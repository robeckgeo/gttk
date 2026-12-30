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
The ArcGIS optimize path, run for real on Linux through a fake OSGeo4W tree.

``optimize_compression_arc`` builds a sequence of GDAL commands and generated Python
scripts and has ``gdal_runner`` execute them under OSGeo4W's interpreter. It was 9%
covered: its orchestration ran only inside ArcGIS Pro, and the one test that reached its
entry point asserted substrings of its source. With the tree from
``tests/fixtures/fake_osgeo4w`` the whole route runs here -- gdalinfo, the NoData remap,
the rounding scripts, gdaladdo, the final translate -- with the real GDAL.
"""

import logging
import os
from pathlib import Path

import numpy as np
import pytest
from osgeo import gdal, osr

import gttk.tools.optimize_compression as in_process
import gttk.tools.optimize_compression_arc as oc
from gttk.utils.band_units import read_units
from gttk.utils.config_loader import config
from gttk.utils.script_arguments import OptimizeArguments
from tests.fixtures.fake_osgeo4w import build_fake_osgeo4w
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF
from tests.integration import test_band_unit, test_error_rasters, test_jpeg_bands, test_jxl_images
from tests.integration.test_error_rasters import levels, predictors
from tests.integration.test_raster_type import raster_types, write_mask

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(os.name == 'nt', reason='the fake OSGeo4W is POSIX-only; Windows has the real one')]


@pytest.fixture(scope='module')
def osgeo4w(tmp_path_factory):
    return build_fake_osgeo4w(tmp_path_factory.mktemp('OSGeo4W'))


@pytest.fixture
def configured(osgeo4w, monkeypatch):
    monkeypatch.setattr(config, 'get', lambda key, default=None: str(osgeo4w) if key == 'paths.osgeo4w' else default)
    return osgeo4w


def _dem(path: Path) -> Path:
    MockGeoTIFF(width=128, height=128, data_type=gdal.GDT_Float32, crs='EPSG:32610',
                nodata_value=-9999.0).save_to_file(path)
    return path


def _optimize(input_path: Path, output_path: Path, **overrides) -> int:
    kwargs = dict(input_path=input_path, output_path=output_path, product_type='dem',
                  vertical_srs='EPSG:5703', report=False, open_report=False, write_pam_xml=True)
    kwargs.update(overrides)
    return oc.optimize_compression(OptimizeArguments(**kwargs))


class TestDemThroughTheTree:

    def test_becomes_a_cog_with_a_compound_crs_and_statistics(self, configured, tmp_path):
        source, out = _dem(tmp_path / 'dem.tif'), tmp_path / 'dem_cog.tif'
        assert _optimize(source, out) == 0
        ds = gdal.Open(str(out))
        assert ds.GetMetadataItem('LAYOUT', 'IMAGE_STRUCTURE') == 'COG'
        assert ds.GetMetadataItem('COMPRESSION', 'IMAGE_STRUCTURE') == 'DEFLATE'
        srs = osr.SpatialReference(wkt=ds.GetProjection())
        assert srs.IsCompound(), ds.GetProjection()[:80]
        assert ds.GetRasterBand(1).GetOverviewCount() >= 1
        assert (tmp_path / 'dem_cog.tif.aux.xml').exists()

    def test_an_input_named_like_a_python_statement(self, configured, tmp_path):
        """Every generated script used to embed this name in its source."""
        source = _dem(tmp_path / 'x"; open("MARKER", "w").close() #.tif')
        out = tmp_path / 'out.tif'
        assert _optimize(source, out) == 0
        assert out.exists() and not (tmp_path / 'MARKER').exists()


class TestImageThroughTheTree:

    def test_an_rgba_image_gets_an_internal_mask(self, configured, tmp_path):
        """The alpha band goes through gdal_calc.py and the mask-attachment script."""
        source, out = tmp_path / 'rgba.tif', tmp_path / 'rgba_cog.tif'
        MockGeoTIFF(width=128, height=128, bands=4, data_type=gdal.GDT_Byte, crs='EPSG:32610').save_to_file(source)
        assert _optimize(source, out, product_type='image', vertical_srs=None) == 0
        ds = gdal.Open(str(out))
        assert ds.GetMetadataItem('LAYOUT', 'IMAGE_STRUCTURE') == 'COG'
        assert ds.GetRasterBand(1).GetMaskFlags() & gdal.GMF_PER_DATASET


    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('bands, nodata', [(1, None), (1, 0), (4, 0), (5, None), (5, 0)])
    def test_jpeg_for_any_number_of_bands(self, configured, tmp_path, bands, nodata, cog):
        data = test_jpeg_bands.make_image(tmp_path / 'in.tif', bands, nodata)
        assert _optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', product_type='image', vertical_srs=None, tile_size=128,
                         cog=cog, write_pam_xml=False) == 0
        test_jpeg_bands.check_image(tmp_path / 'out.tif', data, nodata, 'PIXEL' if bands == 4 else 'BAND')
        assert not list(tmp_path.glob('*.ovr')), 'overviews beside the file, which have no mask'

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    def test_jxl_keeps_floating_point_values(self, configured, tmp_path, cog):
        data = test_jxl_images.make_image(tmp_path / 'in.tif', 117)
        assert _optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', product_type='image', vertical_srs=None, algorithm='JXL',
                         tile_size=128, cog=cog, write_pam_xml=False) == 0
        test_jxl_images.check_every_value(tmp_path / 'out.tif', data)

    def test_jxl_warns_of_a_16_bit_image_that_uses_11(self, configured, tmp_path, messages):
        test_jxl_images.make_image(tmp_path / 'in.tif', 2047, gdal.GDT_UInt16)
        assert _optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', product_type='image', vertical_srs=None, algorithm='JXL',
                         write_pam_xml=False) == 0
        assert [text for text in messages('WARNING') if 'only 2047 of 65535' in text]


def _summary(path: Path) -> dict:
    """What a raster says about itself, with its values and those of its overviews."""
    ds = gdal.Open(str(path))
    band = ds.GetRasterBand(1)
    return {'projection': ds.GetProjection(), 'transform': ds.GetGeoTransform(), 'nodata': repr(band.GetNoDataValue()),
            'structure': ds.GetMetadata('IMAGE_STRUCTURE'), 'mask': band.GetMaskFlags(),
            'values': [level.tobytes() for level in levels(path)]}


class TestTheSameAsInProcess:
    """What ``gttk optimize`` makes of a file, ``optimize-arc`` makes of it too."""

    @pytest.mark.parametrize('product_type', ['dem', 'error', 'scientific', 'thematic', 'image'])
    def test_a_raster_without_a_crs(self, configured, tmp_path, messages, product_type):
        """It stopped with "Corrupt data"; GDAL's word for a CRS that is not there."""
        MockGeoTIFF(width=128, height=128, data_type=gdal.GDT_Byte if product_type in ('thematic', 'image') else gdal.GDT_Float32,
                    crs=None).save_to_file(tmp_path / 'in.tif')
        settings = dict(product_type=product_type, vertical_srs='EPSG:5703' if product_type == 'dem' else None, write_pam_xml=False)
        assert _optimize(tmp_path / 'in.tif', tmp_path / 'arc.tif', **settings) == 0
        assert in_process.optimize_compression(OptimizeArguments(
            input_path=tmp_path / 'in.tif', output_path=tmp_path / 'cli.tif', report=False, open_report=False, **settings)) == 0
        assert _summary(tmp_path / 'arc.tif') == _summary(tmp_path / 'cli.tif')
        # Each of the two runs says that it could not apply the vertical CRS.
        assert sum('EPSG:5703' in text and 'no CRS' in text for text in messages('WARNING')) == (2 if product_type == 'dem' else 0)

    @pytest.mark.parametrize('algorithm', ['LERC', 'LERC_ZSTD'])
    @pytest.mark.parametrize('source, given', [(np.nan, None), (np.nan, np.nan), (-9999.0, np.nan), (-np.inf, None)])
    def test_lerc_with_nan(self, configured, tmp_path, algorithm, source, given):
        """The file said -32767 while its pixels were NaN, so an application took them for heights."""
        data = np.random.default_rng(4).normal(500, 40, (1, 300, 300)).astype(np.float32)
        data[0, :90, :120] = source
        MockGeoTIFF(width=300, height=300, data_type=gdal.GDT_Float32, crs='EPSG:32610', nodata_value=source,
                    pixel_data=data).save_to_file(tmp_path / 'in.tif')
        settings = dict(product_type='dem', algorithm=algorithm, max_z_error=0.01, nodata=given, vertical_srs='EPSG:5703',
                        tile_size=128, write_pam_xml=False)
        assert _optimize(tmp_path / 'in.tif', tmp_path / 'arc.tif', **settings) == 0
        ds = gdal.Open(str(tmp_path / 'arc.tif'))
        band = ds.GetRasterBand(1)
        assert np.isnan(band.GetNoDataValue())
        assert np.array_equal(np.isnan(band.ReadAsArray()), data[0] == source if source == source else np.isnan(data[0]))
        assert np.nanmax(np.abs(band.ReadAsArray() - np.where(np.isfinite(data[0]) & (data[0] != source), data[0], np.nan))) <= 0.0101
        assert in_process.optimize_compression(OptimizeArguments(
            input_path=tmp_path / 'in.tif', output_path=tmp_path / 'cli.tif', report=False, open_report=False, **settings)) == 0
        assert _summary(tmp_path / 'arc.tif')['nodata'] == _summary(tmp_path / 'cli.tif')['nodata']

    @pytest.mark.parametrize('report', [True, False])
    def test_the_report_is_written_when_it_is_wanted(self, configured, tmp_path, report):
        assert _optimize(_dem(tmp_path / 'dem.tif'), tmp_path / 'out.tif', report=report, write_pam_xml=False) == 0
        assert [path.name for path in tmp_path.glob('*.html')] == (['out_comp.html'] if report else [])

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    def test_missing_tiles_fail_the_run(self, configured, tmp_path, cog):
        """LERC takes no 64-bit integers, and GDAL's tools do not always say so with their exit status."""
        MockGeoTIFF(width=128, height=128, data_type=gdal.GDT_Int64, crs='EPSG:32610').save_to_file(tmp_path / 'in.tif')
        with pytest.raises(RuntimeError):
            _optimize(tmp_path / 'in.tif', tmp_path / 'out.tif', product_type='scientific', vertical_srs=None, algorithm='LERC',
                      max_z_error=0.0, cog=cog, write_pam_xml=False)


