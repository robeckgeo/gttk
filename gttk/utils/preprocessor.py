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
GeoTIFF Preprocessing Pipeline.

This module contains the core logic for the optimization preprocessing pipeline. It
builds a tiled intermediate copy of the input (in GDAL's ``/vsimem`` when it fits, beside
the output when it does not), converts an alpha band to an internal mask, remaps or masks
NoData, rounds floating-point data strip by strip without touching NoData or non-finite
pixels, carries the source metadata across (stamping ``TIFFTAG_SOFTWARE`` unless told not
to), sets the raster type and the CRS, and embeds an XML record in the GEO_METADATA tag
when asked, before the final compression stage.

Classes:
    Workspace: A context manager for this run's intermediates, in memory or on disk.

Functions:
    software_tag: The ``TIFFTAG_SOFTWARE`` value an optimized file carries.
    rounds_values: Whether a run rounds the values at all.
    round_overviews: Round built overviews the same way as the data.
    error_floor: The least a positive value of an error raster may become.
    refuse_negative_errors: Stop at an error raster with negative values.
    preprocess_geotiff: The pipeline.
"""
import logging
import math
import numpy as np
import shutil
import tempfile
import traceback
import uuid
from osgeo import gdal, gdal_array, osr
from pathlib import Path
from typing import Iterator, List, NamedTuple, Optional, Tuple
from gttk.utils.exceptions import ProcessingStepFailedError
from gttk.utils.optimize_constants import (LERC_ALGORITHMS, CompressionAlgorithm as CA, ProductType as PT,
                                           default_raster_type_for, discard_lsb_bits_for)
from gttk.utils.geotiff_processor import (GeoTiffInfo, is_nodata_valid, mask_nodata_value, nodata_as_held,
                                           nodata_mask, normalize_existing_mask, remap_nodata_value)
from gttk.utils.geo_metadata_writer import write_geo_metadata
from gttk.utils.path_helpers import find_xml_metadata_file
from gttk.utils.script_arguments import OptimizeArguments

logger = logging.getLogger(__name__)

from gttk import __version__


def _discard_lsb_float(array, decimals, valid_mask):
    """Clear the low mantissa bits of a float32/float64 array (round-to-nearest), sized so the
    worst-case absolute error stays within ``decimals`` decimal places for the band's max
    magnitude. Invalid pixels (NoData / non-finite, per ``valid_mask``) are left untouched.

    Driver-independent equivalent of GDAL's DISCARD_LSB (the COG driver does not support the
    DISCARD_LSB creation option); applying it to the source bands also lets built overviews
    inherit the quantization. Returns (new_array, bits_cleared); bits_cleared == 0 => unchanged.
    """
    if array.dtype == np.float32:
        uint_t, mantissa = np.uint32, 23
    elif array.dtype == np.float64:
        uint_t, mantissa = np.uint64, 52
    else:
        return array, 0
    if not np.any(valid_mask):
        return array, 0
    vmax = float(np.max(np.abs(array[valid_mask])))
    k = discard_lsb_bits_for(decimals, vmax, mantissa_bits=mantissa)
    if k <= 0:
        return array, 0
    out = array.copy()
    u = out.view(uint_t)
    half = uint_t(1) << uint_t(k - 1)
    keep = uint_t(np.iinfo(uint_t).max) ^ uint_t((1 << k) - 1)
    u[valid_mask] = (u[valid_mask] + half) & keep
    return out, k


def software_tag(existing: Optional[str], stamp: bool = True) -> Optional[str]:
    """The ``TIFFTAG_SOFTWARE`` value an optimized file carries.

    With ``stamp`` the tag records that GTTK wrote the file: ``"<existing> - optimized by
    GeoTIFF ToolKit v<version>"``, or ``"GeoTIFF ToolKit v<version>"`` when the input had
    none. Without it the input's value comes back as it is, None included, so that nothing
    is written: a product pipeline that sets the tag itself before calling GTTK keeps it.

    Example:
        >>> software_tag('Producer 1.0', stamp=False)
        'Producer 1.0'
        >>> software_tag(None, stamp=False) is None
        True
        >>> software_tag('Producer 1.0').startswith('Producer 1.0 - optimized by GeoTIFF ToolKit v')
        True
        >>> software_tag(None).startswith('GeoTIFF ToolKit v')
        True
    """
    if not stamp:
        return existing
    existing = (existing or '').strip()
    if existing:
        return f"{existing} - optimized by GeoTIFF ToolKit v{__version__}"
    return f"GeoTIFF ToolKit v{__version__}"


#: Rounding reads full-width strips of about this many bytes (a whole number of block rows).
STRIP_TARGET_BYTES = 16 * 1024 * 1024


#: What a run says when it raised errors, and when it stops at negative ones. Constants,
#: because the ArcGIS path counts in a script of its own, under another interpreter.
RAISED_ERRORS = ("{raised:,} of {posts:,} errors ({share:.1%}) are too small for {setting} and could have become 0, "
                 "which means 'no error'. They were raised to {floor:g}. {way_out} keeps them apart.")
NEGATIVE_ERRORS = ("Negative values: {negative:,} of {posts:,}, the smallest {smallest}. An error is a standard "
                   "deviation and cannot be negative. If {stored} stands for 'no data', name it with --nodata; "
                   "signed differences are '-t scientific'.")


class RoundingCount(NamedTuple):
    """What :func:`_round_band_blockwise` did to a band."""
    changed: bool       #: whether any value is another now
    raised: int         #: positive values that came out below the floor, and were raised to it
    posts: int          #: values of 0 and more; a negative value in an error raster is a hidden one


def _strips(band: gdal.Band) -> Iterator[Tuple[int, int]]:
    """First row and number of rows of each strip of a band.

    The strips are a whole number of block rows, sized toward :data:`STRIP_TARGET_BYTES`, so
    a 9001 x 9001 Float32 band costs about 9 MB at a time rather than the whole band twice.
    """
    block_rows = max(1, int((band.GetBlockSize() or [band.XSize, 1])[1]))
    bytes_per_row = max(1, band.XSize * max(1, gdal.GetDataTypeSize(band.DataType) // 8))
    rows = max(block_rows, (STRIP_TARGET_BYTES // bytes_per_row // block_rows) * block_rows)
    for y in range(0, band.YSize, rows):
        yield y, min(rows, band.YSize - y)


def rounds_values(args: OptimizeArguments, data_type: Optional[str]) -> bool:
    """Whether a run rounds the values to ``args.decimals``: continuous floats, stored without loss."""
    return (args.algorithm in [CA.LZW.value, CA.DEFLATE.value, CA.ZSTD.value] and
            args.product_type in [PT.DEM.value, PT.ERROR.value, PT.SCIENTIFIC.value] and
            isinstance(args.decimals, int) and 'Float' in str(data_type))


def error_floor(args: OptimizeArguments, data_type: Optional[str]) -> Optional[float]:
    """The least a positive value may become in an error raster, or None where no value changes.

    Zero means "no error" there, so a positive error must not turn into it. Rounding makes 0
    of everything below half a step, and one step is the least it can state. LERC may move
    any value by its tolerance, and writes a block that spans less than that as its smallest
    value: with everything positive raised to the tolerance first, no error can reach 0.

    Args:
        args: The arguments, with their defaults resolved.
        data_type: The data type of the band by GDAL's name.

    Returns:
        A number the band can hold. For LERC that is the tolerance or the next one above it:
        as Float32, 0.01 is less than 0.01, and beside a 0 that is enough to become one.
    """
    if args.product_type != PT.ERROR.value:
        return None
    dtype = np.dtype(gdal_array.GDALTypeCodeToNumericTypeCode(gdal.GetDataTypeByName(str(data_type))))
    if rounds_values(args, data_type):
        return float(dtype.type(1 / 10 ** int(args.decimals)))  # type: ignore[arg-type]
    if args.algorithm in LERC_ALGORITHMS and args.max_z_error:
        if np.issubdtype(dtype, np.integer):
            return float(math.ceil(args.max_z_error))
        floor = dtype.type(args.max_z_error)
        return float(floor if float(floor) >= args.max_z_error else np.nextafter(floor, dtype.type(np.inf)))
    return None


def raised_errors_message(args: OptimizeArguments, data_type: Optional[str]) -> str:
    """:data:`RAISED_ERRORS` with the setting and the way out filled in, the counts still open."""
    setting, way_out = ((f"--decimals {args.decimals}", f"--decimals {int(args.decimals) + 1}")  # type: ignore[arg-type]
                        if rounds_values(args, data_type)
                        else (f"LERC's --max-z-error {args.max_z_error:g}", "A smaller --max-z-error"))
    return RAISED_ERRORS.replace('{setting}', setting).replace('{way_out}', way_out)


def refuse_negative_errors(ds: gdal.Dataset) -> None:
    """Stop at an error raster with negative values. NoData and masked posts do not count.

    A standard deviation has none. Most often they are a NoData value that lost its tag, and
    would count as errors in the statistics and the overviews. NoData is compared exactly, as
    in rounding; GDAL's own minimum also skips values close to it.

    Raises:
        ProcessingStepFailedError: with their number, the smallest and the way out.
    """
    for index in range(1, ds.RasterCount + 1):
        band = ds.GetRasterBand(index)
        scale, offset, nodata = band.GetScale(), band.GetOffset(), band.GetNoDataValue()
        negative, posts, smallest, stored = 0, 0, math.inf, None
        for y, height in _strips(band):
            pixels = band.ReadAsArray(0, y, band.XSize, height)
            hidden = nodata_mask(pixels, nodata)
            if band.GetMaskFlags() & gdal.GMF_PER_DATASET:
                hidden |= band.GetMaskBand().ReadAsArray(0, y, band.XSize, height) == 0
            pixels = pixels[~(hidden | np.isnan(pixels))]
            values = pixels.astype(np.float64) * (1.0 if scale is None else scale) + (offset or 0.0)
            posts += values.size
            if values.size and values.min() < 0:
                negative += np.count_nonzero(values < 0)
                if values.min() < smallest:
                    smallest, stored = values.min(), pixels[values.argmin()]
        if negative:
            name = str(stored).removesuffix('.0')       # the shortest text that reads back as the same number
            raise ProcessingStepFailedError(NEGATIVE_ERRORS.format(
                negative=negative, posts=posts, stored=name,
                smallest=name if scale is None and offset is None else f"{smallest:.9g} (stored as {name})"))


def _round_band_blockwise(band: gdal.Band, decimals: Optional[int], nodata: Optional[float],
                          floor: Optional[float] = None) -> RoundingCount:
    """Round a float band to ``decimals`` places strip by strip, leaving NoData alone.

    Only finite pixels that are not the NoData value are rounded, through float64 so that
    decimals beyond the dtype's precision become a true no-op. NaN, +/-inf and the NoData
    value never enter the arithmetic and keep their exact bit patterns.

    Args:
        band: The band, open for update.
        decimals: Decimal places, or None to round nothing and only apply ``floor``.
        nodata: The NoData value.
        floor: The least a positive value may become, see :func:`error_floor`. A 0 stays 0.

    Raises:
        ProcessingStepFailedError: when a strip cannot be read or written back.
    """
    xsize = band.XSize
    changed, raised, posts = False, 0, 0
    for y, height in _strips(band):
        strip = band.ReadAsArray(0, y, xsize, height)
        if strip is None:
            raise ProcessingStepFailedError(f"Could not read rows {y}-{y + height} of the band for rounding.")
        valid = np.isfinite(strip)
        if nodata is not None and not np.isnan(nodata):
            # At the band's precision: a Float32 band holds float32(-99999.123), which is
            # not equal to the float64 GDAL reports for it.
            valid &= (strip != strip.dtype.type(nodata))
        if not valid.any():
            continue
        values = strip[valid]
        rounded = values if decimals is None else np.round(values.astype(np.float64), decimals).astype(strip.dtype)
        if floor is not None:
            least = strip.dtype.type(floor)
            low = (values > 0) & (rounded < least)
            posts += np.count_nonzero(values >= 0)
            raised += np.count_nonzero(least - values[low] > 1e-6 * least)      # by more than its last bits
            rounded = np.where(low, least, rounded)
        if np.array_equal(rounded, values):
            continue
        strip[valid] = rounded
        if band.WriteArray(strip, 0, y) != 0:
            raise ProcessingStepFailedError(f"Could not write rows {y}-{y + height} of the band after rounding.")
        changed = True
    band.FlushCache()
    return RoundingCount(changed, int(raised), int(posts))


# --- Workspace ---

#: The pipeline holds up to two intermediates at once: the tiled copy of the input and,
#: when an alpha band becomes a mask, the copy without it. Both are LZW-compressed, which
#: on real imagery brings them in under this estimate; assuming they do not compress at all
#: keeps the decision on the safe side.
INTERMEDIATE_COPIES = 2

#: Above this share of the free memory the intermediates go to disk. Statistics, GDAL's
#: block cache and the final translate all want memory while they exist, so the workspace
#: cannot be given most of it.
MEMORY_SHARE = 0.5


def estimated_workspace_bytes(x_size: int, y_size: int, bands: int, data_type: Optional[str]) -> int:
    """How much room this run's intermediates need, uncompressed.

    Example:
        >>> gigapixel_ortho = estimated_workspace_bytes(91445, 53704, 4, 'Byte')
        >>> f"{gigapixel_ortho / 1024**3:.1f} GB"
        '36.6 GB'
    """
    gdal_type = gdal.GetDataTypeByName(data_type or 'Byte') or gdal.GDT_Byte
    bytes_per_sample = max(1, gdal.GetDataTypeSize(gdal_type) // 8)
    return int(x_size) * int(y_size) * max(1, int(bands)) * bytes_per_sample * INTERMEDIATE_COPIES


def workspace_fits_in_memory(estimated_bytes: int, available_bytes: Optional[int] = None) -> bool:
    """Whether intermediates of this size belong in memory rather than on disk.

    Args:
        estimated_bytes: What the intermediates need, from :func:`estimated_workspace_bytes`.
        available_bytes: Free memory; detected with psutil when not given. Without psutil
            the answer is memory, which is what GTTK did before the question was asked.

    Example:
        >>> workspace_fits_in_memory(1 * 1024**3, available_bytes=16 * 1024**3)
        True
        >>> workspace_fits_in_memory(30 * 1024**3, available_bytes=16 * 1024**3)
        False
    """
    if available_bytes is None:
        try:
            import psutil
            available_bytes = psutil.virtual_memory().available
        except ImportError:
            logger.info("psutil is not installed; keeping the workspace in memory.")
            return True
        except Exception as e:
            logger.warning(f"Could not read the available memory ({e}); keeping the workspace in memory.")
            return True
    return estimated_bytes <= available_bytes * MEMORY_SHARE


class Workspace:
    """The temporary rasters of one optimize run: in memory when they fit, on disk when not.

    GTTK built its intermediates in GDAL's ``/vsimem`` unconditionally. That is right for
    the common case and wrong at the top of the range: a 91,445 x 53,704 four-band
    orthophoto needs about 36 GB of them, and on a 16 GB machine that is the pagefile --
    every later pass then reads its pixels back from disk anyway, by way of the swapper
    rather than GDAL's block cache. :meth:`plan_for` sizes them from the input and chooses.
    Without a plan the workspace stays in memory, as it always was.

    A disk workspace is made beside the output, where there is room for a file that size,
    and falls back to the platform's temporary directory.
    """

    def __init__(self, preferred_dir: Optional[Path] = None):
        self.vsi_prefix = f"/vsimem/compress_{uuid.uuid4().hex}/"
        self.preferred_dir = preferred_dir
        self.directory: Optional[Path] = None
        self.paths: List[str] = []

    @property
    def on_disk(self) -> bool:
        """Whether the intermediates are being written to a real directory."""
        return self.directory is not None

    def plan_for(self, info: GeoTiffInfo) -> None:
        """Choose memory or disk for this run's intermediates, from the input's size."""
        if self.paths:
            return                                  # already committed to a location
        try:
            estimated = estimated_workspace_bytes(info.x_size, info.y_size, info.bands, info.data_type)
        except (AttributeError, TypeError, ValueError) as e:
            # Every GeoTiffInfo the pipeline builds carries these; a caller that hands over
            # something else gets the behaviour GTTK had before the question was asked.
            logger.debug(f"Workspace: could not size the intermediates ({e}); using memory.")
            return
        gigabytes = estimated / 1024 ** 3
        if workspace_fits_in_memory(estimated):
            logger.info(f"Workspace: intermediates need about {gigabytes:.2f} GB; holding them in memory.")
            return
        self.directory = self._make_directory()
        if self.directory is None:
            logger.warning(f"Workspace: intermediates need about {gigabytes:.2f} GB, more than half the "
                           f"free memory, but no directory could be created for them; using memory.")
        else:
            logger.info(f"Workspace: intermediates need about {gigabytes:.2f} GB, more than half the free "
                        f"memory; writing them to {self.directory}.")

    def _make_directory(self) -> Optional[Path]:
        """A private directory beside the output, or in the platform's temporary directory."""
        for parent in (self.preferred_dir, None):
            try:
                return Path(tempfile.mkdtemp(prefix='gttk_workspace_', dir=str(parent) if parent else None))
            except OSError as e:
                logger.warning(f"Workspace: could not create a directory in "
                               f"{parent or tempfile.gettempdir()} ({e}).")
        return None

    def get_temp_path(self, filename: str) -> str:
        """Generates and registers a path for one intermediate."""
        if self.on_disk:
            path = str(self.directory / filename)
        else:
            path = self.vsi_prefix + filename
            if not path.startswith("/vsimem/"):
                raise ValueError(f"Generated path {path} is not a /vsimem/ path.")
        self.paths.append(path)
        logger.debug(f"Workspace: registered {path}")
        return path

    def cleanup(self):
        """Removes every intermediate, and the directory when there is one."""
        logger.info(f"Workspace: cleaning up {len(self.paths)} intermediate files...")
        cleaned_count = 0
        failed: List[str] = []
        for path in reversed(self.paths):
            try:
                if self.on_disk:
                    if Path(path).exists():
                        Path(path).unlink()
                        cleaned_count += 1
                elif gdal.VSIStatL(path):
                    gdal.Unlink(path)
                    cleaned_count += 1
            except Exception as e:
                logger.error(f"    Error removing intermediate {path}: {e}")
                failed.append(path)

        self.paths = failed

        if self.directory is not None:
            try:
                shutil.rmtree(self.directory)
                self.directory = None
            except OSError as e:
                logger.error(f"Workspace: could not remove {self.directory}: {e}")
        elif not failed:
            # /vsimem keeps the directory entry after its files are gone, and the statistics that
            # GDAL writes beside an intermediate. Neither costs much; one per file over a
            # directory of ten thousand rasters is worth not leaving behind.
            try:
                gdal.RmdirRecursive(self.vsi_prefix)
            except Exception as e:
                logger.debug(f"Workspace: could not remove the virtual directory {self.vsi_prefix}: {e}")

        if failed:
            logger.warning(f"Workspace: cleanup finished. {len(failed)} files could not be removed.")
        else:
            logger.info(f"Workspace: cleanup finished. All {cleaned_count} intermediates removed.")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # An error holds the functions it came through, and they hold their rasters. Windows
        # deletes no open file: after a failed run, the intermediates stayed beside the output.
        # The error that it was made from holds others. The tracebacks keep their lines.
        while exc_val is not None:
            traceback.clear_frames(exc_val.__traceback__)
            exc_val = exc_val.__context__
        self.cleanup()
        return False


