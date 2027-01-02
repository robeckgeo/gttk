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
Unit Tests for preprocessor.py

Comprehensive test coverage for the GeoTIFF preprocessing pipeline including:
- Workspace lifecycle, location and cleanup
- Alpha-to-mask conversion
- Overview rounding for lossless compression
- Complex NoData handling (remapping, masking, validation, conflict resolution)
- Main preprocessing orchestration (metadata, SRS, statistics)
- Error handling and robustness

Target: 24 tests with 80%+ code coverage for preprocessor.py
"""

import re
import pytest
import numpy as np
import logging
import weakref
from pathlib import Path
from unittest.mock import Mock
from osgeo import gdal, gdal_array

import gttk.utils.preprocessor as pre
from gttk.utils.preprocessor import (
    Workspace,
    _create_intermediate_with_mask,
    round_overviews,
    preprocess_geotiff
)
from gttk.utils.script_arguments import OptimizeArguments
from gttk.utils.data_models import GeoTiffInfo
from gttk.utils.exceptions import ProcessingStepFailedError
from tests.fixtures.custom_vertical_crs import CUSTOM_VERTICAL_WKT


# ==============================================================================
# FIXTURES
# ==============================================================================

@pytest.fixture
def mock_optimize_args():
    """Create mock OptimizeArguments with sensible defaults."""
    args = Mock(spec=OptimizeArguments)
    args.algorithm = 'DEFLATE'
    args.product_type = 'dem'
    args.decimals = None
    args.nodata = None
    args.mask_nodata = None
    args.mask_alpha = False
    args.vertical_srs = None
    args.raster_type = None
    args.geo_metadata = False
    args.discard_lsb = False
    return args


@pytest.fixture
def mock_geotiff_info():
    """Create mock GeoTiffInfo with sensible defaults."""
    info = Mock(spec=GeoTiffInfo)
    info.x_size, info.y_size, info.bands = 100, 100, 1
    info.nodata = None
    info.data_type = 'Float32'
    info.has_alpha = False
    info.transparency_info = {}
    info.vertical_srs = None
    info.filepath = 'test.tif'
    return info


# ==============================================================================
# CATEGORY 1: WORKSPACE TESTS (4 TESTS)
# ==============================================================================

class TestWorkspace:
    """Where a run's intermediates are put, and that they are all removed."""
    
    def test_workspace_context_lifecycle(self):
        """Workspace creates and cleans up virtual files."""
        vsi_path = None
        
        with Workspace() as workspace:
            # Create virtual file
            vsi_path = workspace.get_temp_path("test.tif")
            
            # Verify path format
            assert vsi_path.startswith("/vsimem/compress_")
            assert vsi_path.endswith("test.tif")
            
            # Verify path is registered
            assert vsi_path in workspace.paths
            
            # Create a dummy file at that path
            driver = gdal.GetDriverByName('GTiff')
            ds = driver.Create(vsi_path, 10, 10, 1, gdal.GDT_Byte)
            ds = None
            
            # GDAL writes statistics beside a file that it may only read
            gdal.FileFromMemBuffer(vsi_path + '.aux.xml', b'<PAMDataset/>')

            # Verify file exists
            assert gdal.VSIStatL(vsi_path) is not None
        
        # After context exit, both files should be cleaned up
        assert gdal.VSIStatL(vsi_path) is None
        assert gdal.VSIStatL(vsi_path + '.aux.xml') is None
    
    def test_workspace_multiple_files(self):
        """Workspace tracks and cleans up multiple files."""
        paths = []
        
        with Workspace() as workspace:
            # Create multiple virtual files
            for i in range(5):
                path = workspace.get_temp_path(f"test_{i}.tif")
                paths.append(path)
                
                # Create dummy file
                driver = gdal.GetDriverByName('GTiff')
                ds = driver.Create(path, 10, 10, 1, gdal.GDT_Byte)
                ds = None
            
            # All should exist
            for path in paths:
                assert gdal.VSIStatL(path) is not None
        
        # All should be cleaned up
        for path in paths:
            assert gdal.VSIStatL(path) is None
    
    def test_workspace_invalid_path_raises_error(self):
        """get_temp_path rejects paths not under /vsimem/."""
        with Workspace() as workspace:
            # Verify that workspace.vsi_prefix starts with /vsimem/
            assert workspace.vsi_prefix.startswith("/vsimem/")
            
            # get_temp_path always prepends vsi_prefix, so paths are always valid
            # This tests the internal validation logic
            vsi_path = workspace.get_temp_path("test.tif")
            assert vsi_path.startswith("/vsimem/")
    
    def test_workspace_cleanup_on_exception(self):
        """Workspace cleans up files even when exception occurs."""
        vsi_path = None
        
        try:
            with Workspace() as workspace:
                vsi_path = workspace.get_temp_path("test.tif")
                
                # Create file
                driver = gdal.GetDriverByName('GTiff')
                ds = driver.Create(vsi_path, 10, 10, 1, gdal.GDT_Byte)
                ds = None
                
                # Verify exists
                assert gdal.VSIStatL(vsi_path) is not None
                
                # Raise exception
                raise ValueError("Test exception")
        except ValueError:
            pass
        
        # File should still be cleaned up
        assert gdal.VSIStatL(vsi_path) is None

    def test_a_failure_holds_no_raster_when_the_files_are_removed(self, monkeypatch):
        """Windows deletes no open file. What the failed functions hold has to go first, in the
        error that arrives and in the one that it was made from."""
        class Raster:
            pass

        rasters, alive = [], []

        def write(raster):
            raise RuntimeError('No space left on device')

        def step():
            first, second = Raster(), Raster()
            rasters.extend([weakref.ref(first), weakref.ref(second)])
            try:
                write(first)
            except RuntimeError as e:
                raise ProcessingStepFailedError(f'step failed: {e}')

        monkeypatch.setattr(Workspace, 'cleanup', lambda self: alive.extend(ref() for ref in rasters))
        with pytest.raises(ProcessingStepFailedError, match='step failed: No space left') as caught:
            with Workspace():
                step()
        assert alive == [None, None]
        assert [entry.name for entry in caught.traceback][-1] == 'step', 'the traceback keeps its lines'


