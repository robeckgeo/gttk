#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ******************************************************************************
# Project: GeoTIFF ToolKit
# Author: Eric Robeck <robeckgeo@gmail.com>
#
# Copyright (c) 2026, Eric Robeck
# Licensed under the MIT License
# ******************************************************************************

"""
An output with missing tiles is a failure.

What goes wrong in one of GDAL's compression threads is printed and dropped: writing and closing
the file both report success. ``gttk optimize`` then ended with status 0 and a file of zeros, for
LERC with 64-bit integers for one, or with a file cut off by a full disk.
"""

import numpy as np
import pytest
from osgeo import gdal

from gttk.tools.optimize_compression import optimize_compression
from gttk.utils.exceptions import ProcessingStepFailedError
from gttk.utils.geotiff_processor import check_written_tiles
from gttk.utils.script_arguments import OptimizeArguments

pytestmark = pytest.mark.integration


def make_raster(path, data_type=gdal.GDT_Byte, bands=1, options=(), hole=False):
    """A raster of several tiles whose values all differ from 0, but for the hole."""
    y, x = np.mgrid[0:300, 0:300]
    data = (60 + 40 * np.sin(x / 31) + 15 * np.cos(y / 17)).astype(np.float32)
    ds = gdal.GetDriverByName('GTiff').Create(str(path), 300, 300, bands, data_type, ['TILED=YES', 'BLOCKXSIZE=64', 'BLOCKYSIZE=64', *options])
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    ds.SetProjection('EPSG:32610')
    for i in range(bands):
        ds.GetRasterBand(i + 1).WriteArray(data[:, :130] if hole else data)
    ds.Close()
    return path


def optimized(source, target, **settings):
    return optimize_compression(OptimizeArguments(
        input_path=source, output_path=target, report=False, open_report=False, write_pam_xml=False, **settings))


@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('data_type', [gdal.GDT_Int64, gdal.GDT_UInt64, gdal.GDT_Float16], ids=['Int64', 'UInt64', 'Float16'])
def test_a_data_type_that_the_codec_does_not_take(tmp_path, caplog, data_type, cog):
    source = make_raster(tmp_path / 'in.tif', data_type)
    status = optimized(source, tmp_path / 'out.tif', product_type='scientific', algorithm='LERC', max_z_error=0.0, cog=cog)
    if status == 0:             # a GDAL that has learned to do it is welcome
        assert (gdal.Open(str(tmp_path / 'out.tif')).ReadAsArray() == gdal.Open(str(source)).ReadAsArray()).all()
    else:
        assert 'out.tif' in caplog.text and 'tiles' in caplog.text


@pytest.mark.parametrize('exceptions', [True, False], ids=['exceptions', 'no-exceptions'])
@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('threads', ['1', 'ALL_CPUS'])
def test_more_bands_than_a_jpeg_block_holds(tmp_path, monkeypatch, threads, cog, exceptions):
    """GTTK stores them one by one now; without that, the run has to fail in every setting."""
    monkeypatch.setattr('gttk.tools.optimize_compression.jpeg_layout_options', lambda bands, cog: [])
    source = make_raster(tmp_path / 'in.tif', bands=5)
    with gdal.ExceptionMgr(useExceptions=exceptions):
        assert optimized(source, tmp_path / 'out.tif', product_type='image', num_threads=threads, cog=cog) == 1
    assert [n for n in (gdal.ReadDirRecursive('/vsimem/') or []) if 'compress_' in n] == [], 'left in memory'


class TestCheckWrittenTiles:
    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('product_type', ['thematic', 'image'])
    def test_empty_areas_are_no_missing_tiles(self, tmp_path, product_type, cog):
        """Zeros, NoData and hidden pixels are written like any others, in the image and in its mask."""
        source = make_raster(tmp_path / 'in.tif', bands=3 if product_type == 'image' else 1, hole=True)
        with gdal.Open(str(source), gdal.GA_Update) as ds:
            ds.GetRasterBand(1).SetNoDataValue(0)
        assert optimized(source, tmp_path / 'out.tif', product_type=product_type, tile_size=64, cog=cog) == 0
        check_written_tiles(tmp_path / 'out.tif')

    def test_a_tile_without_bytes(self, tmp_path):
        path = make_raster(tmp_path / 'sparse.tif', options=['SPARSE_OK=TRUE'], hole=True)
        with pytest.raises(ProcessingStepFailedError, match=r'10 of 25 tiles.*sparse\.tif'):
            check_written_tiles(path)

    def test_a_tile_that_was_cut_off(self, tmp_path):
        """A COG starts with its directories, so only the pixels show that the end is missing."""
        assert optimized(make_raster(tmp_path / 'in.tif'), tmp_path / 'out.tif', product_type='thematic', tile_size=64) == 0
        content = (tmp_path / 'out.tif').read_bytes()
        (tmp_path / 'out.tif').write_bytes(content[:-10])
        with pytest.raises(ProcessingStepFailedError, match=r'1 of \d+ tiles.*out\.tif'):
            check_written_tiles(tmp_path / 'out.tif')
