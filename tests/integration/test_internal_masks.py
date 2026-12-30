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
What the input shows, the output shows.

A COG is written by ``gdal.Translate``, which reads the intermediate file through handles of its
own. GDAL holds the last tile of an internal mask back until that file is closed, and it was still
open. So the lower right corner of the output, up to 256 x 256 pixels, was transparent, whatever it
held. The other tests only asked whether the output had a mask.

The overviews of a plain GeoTIFF are built from the output, by a handle that opens it once more. GDAL
lists the tiles of a new file when it closes it, and it was still open. So every overview was zero.
"""

import numpy as np
import pytest
from osgeo import gdal, osr

import gttk.tools.optimize_compression as ocmp
import gttk.utils.preprocessor as preprocessor
from gttk.utils.script_arguments import OptimizeArguments

pytestmark = pytest.mark.integration

ONE_TILE, SIX_TILES = (200, 250), (512, 600)        # rows and columns; a tile of the mask has 256 x 256


def write_raster(path, size, hidden_by):
    """Three bands of noise from 1 to 255. The upper left quarter is hidden, the lower right corner is not."""
    rows, columns = size
    pixels = np.random.default_rng(3).integers(1, 256, (3, rows, columns), dtype=np.uint8)
    shown = np.full(size, 255, np.uint8)
    shown[:rows // 2, :columns // 2] = 0
    if hidden_by == 'nodata':
        pixels[:, shown == 0] = 0
    elif hidden_by == 'alpha':
        pixels = np.concatenate([pixels, shown[None]])
    ds = gdal.GetDriverByName('GTiff').Create(str(path), columns, rows, len(pixels), gdal.GDT_Byte, options=['TILED=YES'])
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    srs = osr.SpatialReference(); srs.ImportFromEPSG(32610)
    ds.SetProjection(srs.ExportToWkt())
    ds.WriteArray(pixels)
    if hidden_by == 'nodata':
        for index in (1, 2, 3):
            ds.GetRasterBand(index).SetNoDataValue(0)
    elif hidden_by == 'alpha':
        ds.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand)
    else:
        with gdal.config_option('GDAL_TIFF_INTERNAL_MASK', 'YES'):
            ds.CreateMaskBand(gdal.GMF_PER_DATASET)
            ds.GetRasterBand(1).GetMaskBand().WriteArray(shown)
    ds = None
    return path


def optimize(source, output, **overrides):
    options = dict(product_type='image', algorithm='LZW', report=False, write_pam_xml=False) | overrides
    assert ocmp.optimize_compression(OptimizeArguments(input_path=source, output_path=output, **options)) == 0
    return output


def shown_in(path, overview=None):
    ds = gdal.Open(str(path))                       # a band does not keep its dataset open
    band = ds.GetRasterBand(1) if overview is None else ds.GetRasterBand(1).GetOverview(overview)
    return band.GetMaskBand().ReadAsArray() > 0


@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('size', [ONE_TILE, SIX_TILES], ids=['one tile', 'six tiles'])
@pytest.mark.parametrize('hidden_by', ['nodata', 'mask', 'alpha'])
def test_the_output_shows_what_the_input_shows(tmp_path, hidden_by, size, cog):
    source = write_raster(tmp_path / 'in.tif', size, hidden_by)
    output = optimize(source, tmp_path / 'out.tif', cog=cog)
    assert np.array_equal(shown_in(output), shown_in(source))
    assert np.array_equal(gdal.Open(str(output)).ReadAsArray(), gdal.Open(str(source)).ReadAsArray()[:3])


@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('product_type,given', [
    ('image', {}), ('thematic', {}), ('scientific', {'overview_resampling': 'NEAREST'}),
    ('dem', {'overview_resampling': 'NEAREST', 'vertical_srs': 'EPSG:5703', 'decimals': 'none'}),
])
def test_the_overviews_show_the_pixels_of_the_raster(tmp_path, product_type, given, cog):
    source = tmp_path / 'in.tif'
    bands = 3 if product_type in ('image', 'scientific') else 1
    gdal.Translate(str(source), str(write_raster(tmp_path / 'three.tif', SIX_TILES, 'mask')),
                   bandList=list(range(1, bands + 1)))
    output = optimize(source, tmp_path / 'out.tif', product_type=product_type, cog=cog, tile_size=256, **given)
    ds = gdal.Open(str(output))
    band = ds.GetRasterBand(1)
    assert band.GetOverviewCount() >= 1
    raster, overview = band.ReadAsArray(), band.GetOverview(0).ReadAsArray()
    beneath = np.stack([raster[i::2, j::2] for i in (0, 1) for j in (0, 1)])
    shown = band.GetOverview(0).GetMaskBand().ReadAsArray() > 0
    assert shown.any() and (beneath == overview)[:, shown].any(axis=0).all()


@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('given', [{'decimals': 2}, {'decimals': 'none'}, {'algorithm': 'LERC'}],
                         ids=['rounded', 'full precision', 'LERC'])
@pytest.mark.parametrize('nodata,tagged', [(-99999.123, True), (-99999.123, False), (-9999.0, True)])
def test_every_overview_arrives_whatever_the_nodata_value(tmp_path, nodata, tagged, given, cog):
    """Float32 has no -99999.123. With that in the tag, GDAL could not close the intermediate after building
    its overviews, Python dropped the error, and a rounded COG came out with the first of three."""
    values = np.random.default_rng(4).uniform(100, 200, (1104, 1296)).astype(np.float32)
    values[:300, :300] = nodata
    ds = gdal.GetDriverByName('MEM').Create('', 1296, 1104, 1, gdal.GDT_Float32)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32610)
    ds.SetSpatialRef(srs)
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    ds.GetRasterBand(1).WriteArray(values)
    if tagged:
        ds.GetRasterBand(1).SetNoDataValue(nodata)
    gdal.GetDriverByName('GTiff').CreateCopy(str(tmp_path / 'in.tif'), ds)     # Create would round the tag
    output = optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', product_type='dem', vertical_srs='EPSG:5703', cog=cog,
                      tile_size=256, **({'algorithm': 'DEFLATE'} | given), **({} if tagged else {'nodata': nodata}))
    ds = gdal.Open(str(output))
    band = ds.GetRasterBand(1)
    assert [band.GetOverview(i).XSize for i in range(band.GetOverviewCount())] == [648, 324, 162]
    for level in [band] + [band.GetOverview(i) for i in range(3)]:
        pixels, hidden = level.ReadAsArray(), level.GetMaskBand().ReadAsArray() == 0
        assert hidden[0, 0] and not hidden[-1, -1] and np.all(pixels[hidden] == np.float32(nodata))
        assert 99 < pixels[~hidden].min() and pixels[~hidden].max() < 201


def test_the_overviews_show_the_corner_too(tmp_path):
    output = optimize(write_raster(tmp_path / 'in.tif', SIX_TILES, 'nodata'), tmp_path / 'out.tif')
    overview = shown_in(output, overview=0)
    assert overview[-1, -1] and not overview[0, 0]