def _create_intermediate_with_mask(temp_ds: gdal.Dataset, workspace: "Workspace") -> gdal.Dataset:
    """Handles the alpha to mask conversion and creates an intermediate dataset."""
    threshold = 230
    logger.info(f"Applying threshold of {threshold}/255 (90% opaque) to alpha band to reduce edge effects.")
    
    # Identify alpha band by color interpretation (fallback to last band)
    band_count = temp_ds.RasterCount
    alpha_band_index = band_count
    
    for i in range(1, band_count + 1):
        if temp_ds.GetRasterBand(i).GetColorInterpretation() == gdal.GCI_AlphaBand:
            alpha_band_index = i
            break
            
    logger.info(f"Identified alpha band at index {alpha_band_index}")
    alpha_band = temp_ds.GetRasterBand(alpha_band_index)
    alpha_data = alpha_band.ReadAsArray()
    
    alpha_data[alpha_data < threshold] = 0
    alpha_data[alpha_data >= threshold] = 255
    
    # Keep the processed alpha data for manual mask creation
    mask_data = alpha_data.copy()

    logger.info("Creating intermediate file with data bands only (stripping alpha).")
    
    # Construct band list excluding the alpha band
    band_list = [i for i in range(1, band_count + 1) if i != alpha_band_index]
    
    translate_options = gdal.TranslateOptions(
        format='GTiff',
        bandList=band_list,
        creationOptions=[
            'GEOTIFF_VERSION=1.1', 
            'BIGTIFF=YES', 
            'TILED=YES', 
            'COMPRESS=LZW'
        ]
    )
    masked_path = workspace.get_temp_path("masked.tif")
    masked_ds = gdal.Translate(masked_path, temp_ds, options=translate_options)
    if masked_ds is None:
        raise ProcessingStepFailedError("Failed to create intermediate file.")
    
    # Now manually create the per-dataset mask and write the alpha data to it
    logger.info("Creating per-dataset internal mask from processed alpha band.")
    masked_ds.CreateMaskBand(gdal.GMF_PER_DATASET)
    mask_band = masked_ds.GetRasterBand(1).GetMaskBand()
    mask_band.WriteArray(mask_data)
    mask_band.FlushCache()
    masked_ds.FlushCache()
    
    return masked_ds

