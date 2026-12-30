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
JXL for images that are not 8-bit.

A lossy JXL judges an error on a fixed scale: 0 to 1 for floating-point values, 0 to 65535 for
16-bit integers. At the default quality, Float32 values from 3 to 117 came back as 3 to 8, NaN
spoiled the pixels around it, and the run ended as a success.
"""

import numpy as np
import pytest
from osgeo import gdal

from gttk.tools.optimize_compression import optimize_compression
from gttk.utils.script_arguments import OptimizeArguments

pytestmark = pytest.mark.integration

SIZE = 300


def make_image(path, highest, data_type=gdal.GDT_Float32, bands=1):
    """Smooth bands from 0 to ``highest``; floating-point ones also have NaN, infinity and negative values."""
    y, x = np.mgrid[0:SIZE, 0:SIZE] / SIZE
    data = np.stack([(np.sin((i + 1) * x * 5) * np.cos(y * 4) + 1) / 2 * highest for i in range(bands)])
    data[:, 0, 0] = highest
    if data_type == gdal.GDT_Float32:
        data[:, 100:140, 50:90], data[:, 10, 10], data[:, 200:210, 200] = np.nan, np.inf, -9999.25
    data = data.astype(gdal.GetDataTypeName(data_type).lower() if data_type != gdal.GDT_Byte else np.uint8)
    ds = gdal.GetDriverByName('GTiff').Create(str(path), SIZE, SIZE, bands, data_type)
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    ds.SetProjection('EPSG:32610')
    ds.WriteArray(data if bands > 1 else data[0])
    ds = None
    return data


def check_every_value(path, data):
    """The output has the values of the input, and its overviews have no others."""
    ds = gdal.Open(str(path))
    assert ds.GetMetadataItem('COMPRESSION', 'IMAGE_STRUCTURE') == 'JXL'
    for i, expected in enumerate(data, start=1):
        band = ds.GetRasterBand(i)
        assert np.array_equal(band.ReadAsArray(), expected, equal_nan=True)
        assert band.GetOverviewCount() == 2
        for level in range(2):
            values = band.GetOverview(level).ReadAsArray()
            assert np.isin(values[~np.isnan(values)], expected).all()
    ds = None


def optimize(source, out, **given):
    return optimize_compression(OptimizeArguments(**{**dict(
        input_path=source, output_path=out, product_type='image', algorithm='JXL', tile_size=128,
        report=False, open_report=False, write_pam_xml=False), **given}))


@pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
@pytest.mark.parametrize('bands, given', [(1, {}), (3, {}), (1, {'quality': 100})], ids=['one band', 'three bands', 'quality 100'])
def test_floating_point_values_stay_as_they_are(tmp_path, bands, given, cog):
    data = make_image(tmp_path / 'in.tif', 117, bands=bands)
    assert optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', cog=cog, **given) == 0
    check_every_value(tmp_path / 'out.tif', data)


@pytest.mark.parametrize('quality', [75, 90, 99])
def test_a_quality_that_floating_point_values_cannot_take_is_refused(tmp_path, caplog, quality):
    make_image(tmp_path / 'in.tif', 117)
    assert optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', quality=quality) == 1
    message = next(record.getMessage() for record in caplog.records if record.levelname == 'ERROR')
    assert f'quality {quality}' in message and 'Float32' in message and '--quality 100' in message
    assert not (tmp_path / 'out.tif').exists()


@pytest.mark.parametrize('data_type, highest, given, warns', [
    (gdal.GDT_UInt16, 2047, {}, True), (gdal.GDT_UInt16, 10000, {'quality': 95}, True), (gdal.GDT_UInt16, 60000, {}, False),
    (gdal.GDT_UInt16, 2047, {'quality': 100}, False), (gdal.GDT_UInt16, 2047, {'algorithm': 'ZSTD'}, False), (gdal.GDT_Byte, 120, {}, False)],
    ids=['11 bits', 'chosen quality', '16 bits', 'lossless', 'another codec', '8-bit'])
def test_a_16_bit_image_that_leaves_most_of_its_range_unused(tmp_path, caplog, data_type, highest, given, warns):
    """Imagery of 11 or 12 bits is nearly black on the scale of 16, and JXL drops what one cannot see in black."""
    make_image(tmp_path / 'in.tif', highest, data_type, bands=3)
    assert optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', **given) == 0
    said = [record.getMessage() for record in caplog.records if record.levelname == 'WARNING' and 'JXL' in record.getMessage()]
    assert len(said) == warns
    if warns:
        assert f"only {highest} of 65535" in said[0] and f"quality {given.get('quality', 90)}" in said[0] and '--quality 100' in said[0]


def test_what_nodata_hides_does_not_count(tmp_path, caplog):
    """65535 marks the pixels without data; the image itself has 11 bits."""
    data = make_image(tmp_path / 'in.tif', 2047, gdal.GDT_UInt16)
    ds = gdal.Open(str(tmp_path / 'in.tif'), gdal.GA_Update)
    ds.GetRasterBand(1).SetNoDataValue(65535)
    data[0, 20:70] = 65535
    ds.GetRasterBand(1).WriteArray(data[0])
    ds = None
    assert optimize(tmp_path / 'in.tif', tmp_path / 'out.tif') == 0
    assert any('only 2047 of 65535' in record.getMessage() for record in caplog.records)
