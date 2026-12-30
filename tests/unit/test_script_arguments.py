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
The guards on `gttk optimize`'s arguments hold on the paths that reach them, and fail
loudly rather than quietly.

Two things were wrong. Nothing stopped `-o` from naming the input file, or the input
directory, so `gttk optimize` overwrote its input in place -- it exited 0 and the data
survived only because the pipeline stages through /vsimem/. And the single-band check for
DEM, error and thematic products caught its own ValueError and re-raised it only if the
message contained the words "Multi-band rasters", swallowed every other failure of
gdal.Open without a word, and leaked the dataset handle on the path that raised.
"""

import gc
import logging
import weakref

import pytest
from osgeo import gdal

import gttk.utils.optimize_constants as oc
import gttk.utils.script_arguments as sa
from gttk.utils.exceptions import ProcessingStepFailedError
from gttk.utils.script_arguments import OptimizeArguments, settle_for_input
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF

pytestmark = pytest.mark.unit


@pytest.fixture
def dem(tmp_path):
    path = tmp_path / 'dem.tif'
    MockGeoTIFF(width=16, height=16, data_type=gdal.GDT_Float32, crs='EPSG:32610').save_to_file(path)
    return path


def _args(**kwargs):
    kwargs.setdefault('product_type', 'dem')
    kwargs.setdefault('vertical_srs', 'EPSG:5703')
    return OptimizeArguments(**kwargs)


class TestInPlaceIsRefused:

    def test_the_input_file_as_output(self, dem):
        with pytest.raises(ValueError, match='in place'):
            _args(input_path=dem, output_path=dem)

    def test_the_input_file_by_another_spelling(self, dem):
        with pytest.raises(ValueError, match='in place'):
            _args(input_path=dem, output_path=dem.parent / '.' / dem.name)

    def test_the_input_directory_as_output_directory(self, dem):
        with pytest.raises(ValueError, match='in place'):
            _args(input_path=dem.parent, output_path=dem.parent)

    def test_a_different_output_is_fine(self, dem, tmp_path):
        args = _args(input_path=dem, output_path=tmp_path / 'out.tif')
        assert args.output_path == tmp_path / 'out.tif'


class TestSingleBandGuard:

    def test_a_multiband_raster_is_refused_for_a_dem(self, tmp_path):
        rgb = tmp_path / 'rgb.tif'
        MockGeoTIFF(width=16, height=16, bands=3, data_type=gdal.GDT_Byte, crs='EPSG:32610').save_to_file(rgb)
        with pytest.raises(ValueError, match='3 bands'):
            _args(input_path=rgb, output_path=tmp_path / 'out.tif')

    def test_a_value_error_propagates_whatever_it_says(self, dem, tmp_path, monkeypatch):
        """The guard used to re-raise only when the text said 'Multi-band rasters'."""
        class Spy:
            @property
            def RasterCount(self):
                raise ValueError('not the expected wording')
        monkeypatch.setattr(sa.gdal, 'Open', lambda *a, **k: Spy())
        with pytest.raises(ValueError, match='not the expected wording'):
            _args(input_path=dem, output_path=tmp_path / 'out.tif')

    def test_an_unreadable_input_is_reported_not_swallowed(self, tmp_path, caplog):
        junk = tmp_path / 'junk.tif'
        junk.write_bytes(b'not a raster')
        with caplog.at_level(logging.WARNING):
            _args(input_path=junk, output_path=tmp_path / 'out.tif')
        assert 'band count' in caplog.text

    def test_the_dataset_is_released_on_the_raising_path(self, dem, tmp_path, monkeypatch):
        released = []

        class Spy:
            RasterCount = 3

        spy = Spy()
        weakref.finalize(spy, released.append, True)
        monkeypatch.setattr(sa.gdal, 'Open', lambda *a, **k: spy)
        with pytest.raises(ValueError):
            _args(input_path=dem, output_path=tmp_path / 'out.tif')
        del spy
        gc.collect()
        assert released == [True]


class TestSettleForInput:
    """Defaults that depend on the raster, settled once it is open -- the same way for both optimize paths."""

    @staticmethod
    def settle(product_type, data_type='Float32', area_or_point=None, paletted=False, **given):
        args = _args(product_type=product_type, **given)
        return args, settle_for_input(args, data_type, area_or_point, paletted)

    @pytest.mark.parametrize('given,data_type,expected', [
        ({}, 'Float32', (1, 1)), ({'decimals': 'none'}, 'Float32', (3, 3)), ({'decimals': 'none'}, 'Byte', (1, 1)),
        ({'predictor': 2}, 'Float32', (2, 2)), ({'predictor': 2, 'decimals': 'none'}, 'Float32', (2, 2)),
        ({'overview_predictor': 2}, 'Float32', (1, 2)), ({'overview_predictor': 1, 'decimals': 'none'}, 'Float32', (3, 1)),
        ({'algorithm': 'LERC'}, 'Float32', (None, None)),
    ])
    def test_the_predictor_of_an_error_raster(self, given, data_type, expected):
        args, _ = self.settle('error', data_type, **given)
        assert (args.predictor, args.overview_predictor) == expected

    def test_a_predictor_the_data_cannot_take_is_clamped_and_noted(self, caplog):
        args, notes = self.settle('scientific', 'Int16')
        assert (args.predictor, args.overview_predictor) == (2, 2)
        assert notes == dict.fromkeys(('predictor', 'overview_predictor'), 'clamped for Int16 data')
        assert [record.levelname for record in caplog.records] == ['WARNING']

    @pytest.mark.parametrize('data_type,given,expected', [
        ('Float32', {}, 100), ('Float16', {}, 100), ('Float32', {'quality': 100}, 100), ('Byte', {}, 90), ('UInt16', {}, 90),
        ('Byte', {'quality': 75}, 75), ('Float32', {'algorithm': 'ZSTD'}, None), ('Float32', {'algorithm': 'JPEG'}, 90),
    ])
    def test_the_quality_of_an_image(self, data_type, given, expected):
        """A lossy JXL cuts off floating-point values far above 1, so nobody gets one without asking."""
        args, notes = self.settle('image', data_type, **{'algorithm': 'JXL', **given})
        assert args.quality == expected
        assert notes == ({'quality': f'lossless, for {data_type} data'} if expected == 100 and not given else {})

    def test_a_quality_that_the_data_cannot_take_is_refused(self):
        with pytest.raises(ProcessingStepFailedError, match='quality 95.*Float32.*--quality 100'):
            self.settle('image', 'Float32', algorithm='JXL', quality=95)

    @pytest.mark.parametrize('product_type,given,expected', [
        ('thematic', None, 'Point'), ('thematic', 'area', 'Area'), ('image', None, 'Area'), ('error', None, 'Point'),
    ])
    def test_the_raster_type(self, product_type, given, expected):
        assert self.settle(product_type, area_or_point='Point', raster_type=given)[0].raster_type == expected

    @pytest.mark.parametrize('product_type', ['dem', 'error', 'image', 'scientific', 'thematic'])
    def test_a_palette_never_gets_a_kernel_that_blends_by_default(self, product_type):
        args, notes = self.settle(product_type, 'Byte', paletted=True)
        assert args.overview_resampling == 'NEAREST'
        assert ('palette' in notes.get('overview_resampling', '')) == (product_type in ('dem', 'scientific'))

    @pytest.mark.parametrize('kernel', sorted(oc.INTERPOLATING_RESAMPLING))
    def test_a_chosen_kernel_that_blends_is_refused(self, kernel):
        with pytest.raises(ProcessingStepFailedError, match=f'{kernel}.*palette.*NEAREST or MODE'):
            self.settle('scientific', 'Byte', paletted=True, overview_resampling=kernel)
        self.settle('scientific', 'Byte', paletted=True, overview_resampling=kernel, overviews=False)
        assert self.settle('scientific', 'Byte', overview_resampling=kernel)[0].overview_resampling == kernel

    @pytest.mark.parametrize('kernel', ['NEAREST', 'MODE'])
    def test_a_chosen_kernel_that_picks_a_value_stands(self, kernel):
        args, notes = self.settle('dem', 'Byte', paletted=True, overview_resampling=kernel)
        assert args.overview_resampling == kernel and notes == {}
