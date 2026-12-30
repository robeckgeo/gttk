#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ******************************************************************************
# Project: GeoTIFF ToolKit (GTTK)
# Author: Eric Robeck <robeckgeo@gmail.com>
#
# Copyright (c) 2026, Eric Robeck
# Licensed under the MIT License
# ******************************************************************************

"""
Optimize Compression for the ArcGIS Pro Toolbox.

This script is the user-facing front-end for the GeoTIFF optimization tool,
specifically for use in environments like ArcGIS Pro.

Its primary responsibilities are:
- Parsing all user-provided command-line arguments.
- Performing all intelligent pre-processing analysis (determining SRS, NoData, etc.).
- Constructing a series of command-line calls for GDAL executables.
- Calling the back-end gdal_runner.py script as a subprocess,
  passing the commands as a JSON payload via stdin.
- Handling the final report generation after the back-end script finishes.
"""

import logging
import numpy as np
import os
import sys
import traceback
import json
from contextlib import contextmanager
import subprocess
import tempfile
from osgeo import gdal, osr
from pathlib import Path
from typing import List, Dict, Any, Optional, Union, Tuple, TYPE_CHECKING
from gttk.tools.compare_compression import generate_report_for_datasets
from gttk.utils.band_units import check_written_units, describe_units, resolve_units
from gttk.utils.exceptions import ProcessingStepFailedError
from gttk.utils.optimize_constants import CompressionAlgorithm as CA, ProductType as PT, default_raster_type_for
from gttk.utils.cli_help import render_resolved_settings
from gttk.utils.config_loader import config
from gttk.utils.gdal_env import gdal_env, GDAL_OPTIONS_ARC
from gttk.utils.gdal_runner import create_isolated_env
from gttk.utils.gdal_scripts import python_command, write_script
from gttk.utils.geo_metadata_writer import prepare_xml_for_gdal
from gttk.utils.geotiff_processor import is_nodata_valid, GeoTiffInfo
from gttk.utils.log_helpers import ArcpyLogHandler, PACKAGE_LOGGER
from gttk.utils.path_helpers import get_geotiff_files, prepare_output_path, copy_folder_structure
from gttk.utils.performance_tracker import PerformanceTracker
from gttk.utils.preprocessor import (NEGATIVE_ERRORS, error_floor, find_xml_metadata_file, raised_errors_message,
                                     rounds_values, software_tag)
from gttk.utils.script_arguments import OptimizeArguments, settle_for_input
from gttk.utils.srs_logic import handle_srs_logic, check_vertical_srs_mismatch
from gttk.utils.statistics import calculate_statistics, build_pam_data_from_stats, write_pam_xml

from gttk import __version__

SCRIPT_DIR = Path(__file__).resolve().parent
GDAL_RUNNER_SCRIPT = SCRIPT_DIR.parent / 'utils' / 'gdal_runner.py'

# Global logger variables
logger = logging.getLogger(__name__)
# GDAL configuration is applied per operation by gdal_env(GDAL_OPTIONS_ARC), not at
# import.  GTIFF_SRS_SOURCE in particular changes how every GeoTIFF in the process is
# read, which is not this module's call to make for its importer.


@contextmanager
def _arc_pane_logging(enabled: bool):
    """Send GTTK's log to the geoprocessing pane for the duration of a toolbox call.

    ``main()`` configures logging for the CLI, but the ArcGIS toolbox bypasses ``main()``
    and calls :func:`optimize_compression` itself.  With no handler on the ``gttk``
    logger, every ``logger.info`` in this module -- the resolved-settings block
    included -- went nowhere.  The handler lives only for this call and is skipped
    when another tool already installed one, so nothing prints twice and nothing is
    left behind for the next tool run in the same ArcGIS process.
    """
    package_logger = logging.getLogger(PACKAGE_LOGGER)
    # By name, not isinstance: the ArcGIS toolbox re-imports gttk on every load, so a
    # handler another tool installed may be an instance of an earlier ArcpyLogHandler.
    if not enabled or any(type(h).__name__ == 'ArcpyLogHandler' for h in package_logger.handlers):
        yield
        return
    handler = ArcpyLogHandler()
    handler.setFormatter(logging.Formatter('%(message)s'))
    previous_level = package_logger.level
    if package_logger.getEffectiveLevel() > logging.INFO:
        package_logger.setLevel(logging.INFO)
    package_logger.addHandler(handler)
    try:
        yield
    finally:
        package_logger.removeHandler(handler)
        package_logger.setLevel(previous_level)


if TYPE_CHECKING:
    import arcpy # type: ignore

# --- Temporary File Manager ---
class TemporaryFileManager:
    """Manages a temporary workspace on disk."""
    def __init__(self):
        # tempfile knows the platform's temporary directory; the previous fallback for a
        # missing TEMP variable was the current working directory.
        self.temp_dir = Path(tempfile.mkdtemp(prefix="gttk_"))
        self.temp_files: List[Path] = []
        logger.info(f"Created temporary directory: {self.temp_dir}")

    def get_temp_path(self, filename: str) -> Path:
        """Generates and registers a new path within the temporary directory."""
        temp_path = self.temp_dir / filename
        self.temp_files.append(temp_path)
        logger.debug(f"TemporaryFileManager: Registered temp path: {temp_path}")
        return temp_path

    def cleanup(self):
        """Deletes all registered temporary files and the directory."""
        logger.info(f"Cleaning up {len(self.temp_files)} temporary files...")
        import shutil
        try:
            shutil.rmtree(self.temp_dir)
            logger.info("Temporary directory cleaned up successfully.")
        except OSError as e:
            logger.error(f"Error cleaning up temporary directory {self.temp_dir}: {e}")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.cleanup()
        return False

