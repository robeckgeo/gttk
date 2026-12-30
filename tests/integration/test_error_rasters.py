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
An error raster states the errors it was given: none invented, none lost.

Each post holds the standard deviation of the height there. A blended overview shows errors
no post has, zero means "no error", and a negative value is a NoData value that lost its tag.
"""

import re

import numpy as np
import pytest
import tifffile
from osgeo import gdal, osr

import gttk.tools.optimize_compression as ocmp
from gttk.utils.script_arguments import OptimizeArguments

pytestmark = pytest.mark.integration

ROWS, COLUMNS = 1100, 1300                          # two overviews with tiles of 512
PREDICTOR = 317
CODES = gdal.GDT_Byte


def write_raster(path, values, data_type=gdal.GDT_Float32, nodata=None, unit='m', palette=None):
    rows, columns = values.shape
    ds = gdal.GetDriverByName('GTiff').Create(str(path), columns, rows, 1, data_type)
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32610)
    ds.SetSpatialRef(srs)
    band = ds.GetRasterBand(1)
    if palette is not None:
        band.SetColorTable(palette)
    band.WriteArray(values)
    band.SetUnitType(unit)
    if nodata is not None:
        band.SetNoDataValue(nodata)
    ds = None
    return path


def optimize(source, output, product_type='error', **overrides):
    options = dict(report=False, write_pam_xml=False, arc_mode=True) | overrides
    return ocmp.optimize_compression(OptimizeArguments(
        input_path=source, output_path=output, product_type=product_type, **options))


def levels(path):
    """The raster and its overviews, largest first."""
    ds = gdal.Open(str(path))
    band = ds.GetRasterBand(1)
    return [band.ReadAsArray()] + [band.GetOverview(i).ReadAsArray() for i in range(band.GetOverviewCount())]


def predictors(path):
    """Tag 317 of the raster and of its overviews; a file without the tag has no predictor."""
    with tifffile.TiffFile(path) as tif:
        return {int(page.tags[PREDICTOR].value) if PREDICTOR in page.tags else 1 for page in tif.pages}


def warnings_in(caplog):
    return [record.getMessage() for record in caplog.records if record.levelname == 'WARNING']


@pytest.fixture
def filled_ground():
    """Measured ground with errors around 0.5 m, and patches filled from a source with 4 m."""
    values = np.random.default_rng(5).integers(3, 8, (ROWS, COLUMNS)) / 10
    values[200:500, 300:701] = values[801:1003, 41:640] = 4.0
    return values.astype(np.float32)


@pytest.fixture
def centimeters():
    """Errors of 3 to 9 cm, a third of which round to 0 at one decimal, and a corner without any."""
    values = np.random.default_rng(6).uniform(0.03, 0.09, (ROWS, COLUMNS))
    values[:200, :200] = 0
    return values.astype(np.float32)


@pytest.fixture
def one_byte():
    """The error of each post as one byte with a palette, in steps of 0.1 m; 255 is no data."""
    table = gdal.ColorTable()
    for code in range(256):
        table.SetColorEntry(code, (min(255, 4 * code), 255 - code, 80, 255))
    values = np.random.default_rng(8).choice(np.array([1, 4, 90, 200], np.uint8), (ROWS, COLUMNS))
    values[600:, 900:] = 255
    return dict(values=values, data_type=CODES, nodata=255, unit='decimetre', palette=table)


class TestOverviews:

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('given', [{}, {'decimals': 'none'}, {'algorithm': 'LERC', 'max_z_error': 0}],
                             ids=['rounded', 'full precision', 'LERC'])
    def test_they_hold_only_errors_of_the_raster(self, tmp_path, filled_ground, given, cog):
        source = write_raster(tmp_path / 'in.tif', filled_ground)
        assert optimize(source, tmp_path / 'out.tif', cog=cog, **given) == 0
        raster, *overviews = levels(tmp_path / 'out.tif')
        assert len(overviews) >= 2
        for overview in overviews:
            assert set(np.unique(overview)) <= set(np.unique(raster))

    def test_another_kernel_is_a_choice(self, tmp_path, filled_ground):
        source = write_raster(tmp_path / 'in.tif', filled_ground)
        assert optimize(source, tmp_path / 'out.tif', overview_resampling='RMS') == 0
        raster, first, *_ = levels(tmp_path / 'out.tif')
        assert set(np.unique(first)) - set(np.unique(raster))


class TestPredictor:

    @pytest.mark.parametrize('given,expected', [
        ({}, 1), ({'decimals': 2}, 1), ({'decimals': 'none'}, 3),
        ({'predictor': 2}, 2), ({'decimals': 'none', 'predictor': 2}, 2),
        ({'algorithm': 'ZSTD'}, 1), ({'algorithm': 'LZW', 'decimals': 'none'}, 3),
    ])
    def test_it_follows_the_rounding(self, tmp_path, filled_ground, given, expected):
        assert optimize(write_raster(tmp_path / 'in.tif', filled_ground), tmp_path / 'out.tif', **given) == 0
        assert predictors(tmp_path / 'out.tif') == {expected}

    @pytest.mark.parametrize('decimals', [None, 'none'])
    def test_integers_need_none(self, tmp_path, one_byte, decimals):
        assert optimize(write_raster(tmp_path / 'in.tif', **one_byte), tmp_path / 'out.tif', decimals=decimals) == 0
        assert predictors(tmp_path / 'out.tif') == {1}

    def test_a_directory_settles_it_file_by_file(self, tmp_path, filled_ground, one_byte):
        (tmp_path / 'in').mkdir()
        write_raster(tmp_path / 'in' / 'a.tif', filled_ground)
        write_raster(tmp_path / 'in' / 'b.tif', **one_byte)
        write_raster(tmp_path / 'in' / 'c.tif', filled_ground)
        assert optimize(tmp_path / 'in', tmp_path / 'out', decimals='none') == 0
        assert [predictors(tmp_path / 'out' / name) for name in ('a.tif', 'b.tif', 'c.tif')] == [{3}, {1}, {3}]

    @pytest.mark.parametrize('product_type,given,expected', [
        ('dem', {'vertical_srs': 'EPSG:5703'}, 2), ('scientific', {}, 3),
    ])
    def test_other_products_keep_theirs(self, tmp_path, filled_ground, product_type, given, expected):
        source = write_raster(tmp_path / 'in.tif', filled_ground)
        assert optimize(source, tmp_path / 'out.tif', product_type, **given) == 0
        assert predictors(tmp_path / 'out.tif') == {expected}
        raster, first, *_ = levels(tmp_path / 'out.tif')
        assert set(np.unique(first)) - set(np.unique(raster)), 'BILINEAR blends'


class TestSmallErrors:

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    def test_rounding_turns_none_into_no_error(self, tmp_path, centimeters, caplog, cog):
        assert optimize(write_raster(tmp_path / 'in.tif', centimeters), tmp_path / 'out.tif', cog=cog) == 0
        raster, *overviews = levels(tmp_path / 'out.tif')
        assert np.array_equal(raster > 0, centimeters > 0)
        assert set(np.unique(raster)) == {np.float32(0), np.float32(0.1)}
        assert all(set(np.unique(overview)) <= set(np.unique(raster)) for overview in overviews)

        lifted = int(((centimeters > 0) & (np.round(centimeters, 1) == 0)).sum())
        message, = [text for text in warnings_in(caplog) if 'to 0.1' in text]
        assert f'{lifted:,}' in message and '--decimals 2' in message
        assert f'{lifted / centimeters.size:.1%}' in message

    def test_a_blending_kernel_cannot_do_it_either(self, tmp_path):
        """The average of one error of 0.1 m and three posts without any is 0.03 m."""
        values = np.zeros((ROWS, COLUMNS), np.float32)
        values[::2, ::2] = 0.1
        source = write_raster(tmp_path / 'in.tif', values)
        assert optimize(source, tmp_path / 'out.tif', overview_resampling='AVERAGE') == 0
        assert all((overview > 0).all() for overview in levels(tmp_path / 'out.tif')[1:])

    def test_two_decimals_need_no_lift(self, tmp_path, centimeters, caplog):
        assert optimize(write_raster(tmp_path / 'in.tif', centimeters), tmp_path / 'out.tif', decimals=2) == 0
        assert np.abs(levels(tmp_path / 'out.tif')[0] - centimeters).max() <= 0.0051
        assert not [text for text in warnings_in(caplog) if 'raised' in text]

    @pytest.mark.parametrize('tolerance', [None, 0.1, 0.05, 0.01])
    def test_lerc_turns_none_into_no_error(self, tmp_path, centimeters, caplog, tolerance):
        """LERC writes a block that spans less than its tolerance as the least of its values. And 0.01
        as Float32 lies below the tolerance of 0.01, so it still came out as 0 beside a real 0."""
        centimeters[300:, :] /= 10
        centimeters[::7, ::5] = 0
        source = write_raster(tmp_path / 'in.tif', centimeters)
        assert optimize(source, tmp_path / 'out.tif', algorithm='LERC', max_z_error=tolerance) == 0
        raster, *overviews = levels(tmp_path / 'out.tif')
        assert np.array_equal(raster > 0, centimeters > 0)
        floor = tolerance or 0.1
        assert np.abs(raster - np.maximum(centimeters, np.where(centimeters > 0, floor, 0))).max() <= floor * 1.001
        assert all(overview[overview > 0].min() >= floor * 0.999 for overview in overviews)

        lifted = int(((centimeters > 0) & (centimeters < floor * (1 - 1e-6))).sum())
        message, = [text for text in warnings_in(caplog) if 'raised' in text]
        assert f'{lifted:,}' in message and '--max-z-error' in message

    def test_lossless_lerc_changes_nothing(self, tmp_path, centimeters, caplog):
        source = write_raster(tmp_path / 'in.tif', centimeters)
        assert optimize(source, tmp_path / 'out.tif', algorithm='LERC', max_z_error=0) == 0
        assert np.array_equal(levels(tmp_path / 'out.tif')[0], centimeters)
        assert not [text for text in warnings_in(caplog) if 'raised' in text]

    @pytest.mark.parametrize('product_type,given', [('dem', {'vertical_srs': 'EPSG:5703'}), ('scientific', {})])
    def test_only_an_error_raster_is_lifted(self, tmp_path, centimeters, product_type, given):
        """A height of 4 cm may round to 0, and a slope too."""
        source = write_raster(tmp_path / 'in.tif', centimeters)
        assert optimize(source, tmp_path / 'out.tif', product_type, decimals=1, **given) == 0
        assert np.array_equal(levels(tmp_path / 'out.tif')[0], np.round(centimeters, 1))


class TestNegativeValues:

    @pytest.mark.parametrize('given', [{}, {'decimals': 'none'}, {'algorithm': 'LERC'}, {'algorithm': 'NONE'}],
                             ids=lambda given: ' '.join(map(str, given.values())) or 'default')
    def test_one_fails_the_run(self, tmp_path, filled_ground, caplog, given):
        filled_ground[1050, 1234] = -9999
        source = write_raster(tmp_path / 'in.tif', filled_ground)
        assert optimize(source, tmp_path / 'out.tif', **given) == 1
        assert not (tmp_path / 'out.tif').exists()
        message = next(record.getMessage() for record in caplog.records if record.levelname == 'ERROR')
        assert re.search(r'\b1 of 1,430,000\b', message) and '-9999' in message
        assert '--nodata' in message and '-t scientific' in message

    def test_integers_count_too(self, tmp_path):
        values = np.full((ROWS, COLUMNS), 5, np.int16)
        values[0, :3] = -32767
        source = write_raster(tmp_path / 'in.tif', values, data_type=gdal.GDT_Int16)
        assert optimize(source, tmp_path / 'out.tif') == 1
        assert optimize(source, tmp_path / 'out.tif', nodata=-32767) == 0

    @pytest.mark.parametrize('nodata', [-9999, -32767.1234])
    def test_the_nodata_option_cures_it(self, tmp_path, filled_ground, nodata):
        """And its posts keep their bits, although the input did not tag them."""
        filled_ground[:90, :80] = nodata
        source = write_raster(tmp_path / 'in.tif', filled_ground)
        assert optimize(source, tmp_path / 'out.tif', nodata=nodata) == 0
        with gdal.config_option('GDAL_PAM_ENABLED', 'NO'):
            ds = gdal.Open(str(tmp_path / 'out.tif'))
            stated = float(ds.GetRasterBand(1).GetMetadataItem('STATISTICS_MEAN'))
        valid = np.ones_like(filled_ground, bool)
        valid[:90, :80] = False
        assert stated == pytest.approx(filled_ground[valid].astype(float).mean(), abs=1e-6)
        raster, *overviews = levels(tmp_path / 'out.tif')
        assert np.all(raster[~valid] == np.float32(nodata)) and np.all(raster[valid] > 0)
        assert all(set(np.unique(overview)) <= set(np.unique(raster)) for overview in overviews)

    def test_tagged_nodata_and_masked_posts_do_not_count(self, tmp_path, filled_ground):
        filled_ground[:90, :80] = -9999
        source = write_raster(tmp_path / 'in.tif', filled_ground, nodata=-9999)
        assert optimize(source, tmp_path / 'tagged.tif') == 0
        assert optimize(source, tmp_path / 'masked.tif', mask_nodata=True) == 0
        assert optimize(source, tmp_path / 'other.tif', nodata=-32767) == 0

    def test_a_scientific_raster_may_have_them(self, tmp_path, filled_ground):
        filled_ground[0, 0] = -0.5
        assert optimize(write_raster(tmp_path / 'in.tif', filled_ground), tmp_path / 'out.tif', 'scientific') == 0


class TestOptionsThatDoNotApply:

    @pytest.mark.parametrize('product_type,count', [('error', 1), ('scientific', 1), ('dem', 0)])
    def test_a_vertical_srs_that_is_ignored_gets_a_warning(self, tmp_path, filled_ground, caplog, product_type, count):
        source = write_raster(tmp_path / 'in.tif', filled_ground)
        assert optimize(source, tmp_path / 'out.tif', product_type, vertical_srs='EPSG:5703') == 0
        assert sum('--vertical-srs' in text and 'ignored' in text for text in warnings_in(caplog)) == count


class TestOneByteWithAPalette:

    def test_it_comes_through_whole(self, tmp_path, one_byte):
        source = write_raster(tmp_path / 'in.tif', **one_byte)
        assert optimize(source, tmp_path / 'out.tif') == 0
        raster, *overviews = levels(tmp_path / 'out.tif')
        assert np.array_equal(raster, one_byte['values'])
        ds, before = gdal.Open(str(tmp_path / 'out.tif')), gdal.Open(str(source))
        band = ds.GetRasterBand(1)
        palettes = [[dataset.GetRasterBand(1).GetColorTable().GetColorEntry(code) for code in range(256)]
                    for dataset in (ds, before)]
        assert palettes[0] == palettes[1] and palettes[0][90] == one_byte['palette'].GetColorEntry(90)
        assert (band.GetUnitType(), band.GetNoDataValue(), band.GetScale(), band.GetOffset()) == ('decimetre', 255, None, None)
        for level, overview in enumerate(overviews, start=1):
            beneath = raster
            for _ in range(level):
                beneath = np.pad(beneath, [(0, n % 2) for n in beneath.shape[:2]] + [(0, 0)] * (beneath.ndim - 2), 'edge')
                beneath = np.stack([beneath[i::2, j::2] for i in (0, 1) for j in (0, 1)], -1)
                beneath = beneath.reshape(*beneath.shape[:2], -1)
            assert overview.shape == beneath.shape[:2]
            assert (beneath == overview[..., None]).any(axis=-1).all()

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('product_type,given', [('dem', {'vertical_srs': 'EPSG:5703', 'unit': 'm'}), ('scientific', {})])
    def test_no_product_type_blends_it_by_default(self, tmp_path, one_byte, caplog, product_type, given, cog):
        source = write_raster(tmp_path / 'in.tif', **one_byte)
        with caplog.at_level('INFO'):
            assert optimize(source, tmp_path / 'out.tif', product_type, cog=cog, **given) == 0
        assert all(set(np.unique(overview)) <= {1, 4, 90, 200, 255} for overview in levels(tmp_path / 'out.tif'))
        settings = [line for line in caplog.text.splitlines() if line.split()[:1] == ['--overview-resampling']]
        assert [line.split()[1] for line in settings] == ['NEAREST'] and 'palette' in settings[0]

    @pytest.mark.parametrize('kernel', ['BILINEAR', 'RMS'])
    @pytest.mark.parametrize('product_type', ['error', 'scientific', 'image'])
    def test_a_kernel_that_blends_is_refused(self, tmp_path, one_byte, caplog, product_type, kernel):
        source = write_raster(tmp_path / 'in.tif', **one_byte)
        given = {'algorithm': 'DEFLATE'} if product_type == 'image' else {}
        assert optimize(source, tmp_path / 'out.tif', product_type, overview_resampling=kernel, **given) == 1
        assert not (tmp_path / 'out.tif').exists()
        assert kernel in caplog.text and 'palette' in caplog.text and 'NEAREST or MODE' in caplog.text

    def test_a_class_map_refuses_it_before_the_file_is_open(self):
        with pytest.raises(ValueError, match='palette'):
            OptimizeArguments(product_type='thematic', overview_resampling='BILINEAR')

    def test_without_overviews_there_is_nothing_to_blend(self, tmp_path, one_byte):
        source = write_raster(tmp_path / 'in.tif', **one_byte)
        assert optimize(source, tmp_path / 'out.tif', overviews=False, overview_resampling='BILINEAR') == 0
        assert len(levels(tmp_path / 'out.tif')) == 1