class TestMaskThroughTheTree:

    def test_every_file_of_a_directory_keeps_its_own_raster_type(self, configured, tmp_path):
        """The walk hands one set of arguments from file to file, so nothing may stick to it."""
        (tmp_path / 'in').mkdir()
        expected = {'a.tif': 'Point', 'b.tif': 'Area', 'c.tif': 'Point'}
        for name, raster_type in expected.items():
            write_mask(tmp_path / 'in' / name, raster_type)
        for given, result in ((None, expected), ('area', dict.fromkeys(expected, 'Area'))):
            out = tmp_path / f'out_{given}'
            _optimize(tmp_path / 'in', out, product_type='thematic', vertical_srs=None, write_pam_xml=False,
                      raster_type=given)
            assert raster_types(out) == result


class TestProductHeaderThroughTheTree:
    """The ArcGIS path honours the same product-header rules as the in-process path."""

    def test_nodata_survives_rounding_and_the_software_tag_is_kept(self, configured, tmp_path):
        source, out = tmp_path / 'dem.tif', tmp_path / 'dem_cog.tif'
        data = np.full((1, 128, 128), 123.456, np.float32)
        data[0, :8, :] = np.nan
        MockGeoTIFF(width=128, height=128, data_type=gdal.GDT_Float32, crs='EPSG:32610',
                    nodata_value=np.nan, pixel_data=data).save_to_file(source)
        ds = gdal.Open(str(source), gdal.GA_Update)
        ds.SetMetadataItem('TIFFTAG_SOFTWARE', 'PRODUCER')
        ds = None
        assert _optimize(source, out, decimals=2, software_stamp=False, write_pam_xml=False) == 0
        ds = gdal.Open(str(out))
        band = ds.GetRasterBand(1)
        result = band.ReadAsArray()
        assert np.isnan(band.GetNoDataValue())
        assert np.all(np.isnan(result[:8, :]))
        assert np.all(result[8:, :] == np.float32(123.46))
        assert ds.GetMetadataItem('TIFFTAG_SOFTWARE') == 'PRODUCER'

    def test_an_explicit_record_is_embedded_readable_and_unchanged(self, configured, tmp_path):
        from gttk.utils.xml_formatter import canonical_xml
        record = tmp_path / 'record.xml'
        record.write_text('<record><id>SRC_N00E000_01.xml</id><a x="1"><b>t</b></a></record>', encoding='utf-8')
        source, out = _dem(tmp_path / 'dem.tif'), tmp_path / 'dem_cog.tif'
        assert _optimize(source, out, geo_metadata=record, write_pam_xml=False) == 0
        embedded = gdal.Open(str(out)).GetMetadataItem('GEO_METADATA')
        assert canonical_xml(embedded) == canonical_xml(record.read_text(encoding='utf-8'))
        assert '\n  <a x="1">\n    <b>t</b>' in embedded