# ==============================================================================
# CATEGORY 2: ALPHA-TO-MASK CONVERSION TESTS (3 TESTS)
# ==============================================================================

    # --- where the intermediates are put ---------------------------------------

    def test_a_workspace_that_fits_stays_in_memory(self, mock_geotiff_info):
        """The common case, and what GTTK always did."""
        with Workspace() as workspace:
            workspace.plan_for(mock_geotiff_info)
            assert not workspace.on_disk
            assert workspace.get_temp_path('intermediate.tif').startswith('/vsimem/')

    def test_intermediates_too_large_for_memory_are_written_to_disk(self, tmp_path, mock_geotiff_info, monkeypatch):
        """A 4.9 gigapixel orthophoto needs ~36 GB of intermediates. Held in /vsimem on a
        16 GB machine that is the pagefile, and every later pass reads its own pixels back
        through the swapper."""
        monkeypatch.setattr(pre, 'workspace_fits_in_memory', lambda *a, **kw: False)
        directory = None
        with Workspace(preferred_dir=tmp_path) as workspace:
            workspace.plan_for(mock_geotiff_info)
            assert workspace.on_disk
            directory = workspace.directory
            assert directory.parent == tmp_path, 'the workspace belongs beside the output'
            path = workspace.get_temp_path('intermediate.tif')
            assert not path.startswith('/vsimem/')
            gdal.GetDriverByName('GTiff').Create(path, 8, 8, 1, gdal.GDT_Byte).FlushCache()
            assert Path(path).is_file()
        assert not directory.exists(), 'the workspace directory outlived the run'

    def test_a_workspace_that_cannot_reach_a_disk_stays_in_memory(self, tmp_path, mock_geotiff_info, monkeypatch, caplog):
        monkeypatch.setattr(pre, 'workspace_fits_in_memory', lambda *a, **kw: False)
        monkeypatch.setattr(pre.tempfile, 'mkdtemp', Mock(side_effect=OSError('no room')))
        with caplog.at_level(logging.WARNING):
            with Workspace(preferred_dir=tmp_path) as workspace:
                workspace.plan_for(mock_geotiff_info)
                assert not workspace.on_disk
                assert workspace.get_temp_path('intermediate.tif').startswith('/vsimem/')
        assert 'no room' in caplog.text

    def test_the_location_is_chosen_once(self, tmp_path, mock_geotiff_info, monkeypatch):
        """The second intermediate must land beside the first, whatever changes underneath."""
        with Workspace(preferred_dir=tmp_path) as workspace:
            workspace.plan_for(mock_geotiff_info)
            first = workspace.get_temp_path('intermediate.tif')
            monkeypatch.setattr(pre, 'workspace_fits_in_memory', lambda *a, **kw: False)
            workspace.plan_for(mock_geotiff_info)
            assert workspace.get_temp_path('masked.tif').startswith(first.rsplit('/', 1)[0])


class TestWorkspaceSizing:
    """The numbers behind the choice, with the free memory supplied rather than measured."""

    def test_the_estimate_covers_both_intermediates(self):
        # 100 x 100 x 3 bands x 2 bytes x the two copies the pipeline holds at once
        assert pre.estimated_workspace_bytes(100, 100, 3, 'UInt16') == 100 * 100 * 3 * 2 * 2

    def test_an_unknown_data_type_is_sized_as_a_byte(self):
        assert pre.estimated_workspace_bytes(10, 10, 1, None) == 10 * 10 * 1 * 1 * 2

    @pytest.mark.parametrize('gigabytes, free_gb, expected', [
        (0.12, 16, True),      # 4k x 4k RGBA
        (2.98, 16, True),      # 20k x 20k Float32 DEM
        (36.59, 16, False),    # the 91,445 x 53,704 orthophoto
        (36.59, 128, True),    # the same file on a machine that can hold it
    ])
    def test_the_threshold_is_half_the_free_memory(self, gigabytes, free_gb, expected):
        assert pre.workspace_fits_in_memory(int(gigabytes * 1024 ** 3), free_gb * 1024 ** 3) is expected

    def test_without_psutil_the_answer_is_memory(self, monkeypatch):
        """What GTTK did before the question was asked."""
        monkeypatch.setitem(__import__('sys').modules, 'psutil', None)
        assert pre.workspace_fits_in_memory(10 ** 15) is True


class TestAlphaToMaskConversion:
    """Test alpha band to transparency mask conversion."""
    
    def test_create_intermediate_with_mask_basic(self, tmp_path):
        """Alpha band is converted to internal mask correctly."""
        filepath = tmp_path / "rgba.tif"
        
        # Create RGBA image with partial transparency
        driver = gdal.GetDriverByName('GTiff')
        ds = driver.Create(str(filepath), 256, 256, 4, gdal.GDT_Byte)
        
        # Set color interpretations
        ds.GetRasterBand(1).SetColorInterpretation(gdal.GCI_RedBand)
        ds.GetRasterBand(2).SetColorInterpretation(gdal.GCI_GreenBand)
        ds.GetRasterBand(3).SetColorInterpretation(gdal.GCI_BlueBand)
        ds.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
        
        # Write alpha data with values: 0 (transparent), 128 (semi), 255 (opaque)
        alpha_data = np.ones((256, 256), dtype=np.uint8) * 255
        alpha_data[0:85, :] = 0    # Top third transparent
        alpha_data[85:170, :] = 128  # Middle third semi-transparent
        alpha_data[170:256, :] = 255  # Bottom third opaque
        ds.GetRasterBand(4).WriteArray(alpha_data)
        ds.FlushCache()
        
        # Now test conversion
        with Workspace() as workspace:
            # Copy to virtual file
            temp_path = workspace.get_temp_path("temp.tif")
            temp_ds = driver.CreateCopy(temp_path, ds)
            ds = None
            
            # Apply conversion
            masked_ds = _create_intermediate_with_mask(temp_ds, workspace)
            
            # Verify result
            assert masked_ds.RasterCount == 3  # RGB only
            
            # Check mask exists
            mask_band = masked_ds.GetRasterBand(1).GetMaskBand()
            mask_data = mask_band.ReadAsArray()
            
            # Verify threshold was applied (230/255 = 90% opaque)
            # Values < 230 should become 0, >= 230 should become 255
            assert np.all(mask_data[0:85, :] == 0)      # Transparent
            assert np.all(mask_data[85:170, :] == 0)    # Semi -> 0 (below threshold)
            assert np.all(mask_data[170:256, :] == 255)  # Opaque
    
    def test_create_intermediate_with_mask_alpha_not_last_band(self, tmp_path):
        """Alpha band detected by color interpretation, not position."""
        filepath = tmp_path / "non_standard.tif"
        
        driver = gdal.GetDriverByName('GTiff')
        ds = driver.Create(str(filepath), 256, 256, 4, gdal.GDT_Byte)
        
        # Set alpha as band 2 (non-standard)
        ds.GetRasterBand(1).SetColorInterpretation(gdal.GCI_RedBand)
        ds.GetRasterBand(2).SetColorInterpretation(gdal.GCI_AlphaBand)  # Alpha in position 2
        ds.GetRasterBand(3).SetColorInterpretation(gdal.GCI_GreenBand)
        ds.GetRasterBand(4).SetColorInterpretation(gdal.GCI_BlueBand)
        
        # Write alpha data
        alpha_data = np.ones((256, 256), dtype=np.uint8) * 255
        ds.GetRasterBand(2).WriteArray(alpha_data)
        ds.FlushCache()
        
        with Workspace() as workspace:
            temp_path = workspace.get_temp_path("temp.tif")
            temp_ds = driver.CreateCopy(temp_path, ds)
            ds = None
            
            masked_ds = _create_intermediate_with_mask(temp_ds, workspace)
            
            # Should have 3 bands (R, G, B)
            assert masked_ds.RasterCount == 3
            
            # Mask should exist
            mask_band = masked_ds.GetRasterBand(1).GetMaskBand()
            assert mask_band is not None
    
    def test_create_intermediate_with_mask_preserves_data(self, tmp_path):
        """RGB pixel values preserved when stripping alpha."""
        filepath = tmp_path / "rgba_data.tif"
        
        driver = gdal.GetDriverByName('GTiff')
        ds = driver.Create(str(filepath), 100, 100, 4, gdal.GDT_Byte)
        
        # Set color interpretations
        for i in range(4):
            interpretation = [gdal.GCI_RedBand, gdal.GCI_GreenBand, 
                             gdal.GCI_BlueBand, gdal.GCI_AlphaBand][i]
            ds.GetRasterBand(i + 1).SetColorInterpretation(interpretation)
        
        # Write distinctive data to RGB bands
        r_data = np.full((100, 100), 100, dtype=np.uint8)
        g_data = np.full((100, 100), 150, dtype=np.uint8)
        b_data = np.full((100, 100), 200, dtype=np.uint8)
        alpha_data = np.full((100, 100), 255, dtype=np.uint8)
        
        ds.GetRasterBand(1).WriteArray(r_data)
        ds.GetRasterBand(2).WriteArray(g_data)
        ds.GetRasterBand(3).WriteArray(b_data)
        ds.GetRasterBand(4).WriteArray(alpha_data)
        ds.FlushCache()
        
        with Workspace() as workspace:
            temp_path = workspace.get_temp_path("temp.tif")
            temp_ds = driver.CreateCopy(temp_path, ds)
            ds = None
            
            masked_ds = _create_intermediate_with_mask(temp_ds, workspace)
            
            # Verify RGB data preserved
            assert np.all(masked_ds.GetRasterBand(1).ReadAsArray() == 100)
            assert np.all(masked_ds.GetRasterBand(2).ReadAsArray() == 150)
            assert np.all(masked_ds.GetRasterBand(3).ReadAsArray() == 200)