def round_overviews(ds: gdal.Dataset, decimals: int, floor: Optional[float] = None) -> gdal.Dataset:
    """
    Round every overview level of every band to ``decimals`` places.

    Bilinear resampling gives overview pixels more decimals than the rounded data they were
    built from, which costs compression with a lossless codec. Each level is rounded the way
    the data was: strip by strip, and never touching NoData or non-finite pixels.

    IMPORTANT: the overviews must have been built with COMPRESS=NONE. A compressed overview
    cannot be rewritten in place, and the write then fails.

    Args:
        ds: GDAL dataset with existing UNCOMPRESSED overviews
        decimals: Number of decimal places to round to
        floor: The least a positive value may become, as for the data; see error_floor

    Returns:
        The same dataset, reopened so the rewritten overviews are visible.

    Raises:
        ProcessingStepFailedError: when an overview cannot be read or written back.

    Example:
        >>> ds = gdal.Open('example.tif', gdal.GA_Update)
        >>> ds.BuildOverviews('BILINEAR', [2, 4, 8], options=['COMPRESS=NONE'])
        0
        >>> ds = round_overviews(ds, 2)  # Round all overviews to 2 decimal places
        >>> ds.GetRasterBand(1).GetOverviewCount()
        3
    """
    if not ds or ds.RasterCount == 0:
        logger.warning("Dataset is None or has no bands. Cannot round overviews.")
        return ds

    filepath = ds.GetDescription()
    if ds.GetRasterBand(1).GetOverviewCount() == 0:
        logger.info("No overviews found to round.")
        return ds

    processed = 0
    for band_idx in range(1, ds.RasterCount + 1):
        band = ds.GetRasterBand(band_idx)
        overview_count = band.GetOverviewCount()
        if overview_count == 0:
            continue
        logger.info(f"Rounding {overview_count} overview level(s) of band {band_idx} to {decimals} decimal places...")
        for ovr_idx in range(overview_count):
            overview_band = band.GetOverview(ovr_idx)
            if overview_band is None:
                raise ProcessingStepFailedError(f"Overview {ovr_idx} of band {band_idx} could not be opened for rounding.")
            try:
                _round_band_blockwise(overview_band, decimals, overview_band.GetNoDataValue(), floor)
            except (ProcessingStepFailedError, RuntimeError) as e:
                raise ProcessingStepFailedError(
                    f"Overview {ovr_idx} of band {band_idx} could not be rounded ({e}). "
                    f"Overviews must be built uncompressed to be rounded in place.") from e
            processed += 1
            logger.debug(f"    Rounded overview {ovr_idx} ({overview_band.XSize}x{overview_band.YSize})")

    # Closed outright, because the caller still holds a reference: written to by two handles,
    # GDAL found the file corrupt when the older one closed.
    ds.Close()
    reopened_ds = gdal.Open(filepath, gdal.GA_Update)
    if reopened_ds is None:
        raise ProcessingStepFailedError(f"Could not reopen {filepath} after rounding its overviews.")
    logger.info(f"Overview rounding complete. Processed {processed} overview(s).")
    return reopened_ds