def _error(path: Path, values, **given) -> Path:
    """A 340 x 300 raster, which gets one overview with tiles of 256."""
    values = np.asarray(values)
    return test_error_rasters.write_raster(path, np.resize(values, (300, 340)).astype(values.dtype), **given)


def _optimize_error(source: Path, out: Path, **overrides) -> int:
    given = dict(product_type='error', vertical_srs=None, write_pam_xml=False, tile_size=256) | overrides
    return _optimize(source, out, **given)


@pytest.fixture
def messages(caplog):
    caplog.set_level(logging.INFO, logger='gttk')
    return lambda level='WARNING': [record.getMessage() for record in caplog.records if record.levelname == level]


class TestUnitsThroughTheTree:
    """Every output of this path lost its units, the plain GeoTIFF too (tests/integration/test_band_unit.py)."""

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('of_the_input,given,expected', [
        (('m',), {}, {1: 'm'}), (('',), {'unit': 'm'}, {1: 'm'}), (('m',), {'unit': 'none'}, {}),
    ], ids=['kept', 'stated', 'removed'])
    def test_an_error_raster_states_its_unit(self, configured, tmp_path, of_the_input, given, expected, cog):
        source = test_band_unit.write_raster(tmp_path / 'in.tif', of_the_input)
        assert _optimize_error(source, tmp_path / 'out.tif', cog=cog, **given) == 0
        assert test_band_unit.units(tmp_path / 'out.tif') == expected

    def test_each_band_has_its_own(self, configured, tmp_path):
        source = test_band_unit.write_raster(tmp_path / 'in.tif', ('degree', 'percent'))
        assert _optimize_error(source, tmp_path / 'out.tif', product_type='scientific') == 0
        assert test_band_unit.units(tmp_path / 'out.tif') == {1: 'degree', 2: 'percent'}

    def test_a_record_and_a_unit_that_looks_like_code(self, configured, tmp_path):
        """One script writes both: the unit is a literal in it, the record comes from a file."""
        unit = 'm" ; import os #{x}'
        source = test_band_unit.write_raster(tmp_path / 'in.tif')
        (tmp_path / 'record.xml').write_text('<record><unit>\u00b5m</unit></record>', encoding='utf-8')
        assert _optimize_error(source, tmp_path / 'out.tif', unit=unit, geo_metadata=tmp_path / 'record.xml') == 0
        assert read_units(tmp_path / 'out.tif') == [unit]
        ds = gdal.Open(str(tmp_path / 'out.tif'))
        assert '<unit>\u00b5m</unit>' in ds.GetMetadataItem('GEO_METADATA')
        assert float(ds.GetRasterBand(1).GetMetadataItem('STATISTICS_MINIMUM')) == 1.0

    def test_feet_beside_a_frame_in_meters_stop_before_any_work(self, configured, tmp_path):
        source = test_band_unit.write_raster(tmp_path / 'in.tif', ('ft',))
        with pytest.raises(RuntimeError, match='--vertical-srs.*--unit'):
            _optimize(source, tmp_path / 'out.tif', write_pam_xml=False)
        assert not (tmp_path / 'out.tif').exists()

    def test_the_vertical_frame_of_the_input_names_the_unit_of_its_errors(self, configured, tmp_path):
        source = test_band_unit.write_raster(tmp_path / 'in.tif', crs='EPSG:32610+6360')
        assert _optimize_error(source, tmp_path / 'out.tif') == 0
        assert test_band_unit.units(tmp_path / 'out.tif') == {1: 'US survey foot'}

    def test_a_unit_that_does_not_arrive_fails_the_run(self, configured, tmp_path, monkeypatch):
        source = test_band_unit.write_raster(tmp_path / 'in.tif', ('m',))
        monkeypatch.setattr(oc, '_DESCRIBE_SCRIPT', oc._DESCRIBE_SCRIPT.replace('SetUnitType', 'GetMetadataItem'))
        with pytest.raises(RuntimeError, match='did not arrive'):
            _optimize_error(source, tmp_path / 'out.tif')