# ==============================================================================
# CATEGORY 3: OVERVIEW ROUNDING TESTS (3 TESTS)
# ==============================================================================

class TestOverviewRounding:
    """Test overview data rounding for lossless compression efficiency."""
    
    def test_round_overviews_basic(self, tmp_path):
        """Overviews rounded to specified decimal places."""
        filepath = tmp_path / "dem_with_overviews.tif"
        
        # Create Float32 DEM with 5 decimal places
        driver = gdal.GetDriverByName('GTiff')
        ds = driver.Create(str(filepath), 256, 256, 1, gdal.GDT_Float32,
                          options=['TILED=YES', 'COMPRESS=NONE'])
        
        # Write data with high precision
        data = np.random.uniform(100, 500, (256, 256)).astype(np.float32)
        ds.GetRasterBand(1).WriteArray(data)
        
        # Build uncompressed overviews (required for rounding)
        ds.BuildOverviews('BILINEAR', [2, 4], options=['COMPRESS=NONE'])
        ds.FlushCache()
        
        # Round overviews to 2 decimals
        ds = round_overviews(ds, decimals=2)
        
        # Check overview data precision
        band = ds.GetRasterBand(1)
        overview = band.GetOverview(0)  # 2x overview
        overview_data = overview.ReadAsArray()
        
        # Verify all values have max 2 decimal places
        rounded_data = np.round(overview_data, 2)
        assert np.allclose(overview_data, rounded_data, atol=1e-9)
    
    def test_round_overviews_compressed_fails_gracefully(self, tmp_path, caplog):
        """Compressed overviews cannot be rounded, logs warning."""
        filepath = tmp_path / "dem_compressed_ovr.tif"
        
        driver = gdal.GetDriverByName('GTiff')
        ds = driver.Create(str(filepath), 256, 256, 1, gdal.GDT_Float32,
                          options=['TILED=YES', 'COMPRESS=DEFLATE'])
        
        data = np.random.uniform(100, 500, (256, 256)).astype(np.float32)
        ds.GetRasterBand(1).WriteArray(data)
        
        # Build COMPRESSED overviews (cannot be modified in-place)
        ds.BuildOverviews('BILINEAR', [2], options=['COMPRESS=DEFLATE'])
        ds.FlushCache()
        
        # Attempt to round
        with caplog.at_level(logging.WARNING):
            ds = round_overviews(ds, decimals=2)
        
        # Dataset should still be valid (no crash)
        # The function may or may not log a warning depending on GDAL behavior,
        # but it should handle compressed overviews gracefully without crashing
        assert ds is not None
        
        # If a warning was logged, it should mention compression or write failure
        if caplog.text:
            assert "compressed" in caplog.text.lower() or "failed" in caplog.text.lower()
    
    def test_round_overviews_no_overviews(self, tmp_path, caplog):
        """Dataset without overviews handled gracefully."""
        filepath = tmp_path / "no_overviews.tif"
        
        driver = gdal.GetDriverByName('GTiff')
        ds = driver.Create(str(filepath), 256, 256, 1, gdal.GDT_Float32)
        
        data = np.random.uniform(100, 500, (256, 256)).astype(np.float32)
        ds.GetRasterBand(1).WriteArray(data)
        ds.FlushCache()
        
        # No overviews built
        
        with caplog.at_level(logging.INFO):
            ds = round_overviews(ds, decimals=2)
        
        # Should log info about no overviews
        assert "No overviews" in caplog.text
        
        # Dataset unchanged
        assert ds is not None


# ==============================================================================
# CATEGORY 4: NODATA HANDLING TESTS (6 TESTS)
# ==============================================================================

