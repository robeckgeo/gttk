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
JPEG for an image of any number of bands.

A JPEG block holds at most four components, and only three of them can become YCbCr. A gray
image, or red, green, blue and near infrared, could not be written as a plain GeoTIFF, and an
image of five bands or more not at all.
"""

import numpy as np
import pytest
from osgeo import gdal

from gttk.tools.optimize_compression import optimize_compression
from gttk.utils.script_arguments import OptimizeArguments

pytestmark = pytest.mark.integration

SIZE = 300
COLORS = [gdal.GCI_RedBand, gdal.GCI_GreenBand, gdal.GCI_BlueBand, gdal.GCI_Undefined, gdal.GCI_Undefined]


def make_image(path, bands, nodata):
    """Smooth bands that all differ, and a corner without data."""
    y, x = np.mgrid[0:SIZE, 0:SIZE] / SIZE
    data = np.stack([120 + 60 * np.sin((i + 1) * x * 3) + 50 * np.cos((bands - i) * y * 2) for i in range(bands)])
    data = np.clip(data, 1, 255).astype(np.uint8)
    if nodata is not None:
        data[:, :70, :90] = nodata
    ds = gdal.GetDriverByName('GTiff').Create(str(path), SIZE, SIZE, bands, gdal.GDT_Byte, ['PHOTOMETRIC=MINISBLACK'])
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    ds.SetProjection('EPSG:32610')
    for i in range(bands):
        band = ds.GetRasterBand(i + 1)
        band.SetColorInterpretation(COLORS[i] if bands > 2 else gdal.GCI_GrayIndex if i == 0 else gdal.GCI_Undefined)
        if nodata is not None:
            band.SetNoDataValue(nodata)
        band.WriteArray(data[i])
    ds = None
    return data


def check_image(path, data, nodata, interleave):
    """The output shows the picture of the input, in the image itself and in each overview."""
    visible = np.ones((SIZE, SIZE), dtype=bool)
    if nodata is not None:
        visible[:70, :90] = False
    ds = gdal.Open(str(path))
    assert ds.RasterCount == len(data)
    structure = ds.GetMetadata('IMAGE_STRUCTURE')
    assert structure['COMPRESSION'] == ('YCbCr JPEG' if len(data) == 3 else 'JPEG')
    assert structure['INTERLEAVE'] == interleave
    assert ds.GetRasterBand(1).GetOverviewCount() == 2
    for level in (None, 0, 1):
        for i, expected in enumerate(data, start=1):
            band = ds.GetRasterBand(i) if level is None else ds.GetRasterBand(i).GetOverview(level)
            step = SIZE // band.XSize
            seen = band.GetMaskBand().ReadAsArray() > 0
            inner = np.ones_like(seen)              # the edge of the hidden corner may round either way
            inner[70 // step - 1:70 // step + 1, :90 // step + 1] = inner[:70 // step + 1, 90 // step - 1:90 // step + 1] = 0
            assert (seen == visible[::step, ::step])[inner > 0].all(), f'visible pixels of band {i}, level {level}'
            difference = np.abs(band.ReadAsArray().astype(float) - expected[::step, ::step])
            assert difference[seen & (inner > 0)].mean() < 4, f'pixels of band {i}, level {level}'
    ds = None


@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('nodata', [None, 0], ids=['full', 'hidden-corner'])
@pytest.mark.parametrize('bands', [1, 2, 3, 4, 5])
def test_an_image_of_any_number_of_bands(tmp_path, bands, nodata, cog):
    data = make_image(tmp_path / 'in.tif', bands, nodata)
    assert optimize_compression(OptimizeArguments(
        input_path=tmp_path / 'in.tif', output_path=tmp_path / 'out.tif', product_type='image', tile_size=128, cog=cog,
        report=False, open_report=False, write_pam_xml=False)) == 0
    # GDAL also says BAND where there is only one.
    check_image(tmp_path / 'out.tif', data, nodata, 'PIXEL' if 1 < bands < 5 else 'BAND')