class TestErrorRastersThroughTheTree:
    """The rules of tests/integration/test_error_rasters.py, in the scripts for the other interpreter."""

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('given,predictor', [({}, 1), ({'decimals': 'none'}, 3)], ids=['rounded', 'full precision'])
    def test_overviews_hold_only_errors_of_the_raster(self, configured, tmp_path, given, predictor, cog):
        values = np.random.default_rng(1).uniform(0.3, 4, 300 * 340).astype(np.float32)
        source = _error(tmp_path / 'in.tif', values)
        assert _optimize_error(source, tmp_path / 'out.tif', cog=cog, **given) == 0
        raster, overview = levels(tmp_path / 'out.tif')
        expected = np.round(values.astype(np.float64), 1).astype(np.float32) if not given else values
        assert np.array_equal(raster.ravel(), expected)
        assert set(np.unique(overview)) <= set(np.unique(raster))
        assert predictors(tmp_path / 'out.tif') == {predictor}

    @pytest.mark.parametrize('given,floor,said', [
        ({}, 0.1, '--decimals 2'), ({'algorithm': 'LERC'}, 0.1, '--max-z-error'),
        ({'algorithm': 'LERC', 'max_z_error': 0.01}, 0.01, '--max-z-error'),
        ({'overview_resampling': 'AVERAGE'}, 0.1, '--decimals 2'),
    ], ids=['rounded', 'LERC', 'LERC 0.01', 'averaged overviews'])
    def test_no_error_becomes_none(self, configured, tmp_path, messages, given, floor, said):
        values = np.random.default_rng(2).choice([0, 0.004, 0.2, 0.3], 300 * 340, p=[0.6, 0.2, 0.1, 0.1])
        source = _error(tmp_path / 'in.tif', values.astype(np.float32))
        assert _optimize_error(source, tmp_path / 'out.tif', **given) == 0
        raster, overview = levels(tmp_path / 'out.tif')
        assert np.array_equal(raster.ravel() > 0, values > 0)
        # An average of four posts is 0 where all of them are, and at least one step elsewhere.
        assert overview.min() == 0 and overview[overview > 0].min() >= floor * (1 - 1e-6)
        message, = [text for text in messages() if 'raised to' in text]
        assert f'{int((values == 0.004).sum()):,} of {values.size:,}' in message and said in message

    @pytest.mark.parametrize('given', [{}, {'decimals': 'none'}, {'algorithm': 'LERC'}, {'algorithm': 'NONE'}],
                             ids=['rounded', 'full precision', 'LERC', 'uncompressed'])
    def test_a_negative_error_fails_the_run(self, configured, tmp_path, given):
        source = _error(tmp_path / 'in.tif', np.array([0.5] * 101999 + [-32767.1234567]), data_type=gdal.GDT_Float64)
        with pytest.raises(RuntimeError, match='Negative values: 1 of 102,000, the smallest -32767.1234567.*--nodata'):
            _optimize_error(source, tmp_path / 'out.tif', **given)
        assert not (tmp_path / 'out.tif').exists()

    def test_what_nodata_or_a_mask_hides_is_no_error(self, configured, tmp_path):
        values = np.array([0.5] * 339 + [-9999], np.float32)
        tagged, masked = _error(tmp_path / 'in.tif', values), _error(tmp_path / 'masked.tif', values)
        with gdal.config_option('GDAL_TIFF_INTERNAL_MASK', 'YES'), gdal.OpenEx(str(masked), gdal.OF_UPDATE) as ds:
            ds.CreateMaskBand(gdal.GMF_PER_DATASET)
            ds.GetRasterBand(1).GetMaskBand().WriteArray(np.where(ds.ReadAsArray() < 0, 0, 255).astype(np.uint8))
        for source, given in ((tagged, {'nodata': -9999}), (tagged, {'nodata': -9999, 'mask_nodata': True}), (masked, {})):
            assert _optimize_error(source, tmp_path / 'out.tif', **given) == 0
            with gdal.Open(str(tmp_path / 'out.tif')) as ds:
                hidden = ds.GetRasterBand(1).GetMaskBand().ReadAsArray() == 0
                assert hidden[:, 339].all() and hidden.sum() == 300

    def test_a_palette_is_not_blended(self, configured, tmp_path):
        table = gdal.ColorTable()
        for code in range(256):
            table.SetColorEntry(code, (code, 255 - code, 80, 255))
        codes = np.random.default_rng(3).choice(np.array([1, 90, 200], np.uint8), 300 * 340)
        source = _error(tmp_path / 'in.tif', codes, data_type=gdal.GDT_Byte, unit='decimetre', palette=table)
        for product_type in ('error', 'scientific'):
            assert _optimize_error(source, tmp_path / 'out.tif', product_type=product_type) == 0
            raster, overview = levels(tmp_path / 'out.tif')
            assert np.array_equal(raster.ravel(), codes) and set(np.unique(overview)) <= {1, 90, 200}
            with gdal.Open(str(tmp_path / 'out.tif')) as ds:
                assert ds.GetRasterBand(1).GetColorTable().GetColorEntry(90) == (90, 165, 80, 255)
        with pytest.raises(RuntimeError, match='NEAREST or MODE'):
            _optimize_error(source, tmp_path / 'out.tif', overview_resampling='BILINEAR')