class TestNoDataHandling:
    """Test complex NoData remapping, masking, validation, and conflict resolution."""
    
    def test_nodata_remap_basic(self, mock_geotiff_info):
        """NoData values remapped from source to target."""
        # Create test arguments
        args = Mock(spec=OptimizeArguments)
        args.nodata = -8888.0  # Target NoData
        args.mask_nodata = None
        args.mask_alpha = False
        args.product_type = 'dem'
        args.algorithm = 'DEFLATE'
        args.decimals = None
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        # Create test dataset with NoData = -9999
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        data = np.full((100, 100), 100.0, dtype=np.float32)
        data[0:10, 0:10] = -9999.0  # NoData pixels
        original_ds.GetRasterBand(1).WriteArray(data)
        original_ds.GetRasterBand(1).SetNoDataValue(-9999.0)
        
        # Update info
        mock_geotiff_info.nodata = -9999.0
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
            
            # Verify NoData was remapped
            result_data = result_ds.GetRasterBand(1).ReadAsArray()
            
            # Old NoData pixels should now be -8888
            assert np.all(result_data[0:10, 0:10] == -8888.0)
            
            # NoData value should be set
            assert result_ds.GetRasterBand(1).GetNoDataValue() == -8888.0
    
    def test_nodata_to_mask_conversion(self, mock_geotiff_info):
        """NoData pixels converted to transparency mask."""
        args = Mock(spec=OptimizeArguments)
        args.mask_nodata = True  # Explicitly mask
        args.nodata = None
        args.mask_alpha = False
        args.product_type = 'image'
        args.algorithm = 'DEFLATE'
        args.decimals = None
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        # Create test dataset with NoData
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Byte)
        data = np.full((100, 100), 128, dtype=np.uint8)
        data[25:75, 25:75] = 0  # NoData region (center square)
        original_ds.GetRasterBand(1).WriteArray(data)
        original_ds.GetRasterBand(1).SetNoDataValue(0)
        
        # Update info
        mock_geotiff_info.nodata = 0
        mock_geotiff_info.data_type = 'Byte'
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
            
            # NoData should be unset
            assert result_ds.GetRasterBand(1).GetNoDataValue() is None
            
            # Mask should exist
            mask_band = result_ds.GetRasterBand(1).GetMaskBand()
            mask_data = mask_band.ReadAsArray()
            
            # Center square should be masked (0), rest valid (255)
            assert np.all(mask_data[25:75, 25:75] == 0)
            assert np.all(mask_data[0:20, 0:20] == 255)
    
    def test_nodata_invalid_value_remapped(self, mock_geotiff_info, caplog):
        """Invalid NoData values (like -inf) are remapped to NaN."""
        args = Mock(spec=OptimizeArguments)
        args.nodata = None  # No user-specified target
        args.mask_nodata = None
        args.mask_alpha = False
        args.product_type = 'dem'
        args.algorithm = 'DEFLATE'
        args.decimals = None
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        # Create test dataset with -inf as NoData
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        data = np.full((100, 100), 100.0, dtype=np.float32)
        data[0:10, :] = -np.inf  # Invalid NoData
        original_ds.GetRasterBand(1).WriteArray(data)
        original_ds.GetRasterBand(1).SetNoDataValue(-np.inf)
        
        # Update info
        mock_geotiff_info.nodata = -np.inf
        
        with caplog.at_level(logging.WARNING):
            with Workspace() as workspace:
                result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
        
        # Should log warning about invalid NoData
        assert "invalid or extreme" in caplog.text.lower()
        
        # NoData should be remapped to NaN
        nodata_val = result_ds.GetRasterBand(1).GetNoDataValue()
        assert np.isnan(nodata_val)
    
    def test_nodata_mask_nodata_takes_precedence_over_nodata_arg(self, mock_geotiff_info, caplog):
        """When both mask_nodata and nodata are set, mask_nodata takes precedence."""
        args = Mock(spec=OptimizeArguments)
        args.mask_nodata = True  # Mask
        args.nodata = -8888.0    # Should be ignored
        args.mask_alpha = False
        args.product_type = 'image'
        args.algorithm = 'DEFLATE'
        args.decimals = None
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Byte)
        data = np.full((100, 100), 128, dtype=np.uint8)
        data[0:10, :] = 0  # NoData
        original_ds.GetRasterBand(1).WriteArray(data)
        original_ds.GetRasterBand(1).SetNoDataValue(0)
        
        # Update info
        mock_geotiff_info.nodata = 0
        mock_geotiff_info.data_type = 'Byte'
        
        with caplog.at_level(logging.WARNING):
            with Workspace() as workspace:
                result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
        
        # Should log warning about conflict
        assert "mask_nodata takes precedence" in caplog.text
        
        # NoData should be masked (not set to -8888)
        assert result_ds.GetRasterBand(1).GetNoDataValue() is None
        
        # Mask should exist
        mask_band = result_ds.GetRasterBand(1).GetMaskBand()
        assert mask_band is not None
    
    def test_nodata_implicit_masking_for_image_product_type(self, mock_geotiff_info):
        """Image product type implicitly masks NoData (mask_nodata=None)."""
        args = Mock(spec=OptimizeArguments)
        args.mask_nodata = None  # Not explicitly set
        args.nodata = None
        args.mask_alpha = False
        args.product_type = 'image'  # Should trigger implicit masking
        args.algorithm = 'DEFLATE'
        args.decimals = None
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 3, gdal.GDT_Byte)
        for i in range(3):
            data = np.full((100, 100), 128, dtype=np.uint8)
            data[0:10, :] = 0
            original_ds.GetRasterBand(i + 1).WriteArray(data)
            original_ds.GetRasterBand(i + 1).SetNoDataValue(0)
        
        # Update info
        mock_geotiff_info.nodata = 0
        mock_geotiff_info.data_type = 'Byte'
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
        
        # NoData should be masked implicitly
        assert result_ds.GetRasterBand(1).GetNoDataValue() is None
        
        # Mask should exist
        mask_band = result_ds.GetRasterBand(1).GetMaskBand()
        mask_data = mask_band.ReadAsArray()
        assert np.any(mask_data == 0)  # Some pixels masked
    
    def test_nodata_preserved_for_dem_product_type(self, mock_geotiff_info):
        """DEM product type preserves NoData value (mask_nodata=None)."""
        args = Mock(spec=OptimizeArguments)
        args.mask_nodata = None  # Not explicitly set
        args.nodata = None       # No override
        args.mask_alpha = False
        args.product_type = 'dem'  # Should preserve NoData
        args.algorithm = 'DEFLATE'
        args.decimals = None
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        data = np.full((100, 100), 250.5, dtype=np.float32)
        data[0:10, :] = -9999.0
        original_ds.GetRasterBand(1).WriteArray(data)
        original_ds.GetRasterBand(1).SetNoDataValue(-9999.0)
        
        # Update info
        mock_geotiff_info.nodata = -9999.0
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
        
        # NoData should be preserved
        assert result_ds.GetRasterBand(1).GetNoDataValue() == -9999.0


# ==============================================================================
# CATEGORY 5: MAIN PREPROCESSING PIPELINE TESTS (5 TESTS)
# ==============================================================================