def run_gdal_commands(commands: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Executes a list of GDAL commands in an isolated OSGeo4W environment
    by calling the gdal_runner.py script as a subprocess.
    """
    osgeo4w_path_str = config.get('paths.osgeo4w')
    if not osgeo4w_path_str:
        raise ValueError(f"'osgeo4w' is not set under [paths] in {config.path}.")
    
    osgeo4w_dir = Path(osgeo4w_path_str)
    python_executable = osgeo4w_dir / "bin" / "python.exe"

    if not python_executable.exists():
        raise FileNotFoundError(f"OSGeo4W Python executable not found at: {python_executable}")
    
    command = [str(python_executable), str(GDAL_RUNNER_SCRIPT)]
    payload = json.dumps({"osgeo4w_root": str(osgeo4w_dir), "commands": commands})
    
    logger.info(f"Executing {len(commands)} GDAL command(s) in isolated environment via {python_executable}...")
    
    captured_outputs = []
    
    try:
        isolated_env = create_isolated_env(osgeo4w_dir)

        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=isolated_env,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        )
        
        stdout, stderr = process.communicate(input=payload)

        if stdout:
            # gdalinfo with JSON output is very verbose; log at debug level
            logger.debug("--- GDAL Runner STDOUT ---")
            for line in stdout.strip().split('\n'):
                logger.debug(f"[Runner]: {line}")
                # Try to parse line as JSON for captured output
                try:
                    captured_data = json.loads(line)
                    if isinstance(captured_data, dict) and "stdout" in captured_data:
                        captured_outputs.append(captured_data)
                except json.JSONDecodeError:
                    pass # Ignore lines that are not JSON
            logger.debug("---------------------------------------\n")
        if stderr:
            logger.warning("--- GDAL Runner STDERR ---")
            for line in stderr.strip().split('\n'):
                logger.warning(f"[Runner]: {line}")
            logger.warning("---------------------------------------\n")

        if process.returncode != 0:
            error_message = f"GDAL runner script failed with exit code {process.returncode}."
            if stderr:
                error_message += f"\n--- STDERR ---\n{stderr.strip()}"
            if stdout:
                 error_message += f"\n--- STDOUT ---\n{stdout.strip()}"
            raise RuntimeError(error_message)
            
        return captured_outputs
            
    except Exception as e:
        logger.error(f"An error occurred while launching the GDAL runner: {e}")
        raise

def _get_initial_info(input_path: Path) -> Dict[str, Any]:
    """Gets initial GeoTIFF info using gdalinfo -json."""
    gdalinfo_command = {
        "command": ["gdalinfo", "-json", str(input_path)],
        "capture_output": True
    }
    logger.info(f"Requesting initial metadata for {input_path} using gdalinfo...")
    return _parse_gdalinfo(run_gdal_commands([gdalinfo_command]), input_path)

def _parse_gdalinfo(captured_output: List[Dict[str, Any]], path: Path) -> Dict[str, Any]:
    """What ``gdalinfo -json``, the last captured command, said about a file."""
    if not captured_output or "stdout" not in captured_output[-1]:
        raise ProcessingStepFailedError(f"No output captured from gdalinfo for {path}.")

    try:
        return json.loads(captured_output[-1]["stdout"])
    except json.JSONDecodeError as e:
        raise ProcessingStepFailedError(f"Failed to parse gdalinfo JSON output for {path}: {e}")

def _get_jxl_options(quality: int, effort: int = 7):
    """
    Maps an integer quality (1-100) to GDAL JXL creation options.
   
    Args:
        quality_int (int): 1-100 (75-100 recommended for JXL).
        effort (int): 1-9 (Speed vs Density). 7 is a strong default for JXL.
       
    Returns:
        list: A list of strings for GDAL creation options.
    """
    options = [f"JXL_EFFORT={effort}"]
   
    if quality == 100:  # Lossless
        options.append("JXL_LOSSLESS=YES")
        # JXL_DISTANCE is ignored when Lossless is YES
    else:  # Lossy
        options.append("JXL_LOSSLESS=NO")
       
        # Calculate Distance using "The Rule of Ten" formula
        # Q90 -> Dist 1.0 (Visually Lossless)
        # Q75 -> Dist 2.5 (Standard Web Quality)
        distance = (100.0 - quality) * 0.1
       
        # Clamp to safe JXL bounds (minimum quality value is 75 -> max distance 2.5)
        distance = max(0.01, distance)
        options.append(f"JXL_DISTANCE={distance:.2f}")
       
        # Explicitly let Alpha follow the main distance
        options.append("JXL_ALPHA_DISTANCE=-1")

    return options

def _determine_target_nodata_and_remap_status(
    input_info: GeoTiffInfo,
    args: OptimizeArguments
) -> Tuple[Optional[Union[float, str]], bool]:
    """
    Determine the target NoData value and whether remapping is needed.
    
    This implements the simplified NoData logic: if source NoData is invalid,
    no pixels can have that value, so just use the user-specified value if provided,
    otherwise unset it (return None).
    
    Args:
        input_info: GeoTiffInfo object with source dataset information
        args: OptimizeArguments with user-specified parameters
    
    Returns:
        A tuple containing:
        - The target NoData value (or None if no NoData needed)
        - Boolean indicating whether remapping is needed
    """
    # Convert string "nan" to np.nan if needed
    user_nodata = None
    if args.nodata is not None:
        if isinstance(args.nodata, str) and args.nodata.lower() == 'nan':
            user_nodata = np.nan
        else:
            user_nodata = float(args.nodata)
    
    # Priority 1: User-specified target NoData always takes precedence
    if user_nodata is not None:
        # Override user request if incompatible with LERC CLI
        if args.algorithm == CA.LERC.value and isinstance(user_nodata, float) and np.isnan(user_nodata):
            SAFE_LERC_NODATA = -32767.0
            logger.warning("User requested NoData 'NaN', but gdal_translate CLI cannot handle NaN with LERC.")
            logger.warning(f"Overriding user request: Substituting NaN with {SAFE_LERC_NODATA} for NoData value.")
            user_nodata = SAFE_LERC_NODATA

        # Check if remapping is needed (source differs from user value)
        needs_remap = (input_info.nodata is not None and input_info.nodata != user_nodata)
        return user_nodata, needs_remap
    
    # If no source NoData, no correction needed
    if input_info.nodata is None:
        return None, False
    
    # If no data type provided, can't validate - return as-is
    if input_info.data_type is None:
        return input_info.nodata, False
    
    # Check if the source NoData value is valid for the data type
    if not is_nodata_valid(input_info.nodata, input_info.data_type):
        # Remap invalid or extreme NoData (e.g. -inf) to a safe value if no user value provided
        logger.warning(
            f"Source NoData value {input_info.nodata} is invalid or extreme for {input_info.data_type}. "
            f"Will attempt to remap to a safe value."
        )
        
        if 'Float' in input_info.data_type:
            # Handle LERC + NaN issue for remapping too
            if args.algorithm == CA.LERC.value:
                SAFE_LERC_NODATA = -32767.0
                logger.warning(f"Remapping invalid NoData to {SAFE_LERC_NODATA} instead of NaN for LERC stability.")
                return SAFE_LERC_NODATA, True
            
            # For floats, map invalid NoData to NaN
            return np.nan, True
        else:
            # For integers, if the current one is invalid no pixels can have that value, so unset it
            return None, False
    
    # Valid source NoData, keep it
    return input_info.nodata, False

_REMAP_NODATA_SCRIPT = """
import sys
import numpy as np
from osgeo import gdal

gdal.UseExceptions()

# NaN arrives as float('nan'); every other value is a plain literal.
SOURCE_NODATA = {source_nodata}
TARGET_NODATA = {target_nodata}

def remap_nodata(input_path, output_path):
    print(f"Opening input dataset: {{input_path}}")
    src_ds = gdal.Open(input_path, gdal.GA_ReadOnly)
    if not src_ds:
        print("Failed to open input dataset")
        sys.exit(1)
    
    # Create output dataset as copy
    driver = gdal.GetDriverByName('GTiff')
    dst_ds = driver.CreateCopy(output_path, src_ds, options=['TILED=YES', 'BIGTIFF=YES', 'COMPRESS=LZW'])
    if not dst_ds:
        print("Failed to create output dataset")
        sys.exit(1)
    
    band_count = src_ds.RasterCount
    print(f"Remapping NoData for {{band_count}} band(s)...")
    
    for band_idx in range(1, band_count + 1):
        src_band = src_ds.GetRasterBand(band_idx)
        dst_band = dst_ds.GetRasterBand(band_idx)
        
        print(f"Band {{band_idx}}: Remapping NoData values...")
        
        # Read the data
        array = src_band.ReadAsArray()
        if array is None:
            print(f"  Warning: Failed to read band {{band_idx}}")
            continue
        
        # NaN is the one value that is not equal to itself, so it needs isnan()
        if SOURCE_NODATA != SOURCE_NODATA:
            nodata_mask = np.isnan(array)
        else:
            nodata_mask = array == SOURCE_NODATA
        remapped_array = np.where(nodata_mask, TARGET_NODATA, array)
        
        # Write back the remapped data
        result = dst_band.WriteArray(remapped_array)
        if result != 0:
            print(f"  Warning: Failed to write remapped data to band {{band_idx}}")
            continue
        
        # Set the NoData value
        dst_band.SetNoDataValue(TARGET_NODATA)
        
        dst_band.FlushCache()
        print(f"  Band {{band_idx}}: NoData remapped successfully")
    
    # Flush all changes
    dst_ds.FlushCache()
    src_ds = None
    dst_ds = None
    print("NoData remapping complete.")

if __name__ == "__main__":
    remap_nodata(sys.argv[1], sys.argv[2])
"""


def _write_nodata_remap_script(
    script_path: Path,
    source_nodata: Union[float, str],
    target_nodata: Union[float, str],
    data_type: str
) -> Path:
    """
    Writes a temporary Python script to remap NoData values for all bands.
    This replaces gdal_calc.py to support multi-band files properly.

    The input and output paths are not part of the script: the command that runs it
    passes them as its two arguments (see ``python_command``).

    Args:
        script_path: Path where the script will be written
        source_nodata: Source NoData value to remap from
        target_nodata: Target NoData value to remap to
        data_type: GDAL data type string (e.g., 'Float32', 'Int16')
    """
    source_nodata = _nodata_number(source_nodata)
    target_nodata = _nodata_number(target_nodata)

    # Check if this is float data
    is_float_type = 'Float' in data_type

    source_is_nan = isinstance(source_nodata, float) and np.isnan(source_nodata)
    target_is_nan = isinstance(target_nodata, float) and np.isnan(target_nodata)

    # For non-float types, NaN cannot be used
    if not is_float_type and (source_is_nan or target_is_nan):
        raise ValueError(f"Cannot use NaN as NoData value for non-float data type: {data_type}")

    return write_script(script_path, _REMAP_NODATA_SCRIPT,
                        source_nodata=source_nodata, target_nodata=target_nodata)


def _nodata_number(value: Union[float, int, str, None]) -> Union[float, int, None]:
    """A NoData value as a number: 'nan' becomes NaN, numeric strings become floats."""
    if isinstance(value, str):
        if value.strip().lower() == 'nan':
            return np.nan
        try:
            return float(value)
        except ValueError:
            raise ValueError(f"NoData value is not a number: {value!r}") from None
    return value

def _build_alpha_threshold_command(
    input_file: str,
    thresholded_alpha_file: str,
    threshold: int = 230,
    alpha_band_index: str = "4"
) -> List[str]:
    """
    Builds a gdal_calc.py command to threshold the alpha band.
    Uses a threshold of 230 (90% opaque) to reduce edge effects.
    Creates a single-band GeoTIFF with the thresholded alpha values.
    """
    threshold_alpha_cmd = [
        "gdal_calc.py",
        "--calc", f"numpy.where(A>={threshold}, 255, 0)",
        "-A", input_file,
        "--A_band", alpha_band_index,
        "--outfile", thresholded_alpha_file,
        "--type", "Byte",
        "--NoDataValue", "0"
    ]
    return threshold_alpha_cmd

def _calculate_overview_levels(x_size: int, y_size: int, tile_size: int = 512) -> List[str]:
    """
    Calculate optimal overview levels, stopping when at least one dimension reaches tile_size.
    
    Generates overview levels [2, 4, 8, 16, ...] until EITHER width OR height
    is less than or equal to tile_size. This prevents generating unnecessary
    overviews for images where one or both dimensions are already small.
    
    Args:
        x_size: Image width in pixels
        y_size: Image height in pixels
        tile_size: Tile/block size (default: 512)
    
    Returns:
        List of overview levels as strings (e.g., ["2", "4", "8"])
    
    Example:
        For a 6000x4000 (width x height) image with 512 tile size:
        - Level 2: 3000x2000 (both > 512)
        - Level 4: 1500x1000 (both > 512)
        - Level 8: 750x500 (height <= 512) STOP
        Returns: [2, 4, 8]
    """
    levels = []
    factor = 2
    
    # Keep generating levels until one dimension reaches tile_size
    while True:
        # Calculate dimensions at this overview level
        overview_width = x_size / factor
        overview_height = y_size / factor
        
        # Add this overview level
        levels.append(str(factor))
        
        # Stop if either dimension is now <= tile_size
        if overview_width <= tile_size or overview_height <= tile_size:
            break

        factor *= 2
        
        # Safety check to prevent infinite loops
        if factor > 2**18:  # sufficient for 1m global COG at equator with 256x256 tiles
            logger.warning(f"Overview calculation stopped at factor {factor}. This is unexpected.")
            break
    
    # Always include at least one overview level if image is larger than tile_size
    if not levels and (x_size > tile_size and y_size > tile_size):
        levels = ["2"]
    
    logger.debug(f"Calculated overview levels for {x_size}x{y_size}: {levels}")
    return levels

_ATTACH_MASK_SCRIPT = """
import sys
import os
import numpy as np
from osgeo import gdal

gdal.UseExceptions()

def attach_mask(target_path, mask_path):
    print(f"Opening target: {{target_path}}")
    ds = gdal.Open(target_path, gdal.GA_Update)
    if not ds:
        print("Failed to open target dataset")
        sys.exit(1)
        
    print(f"Opening mask: {{mask_path}}")
    mask_ds = gdal.Open(mask_path)
    if not mask_ds:
        print("Failed to open mask dataset")
        sys.exit(1)
        
    new_mask_data = mask_ds.GetRasterBand(1).ReadAsArray()
    
    # Check if target already has an internal mask
    band = ds.GetRasterBand(1)
    mask_flags = band.GetMaskFlags()
    has_mask = (mask_flags & gdal.GMF_PER_DATASET) != 0
    
    if has_mask:
        print("Existing internal mask detected. Merging masks...")
        existing_mask = band.GetMaskBand()
        existing_mask_data = existing_mask.ReadAsArray()
        
        # Merge: pixel is valid (255) only if BOTH masks mark it as valid
        # This is a logical AND operation on the mask values
        merged_mask_data = np.minimum(existing_mask_data, new_mask_data)
        
        # Write merged mask back
        mb = existing_mask
        mb.WriteArray(merged_mask_data)
        mb.FlushCache()
        print("Masks merged successfully.")
    else:
        print("Creating new internal mask band...")
        ds.CreateMaskBand(gdal.GMF_PER_DATASET)
        mb = ds.GetRasterBand(1).GetMaskBand()
        mb.WriteArray(new_mask_data)
        mb.FlushCache()
        print("New mask created successfully.")
    
    # Unset NoData
    print("Unsetting NoData values...")
    for i in range(1, ds.RasterCount + 1):
        ds.GetRasterBand(i).DeleteNoDataValue()
        
    ds = None
    mask_ds = None
    print("Mask attachment complete.")

if __name__ == "__main__":
    attach_mask(sys.argv[1], sys.argv[2])
"""


def _write_mask_attachment_script(script_path: Path) -> Path:
    """
    Writes a temporary Python script to attach a mask band to a target GeoTIFF.
    The command that runs it passes the target and the mask raster as its two arguments.
    """
    return write_script(script_path, _ATTACH_MASK_SCRIPT)

_ROUND_SCRIPT = """
import sys
import numpy as np
from osgeo import gdal

gdal.UseExceptions()

OVERVIEWS = {overviews}     # round the overviews of the file, not its data
DECIMALS = {decimals}       # None rounds nothing
FLOOR = {floor}             # the least a positive value may become; None sets no limit
RAISED = {raised}           # what to say when values were raised to it
NEGATIVE = {negative}       # what to say when values are negative; None allows them


def strips(band):
    # Whole rows of blocks, about 8 MB at a time.
    block_rows = max(1, band.GetBlockSize()[1])
    rows = block_rows * max(1, 2 ** 23 // (8 * band.XSize * block_rows))
    for y in range(0, band.YSize, rows):
        yield y, min(rows, band.YSize - y)


def differs(pixels, nodata):
    # A Python float is compared at the precision of the pixels; NaN is dealt with below.
    return np.ones(pixels.shape, bool) if nodata is None or nodata != nodata else pixels != float(nodata)


def refuse_negatives(band):
    scale, offset, masked = band.GetScale(), band.GetOffset(), band.GetMaskFlags() & gdal.GMF_PER_DATASET
    negative, posts, smallest, stored = 0, 0, 0, None
    for y, rows in strips(band):
        pixels = band.ReadAsArray(0, y, band.XSize, rows)
        shown = differs(pixels, band.GetNoDataValue()) & ~np.isnan(pixels)
        if masked:
            shown &= band.GetMaskBand().ReadAsArray(0, y, band.XSize, rows) != 0
        pixels = pixels[shown]
        values = pixels.astype(np.float64) * (1.0 if scale is None else scale) + (offset or 0.0)
        posts += values.size
        if values.size and values.min() < 0:
            negative += np.count_nonzero(values < 0)
            if values.min() < smallest:
                smallest, stored = values.min(), pixels[values.argmin()]
    if negative:
        name = str(stored)
        name = name[:-2] if name.endswith('.0') else name
        scaled = scale is not None or offset is not None
        sys.exit(NEGATIVE.format(negative=negative, posts=posts, stored=name,
                                 smallest=f"{{smallest:.9g}} (stored as {{name}})" if scaled else name))


def round_band(band):
    nodata = band.GetNoDataValue()
    raised, posts = 0, 0
    for y, rows in strips(band):
        pixels = band.ReadAsArray(0, y, band.XSize, rows)
        # Finite values that are not NoData; the others keep their exact bits.
        valid = np.isfinite(pixels) & differs(pixels, nodata)
        values = pixels[valid]
        rounded = values if DECIMALS is None else np.round(values.astype(np.float64), DECIMALS).astype(pixels.dtype)
        if FLOOR is not None:
            least = pixels.dtype.type(FLOOR)
            low = (values > 0) & (rounded < least)
            posts += np.count_nonzero(values >= 0)
            raised += np.count_nonzero(least - values[low] > 1e-6 * least)
            rounded = np.where(low, least, rounded)
        pixels[valid] = rounded
        band.WriteArray(pixels, 0, y)
    band.FlushCache()
    return raised, posts


def main(filepath):
    ds = gdal.Open(filepath, gdal.GA_Update)
    for index in range(1, ds.RasterCount + 1):
        band = ds.GetRasterBand(index)
        if NEGATIVE is not None:
            refuse_negatives(band)
        if DECIMALS is None and FLOOR is None:
            continue
        for part in [band.GetOverview(i) for i in range(band.GetOverviewCount())] if OVERVIEWS else [band]:
            raised, posts = round_band(part)
            print(f"Band {{index}}, {{part.XSize}} x {{part.YSize}}: rounded")
            if raised and RAISED is not None:
                print(RAISED.format(raised=raised, posts=posts, share=raised / posts, floor=FLOOR), file=sys.stderr)
    ds.Close()


if __name__ == "__main__":
    main(sys.argv[1])
"""


def _write_round_data_script(script_path: Path, decimals: Optional[int], floor: Optional[float] = None,
                             raised: Optional[str] = None, negative: Optional[str] = None) -> Path:
    """
    Writes a temporary Python script to round raster values in-place, as ``optimize`` does.
    The command that runs it passes the GeoTIFF as its one argument.

    Args:
        script_path: Path where the script will be written
        decimals: Number of decimal places to round to, or None to round nothing
        floor: The least a positive value may become (see ``preprocessor.error_floor``)
        raised: The warning for values that were raised to it, with its counts still open
        negative: The error for negative values; without one they are allowed
    """
    return write_script(script_path, _ROUND_SCRIPT, overviews=False, decimals=decimals, floor=floor,
                        raised=raised, negative=negative)


def _write_round_overviews_script(script_path: Path, decimals: int, floor: Optional[float] = None) -> Path:
    """
    Writes a temporary Python script to round overview values in-place, like the data.
    This script is intended to be executed by the gdal_runner in the isolated environment;
    the command that runs it passes the GeoTIFF as its one argument.
    """
    return write_script(script_path, _ROUND_SCRIPT, overviews=True, decimals=decimals, floor=floor,
                        raised=None, negative=None)

_DESCRIBE_SCRIPT = """
import sys
from osgeo import gdal

gdal.UseExceptions()

UNITS = {units}


def main(vrt_path, record_path=None):
    ds = gdal.Open(vrt_path, gdal.GA_Update)
    for index, unit in enumerate(UNITS, start=1):
        ds.GetRasterBand(index).SetUnitType(unit)
    if record_path:
        with open(record_path, 'r', encoding='utf-8') as record:
            ds.SetMetadataItem('GEO_METADATA', record.read())
    ds.Close()


if __name__ == "__main__":
    main(*sys.argv[1:])
"""


def _write_describe_script(script_path: Path, units: List[str]) -> Path:
    """
    Writes a temporary Python script that adds to a VRT what gdal_translate cannot take.

    That is the unit of each band, for which it has no option, and the GEO_METADATA record,
    which can be longer than a command line. The command that runs it passes the VRT and,
    optionally, the file with the record as its arguments.
    """
    return write_script(script_path, _DESCRIBE_SCRIPT, units=list(units))


def _orchestrate_geotiff_optimization(args: OptimizeArguments, tracker: Optional[PerformanceTracker] = None):
    """Builds and executes a sequence of GDAL commands."""
    
    if tracker:
        tracker.start("gdal_processing")
    
    # 1. Initial State Assessment
    assert args.input_path is not None, "Input path must be provided"
    if not isinstance(args.input_path, Path):
        raise TypeError("optimize_compression requires a single Path object for input_path.")

    info = _get_initial_info(args.input_path)
    
    # Create a GeoTiffInfo object from the gdalinfo output
    wkt = info.get('coordinateSystem', {}).get('wkt', '')
    srs = osr.SpatialReference()
    srs.ImportFromWkt(wkt)
    geo_transform = tuple(info.get('geoTransform', [0, 1, 0, 0, 0, -1]))
    
    input_info = GeoTiffInfo(
        filepath=str(args.input_path),
        wkt_string=wkt,
        geo_transform=geo_transform,
        srs=srs,
        x_size=info.get('size', [0, 0])[0],
        y_size=info.get('size', [0, 0])[1],
        bands=len(info.get('bands', [])),
        res_x=abs(geo_transform[1]),
        res_y=abs(geo_transform[5]),
        # gdalinfo -json spells a NaN NoData as the string "nan"; every later step wants a number.
        nodata=_nodata_number(info.get('bands', [{}])[0].get('noDataValue')),
        data_type=info.get('bands', [{}])[0].get('type'),
        has_alpha=any(b.get('colorInterpretation') == 'Alpha' for b in info.get('bands', []))
    )

    target_srs = handle_srs_logic(args, input_info)

    # An alpha band becomes a mask, unless the options keep it.
    source_bands = info.get('bands', [])
    alpha_band_index = next((i for i, band in enumerate(source_bands, start=1)
                             if args.mask_alpha and band.get('colorInterpretation') == 'Alpha'), None)

    # The units come from the input: gdal_translate drops them, and the intermediate has the
    # new vertical frame, whose unit GDAL gives for a band without one of its own.
    units, unit_note = resolve_units(
        args.product_type, args.unit if 'unit' in args.explicit_fields else None,
        [band.get('unit', '') for i, band in enumerate(source_bands, start=1) if i != alpha_band_index],
        input_info.srs, target_srs)
    args.unit = describe_units(units)

    notes = settle_for_input(args, input_info.data_type,
                             info.get('metadata', {}).get('', {}).get('AREA_OR_POINT'),
                             paletted=any('colorTable' in band for band in source_bands))
    if unit_note:
        notes['unit'] = unit_note

    # Nobody typed these flags -- they came from a dialog, or from the profile -- so
    # saying where each one came from matters more here than on the command line.
    logger.info(render_resolved_settings(args, notes=notes, data_type=str(input_info.data_type)))

    if args.product_type == PT.DEM.value:
        ds = gdal.Open(str(args.input_path))
        if ds:
            try:
                check_vertical_srs_mismatch(ds, args.vertical_srs, str(args.input_path))
            finally:
                ds = None # Ensure the dataset is closed to release file locks

    commands = []
    current_input = args.input_path
    
    # Determine masking logic (must be defined before use)
    should_mask = False
    if args.mask_nodata is True:
        should_mask = True
    elif args.mask_nodata is None:
        if args.product_type == PT.THEMATIC.value:
            # Thematic data should NOT have transparency masks
            should_mask = False
        elif input_info.has_alpha and args.mask_alpha:
            should_mask = True
        elif args.product_type == PT.IMAGE.value:
            should_mask = True

    with TemporaryFileManager() as tfm:
        # --- Step 1: Remap NoData Values if Necessary ---
        target_nodata, needs_remapping = _determine_target_nodata_and_remap_status(input_info, args)
        
        if needs_remapping:
            if tracker:
                tracker.start("nodata_remap")
            
            assert target_nodata is not None, "target_nodata should not be None when remapping is needed"
            
            remapped_file = tfm.get_temp_path("nodata_remapped.tif")
            
            # Use Python script for multi-band NoData remapping
            logger.info(f"Step 1: Remapping NoData from {input_info.nodata} to {target_nodata}")
            remap_script_path = tfm.get_temp_path("remap_nodata.py")
            _write_nodata_remap_script(
                remap_script_path,
                input_info.nodata,
                target_nodata,
                input_info.data_type or "Float32"
            )
            commands.append(python_command(remap_script_path, current_input, remapped_file))
            current_input = remapped_file
            
            if tracker:
                tracker.stop("nodata_remap")

        # --- Step 2: Packed Preprocessing Translate ---
        if tracker:
            tracker.start("intermediate_processing")
        
        preprocessed_file = tfm.get_temp_path("preprocessed.tif")
        preprocess_cmd = ["gdal_translate",
                          "--config", "OSR_WKT_FORMAT", "WKT2_2019",
                          "--config", "GTIFF_WRITE_SRS_WKT2", "YES",
                          "--config", "GTIFF_SRS_SOURCE", "WKT",
                          "-of", "GTiff", "-co", "TILED=YES", "-co", "BIGTIFF=YES"]

        # Add metadata
        source_metadata = info.get('metadata', {}).get('', {})
        new_software_tag = software_tag(source_metadata.get('TIFFTAG_SOFTWARE'),
                                        getattr(args, 'software_stamp', True))
        # Check for vertical SRS to conditionally remove UNITTYPE
        # This removes potential conflicts if vertical SRS is being stripped
        has_vertical = 'VERT_CS' in wkt or 'VERTCRS' in wkt

        for key, value in source_metadata.items():
            if key == 'TIFFTAG_SOFTWARE':
                continue

            if key == 'UNITTYPE' and has_vertical and not args.vertical_srs:
                continue

            # Quote the value to handle potential special characters
            preprocess_cmd.extend(["-mo", f"{key}={value}"])
        if new_software_tag is not None:
            preprocess_cmd.extend(["-mo", f"TIFFTAG_SOFTWARE={new_software_tag}"])

        # Add Area/Point with correct priority
        final_raster_type = args.raster_type or default_raster_type_for(args.product_type)
        preprocess_cmd.extend(["-mo", f"AREA_OR_POINT={final_raster_type}"])

        # State the bands to keep: all of them, except an alpha band that becomes a mask.
        for i in range(1, len(source_bands) + 1):
            if i != alpha_band_index:
                preprocess_cmd.extend(["-b", str(i)])

        if target_nodata is not None:
            # If masking is enabled, the NoData value will be unset later.
            # BUT, we need to preserve it during this step so the mask generation works correctly if it depends on it.
            # Only use "nan" for float data types
            if isinstance(target_nodata, float) and np.isnan(target_nodata) and input_info.data_type and 'Float' in input_info.data_type:
                preprocess_cmd.extend(["-a_nodata", "nan"])
            else:
                preprocess_cmd.extend(["-a_nodata", str(target_nodata)])
        else:
            # If target_nodata is None, explicitly unset NoData to not inherit default values
            # from previous steps (e.g. gdal_calc defaults) or the source file.
            preprocess_cmd.extend(["-a_nodata", "none"])

        preprocess_cmd.extend([str(current_input), str(preprocessed_file)])
        commands.append({"command": preprocess_cmd})
        current_input = preprocessed_file
        logger.info(f"Step 3: Packed preprocessing command created. Output: {current_input}")
        
        # --- Step 3: Handle Masking (Alpha to Mask OR NoData Masking) ---
        # The 'preprocessed.tif' has data bands.
        # A mask file may need to be created and attached to it.
        
        mask_source_file = None
        
        if input_info.has_alpha and args.mask_alpha:
            # Case A: Alpha -> Mask
            if tracker:
                tracker.start("alpha_threshold")
            
            logger.info("Step 3b: Extracting and thresholding alpha band for mask...")
            thresholded_alpha_file = tfm.get_temp_path("alpha_thresholded.tif")
            
            # Use the ORIGINAL input (before preprocessing) to get the alpha band.
            # The original input might be 'rounded.tif' or 'remapped.tif' which is fine as they preserved bands.
            # But 'current_input' was just updated to 'preprocessed.tif' which DOES NOT have the alpha band!
            input_for_mask = preprocess_cmd[-2]
            
            # Dynamically determine alpha band index for the CLI call
            # We need the index of the alpha band in 'input_for_mask'
            # Note: input_for_mask corresponds to 'current_input' BEFORE the update above, 
            # so it has all original bands.
            
            alpha_idx_arg = "4" # Default fallback for most RGBA files
            if alpha_band_index:
                alpha_idx_arg = str(alpha_band_index)
            
            alpha_threshold_cmd = _build_alpha_threshold_command(
                input_file=input_for_mask,
                thresholded_alpha_file=str(thresholded_alpha_file),
                alpha_band_index=alpha_idx_arg
            )
            commands.append({"command": alpha_threshold_cmd})
            mask_source_file = thresholded_alpha_file
            
            if tracker:
                tracker.stop("alpha_threshold")
                
        elif should_mask and target_nodata is not None:
            # Case B: NoData -> Mask
            if tracker:
                tracker.start("mask_creation")
            
            logger.info(f"Step 3b: Creating mask from NoData ({target_nodata})...")
            mask_from_nodata_file = tfm.get_temp_path("mask_from_nodata.tif")
            
            # Use preprocessed file (current_input) which has the correct NoData set
            # Create mask: 0 where NoData, 255 where valid
            # Only use isnan for float data types, not for integers
            if isinstance(target_nodata, float) and np.isnan(target_nodata) and input_info.data_type and 'Float' in input_info.data_type:
                mask_calc_expr = "numpy.where(numpy.isnan(A), 0, 255)"
            else:
                mask_calc_expr = f"numpy.where(A == {target_nodata}, 0, 255)"
            
            mask_cmd = [
                "gdal_calc.py",
                "--calc", mask_calc_expr,
                "-A", str(current_input),
                "--outfile", str(mask_from_nodata_file),
                "--type", "Byte",
                "--NoDataValue", "0"
            ]
            commands.append({"command": mask_cmd})
            mask_source_file = mask_from_nodata_file
            
            if tracker:
                tracker.stop("mask_creation")

        # Attach the mask if we created one
        if mask_source_file:
            if tracker:
                tracker.start("mask_attachment")
            
            logger.info(f"Step 3c: Attaching internal mask to {current_input}...")
            
            attach_script_path = tfm.get_temp_path("attach_mask.py")
            _write_mask_attachment_script(attach_script_path)

            # Run the python script via gdal_runner
            commands.append(python_command(attach_script_path, current_input, mask_source_file))
            
            if tracker:
                tracker.stop("mask_attachment")

        # --- Step 4: Round the Values, and Look After Those of an Error Raster ---
        # After the masks, as in the standard path: a value that they hide is no error, and
        # one that rounds to the NoData value must not be hidden.
        floor = error_floor(args, input_info.data_type)
        is_error_raster = args.product_type == PT.ERROR.value
        if rounds_values(args, input_info.data_type) or is_error_raster:
            if tracker:
                tracker.start("rounding")

            decimals = int(args.decimals) if rounds_values(args, input_info.data_type) else None
            if decimals is not None:
                logger.info(f"Step 3d: Rounding data to {decimals} decimal places...")
            round_data_script_path = tfm.get_temp_path("round_data.py")
            _write_round_data_script(
                round_data_script_path, decimals, floor,
                raised=raised_errors_message(args, input_info.data_type) if floor is not None else None,
                negative=NEGATIVE_ERRORS if is_error_raster else None)
            commands.append(python_command(round_data_script_path, current_input))

            if tracker:
                tracker.stop("rounding")

        if tracker:
            tracker.stop("intermediate_processing")

        # --- Step 5: Build and Round Internal Overviews (ONLY IF NEEDED) ---
        # Determine if file has an internal mask (either newly created or from source)
        has_internal_mask = (mask_source_file is not None)
        
        # Check if input file had a mask that gdal_translate preserved
        for band in info.get('bands', []):
            mask_info = band.get('mask', {})
            flags = mask_info.get('flags', [])
            if 'PER_DATASET' in flags:
                has_internal_mask = True
                logger.info("Detected existing internal mask from input file")
                break
        
        # Determine overview strategy
        # Rounding workflow requires: float data, lossless compression, and no internal mask
        # Internal masks conflict with external overview creation and overview rounding
        should_round_overviews = (
            args.overviews and
            isinstance(args.decimals, int) and
            not getattr(args, 'discard_lsb', False) and  # LSB mode quantizes at write time, not via np.round
            args.algorithm in [CA.LZW.value, CA.DEFLATE.value, CA.ZSTD.value] and
            args.product_type in [PT.DEM.value, PT.ERROR.value, PT.SCIENTIFIC.value] and
            'Float' in str(input_info.data_type) and
            not has_internal_mask
        )
        
        # Log the decision
        if args.overviews:
            if should_round_overviews:
                logger.info("Overview strategy: ROUNDING workflow (float data, lossless compression, no mask)")
            elif has_internal_mask:
                logger.info("Overview strategy: STANDARD workflow (internal mask detected)")
            else:
                logger.info("Overview strategy: STANDARD workflow (rounding conditions not met)")
        # Build and round internal overviews if rounding workflow is active
        if should_round_overviews:
            if tracker:
                tracker.start("overview_creation")
            
            # Type guard: should_round_overviews is True means args.decimals is not None
            assert args.decimals is not None, "args.decimals must be set when should_round_overviews is True"
            
            logger.info("Building internal overviews on preprocessed file for rounding (float data, no mask).")
            resample_alg = args.overview_resampling
            overview_list = _calculate_overview_levels(input_info.x_size, input_info.y_size, tile_size=args.tile_size)
            logger.info(f"Using overview levels: {', '.join(overview_list)}")
            
            # Build uncompressed internal overviews on preprocessed file
            build_overviews_cmd = [
                "gdaladdo",
                "-r", resample_alg,
                "-ro",  # Internal overviews
                "--config", "OSR_WKT_FORMAT", "WKT2_2019",
                "--config", "GTIFF_WRITE_SRS_WKT2", "YES",
                "--config", "GTIFF_SRS_SOURCE", "WKT",
                "--config", "COMPRESS_OVERVIEW", "NONE",  # Uncompressed for rounding
                "--config", "TILED", "YES",
                "--config", "BLOCKXSIZE", str(args.tile_size),
                "--config", "BLOCKYSIZE", str(args.tile_size),
                str(current_input)
            ]
            build_overviews_cmd.extend(overview_list)
            commands.append({"command": build_overviews_cmd})
            
            # Round the overviews
            logger.info(f"Rounding overviews to {args.decimals} decimal places...")
            round_overviews_script_path = tfm.get_temp_path("round_overviews.py")
            _write_round_overviews_script(round_overviews_script_path, args.decimals, floor)
            commands.append(python_command(round_overviews_script_path, current_input))
            
            if tracker:
                tracker.stop("overview_creation")


        # --- Step 6: Final Compression (with COPY_SRC_OVERVIEWS) ---
        if tracker:
            tracker.start("final_translate")
            
        # What the output says goes into a VRT first, and how it is stored into the command
        # that writes it. With both in one call, gdal_translate drops the units of the bands.
        translate_options = ["-of", "VRT"]

        # Add Area/Point with correct priority
        # Use user's value ONLY if it's explicitly provided and not an empty string from the toolbox.
        final_raster_type = args.raster_type or default_raster_type_for(args.product_type)
        translate_options.extend(["-mo", f"AREA_OR_POINT={final_raster_type}"])
        
        creation_options = [
            "GEOTIFF_VERSION=1.1",
            "BIGTIFF=IF_SAFER",
            f"NUM_THREADS={args.num_threads}",
            f"COMPRESS={args.algorithm}"
        ]
        
        if args.cog:
            creation_options.extend([
                f'BLOCKSIZE={args.tile_size}',
            ])
            
            if args.overviews:
                if should_round_overviews:
                    # Use existing overviews (built on intermediate and rounded)
                    creation_options.append('OVERVIEWS=FORCE_USE_EXISTING')
                else:
                    # Let COG driver build overviews.  Its own default kernel
                    # interpolates, which invents class codes in categorical data.
                    creation_options.append('OVERVIEWS=AUTO')
                    creation_options.append(f'OVERVIEW_RESAMPLING={args.overview_resampling}')
                # The COG driver otherwise defaults OVERVIEW_COMPRESS to LZW.
                creation_options.append(f'OVERVIEW_COMPRESS={args.overview_compress}')
                if (args.overview_compress in [CA.LZW.value, CA.DEFLATE.value, CA.ZSTD.value]
                        and args.overview_predictor and int(args.overview_predictor) != 1):
                    creation_options.append(f'OVERVIEW_PREDICTOR={args.overview_predictor}')
            else:
                creation_options.append('OVERVIEWS=NONE')
        else:
            creation_options.extend([
                "TILED=YES",
                f"BLOCKXSIZE={args.tile_size}",
                f"BLOCKYSIZE={args.tile_size}",
            ])
            
            if args.overviews:
                if should_round_overviews:
                    # Copy existing overviews from intermediate
                    creation_options.append("COPY_SRC_OVERVIEWS=YES")
                else:
                    # Don't copy - will build external overviews after
                    creation_options.append("COPY_SRC_OVERVIEWS=NO")
            else:
                creation_options.append("COPY_SRC_OVERVIEWS=NO")

        if (args.algorithm in [CA.LZW.value, CA.DEFLATE.value, CA.ZSTD.value]
                and args.predictor and int(args.predictor) != 1):
            creation_options.append(f"PREDICTOR={args.predictor}")
        if args.algorithm == CA.JPEG.value:
            quality_flag = f"QUALITY={args.quality}" if args.cog else f"JPEG_QUALITY={args.quality}"
            creation_options.append(quality_flag)
            if not args.cog:
                creation_options.append("PHOTOMETRIC=YCBCR") # COGs use YCbCr by default, don't have PHOTOMETRIC option
        if args.algorithm == CA.JXL.value and args.quality is not None:
            jxl_options = _get_jxl_options(args.quality)
            creation_options.extend(jxl_options)
        if args.algorithm in [CA.LERC.value, CA.LERC_DEFLATE.value, CA.LERC_ZSTD.value]:
            creation_options.append(f"MAX_Z_ERROR={args.max_z_error}")

        # Compression level: the COG driver uses LEVEL; the GTiff driver uses ZLEVEL
        # (deflate) / ZSTD_LEVEL (zstd) -- also covering the LERC_DEFLATE/LERC_ZSTD
        # backends. The arc path previously set no level option at all.
        if args.level:
            if args.algorithm in [CA.DEFLATE.value, CA.LERC_DEFLATE.value]:
                creation_options.append(f"LEVEL={args.level}" if args.cog else f"ZLEVEL={args.level}")
            elif args.algorithm in [CA.ZSTD.value, CA.LERC_ZSTD.value]:
                creation_options.append(f"LEVEL={args.level}" if args.cog else f"ZSTD_LEVEL={args.level}")

        # DISCARD_LSB is a benchmark-only capability implemented in the standard optimize
        # path (which computes per-band magnitude in-process). The arc path stages GDAL
        # commands before the preprocessed file exists, so it is not applied here.
        if getattr(args, 'discard_lsb', False):
            logger.warning("discard_lsb is only applied in the standard optimize path, not in "
                           "ArcGIS (arc) mode; this output will not be LSB-quantized.")

        translate_options.extend(["-stats"])

        # Ensure NoData value is explicitly set on the final output
        if target_nodata is not None and not should_mask:
             if isinstance(target_nodata, float) and np.isnan(target_nodata):
                # Handle the LERC + NaN issue by substituting a safe numeric value
                if args.algorithm == CA.LERC.value and 'Float' in (input_info.data_type or 'Float32'):
                    SAFE_LERC_NODATA = -32767.0
                    logger.warning("WARNING: gdal_translate CLI cannot handle NaN NoData with LERC compression.")
                    logger.warning(f"Substituting NaN with {SAFE_LERC_NODATA} for NoData value.")
                    translate_options.extend(["-a_nodata", str(SAFE_LERC_NODATA)])
                else:
                    translate_options.extend(["-a_nodata", "nan"])
             else:
                translate_options.extend(["-a_nodata", str(target_nodata)])

        if target_srs:
            translate_options.extend(["-a_srs", target_srs.ExportToWkt(['FORMAT=WKT2_2019'])])
            
            # For custom vertical CRSs (without EPSG codes), also store the full WKT in metadata
            # This preserves datum names and axis information that GeoTIFF's GeoKey encoding loses
            if target_srs.IsCompound():
                # Check if the vertical component has an EPSG authority code
                vert_auth_name = target_srs.GetAuthorityName('COMPD_CS|VERT_CS')
                vert_auth_code = target_srs.GetAuthorityCode('COMPD_CS|VERT_CS')
                
                # Only store metadata if we don't have a valid EPSG code
                is_epsg_vertical = (vert_auth_name == 'EPSG' and vert_auth_code is not None)
                
                if not is_epsg_vertical:
                    # No EPSG code for vertical CRS - store full WKT to preserve custom datum info
                    logger.info("Custom vertical CRS detected (non-EPSG). Storing full WKT2 in metadata to preserve datum information.")
                    wkt2_full = target_srs.ExportToWkt(['FORMAT=WKT2_2019'])
                    translate_options.extend(["-mo", f"COMPOUND_CRS_WKT2={wkt2_full}"])

        # --- Add GEO_METADATA if requested ---
        xml_metadata_temp_path = None
        geo_metadata = getattr(args, 'geo_metadata', False)
        if geo_metadata:
            if isinstance(geo_metadata, bool):
                xml_path = find_xml_metadata_file(Path(args.input_path))
                if xml_path is None:
                    logger.info(f"XML metadata file not found for {args.input_path.name}. Skipping metadata embedding.")
            else:
                xml_path = Path(geo_metadata)
            if xml_path is not None:
                # Pretty-printed without being changed (see geo_metadata_writer); written to a
                # temporary file to stay clear of command-line length limits.
                xml_content = prepare_xml_for_gdal(xml_path)
                xml_metadata_temp_path = tfm.get_temp_path("geo_metadata.xml")
                xml_metadata_temp_path.write_text(xml_content, encoding='utf-8')
                logger.info(f"Prepared GEO_METADATA from {xml_path.name}.")

        gdal_translate = ["gdal_translate",
                          "--config", "OSR_WKT_FORMAT", "WKT2_2019",
                          "--config", "GTIFF_WRITE_SRS_WKT2", "YES",
                          "--config", "GTIFF_SRS_SOURCE", "WKT"]
        output_vrt = tfm.get_temp_path("output.vrt")
        commands.append({"command": gdal_translate + translate_options + [str(current_input), str(output_vrt)]})

        describe_script_path = tfm.get_temp_path("describe_output.py")
        _write_describe_script(describe_script_path, units)
        commands.append(python_command(describe_script_path, output_vrt,
                                       *([xml_metadata_temp_path] if xml_metadata_temp_path else [])))

        final_translate_cmd = gdal_translate + ["-of", "COG" if args.cog else "GTiff"]
        for co in creation_options:
            final_translate_cmd.extend(["-co", co])
        commands.append({"command": final_translate_cmd + [str(output_vrt), str(args.output_path)]})

        logger.info(f"Step 5: Final compression command created. Output: {args.output_path}")

        if tracker:
            tracker.stop("final_translate")

        # --- Step 7: Build external overviews for GTiff if using standard workflow ---
        # If an internal mask is present, use internal overviews (-ro) to avoid GDAL warnings
        # about unsupported external overviews with internal masks
        
        if not args.cog and args.overviews and not should_round_overviews:
            if tracker:
                tracker.start("external_overviews")
            
            logger.info("Step 6: Building overviews on final GTiff file (standard workflow)...")
            resample_alg = args.overview_resampling
            overview_levels = _calculate_overview_levels(input_info.x_size, input_info.y_size, tile_size=args.tile_size)
            
            external_overview_cmd = [
                "gdaladdo",
                "-r", resample_alg,
                "--config", "OSR_WKT_FORMAT", "WKT2_2019",
                "--config", "GTIFF_WRITE_SRS_WKT2", "YES",
                "--config", "GTIFF_SRS_SOURCE", "WKT",
                "--config", "COMPRESS_OVERVIEW", args.algorithm,
                "--config", "TILED", "YES",
                "--config", "BLOCKXSIZE", str(args.tile_size),
                "--config", "BLOCKYSIZE", str(args.tile_size),
            ]
            
            # If internal mask is present, force internal overviews to avoid warning/issues with external ovr + internal mask
            if has_internal_mask:
                 logger.info("Internal mask detected. Forcing internal overviews to avoid GDAL conflicts.")
                 external_overview_cmd.append("-ro")
            
            # Add predictor if applicable
            if args.algorithm in [CA.LZW.value, CA.DEFLATE.value, CA.ZSTD.value] and args.predictor:
                external_overview_cmd.extend(["--config", "PREDICTOR_OVERVIEW", str(args.predictor)])
            
            external_overview_cmd.append(str(args.output_path))
            external_overview_cmd.extend(overview_levels)
            
            commands.append({"command": external_overview_cmd})
            logger.info(f"Overviews will be built with {args.algorithm} compression and levels: {', '.join(overview_levels)}")
            
            if tracker:
                tracker.stop("external_overviews")

        # What the file says by itself, without a sidecar beside it
        commands.append({"command": ["gdalinfo", "--config", "GDAL_PAM_ENABLED", "NO",
                                     "-json", "-nomd", "-norat", "-noct", str(args.output_path)],
                         "capture_output": True})

        # Print all commands staged in order
        logger.info(f"\nGDAL commands staged. Total commands: {len(commands)}")
        logger.info("---------------------------------------\n")
        for line in [" ".join(cmd['command']) for cmd in commands]:
            logger.info(f"> {line}\n")
        logger.info("---------------------------------------\n")

        # --- Execute all commands, and read back the units that arrived ---
        written = _parse_gdalinfo(run_gdal_commands(commands), args.output_path)
        check_written_units([band.get('unit', '') for band in written.get('bands', [])], units, args.output_path)

        # --- Write external .aux.xml if requested ---
        if args.write_pam_xml:
            if tracker:
                tracker.start("pam_xml_generation")
            
            logger.info("Writing external .aux.xml file for the final dataset...")
            
            output_ds = gdal.Open(str(args.output_path), gdal.GA_ReadOnly)
            if output_ds:
                stats = calculate_statistics(output_ds)
                if stats:
                    pam_data = build_pam_data_from_stats(stats, output_ds)
                    write_pam_xml(str(args.output_path), pam_data)
                    logger.info(f"Successfully wrote .aux.xml file for {args.output_path}")
                else:
                    logger.warning("Failed to calculate statistics for .aux.xml file.")
                output_ds = None
            else:
                logger.error(f"Failed to open output file {args.output_path} for statistics calculation.")
            
            if tracker:
                tracker.stop("pam_xml_generation")
        
        if tracker:
            tracker.stop("gdal_processing")

def optimize_compression(args: OptimizeArguments, tracker: Optional[PerformanceTracker] = None):
    """Public entry point: applies GTTK's GDAL settings for this call only.

    The settings are restored afterwards, so importing this module does not
    change GDAL's behaviour for the rest of the host process.
    """
    with gdal_env(GDAL_OPTIONS_ARC), _arc_pane_logging(args.arc_mode or False):
        return _optimize_compression_arc_inner(args, tracker)


def _optimize_and_report(args: OptimizeArguments, tracker: Optional[PerformanceTracker] = None):
    """One file: the GDAL commands, then the comparison report."""
    _orchestrate_geotiff_optimization(args, tracker)
    if tracker:
        tracker.start("report_generation")
    logger.info("GDAL processing complete. Generating report...")

    # Use shared report generation function passing PATHS instead of open datasets
    # to avoid file locking issues affecting tifffile/metadata extraction
    generate_report_for_datasets(
        str(args.input_path),
        str(args.output_path),
        args,
        'Input File',
        'Output File',
        args.report_suffix or '_comp'
    )

    if tracker:
        tracker.stop("report_generation")


def _optimize_compression_arc_inner(args: OptimizeArguments, tracker: Optional[PerformanceTracker] = None) -> int:
    """
    Main entry point for the ArcPy script.

    Returns:
        0 when every file was optimized, 1 when some of a directory were not. A single file
        that fails raises, and the toolbox shows the message.
    """
    input_path = str(args.input_path)
    output_path = str(args.output_path)
    failed: List[str] = []

    if tracker:
        tracker.start("total_processing")

    if os.path.isdir(input_path):
        if not os.path.exists(output_path):
            os.makedirs(output_path)
        copy_folder_structure(input_path, output_path)
        geotiff_files = get_geotiff_files(input_path)
        for file_path in geotiff_files:
            out_file = prepare_output_path(input_path, output_path, file_path)
            try:
                # Arguments of its own for every file: what one raster decides, such as its
                # unit or predictor, says nothing about the next.
                current_args = OptimizeArguments(**{**vars(args), 'input_path': Path(file_path),
                                                    'output_path': Path(out_file)})
                _optimize_and_report(current_args, tracker)
            except Exception as e:
                logger.error(f"Error processing {file_path}: {e}")
                failed.append(Path(file_path).name)
        if failed:
            logger.error(f"{len(failed)} of {len(geotiff_files)} files failed: {', '.join(failed[:10])}"
                         f"{'...' if len(failed) > 10 else ''}")
    else:
        try:
            _optimize_and_report(args, tracker)
        except RuntimeError as e:
            # This is the exception from run_gdal_commands with detailed stderr
            logger.error(f"A GDAL execution error occurred:\n{e}")
            if tracker:
                tracker.stop("total_processing")
            raise e # Re-raise the exception to be caught by the .pyt file
        except Exception as e:
            logger.error(f"AN UNEXPECTED ERROR OCCURRED: {e}")
            traceback.print_exc(file=sys.stderr)
            if tracker:
                tracker.stop("total_processing")
            # Wrap the generic exception to be caught by the .pyt file
            raise RuntimeError(f"An unexpected error occurred: {e}")

    if tracker:
        tracker.stop("total_processing")
    return 1 if failed else 0
