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

import os
from pathlib import Path

import pytest
from osgeo import gdal, osr

import gttk.tools.optimize_compression_arc as oc
from gttk.utils.config_loader import config
from gttk.utils.script_arguments import OptimizeArguments
from tests.fixtures.fake_osgeo4w import build_fake_osgeo4w
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF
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
        import numpy as np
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