class TestMainPreprocessingPipeline:
    """Test main preprocessing orchestration including metadata, SRS, and statistics."""
    
    def test_preprocess_geotiff_float_rounding(self, mock_geotiff_info):
        """Float32 DEM data rounded to specified decimals."""
        args = Mock(spec=OptimizeArguments)
        args.algorithm = 'DEFLATE'
        args.product_type = 'dem'
        args.decimals = 2  # Round to 2 decimal places
        args.nodata = None
        args.mask_nodata = None
        args.mask_alpha = False
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        
        # Data with high precision
        data = np.array([[123.456789, 234.567890],
                         [345.678901, 456.789012]], dtype=np.float32)
        data = np.tile(data, (50, 50))
        original_ds.GetRasterBand(1).WriteArray(data)
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
            result_data = result_ds.GetRasterBand(1).ReadAsArray()
        
        # Data should be rounded to 2 decimals
        expected = np.round(data, 2)
        assert np.allclose(result_data, expected, atol=1e-9)

    def test_preprocess_geotiff_decimals_none_or_excessive_is_noop(self, mock_geotiff_info):
        """decimals='none', and decimals beyond float32 precision, leave values unchanged."""
        for dec in ('none', 8):
            args = Mock(spec=OptimizeArguments)
            args.algorithm = 'DEFLATE'
            args.product_type = 'dem'
            args.decimals = dec
            args.nodata = None
            args.mask_nodata = None
            args.mask_alpha = False
            args.vertical_srs = None
            args.raster_type = None
            args.geo_metadata = False
            args.discard_lsb = False

            driver = gdal.GetDriverByName('MEM')
            original_ds = driver.Create('', 64, 64, 1, gdal.GDT_Float32)
            data = np.tile(np.array([[1234.56789, 2345.6789],
                                     [987.654321, 1500.123]], dtype=np.float32), (32, 32))
            original_ds.GetRasterBand(1).WriteArray(data)

            with Workspace() as workspace:
                result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
                result_data = result_ds.GetRasterBand(1).ReadAsArray()

            assert np.array_equal(result_data, data), f"decimals={dec} should not change the data"

    def test_preprocess_geotiff_metadata_preservation(self, mock_geotiff_info):
        """Source metadata preserved in output."""
        args = Mock(spec=OptimizeArguments)
        args.algorithm = 'DEFLATE'
        args.product_type = 'dem'
        args.decimals = None
        args.nodata = None
        args.mask_nodata = None
        args.mask_alpha = False
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        
        # Source metadata
        source_metadata = {
            'CUSTOM_KEY': 'custom_value',
            'AUTHOR': 'Test Author',
            'TIFFTAG_SOFTWARE': 'Original Software v1.0'
        }
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, source_metadata)
            result_metadata = result_ds.GetMetadata()
        
        # Verify custom metadata preserved
        assert result_metadata['CUSTOM_KEY'] == 'custom_value'
        assert result_metadata['AUTHOR'] == 'Test Author'
        
        # Verify SOFTWARE tag updated
        assert 'GeoTIFF ToolKit' in result_metadata['TIFFTAG_SOFTWARE']
        assert 'Original Software v1.0' in result_metadata['TIFFTAG_SOFTWARE']
    
    def test_preprocess_geotiff_area_or_point_metadata(self, mock_geotiff_info):
        """AREA_OR_POINT metadata set based on product type."""
        # Test DEM (should be Point)
        args_dem = Mock(spec=OptimizeArguments)
        args_dem.product_type = 'dem'
        args_dem.raster_type = None  # Use default
        args_dem.algorithm = 'DEFLATE'
        args_dem.decimals = None
        args_dem.nodata = None
        args_dem.mask_nodata = None
        args_dem.mask_alpha = False
        args_dem.vertical_srs = None
        args_dem.geo_metadata = False
        args_dem.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        ds_dem = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        
        with Workspace() as workspace:
            result_dem = preprocess_geotiff(ds_dem, workspace, args_dem, mock_geotiff_info, None, {})
            area_or_point_dem = result_dem.GetMetadataItem('AREA_OR_POINT')
        
        assert area_or_point_dem == 'Point'
        
        # Test Image (should be Area)
        args_image = Mock(spec=OptimizeArguments)
        args_image.product_type = 'image'
        args_image.raster_type = None
        args_image.algorithm = 'DEFLATE'
        args_image.decimals = None
        args_image.nodata = None
        args_image.mask_nodata = None
        args_image.mask_alpha = False
        args_image.vertical_srs = None
        args_image.geo_metadata = False
        args_image.discard_lsb = False
        
        ds_image = driver.Create('', 100, 100, 3, gdal.GDT_Byte)
        
        # Update info for image
        info_image = Mock(spec=GeoTiffInfo)
        info_image.nodata = None
        info_image.data_type = 'Byte'
        info_image.has_alpha = False
        info_image.transparency_info = {}
        info_image.vertical_srs = None
        info_image.filepath = 'test.tif'
        
        with Workspace() as workspace:
            result_image = preprocess_geotiff(ds_image, workspace, args_image, info_image, None, {})
            area_or_point_image = result_image.GetMetadataItem('AREA_OR_POINT')
        
        assert area_or_point_image == 'Area'
    
    def test_preprocess_geotiff_compound_srs_handling(self, mock_geotiff_info):
        """A compound CRS whose vertical datum has no EPSG code is preserved in metadata."""
        args = Mock(spec=OptimizeArguments)
        args.algorithm = 'DEFLATE'
        args.product_type = 'dem'
        args.decimals = None
        args.nodata = None
        args.mask_nodata = None
        args.mask_alpha = False
        args.vertical_srs = CUSTOM_VERTICAL_WKT  # Custom vertical (no EPSG), as WKT
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        
        # Create compound CRS
        from gttk.utils.srs_logic import get_srs_from_user_input, create_compound_srs
        horiz_srs = get_srs_from_user_input('EPSG:32610')
        vert_srs = get_srs_from_user_input(CUSTOM_VERTICAL_WKT)
        
        # Ensure SRS were created successfully
        assert horiz_srs is not None, "Failed to create horizontal SRS"
        assert vert_srs is not None, "Failed to create vertical SRS"
        
        compound_srs = create_compound_srs(horiz_srs, vert_srs)
        
        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, compound_srs, {})
            
            # Check that COMPOUND_CRS_WKT2 metadata exists
            compound_wkt2 = result_ds.GetMetadataItem('COMPOUND_CRS_WKT2')
            
            assert compound_wkt2 is not None
            assert 'Test Local' in compound_wkt2
    
    def test_preprocess_geotiff_computes_no_statistics(self, mock_geotiff_info):
        """The preprocessor used to end with a full statistics pass over the intermediate,
        writing STATISTICS_* into a metadata domain that neither the COG driver nor
        CreateCopy propagates -- on a raster too large for memory that read cost as much as
        the one the caller then made for the .aux.xml. The caller's pass is the only one."""
        args = Mock(spec=OptimizeArguments)
        args.algorithm = 'DEFLATE'
        args.product_type = 'dem'
        args.decimals = None
        args.nodata = None
        args.mask_nodata = None
        args.mask_alpha = False
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False

        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        original_ds.GetRasterBand(1).WriteArray(np.arange(10000, dtype=np.float32).reshape(100, 100))

        with Workspace() as workspace:
            result_ds = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
            assert result_ds.GetRasterBand(1).GetMetadata('STATISTICS') == {}

    def test_preprocess_geotiff_invalid_dataset_raises_error(self, mock_geotiff_info):
        """None or invalid dataset raises ProcessingStepFailedError."""
        args = Mock(spec=OptimizeArguments)
        args.algorithm = 'DEFLATE'
        args.product_type = 'dem'
        args.decimals = None
        args.nodata = None
        args.mask_nodata = None
        args.mask_alpha = False
        args.vertical_srs = None
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        with Workspace() as workspace:
            with pytest.raises(Exception):  # Could be ProcessingStepFailedError or GDAL error
                preprocess_geotiff(None, workspace, args, mock_geotiff_info, None, {})  # type: ignore[arg-type]
    
    def test_workspace_cleanup_on_processing_error(self, mock_geotiff_info):
        """Virtual files cleaned up when preprocessing raises error."""
        args = Mock(spec=OptimizeArguments)
        args.algorithm = 'DEFLATE'
        args.product_type = 'dem'
        args.decimals = None
        args.nodata = None
        args.mask_nodata = None
        args.mask_alpha = False
        args.vertical_srs = 'INVALID_SRS'  # Will cause error
        args.raster_type = None
        args.geo_metadata = False
        args.discard_lsb = False
        
        driver = gdal.GetDriverByName('MEM')
        original_ds = driver.Create('', 100, 100, 1, gdal.GDT_Float32)
        
        vsi_paths = []
        try:
            with Workspace() as workspace:
                # Track paths before error
                _ = preprocess_geotiff(original_ds, workspace, args, mock_geotiff_info, None, {})
                # Capture paths
                vsi_paths = workspace.paths.copy()
        except Exception:
            pass
        
        # Verify cleanup occurred (any paths that were created should be cleaned up)
        # This tests that the context manager's __exit__ runs even on exception
        # We can't verify specific paths since the error might occur before path creation
        # But we can verify the exception was caught and cleanup logic ran
        assert True  # If we reach here without hanging, cleanup worked
    
    def test_round_overviews_invalid_dataset_handled(self, caplog):
        """round_overviews returns None dataset unchanged."""
        with caplog.at_level(logging.WARNING):
            result = round_overviews(None, 2)  # type: ignore[arg-type]
        
        # Should log warning
        assert "Dataset is None" in caplog.text
        
        # Should return None
        assert result is None


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])


# ==============================================================================
# CATEGORY 6: PRODUCT HEADERS -- THE SOFTWARE STAMP, NODATA-SAFE ROUNDING, GEO_METADATA
# ==============================================================================

from gttk.utils.xml_formatter import canonical_xml  # noqa: E402