class TestADirectoryThroughTheTree:

    def test_a_failed_file_is_named_and_the_others_are_finished(self, configured, tmp_path, messages):
        (tmp_path / 'in').mkdir()
        for name, last in (('a.tif', 0.5), ('b.tif', -5), ('c.tif', 0.5)):
            _error(tmp_path / 'in' / name, np.array([0.5] * 101999 + [last], np.float32))
        assert _optimize_error(tmp_path / 'in', tmp_path / 'out') == 1
        assert sorted(path.name for path in (tmp_path / 'out').glob('*.tif')) == ['a.tif', 'c.tif']
        assert any('1 of 3 files failed: b.tif' in text for text in messages('ERROR'))

    def test_what_one_file_decides_does_not_reach_the_next(self, configured, tmp_path):
        (tmp_path / 'in').mkdir()
        test_band_unit.write_raster(tmp_path / 'in' / 'a.tif', ('m',), data_type=gdal.GDT_Int16)
        test_band_unit.write_raster(tmp_path / 'in' / 'b.tif', ('K',))
        test_band_unit.write_raster(tmp_path / 'in' / 'c.tif')
        assert _optimize_error(tmp_path / 'in', tmp_path / 'out', product_type='scientific') == 0
        assert [test_band_unit.units(tmp_path / 'out' / name) for name in ('a.tif', 'b.tif', 'c.tif')] == [
            {1: 'm'}, {1: 'K'}, {}]
        assert [predictors(tmp_path / 'out' / name) for name in ('a.tif', 'b.tif', 'c.tif')] == [{2}, {3}, {3}]
