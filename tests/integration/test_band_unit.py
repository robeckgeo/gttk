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
The unit of the values survives ``gttk optimize``.

``gdal_translate -stats`` drops the unit of every band, and the last step of ``optimize`` is
one. So no COG said what its numbers were. The vertical frame of an elevation model hid it:
where a band has no item of its own, GDAL answers with the unit of the frame. These tests
therefore read the items in the file, not GDAL's answer.
"""

import numpy as np
import pytest
import tifffile
from osgeo import gdal, osr

import gttk.tools.optimize_compression as ocmp
import gttk.tools.test_compression as benchmark
from gttk.utils.script_arguments import OptimizeArguments
from gttk.utils.xml_safety import parse_untrusted

pytestmark = pytest.mark.integration

ROWS, COLUMNS = 300, 340
GDAL_METADATA, TILE_OFFSETS = 42112, 324
BYTES = ('image', 'thematic')


def write_raster(path, units=('',), crs='EPSG:32610', data_type=gdal.GDT_Float32, masked=False):
    """One band per unit, with values from 1.0 to 8.9 in steps of 0.1 (10 to 89 for integers)."""
    ds = gdal.GetDriverByName('GTiff').Create(str(path), COLUMNS, ROWS, len(units), data_type)
    ds.SetGeoTransform((0.5, 0.001, 0, 0.5, 0, -0.001) if '4326' in crs else (500000, 1, 0, 4000000, 0, -1))
    srs = osr.SpatialReference()
    srs.SetFromUserInput(crs)
    ds.SetSpatialRef(srs)
    values = np.random.default_rng(7).integers(10, 90, (len(units), ROWS, COLUMNS))
    for index, unit in enumerate(units, start=1):
        band = ds.GetRasterBand(index)
        band.WriteArray(values[index - 1] / (10 if data_type == gdal.GDT_Float32 else 1))
        band.SetUnitType(unit)
    if masked:
        with gdal.config_option('GDAL_TIFF_INTERNAL_MASK', 'YES'):
            ds.CreateMaskBand(gdal.GMF_PER_DATASET)
            shown = np.full((ROWS, COLUMNS), 255, np.uint8)
            shown[:100, :100] = 0
            ds.GetRasterBand(1).GetMaskBand().WriteArray(shown)
    ds = None
    return path


def optimize(source, output, product_type, **overrides):
    options = dict(report=False, write_pam_xml=False, arc_mode=True) | overrides
    return ocmp.optimize_compression(OptimizeArguments(
        input_path=source, output_path=output, product_type=product_type, **options))


def items(path):
    """The items of the GDAL_METADATA tag as (name, sample, role) -> text."""
    with tifffile.TiffFile(path) as tif:
        tag = tif.pages[0].tags.get(GDAL_METADATA)
        found = parse_untrusted(tag.value) if tag else []
    return {(item.get('name'), item.get('sample'), item.get('role')): item.text for item in found}


def units(path):
    """What the file itself states, by the number of the band."""
    return {int(sample) + 1: text for (_, sample, role), text in items(path).items() if role == 'unittype'}


def translate_as_0_13_0(output_path, source_path, band_units, translate_options, creation_options, callback=None):
    """The last step as it was: one call, which drops the units."""
    return gdal.Translate(str(output_path), str(source_path), options=gdal.TranslateOptions(
        **translate_options, format='COG', stats=True, creationOptions=creation_options, callback=callback))


class TestTheInputsUnit:

    @pytest.mark.parametrize('masked', [False, True], ids=['plain', 'masked'])
    @pytest.mark.parametrize('product_type', ['dem', 'error', 'image', 'scientific', 'thematic'])
    def test_a_cog_keeps_it(self, tmp_path, product_type, masked):
        source = write_raster(tmp_path / 'in.tif', ['m'], masked=masked,
                              data_type=gdal.GDT_Byte if product_type in BYTES else gdal.GDT_Float32)
        frame = {'vertical_srs': 'EPSG:5703'} if product_type == 'dem' else {}
        assert optimize(source, tmp_path / 'out.tif', product_type, **frame) == 0
        assert units(tmp_path / 'out.tif') == {1: 'm'}

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    def test_an_error_raster_keeps_the_unit_of_the_frame_it_loses(self, tmp_path, cog):
        source = write_raster(tmp_path / 'in.tif', crs='EPSG:32610+5703')
        assert units(source) == {} and gdal.Info(str(source), format='json')['bands'][0]['unit'] == 'metre'
        assert optimize(source, tmp_path / 'out.tif', 'error', cog=cog) == 0
        assert units(tmp_path / 'out.tif') == {1: 'metre'}

    def test_a_class_map_does_not_get_it(self, tmp_path, caplog):
        """GDAL reports the unit of the frame for class codes too."""
        source = write_raster(tmp_path / 'in.tif', crs='EPSG:32610+5703', data_type=gdal.GDT_Byte)
        with caplog.at_level('INFO'):
            assert optimize(source, tmp_path / 'out.tif', 'thematic') == 0
        assert units(tmp_path / 'out.tif') == {}
        assert "The unit 'metre' belongs to the input's vertical frame" in caplog.text

    def test_every_file_of_a_directory_keeps_its_own(self, tmp_path):
        (tmp_path / 'in').mkdir()
        for name, unit in (('a.tif', 'm'), ('b.tif', 'ft'), ('c.tif', 'dm')):
            write_raster(tmp_path / 'in' / name, [unit])
        assert optimize(tmp_path / 'in', tmp_path / 'out', 'error') == 0
        assert [units(path) for path in sorted((tmp_path / 'out').glob('*.tif'))] == [{1: 'm'}, {1: 'ft'}, {1: 'dm'}]


class TestSeveralBands:

    def test_each_keeps_its_own(self, tmp_path):
        source = write_raster(tmp_path / 'in.tif', ['m', 'm2'])
        assert optimize(source, tmp_path / 'out.tif', 'scientific') == 0
        assert units(tmp_path / 'out.tif') == {1: 'm', 2: 'm2'}

    @pytest.mark.parametrize('stated,expected', [
        ('m,m2', {1: 'm', 2: 'm2'}), ('degree,percent', {1: 'degree', 2: 'percent'}),
        ('K', {1: 'K', 2: 'K'}), ('none,rad', {2: 'rad'}),
    ])
    def test_the_option_states_one_for_all_or_one_for_each(self, tmp_path, stated, expected):
        source = write_raster(tmp_path / 'in.tif', ['', ''])
        assert optimize(source, tmp_path / 'out.tif', 'scientific', unit=stated) == 0
        assert units(tmp_path / 'out.tif') == expected

    def test_a_list_that_does_not_fit_fails(self, tmp_path, caplog):
        source = write_raster(tmp_path / 'in.tif', ['', ''])
        assert optimize(source, tmp_path / 'out.tif', 'scientific', unit='a,b,c') == 1
        assert '3 units' in caplog.text and '2 bands' in caplog.text
        assert not (tmp_path / 'out.tif').exists()

    def test_an_alpha_band_that_becomes_a_mask_takes_no_unit(self, tmp_path):
        source = write_raster(tmp_path / 'in.tif', ['m', 'none of it'], data_type=gdal.GDT_Byte)
        ds = gdal.Open(str(source), gdal.GA_Update)
        ds.GetRasterBand(2).SetColorInterpretation(gdal.GCI_AlphaBand)
        ds = None
        for name, given in (('kept.tif', {}), ('stated.tif', {'unit': 'dm'})):
            assert optimize(source, tmp_path / name, 'image', algorithm='DEFLATE', **given) == 0
            assert units(tmp_path / name) == {1: given.get('unit', 'm')}


class TestTheOption:

    @pytest.mark.parametrize('cog', [True, False], ids=['cog', 'geotiff'])
    @pytest.mark.parametrize('source_unit,stated,expected', [
        ('', 'm', {1: 'm'}), ('m', 'metre', {1: 'metre'}), ('m', 'none', {}),
    ])
    def test_it_has_the_last_word(self, tmp_path, source_unit, stated, expected, cog):
        source = write_raster(tmp_path / 'in.tif', [source_unit])
        assert optimize(source, tmp_path / 'out.tif', 'error', unit=stated, cog=cog) == 0
        assert units(tmp_path / 'out.tif') == expected

    def test_it_converts_nothing(self, tmp_path):
        source = write_raster(tmp_path / 'in.tif', ['m'])
        assert optimize(source, tmp_path / 'out.tif', 'error', unit='ft') == 0
        before, after = gdal.Open(str(source)), gdal.Open(str(tmp_path / 'out.tif'))
        assert np.array_equal(after.ReadAsArray(), before.ReadAsArray())

    def test_the_settings_say_where_the_unit_comes_from(self, tmp_path, caplog):
        source = write_raster(tmp_path / 'in.tif', ['m'])
        with caplog.at_level('INFO'):
            optimize(source, tmp_path / 'kept.tif', 'error')
            optimize(source, tmp_path / 'stated.tif', 'error', unit='dm')
        kept, stated = [line.split() for line in caplog.text.splitlines() if line.split()[:1] == ['--unit']]
        assert kept[1] == 'm' and 'inherited from the input file' in ' '.join(kept)
        assert stated[1] == 'dm' and 'set by you; no value is converted' in ' '.join(stated)

    def test_an_error_raster_without_one_gets_a_warning(self, tmp_path, caplog):
        assert optimize(write_raster(tmp_path / 'in.tif'), tmp_path / 'out.tif', 'error') == 0
        assert [record.levelname for record in caplog.records if '--unit' in record.message
                and 'states no unit' in record.message] == ['WARNING']


class TestAnElevationModelAndItsFrame:

    def test_feet_in_a_frame_of_meters_fail_before_any_work(self, tmp_path, caplog):
        source = write_raster(tmp_path / 'in.tif', ['ft'])
        assert optimize(source, tmp_path / 'out.tif', 'dem', vertical_srs='EPSG:5703') == 1
        assert not (tmp_path / 'out.tif').exists()
        for part in ("'ft'", 'metre', 'NAVD88 height', '--vertical-srs', '--unit'):
            assert part in caplog.text
        assert optimize(source, tmp_path / 'out.tif', 'dem', vertical_srs='EPSG:5703', unit='m') == 0
        assert units(tmp_path / 'out.tif') == {1: 'm'}

    def test_a_new_frame_does_not_turn_feet_into_meters(self, tmp_path, caplog):
        """The input says feet only through its frame, so the intermediate already said ``metre``."""
        source = write_raster(tmp_path / 'in.tif', crs='EPSG:32610+6360')
        assert optimize(source, tmp_path / 'out.tif', 'dem', vertical_srs='EPSG:5703') == 1
        assert 'US survey foot' in caplog.text and 'metre' in caplog.text

    @pytest.mark.parametrize('unit,warnings', [('US survey foot', 0), ('ftUS', 0), ('ft', 1)])
    def test_either_foot_passes_in_a_frame_of_us_survey_feet(self, tmp_path, caplog, unit, warnings):
        source = write_raster(tmp_path / 'in.tif', [unit])
        assert optimize(source, tmp_path / 'out.tif', 'dem', vertical_srs='EPSG:6360') == 0
        assert gdal.Info(str(tmp_path / 'out.tif'), format='json')['bands'][0]['unit'] == unit
        assert caplog.text.count('2 parts per million') == warnings

    @pytest.mark.parametrize('stated', [None, 'none'])
    def test_without_an_item_the_frame_speaks_for_it(self, tmp_path, stated):
        source = write_raster(tmp_path / 'in.tif', crs='EPSG:4326')
        assert optimize(source, tmp_path / 'out.tif', 'dem', vertical_srs='EPSG:3855', unit=stated) == 0
        assert units(tmp_path / 'out.tif') == {}
        assert gdal.Info(str(tmp_path / 'out.tif'), format='json')['bands'][0]['unit'] == 'metre'

    def test_another_datum_than_the_inputs_gets_a_warning(self, tmp_path, caplog):
        source = write_raster(tmp_path / 'in.tif', crs='EPSG:4326+3855')
        assert optimize(source, tmp_path / 'out.tif', 'dem', vertical_srs='EPSG:5773') == 0
        assert any(record.levelname == 'WARNING' and "'EPSG:5773' does not match" in record.message
                   and "'EGM2008 height'" in record.message for record in caplog.records), caplog.text


class TestTheBenchmark:
    """The frame in the rows of `gttk test -t dem` is a stand-in: NAVD88, in meters."""

    @pytest.mark.parametrize('unit', ['ft', 'm', ''])
    def test_it_measures_models_in_any_unit(self, tmp_path, unit):
        source = write_raster(tmp_path / 'in.tif', (unit,))
        row = {'algorithm': 'DEFLATE', 'level': '6', 'predictor': '2', 'decimals': '2', 'vertical_srs': 'NAVD88'}
        _, success, message = benchmark._call_optimize_geotiff(source, tmp_path / 'out.tif', 'dem', row)
        assert success, message


class TestTheLastStep:

    @pytest.mark.parametrize('given', [
        dict(product_type='dem', vertical_srs='EPSG:5703'),
        dict(product_type='error'),
        dict(product_type='error', decimals='none'),
        dict(product_type='image'),
        dict(product_type='scientific', algorithm='LERC', max_z_error=0.01),
        dict(product_type='thematic'),
        dict(product_type='scientific', nodata=-1.0),
        dict(product_type='image', algorithm='DEFLATE', mask_nodata=False, nodata=0),
    ], ids=lambda given: ' '.join(str(value) for value in given.values()))
    @pytest.mark.parametrize('masked', [False, True], ids=['plain', 'masked'])
    def test_nothing_but_the_unit_changes(self, tmp_path, monkeypatch, given, masked):
        """Tiles, tags, items and statistics are those of the one call this step used to be."""
        source = write_raster(tmp_path / 'in.tif', ['m'], masked=masked,
                              data_type=gdal.GDT_Byte if given['product_type'] in BYTES else gdal.GDT_Float32)
        given = given | {'tile_size': 128}                      # small enough for two overviews
        assert optimize(source, tmp_path / 'now.tif', **given) == 0
        monkeypatch.setattr(ocmp, '_write_cog', translate_as_0_13_0)
        monkeypatch.setattr(ocmp, 'check_written_units', lambda *_: None)
        assert optimize(source, tmp_path / 'then.tif', **given) == 0

        now, then = items(tmp_path / 'now.tif'), items(tmp_path / 'then.tif')
        assert {key for key in now if key not in then} == {('UNITTYPE', '0', 'unittype')}
        assert {key: text for key, text in now.items() if key in then} == then
        assert ('STATISTICS_MEAN', '0', None) in then
        with tifffile.TiffFile(tmp_path / 'now.tif') as new, tifffile.TiffFile(tmp_path / 'then.tif') as old:
            assert len(new.pages) == len(old.pages) >= 3
            for new_page, old_page in zip(new.pages, old.pages):
                new_tags, old_tags = ({tag.code: tag.value for tag in page.tags
                                       if tag.code not in (GDAL_METADATA, TILE_OFFSETS)} for page in (new_page, old_page))
                assert new_tags == old_tags
                for offset, old_offset, size in zip(new_page.dataoffsets, old_page.dataoffsets, new_page.databytecounts):
                    new.filehandle.seek(offset), old.filehandle.seek(old_offset)
                    assert new.filehandle.read(size) == old.filehandle.read(size)

    def test_a_writer_that_drops_the_unit_fails_the_run(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(ocmp, '_write_cog', translate_as_0_13_0)
        assert optimize(write_raster(tmp_path / 'in.tif', ['m']), tmp_path / 'out.tif', 'error') == 1
        assert "should state 'm' and states none" in caplog.text

    def test_a_sidecar_does_not_speak_for_the_file(self, tmp_path, monkeypatch):
        """A unit left in the ``.aux.xml`` of an earlier run is not in the file."""
        (tmp_path / 'out.tif.aux.xml').write_text(
            '<PAMDataset><PAMRasterBand band="1"><UnitType>m</UnitType></PAMRasterBand></PAMDataset>',
            encoding='utf-8')
        monkeypatch.setattr(ocmp, '_write_cog', translate_as_0_13_0)
        assert optimize(write_raster(tmp_path / 'in.tif', ['m']), tmp_path / 'out.tif', 'error') == 1