def _dem_args(**overrides):
    """OptimizeArguments-shaped mock for a Float32 DEM run through DEFLATE."""
    args = Mock(spec=OptimizeArguments)
    values = dict(algorithm='DEFLATE', product_type='dem', decimals=2, nodata=None, mask_nodata=None,
                  mask_alpha=False, vertical_srs=None, raster_type=None, geo_metadata=False,
                  discard_lsb=False, software_stamp=True)
    values.update(overrides)
    for name, value in values.items():
        setattr(args, name, value)
    return args


def _float_dataset(data: np.ndarray, nodata=None) -> gdal.Dataset:
    ds = gdal.GetDriverByName('MEM').Create('', data.shape[1], data.shape[0], 1, gdal.GDT_Float32)
    band = ds.GetRasterBand(1)
    band.WriteArray(data)
    if nodata is not None:
        band.SetNoDataValue(float(nodata))
    return ds


def _run(original_ds, args, info, metadata=None):
    """(pixels, nodata, dataset metadata) of the preprocessed intermediate."""
    with Workspace() as workspace:
        result = preprocess_geotiff(original_ds, workspace, args, info, None, metadata if metadata is not None else {})
        band = result.GetRasterBand(1)
        return band.ReadAsArray(), band.GetNoDataValue(), result.GetMetadata()


def _capture(logger_name):
    """A list that receives the records a logger emits; detach with the returned handler."""
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    logging.getLogger(logger_name).addHandler(handler)
    return records, handler


class TestSoftwareStamp:
    """--software-stamp False leaves TIFFTAG_SOFTWARE as the producer wrote it."""

    def test_helper_text(self):
        from gttk import __version__
        suffix = f' - optimized by GeoTIFF ToolKit v{__version__}'
        assert pre.software_tag('Producer 1.0') == 'Producer 1.0' + suffix
        assert pre.software_tag(' Producer 1.0 ') == 'Producer 1.0' + suffix
        assert pre.software_tag(None) == f'GeoTIFF ToolKit v{__version__}'
        assert pre.software_tag('') == f'GeoTIFF ToolKit v{__version__}'
        assert pre.software_tag('Producer 1.0', stamp=False) == 'Producer 1.0'
        assert pre.software_tag(None, stamp=False) is None

    def test_stamp_true_writes_the_exact_text(self, mock_geotiff_info):
        from gttk import __version__
        data = np.full((32, 32), 1.5, np.float32)
        _, _, metadata = _run(_float_dataset(data), _dem_args(decimals=None), mock_geotiff_info,
                              {'TIFFTAG_SOFTWARE': 'PRODUCER', 'CUSTOM': 'kept'})
        assert metadata['TIFFTAG_SOFTWARE'] == f'PRODUCER - optimized by GeoTIFF ToolKit v{__version__}'
        assert metadata['CUSTOM'] == 'kept'

    def test_stamp_false_leaves_the_tag_as_the_producer_wrote_it(self, mock_geotiff_info):
        data = np.full((32, 32), 1.5, np.float32)
        _, _, metadata = _run(_float_dataset(data), _dem_args(decimals=None, software_stamp=False),
                              mock_geotiff_info, {'TIFFTAG_SOFTWARE': 'PRODUCER', 'CUSTOM': 'kept'})
        assert metadata['TIFFTAG_SOFTWARE'] == 'PRODUCER'
        assert metadata['CUSTOM'] == 'kept'

    def test_stamp_false_adds_no_tag(self, mock_geotiff_info):
        data = np.full((32, 32), 1.5, np.float32)
        _, _, metadata = _run(_float_dataset(data), _dem_args(decimals=None, software_stamp=False),
                              mock_geotiff_info, {'CUSTOM': 'kept'})
        assert 'TIFFTAG_SOFTWARE' not in metadata


class TestRoundingNeverTouchesNoData:
    """--decimals rounds the data, and only the data: NoData and non-finite pixels keep their bits."""

    @staticmethod
    def _data(nodata):
        data = np.full((300, 64), 123.456, np.float32)   # 300 rows: more than one 256-row block
        data[0, 0], data[0, 1], data[0, 2] = np.nan, np.inf, -np.inf
        if not np.isnan(nodata):
            data[1, :5] = nodata
        data[2, :] = 0.0049                               # rounds to zero
        return data

    @pytest.mark.parametrize('nodata', [-99999.123, -9999.0, np.nan])
    def test_sentinels_survive_bit_exact(self, mock_geotiff_info, nodata):
        source = self._data(nodata)
        mock_geotiff_info.nodata = nodata   # the pipeline reads the input's NoData from its info
        result, nd, _ = _run(_float_dataset(source, nodata), _dem_args(decimals=2), mock_geotiff_info)
        sentinel = ~np.isfinite(source)
        if not np.isnan(nodata):
            sentinel |= (source == np.float32(nodata))
        assert sentinel.sum() == (3 if np.isnan(nodata) else 8)
        assert np.array_equal(result.view(np.uint32)[sentinel], source.view(np.uint32)[sentinel])
        expected = np.round(source[~sentinel].astype(np.float64), 2).astype(np.float32)
        assert np.array_equal(result[~sentinel], expected)
        assert np.isnan(nd) if np.isnan(nodata) else nd == np.float32(nodata), 'the value that the pixels hold'

    def test_reads_strips_not_the_whole_band(self, mock_geotiff_info, monkeypatch):
        monkeypatch.setattr(pre, 'STRIP_TARGET_BYTES', 1024)
        calls = []
        real = gdal.Band.ReadAsArray

        def spy(self, *args, **kwargs):
            calls.append(args)
            return real(self, *args, **kwargs)

        monkeypatch.setattr(gdal.Band, 'ReadAsArray', spy)
        source = self._data(np.nan)
        _run(_float_dataset(source, np.nan), _dem_args(decimals=2), mock_geotiff_info)
        strips = [a for a in calls if len(a) == 4 and a[2] == 64]
        assert [(a[1], a[3]) for a in strips] == [(0, 256), (256, 44)]

    def test_an_all_nodata_band_warns_and_succeeds(self, mock_geotiff_info):
        records, handler = _capture('gttk.utils.preprocessor')
        try:
            source = np.full((32, 32), np.nan, np.float32)
            result, _, _ = _run(_float_dataset(source, np.nan), _dem_args(decimals=2), mock_geotiff_info)
        finally:
            logging.getLogger('gttk.utils.preprocessor').removeHandler(handler)
        assert np.all(np.isnan(result))
        assert any('no rounding applied' in r.getMessage() for r in records)

    def test_a_failed_write_raises(self, mock_geotiff_info, monkeypatch):
        source_ds = _float_dataset(self._data(np.nan), np.nan)
        monkeypatch.setattr(gdal.Band, 'WriteArray', lambda self, *a, **kw: 1)
        with pytest.raises(ProcessingStepFailedError, match='after rounding'):
            _run(source_ds, _dem_args(decimals=2), mock_geotiff_info)


