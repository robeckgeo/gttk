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
A mask of an elevation model stays on the model's posts.

A one-degree elevation tile has posts on both edges, so it has an odd number of rows and
columns, and so has its mask. ``gttk optimize -t thematic`` used to write every such mask as
PixelIsArea. The cells did not move, but as areas the outer ones reached half a cell into the
neighboring tiles.
"""

import numpy as np
import pytest
import tifffile
from osgeo import gdal

import gttk.tools.optimize_compression as ocmp
from gttk.utils.script_arguments import OptimizeArguments
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF

pytestmark = pytest.mark.integration

CELLS = 90      # per degree, so 91 posts


def write_mask(path, raster_type):
    """A mask of the tile N48W123: posts on its edges (Point), or cells between them (Area)."""
    size, half = (CELLS + 1, 0.5 / CELLS) if raster_type == 'Point' else (CELLS, 0)
    codes = np.arange(size * size, dtype=np.uint8).reshape(1, size, size) % 4
    MockGeoTIFF(width=size, height=size, data_type=gdal.GDT_Byte, crs='EPSG:4326', pixel_data=codes,
                geo_transform=(-123 - half, 1 / CELLS, 0, 49 + half, 0, -1 / CELLS)).save_to_file(path)
    ds = gdal.Open(str(path), gdal.GA_Update)
    ds.SetMetadataItem('AREA_OR_POINT', raster_type)
    ds = None
    return path


def raster_types(folder):
    return {path.name: gdal.Open(str(path)).GetMetadataItem('AREA_OR_POINT') for path in sorted(folder.glob('*.tif'))}


def optimize(source, output, **overrides):
    return ocmp.optimize_compression(OptimizeArguments(
        input_path=source, output_path=output, product_type='thematic', report=False, write_pam_xml=False,
        **overrides))


def test_a_mask_on_posts_stays_on_them(tmp_path):
    """The file says so in its own terms: PixelIsPoint, tied to the first post, which is the tile's corner."""
    source, output = write_mask(tmp_path / 'in.tif', 'Point'), tmp_path / 'out.tif'
    assert optimize(source, output) == 0
    with tifffile.TiffFile(output) as tif:
        assert tif.pages[0].shape == (CELLS + 1, CELLS + 1)
        assert tif.geotiff_metadata['GTRasterTypeGeoKey'] == 2
        assert tif.geotiff_metadata['ModelTiepoint'][3:5] == pytest.approx([-123, 49], abs=1e-12)
    before, after = gdal.Open(str(source)), gdal.Open(str(output))
    assert after.GetGeoTransform() == pytest.approx(before.GetGeoTransform(), abs=1e-12)
    assert np.array_equal(after.ReadAsArray(), before.ReadAsArray())


def test_a_land_cover_of_areas_stays_one(tmp_path):
    assert optimize(write_mask(tmp_path / 'in.tif', 'Area'), tmp_path / 'out.tif') == 0
    assert raster_types(tmp_path) == {'in.tif': 'Area', 'out.tif': 'Area'}


@pytest.mark.parametrize('source,given', [('Point', 'area'), ('Area', 'point')])
def test_the_option_has_the_last_word(tmp_path, source, given):
    assert optimize(write_mask(tmp_path / 'in.tif', source), tmp_path / 'out.tif', raster_type=given) == 0
    assert raster_types(tmp_path) == {'in.tif': source, 'out.tif': given.capitalize()}


def test_every_file_of_a_directory_keeps_its_own(tmp_path):
    (tmp_path / 'in').mkdir()
    expected = {'a.tif': 'Point', 'b.tif': 'Area', 'c.tif': 'Point'}
    for name, raster_type in expected.items():
        write_mask(tmp_path / 'in' / name, raster_type)
    assert optimize(tmp_path / 'in', tmp_path / 'out') == 0
    assert raster_types(tmp_path / 'out') == expected