def preprocess_geotiff(
    original_ds: gdal.Dataset,
    workspace: Workspace,
    args: OptimizeArguments,
    info: GeoTiffInfo,
    srs: Optional[osr.SpatialReference],
    metadata: dict
) -> gdal.Dataset:
    """
    Performs all in-place preprocessing operations on a GDAL dataset.

    This function is designed to be called by both the CLI and ArcGIS scripts
    to ensure that the core logic is consistent.

    Args:
        ds: The GDAL dataset to preprocess (can be in-memory or on-disk).
        args: The validated script arguments.
        info: The GeoTiffInfo object for the input dataset.
        srs: The target spatial reference system.
        metadata: The source metadata.

    Returns:
        The preprocessed GDAL dataset.
    """
    # --- 1. Create Intermediate File ---
    workspace.plan_for(info)
    temp_path = workspace.get_temp_path("intermediate.tif")
    logger.info(f"Creating intermediate file at: {temp_path}")
    ds = gdal.GetDriverByName('GTiff').CreateCopy(
        temp_path, 
        original_ds, 
        options=[
            'GEOTIFF_VERSION=1.1', 
            'BIGTIFF=YES',  # Force BigTIFF to avoid 4GB limit on uncompressed/intermediate files
            'TILED=YES', 
            'COMPRESS=LZW'
        ]
    )
    if ds is None:
        raise ProcessingStepFailedError("Failed to create intermediate tiled copy.")

    if info.has_alpha and args.mask_alpha:
        ds = _create_intermediate_with_mask(ds, workspace)

    # --- 2. Process NoData Values ---
    
    # Ensure any existing mask is normalized (0/1 -> 0/255) and clean of NoData values
    if info.transparency_info.get('Mask') or info.has_alpha:
        normalize_existing_mask(ds)
    
    # Step 2a: Resolve argument conflicts
    # Conflict 1: args.nodata vs args.mask_nodata
    if args.mask_nodata and args.nodata is not None:
        logger.warning(
            "Both --mask_nodata and --nodata were specified. "
            "--mask_nodata takes precedence. "
            "--nodata argument will be ignored."
        )
        args.nodata = None  # Force to None when masking
    
    # Conflict 2: args.nodata vs args.mask_alpha
    if info.has_alpha and args.mask_alpha and args.nodata is not None:
        logger.warning(
            "Both --mask-alpha (band) and --nodata (value) were specified. "
            "When converting alpha band to mask, NoData pixels will be added to mask. "
            "--nodata argument will be ignored."
        )
        args.nodata = None  # Force to None when stripping alpha band
    
    # Step 2b: Check if source NoData is valid
    # If invalid, it might be a special case (like -inf) that needs remapping or it might be junk
    if info.nodata is not None and info.data_type is not None and not is_nodata_valid(info.nodata, info.data_type):
        logger.warning(
            f"Source NoData value {info.nodata} is invalid or extreme for {info.data_type}. "
            f"Checking if pixels with this value exist..."
        )
        
        source_nodata_val = float(info.nodata)
        for i in range(1, ds.RasterCount + 1):
            band = ds.GetRasterBand(i)
            # Read small chunk or statistics to verify? Ideally just read array if small enough or use ComputeStatistics?
            # For now, we rely on remap_nodata_value to handle the actual pixel scan efficiently.
            pass

        # Determine target NoData for this specific case
        # If user provided a NoData value, we remap the invalid source NoData to that.
        # If NOT, we must remap to a safe value (NaN for float) if pixels exist, because -inf is bad.
        
        target_safe_nodata = None
        if args.nodata is not None:
             target_safe_nodata = float(args.nodata)
        elif 'Float' in info.data_type:
             target_safe_nodata = float('nan')
        
        if target_safe_nodata is not None:
             logger.info(f"Attempting to remap potential extreme NoData values ({info.nodata}) to {target_safe_nodata}")
             ds = remap_nodata_value(ds, source_nodata_val, target_safe_nodata)
             
             # After remapping, update the dataset's NoData value to the new safe one
             for i in range(1, ds.RasterCount + 1):
                 ds.GetRasterBand(i).SetNoDataValue(target_safe_nodata)
             info.nodata = target_safe_nodata
        else:
            # Fallback for non-float or if we can't determine a safe target (unlikely for float issues)
            # Just unset the tag as before
            logger.info("Unsetting invalid NoData value tag (no remapping performed).")
            for i in range(1, ds.RasterCount + 1):
                ds.GetRasterBand(i).DeleteNoDataValue()
            info.nodata = None
    
    # Step 2c: Determine if we should keep NoData or convert to mask
    should_mask = False
    if args.mask_nodata is True:
        # User explicitly requested masking
        should_mask = True
    elif args.mask_nodata is None:
        # Not explicitly set, determine based on context
        if args.mask_alpha and info.has_alpha:
            # If we are converting alpha band to an internal mask, we should also mask NoData
            # so all transparency is handled in the same way
            should_mask = True
        elif args.product_type == PT.IMAGE.value:
            # For standard RGB/Image products, we prefer masking over NoData values
            # unless the user explicitly set mask_nodata=False
            should_mask = True
        # else: Default to False for DEM, SCIENTIFIC, ERROR, THEMATIC types to preserve NoData values
    # else: args.mask_nodata is False, so we keep NoData
    
    # Step 2d: Determine target NoData value
    target_nodata = None
    if should_mask:
        # When masking, use source NoData as the value to mask
        # After masking, NoData will be unset
        if info.nodata is not None:
            target_nodata = info.nodata
        # else: No source NoData, nothing to mask
    elif args.nodata is not None:
        # User specified a NoData value and NOT masking
        target_nodata = args.nodata
    elif info.nodata is not None:
        # Keep existing valid NoData
        target_nodata = info.nodata
    # else: No target NoData
    
    # Step 2e: Remap NoData if needed (before masking)
    # Only remap if source and target differ
    if (info.nodata is not None and target_nodata is not None and
        info.nodata != target_nodata and not should_mask):
        logger.info(f"Remapping NoData from {info.nodata} to {target_nodata}")
        ds = remap_nodata_value(ds, float(info.nodata), float(target_nodata))
    
    # Step 2f: Convert NoData to mask if requested
    if should_mask and target_nodata is not None:
        logger.info("Converting NoData to transparency mask.")
        ds = mask_nodata_value(ds, float(target_nodata))
        target_nodata = None  # NoData is now in mask, unset the value

    # --- 3. Set Final NoData Value ---
    # Before the next steps, which must leave it alone: --nodata can name a value that the
    # input holds and does not tag.
    if target_nodata is not None:
        logger.info(f"Setting NoData value to {target_nodata}")
        for i in range(1, ds.RasterCount + 1):
            band = ds.GetRasterBand(i)
            held = nodata_as_held(float(target_nodata), gdal.GetDataTypeName(band.DataType))
            if band.GetNoDataValue() not in (None, held):
                band.DeleteNoDataValue()        # GDAL keeps a tag that is equal at the band's precision
            band.SetNoDataValue(held)
    else:
        # Explicitly unset NoData (either masked or just no NoData)
        for i in range(1, ds.RasterCount + 1):
            ds.GetRasterBand(i).DeleteNoDataValue()

    if args.product_type == PT.ERROR.value:
        refuse_negative_errors(ds)

    # --- 4. Quantize floating point data (base-10 rounding, or DISCARD_LSB bit-clearing) ---
    # Rounding and DISCARD_LSB are mutually exclusive. When discard_lsb is set we clear low
    # mantissa bits (driver-independent -- works for COG too, and built overviews inherit it)
    # sized to stay within the requested decimal precision; otherwise we round in base-10.
    _quantize = rounds_values(args, info.data_type)
    floor = error_floor(args, info.data_type)
    if _quantize or floor is not None:
        use_lsb = getattr(args, 'discard_lsb', False)
        for i in range(1, ds.RasterCount + 1):
            band = ds.GetRasterBand(i)
            if use_lsb:
                # Benchmark-only path (no CLI flag). It is sized from the band's maximum
                # magnitude, which needs the whole band, so it still reads it in one piece.
                array = band.ReadAsArray()
                nd = band.GetNoDataValue()
                valid = np.isfinite(array)
                if nd is not None and not np.isnan(nd):
                    valid &= (array != array.dtype.type(nd))
                array, k = _discard_lsb_float(array, int(args.decimals), valid)
                if k > 0:
                    band.WriteArray(array)
                    band.FlushCache()
                    logger.info(f"DISCARD_LSB: cleared {k} low mantissa bit(s) on band {i} "
                                f"for ~{args.decimals}-decimal precision.")
            else:
                # Strip by strip, finite non-NoData pixels only: NoData and NaN survive
                # bit-exact, and a 9001 x 9001 band is never held twice in memory.
                count = _round_band_blockwise(band, int(args.decimals) if _quantize else None,  # type: ignore[arg-type]
                                              band.GetNoDataValue(), floor)
                if count.raised:
                    logger.warning(raised_errors_message(args, info.data_type).format(
                        raised=count.raised, posts=count.posts, share=count.raised / count.posts, floor=floor))
                if _quantize and not count.changed and i == 1:
                    logger.warning(f"--decimals {args.decimals} changes no value: they are rounded already, or "
                                   f"{info.data_type} holds no more digits at this magnitude; no rounding applied.")

    # --- 5. Transfer source metadata ---
    if metadata:
        # if the input has a vertical SRS but the output will not, remove UNITTYPE from the metadata
        if info.vertical_srs and not args.vertical_srs:
            for key in list(metadata.keys()):
                if key == 'UNITTYPE':
                    metadata.pop(key)
        
        # Remove AREA_OR_POINT from source metadata to prevent overwriting the calculated value in the next step
        if 'AREA_OR_POINT' in metadata:
            metadata.pop('AREA_OR_POINT')

        software = software_tag(metadata.get('TIFFTAG_SOFTWARE'), getattr(args, 'software_stamp', True))
        if software is None:
            metadata.pop('TIFFTAG_SOFTWARE', None)
        else:
            metadata['TIFFTAG_SOFTWARE'] = software
        ds.SetMetadata(metadata)

    # --- 6. Set Area/Point Metadata ---
    # This is done AFTER transferring source metadata to ensure our explicit choice takes precedence
    final_raster_type = args.raster_type or default_raster_type_for(args.product_type)
    ds.SetMetadataItem('AREA_OR_POINT', final_raster_type)
    if srs:
        # Set the projection using WKT2
        wkt2_full = srs.ExportToWkt(['FORMAT=WKT2_2019'])
        ds.SetProjection(wkt2_full)
        
        # For custom vertical CRSs (without EPSG codes), also store the full WKT in metadata
        # This preserves datum names and axis information that GeoTIFF's GeoKey encoding loses
        if srs.IsCompound():
            # Check if the vertical component has an EPSG authority code
            vert_auth_name = srs.GetAuthorityName('COMPD_CS|VERT_CS')
            vert_auth_code = srs.GetAuthorityCode('COMPD_CS|VERT_CS')
            
            # Only skip metadata storage if we have a valid EPSG code
            is_epsg_vertical = (vert_auth_name == 'EPSG' and vert_auth_code is not None)
            
            if not is_epsg_vertical:
                # No EPSG code for vertical CRS - store full WKT to preserve custom datum info
                logger.info("Custom vertical CRS detected (non-EPSG). Storing full WKT2 in metadata to preserve datum information.")
                ds.SetMetadataItem('COMPOUND_CRS_WKT2', wkt2_full)

    # --- 7. Write GEO_METADATA tag if requested ---
    # A record the input already carries in the tag is not touched here: it came across
    # with the source metadata above and reaches the output byte for byte.
    geo_metadata = getattr(args, 'geo_metadata', False)
    if geo_metadata:
        if isinstance(geo_metadata, bool):
            xml_path = find_xml_metadata_file(Path(info.filepath))
            if xml_path is None:
                logger.info("XML metadata file not found. Skipping metadata embedding.")
        else:
            xml_path = Path(geo_metadata)
        if xml_path is not None:
            ds.FlushCache()
            write_geo_metadata(ds, xml_path)
            description = ds.GetDescription()
            ds = None  # type: ignore[assignment]
            ds = gdal.Open(description, gdal.GA_Update)
            if ds is None:
                raise ProcessingStepFailedError(f"Could not reopen {description} after writing GEO_METADATA.")
            logger.info(f"Embedded {xml_path} in the GEO_METADATA tag.")

    # The intermediate carried STATISTICS_* band metadata from here, computed by a full
    # read of it. Nothing consumed that: the metadata sat in a named domain that neither
    # the COG driver nor CreateCopy propagates, the intermediate is deleted at the end of
    # the run, and the caller computes the same numbers again for the .aux.xml. The
    # output is byte-identical without it; see tests/unit/test_statistics_passes.py.
    ds.FlushCache()
    return ds