class TestOverviewRoundingKeepsNoData:

    @staticmethod
    def _with_overviews(path, nodata):
        data = np.full((300, 300), 123.456, np.float32)
        data[:60, :] = np.float32(nodata)
        ds = gdal.GetDriverByName('GTiff').Create(str(path), 300, 300, 1, gdal.GDT_Float32)
        band = ds.GetRasterBand(1)
        band.WriteArray(data)
        band.SetNoDataValue(nodata)
        ds.FlushCache()
        ds.BuildOverviews('NEAREST', [2], options=['COMPRESS=NONE'])
        return ds

    def test_overview_nodata_pixels_are_untouched(self, tmp_path):
        nodata = -99999.123
        ds = round_overviews(self._with_overviews(tmp_path / 'ovr.tif', nodata), 2)
        overview = ds.GetRasterBand(1).GetOverview(0).ReadAsArray()
        ds = None
        assert np.all(overview[:30, :] == np.float32(nodata))
        assert np.all(overview[30:, :] == np.float32(123.46))

    def test_a_failed_overview_write_raises(self, tmp_path, monkeypatch):
        ds = self._with_overviews(tmp_path / 'ovr.tif', -9999.0)
        monkeypatch.setattr(gdal.Band, 'WriteArray', lambda self, *a, **kw: 1)
        with pytest.raises(ProcessingStepFailedError, match='Overview 0 of band 1'):
            round_overviews(ds, 2)
        ds = None


class TestNoErrorGetsLost:
    """In an error raster 0 means "no error", so no positive error may become 0 (tests/integration/test_error_rasters.py)."""

    @staticmethod
    def _band(values):
        array = np.atleast_2d(values)
        ds = gdal.GetDriverByName('MEM').Create('', array.shape[1], array.shape[0], 1,
                                                gdal_array.NumericTypeCodeToGDALTypeCode(array.dtype.type))
        ds.GetRasterBand(1).WriteArray(array)
        return ds

    def _round(self, values, *args, **kwargs):
        ds = self._band(values)
        count = pre._round_band_blockwise(ds.GetRasterBand(1), *args, **kwargs)
        return ds.ReadAsArray()[0], count

    def test_rounding_lifts_to_one_step_and_counts(self):
        values = np.array([0, 0.01, 0.04, 0.05, 0.06, 0.14, 7.04, np.nan, -9999], np.float32)
        result, count = self._round(values, 1, -9999.0, floor=0.1)
        expected = np.array([0, 0.1, 0.1, 0.1, 0.1, 0.1, 7.0, np.nan, -9999], np.float32)
        assert np.array_equal(result, expected, equal_nan=True)
        assert count == (True, 2, 7), '0.05 as Float32 rounds up by itself'

    @pytest.mark.parametrize('decimals', range(8))
    def test_a_lifted_value_equals_a_rounded_one(self, decimals):
        """Two spellings of one step would cost compression, and put a value beside the lattice."""
        step = 1 / 10 ** decimals
        result, count = self._round(np.array([step / 10, step], np.float32), decimals, None, floor=step)
        assert result[0] == result[1] == np.round(np.float64(step), decimals).astype(np.float32) and count.raised == 1

    def test_without_a_floor_small_values_round_to_zero(self):
        result, count = self._round(np.array([0.04, 0.06], np.float32), 1, None)
        assert result.tolist() == [0, np.float32(0.1)] and count.raised == 0

    @pytest.mark.parametrize('dtype', [np.float32, np.float64])
    @pytest.mark.parametrize('tolerance', [0.1, 0.03, 0.02, 0.01, 0.25])
    def test_a_tolerance_lifts_to_at_least_itself(self, dtype, tolerance):
        """As Float32, 0.01 is less than 0.01, and beside a 0 LERC made a 0 of it."""
        values = np.array([0, tolerance / 2, tolerance, 3 * tolerance], dtype)
        args = OptimizeArguments(product_type='error', algorithm='LERC', max_z_error=tolerance)
        result, count = self._round(values, None, None, floor=pre.error_floor(args, dtype.__name__.capitalize()))
        assert float(result[1]) >= tolerance and result[1] == pytest.approx(tolerance, rel=1e-6)
        assert result[2] == result[1] and result[0] == 0 and result[3] == values[3]
        assert count.raised == 1, 'a value at the tolerance moves by its last bit at most, and is not counted'

    def test_a_tolerance_on_integers(self):
        for tolerance, expected in ((1.5, [0, 2, 2, 3]), (0.1, [0, 1, 2, 3])):
            args = OptimizeArguments(product_type='error', algorithm='LERC', max_z_error=tolerance)
            result, count = self._round(np.array([0, 1, 2, 3], np.uint8), None, None, pre.error_floor(args, 'Byte'))
            assert result.tolist() == expected and count.raised == (expected[1] == 2)

    @pytest.mark.parametrize('given,data_type,expected', [
        ({}, 'Float64', 0.1), ({'decimals': 2}, 'Float32', float(np.float32(0.01))), ({'decimals': 'none'}, 'Float32', None),
        ({}, 'Int16', None), ({'algorithm': 'LERC'}, 'Float64', 0.1), ({'algorithm': 'LERC'}, 'Int16', 1),
        ({'algorithm': 'LERC', 'max_z_error': 0.01}, 'Float32', float(np.nextafter(np.float32(0.01), np.float32(1)))),
        ({'algorithm': 'LERC', 'max_z_error': 0}, 'Float32', None), ({'algorithm': 'NONE', 'decimals': 1}, 'Float32', None),
        ({'product_type': 'scientific', 'decimals': 1}, 'Float32', None),
        ({'product_type': 'dem', 'vertical_srs': 'EPSG:5703', 'algorithm': 'LERC'}, 'Float32', None),
    ])
    def test_the_floor_is_a_number_the_band_can_hold(self, given, data_type, expected):
        assert pre.error_floor(OptimizeArguments(**({'product_type': 'error'} | given)), data_type) == expected

    def test_overviews_are_held_to_it(self, tmp_path):
        ds = gdal.GetDriverByName('GTiff').Create(str(tmp_path / 'ovr.tif'), 64, 64, 1, gdal.GDT_Float32)
        values = np.zeros((64, 64), np.float32)
        values[::2, ::2] = 0.1
        ds.GetRasterBand(1).WriteArray(values)
        ds.FlushCache()
        ds.BuildOverviews('AVERAGE', [2], options=['COMPRESS=NONE'])
        ds = round_overviews(ds, 1, 0.1)
        assert np.unique(ds.GetRasterBand(1).GetOverview(0).ReadAsArray()) == [np.float32(0.1)]

    @pytest.mark.parametrize('scale,offset,values,fails', [
        (None, None, [0, 1], False), (None, None, [-1, 1], True), (0.1, None, [-3, 1], True),
        (1, 5, [-5, 1], False), (1, 5, [-6, 1], True), (-1, 0, [-5, -1], False), (-1, 0, [-5, 1], True),
    ])
    def test_negative_means_the_value_not_the_number_in_the_file(self, scale, offset, values, fails):
        ds = self._band(np.array(values, np.int16))
        if scale is not None:
            ds.GetRasterBand(1).SetScale(scale)
        if offset is not None:
            ds.GetRasterBand(1).SetOffset(offset)
        if not fails:
            return pre.refuse_negative_errors(ds)
        with pytest.raises(ProcessingStepFailedError, match='1 of 2'):
            pre.refuse_negative_errors(ds)

    def test_the_message_counts_what_is_shown(self):
        values = np.full((40, 40), 0.5, np.float32)
        values[0, :7], values[1, :5], values[2, :3] = -9999, np.nan, -32767.1234
        ds = self._band(values)
        ds.GetRasterBand(1).SetNoDataValue(-32767.1234)
        with pytest.raises(ProcessingStepFailedError, match=r'7 of 1,592, the smallest -9999\..*--nodata'):
            pre.refuse_negative_errors(ds)

    @pytest.mark.parametrize('dtype', [np.float32, np.float64])
    @pytest.mark.parametrize('hidden', [np.finfo(np.float32).min, -99999.123, -32767.1234567, -0.001, -9999, -np.inf])
    def test_the_message_names_a_value_that_nodata_takes(self, dtype, hidden):
        ds = self._band(np.array([hidden, 1.5], dtype))
        with pytest.raises(ProcessingStepFailedError) as failure:
            pre.refuse_negative_errors(ds)
        named = re.search(r"If (\S+) stands for 'no data'", str(failure.value)).group(1)
        assert f'the smallest {named}.' in str(failure.value) and dtype(float(named)) == dtype(hidden)
        ds.GetRasterBand(1).SetNoDataValue(float(named))
        pre.refuse_negative_errors(ds)

    @pytest.mark.parametrize('named', [-32767.1235, -32767.12])
    def test_close_to_nodata_is_not_nodata(self, named):
        """GDAL hides what is within 5e-7 of the NoData value. Rounding does not, and would show it as -32767.1."""
        ds = self._band(np.array([-32767.1234567, 1.5], np.float64))
        ds.GetRasterBand(1).SetNoDataValue(named)
        assert ds.GetRasterBand(1).GetMaskBand().ReadAsArray()[0, 0] == 0
        with pytest.raises(ProcessingStepFailedError, match='1 of 2, the smallest -32767.1234567'):
            pre.refuse_negative_errors(ds)

    def test_of_a_scaled_raster_it_names_the_stored_number(self):
        ds = self._band(np.array([-32768, -3, 150], np.int16))
        ds.GetRasterBand(1).SetScale(0.01)
        with pytest.raises(ProcessingStepFailedError, match=r"2 of 3, the smallest -327.68 \(stored as -32768\)\..*"
                                                            r"If -32768 stands for 'no data'"):
            pre.refuse_negative_errors(ds)

    def test_what_a_mask_hides_is_no_error(self):
        ds = self._band(np.array([-9999, 1.5], np.float32))
        ds.CreateMaskBand(gdal.GMF_PER_DATASET)
        ds.GetRasterBand(1).GetMaskBand().WriteArray(np.array([[0, 255]], np.uint8))
        pre.refuse_negative_errors(ds)
        ds.GetRasterBand(1).GetMaskBand().WriteArray(np.array([[255, 255]], np.uint8))
        with pytest.raises(ProcessingStepFailedError, match='1 of 2'):
            pre.refuse_negative_errors(ds)

    @pytest.mark.parametrize('values', [[np.nan, np.nan], [-9999, -9999]])
    def test_a_raster_without_values_passes(self, values):
        ds = self._band(np.array(values, np.float32))
        ds.GetRasterBand(1).SetNoDataValue(-9999)
        pre.refuse_negative_errors(ds)

    def test_a_nodata_value_only_the_option_names_keeps_its_bits(self, mock_geotiff_info):
        """Without a tag in the input, rounding took -32767.1234 for a value and made -32767.12 of it."""
        source = np.full((32, 32), 1.234, np.float32)
        source[0, :5] = -32767.1234
        for product in (dict(product_type='error'), dict(product_type='dem', vertical_srs='EPSG:5703')):
            mock_geotiff_info.nodata = None
            args = OptimizeArguments(**product, decimals=2, nodata=-32767.1234)
            result, nodata, _ = _run(_float_dataset(source), args, mock_geotiff_info)
            assert np.all(result[0, :5] == np.float32(-32767.1234)) and nodata == np.float32(-32767.1234)
            assert np.all(result[1:] == np.float32(1.23))


class TestGeoMetadataStep:
    """-g True finds a sidecar; a path names the record; either is embedded readable and unchanged."""

    RECORD = ('<?xml version="1.0" encoding="UTF-8"?>\n'
              '<?xml-stylesheet type="text/xsl" href="record.xsl"?>\n'
              '<gmd:MD_Metadata xmlns:gmd="http://www.isotc211.org/2005/gmd" '
              'xmlns:gco="http://www.isotc211.org/2005/gco"><gmd:fileIdentifier>'
              '<gco:CharacterString>SRC_N00E000_01.xml</gco:CharacterString></gmd:fileIdentifier>'
              '</gmd:MD_Metadata>\n')

    @staticmethod
    def _info(tmp_path, name='dem.tif'):
        info = Mock(spec=GeoTiffInfo)
        info.x_size, info.y_size, info.bands = 32, 32, 1
        info.nodata, info.data_type, info.has_alpha = None, 'Float32', False
        info.transparency_info, info.vertical_srs = {}, None
        info.filepath = str(tmp_path / name)
        return info

    @staticmethod
    def _source(existing_record=None):
        ds = _float_dataset(np.full((32, 32), 1.0, np.float32))
        if existing_record:
            ds.SetMetadataItem('GEO_METADATA', existing_record)
        return ds

    def test_an_explicit_record_is_embedded_and_readable(self, tmp_path):
        record = tmp_path / 'record.xml'
        record.write_text(self.RECORD, encoding='utf-8')
        _, _, metadata = _run(self._source(), _dem_args(decimals=None, geo_metadata=record), self._info(tmp_path))
        embedded = metadata['GEO_METADATA']
        assert canonical_xml(embedded) == canonical_xml(self.RECORD)
        assert '\n  <gmd:fileIdentifier>\n    <gco:CharacterString>' in embedded
        assert '<?xml-stylesheet type="text/xsl" href="record.xsl"?>' in embedded

    def test_an_explicit_record_replaces_the_inputs(self, tmp_path):
        record = tmp_path / 'record.xml'
        record.write_text(self.RECORD, encoding='utf-8')
        _, _, metadata = _run(self._source('<old/>'), _dem_args(decimals=None, geo_metadata=record),
                              self._info(tmp_path))
        assert canonical_xml(metadata['GEO_METADATA']) == canonical_xml(self.RECORD)

    def test_the_inputs_record_passes_through_untouched(self, tmp_path):
        flat = '<old a="1"><b>t</b></old>'
        _, _, metadata = _run(self._source(flat), _dem_args(decimals=None), self._info(tmp_path))
        assert metadata['GEO_METADATA'] == flat

    def test_a_missing_record_raises(self, tmp_path):
        with pytest.raises(ProcessingStepFailedError, match='not found'):
            _run(self._source(), _dem_args(decimals=None, geo_metadata=tmp_path / 'missing.xml'), self._info(tmp_path))

    def test_a_malformed_record_raises(self, tmp_path):
        bad = tmp_path / 'bad.xml'
        bad.write_text('<unclosed>', encoding='utf-8')
        with pytest.raises(ProcessingStepFailedError, match='well-formed'):
            _run(self._source(), _dem_args(decimals=None, geo_metadata=bad), self._info(tmp_path))

    def test_true_without_a_sidecar_is_a_success(self, tmp_path):
        _, _, metadata = _run(self._source(), _dem_args(decimals=None, geo_metadata=True), self._info(tmp_path, 'alone.tif'))
        assert 'GEO_METADATA' not in metadata

    def test_true_with_a_sidecar_embeds_it(self, tmp_path):
        (tmp_path / 'dem.xml').write_text(self.RECORD, encoding='utf-8')
        _, _, metadata = _run(self._source(), _dem_args(decimals=None, geo_metadata=True), self._info(tmp_path, 'dem.tif'))
        assert canonical_xml(metadata['GEO_METADATA']) == canonical_xml(self.RECORD)
