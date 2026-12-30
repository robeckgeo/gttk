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
Which unit each band of an optimized file states, and when a run has to stop over it.

``tests/integration/test_band_unit.py`` follows the units into real files.
"""

import pytest
from osgeo import gdal, osr

from gttk.utils.band_units import (check_written_units, describe_units, get_units, parse_units, read_units,
                                   resolve_units, set_units)
from gttk.utils.exceptions import ProcessingStepFailedError
from gttk.utils.script_arguments import OptimizeArguments

pytestmark = pytest.mark.unit

METERS, SURVEY_FEET, FEET = 'EPSG:32610+5703', 'EPSG:32610+6360', 'EPSG:32610+8228'
FEET_BY_HAND = ('COMPOUNDCRS["UTM + local",PROJCRS["x",BASEGEOGCRS["WGS 84",DATUM["World Geodetic System 1984",'
                'ELLIPSOID["WGS 84",6378137,298.257223563]]],CONVERSION["y",METHOD["Transverse Mercator"]],'
                'CS[Cartesian,2],AXIS["e",east],AXIS["n",north],LENGTHUNIT["metre",1]],'
                'VERTCRS["Local height",VDATUM["Local"],CS[vertical,1],AXIS["h",up],LENGTHUNIT["foot",0.3048]]]')


def srs(text):
    if text is None:
        return None
    result = osr.SpatialReference()
    result.SetFromUserInput(text)
    return result


def resolve(product_type, source_units, stated=None, source=None, target=None):
    return resolve_units(product_type, stated, source_units, srs(source), srs(target or source))


def warnings_in(caplog):
    return [record.getMessage() for record in caplog.records if record.levelname == 'WARNING']


class TestTheArgument:

    @pytest.mark.parametrize('text,expected', [
        ('m', ['m']), (' m , m2 ', ['m', 'm2']), ('none', ['']), ('None,K', ['', 'K']), ('US survey foot', ['US survey foot']),
    ])
    def test_one_unit_or_a_list(self, text, expected):
        assert parse_units(text) == expected

    @pytest.mark.parametrize('text', ['', ' ', 'm,', ',m', 'm,,m'])
    def test_an_empty_entry_is_refused_before_any_file_is_open(self, text):
        with pytest.raises(ValueError, match="empty entry.*'none'"):
            OptimizeArguments(product_type='scientific', unit=text)

    def test_it_is_written_as_stated(self):
        assert resolve('error', ['m'], stated='Metros')[0] == ['Metros']


class TestWhoseUnitItIs:

    @pytest.mark.parametrize('product_type', ['dem', 'error', 'image', 'scientific', 'thematic'])
    def test_the_inputs_own_is_kept_for_every_product(self, product_type):
        assert resolve(product_type, ['m'], source=METERS) == (['m'], None)

    @pytest.mark.parametrize('product_type,expected', [
        ('dem', 'metre'), ('error', 'metre'), ('image', ''), ('scientific', ''), ('thematic', ''),
    ])
    def test_the_frames_is_kept_for_heights_and_their_errors(self, product_type, expected):
        units, note = resolve(product_type, ['metre'], source=METERS)
        assert units == [expected] and 'vertical frame' in note

    def test_the_log_names_what_is_left_out(self, caplog):
        with caplog.at_level('INFO'):
            resolve('scientific', ['US survey foot', 'percent'], source=SURVEY_FEET)
        message, = [record.getMessage() for record in caplog.records]
        assert "'US survey foot'" in message and '--unit' in message

    def test_a_band_of_its_own_unit_stays_beside_one_without(self):
        assert resolve('scientific', ['metre', 'percent'], source=METERS)[0] == ['', 'percent']

    def test_a_list_has_to_fit_the_bands(self):
        assert resolve('scientific', ['', ''], stated='m,none')[0] == ['m', '']
        for bands, words in ((1, '1 band'), (3, '3 bands')):
            with pytest.raises(ProcessingStepFailedError, match=f'2 units.*{words}'):
                resolve('scientific', [''] * bands, stated='m,m2')

    @pytest.mark.parametrize('stated', [None, 'none'])
    def test_an_error_raster_without_one_is_a_warning(self, caplog, stated):
        assert resolve('error', [''], stated=stated)[0] == ['']
        assert ['--unit' in text for text in warnings_in(caplog)] == [True]
        caplog.clear()
        resolve('scientific', [''], stated=stated)
        assert not warnings_in(caplog)


class TestTheFrameOfAModel:

    @pytest.mark.parametrize('unit,target', [
        ('m', METERS), ('Metre', METERS), ('meters', METERS), ('ft', FEET), ('foot', FEET), ('foot', FEET_BY_HAND),
        ('US survey foot', SURVEY_FEET), ('ftUS', SURVEY_FEET), ('us-ft', SURVEY_FEET), ('m', 'EPSG:4979'),
        ('ft', 'EPSG:32610'), ('', METERS),
    ])
    def test_the_same_unit_by_any_name_passes(self, caplog, unit, target):
        assert resolve('dem', [unit], source='EPSG:32610', target=target)[0] == [unit]
        assert not warnings_in(caplog)

    @pytest.mark.parametrize('unit,target', [('ft', SURVEY_FEET), ('ftUS', FEET)])
    def test_the_two_feet_pass_with_a_warning(self, caplog, unit, target):
        """Two parts per million: 2 cm in 10 km."""
        assert resolve('dem', [unit, unit], source='EPSG:32610', target=target)[0] == [unit, unit]
        assert len(warnings_in(caplog)) == 1

    @pytest.mark.parametrize('unit,target,frame_unit', [
        ('ft', METERS, 'metre'), ('m', FEET, 'foot'), ('m', SURVEY_FEET, 'US survey foot'), ('dm', METERS, 'metre'),
        ('m', FEET_BY_HAND, 'foot'), ('ft', 'EPSG:4979', 'metre'),
    ])
    def test_another_unit_fails_and_shows_both_ways_out(self, unit, target, frame_unit):
        with pytest.raises(ProcessingStepFailedError) as error:
            resolve('dem', [unit], source='EPSG:32610', target=target)
        for part in (f"'{unit}'", frame_unit, '--vertical-srs', '--unit'):
            assert part in str(error.value)

    def test_the_option_is_held_to_the_frame_too(self):
        with pytest.raises(ProcessingStepFailedError):
            resolve('dem', ['m'], stated='ft', source=METERS)
        assert resolve('dem', ['ft'], stated='none', source=METERS)[0] == ['']

    def test_a_unit_known_from_the_old_frame_is_held_to_the_new_one(self, caplog):
        """The heights stay in feet when the frame changes, although GDAL will call them ``metre``."""
        with pytest.raises(ProcessingStepFailedError, match='US survey foot'):
            resolve('dem', ['US survey foot'], source=SURVEY_FEET, target=METERS)
        assert resolve('dem', ['foot'], source=FEET, target=SURVEY_FEET)[0] == ['foot']
        assert len(warnings_in(caplog)) == 1

    def test_an_unknown_word_is_written_with_a_warning(self, caplog):
        assert resolve('dem', ['klafter'], source='EPSG:32610', target=METERS)[0] == ['klafter']
        message, = warnings_in(caplog)
        assert "'klafter'" in message and 'metre' in message

    @pytest.mark.parametrize('product_type', ['error', 'scientific'])
    def test_other_products_have_no_frame_to_agree_with(self, product_type):
        assert resolve(product_type, ['ft'], source=METERS)[0] == ['ft']


class TestReadingAndWriting:

    @staticmethod
    def write(path, units, crs='EPSG:32610', **create):
        ds = gdal.GetDriverByName('GTiff').Create(str(path), 8, 8, len(units), **create)
        ds.SetSpatialRef(srs(crs))
        set_units(ds, units)
        return path

    def test_what_is_set_is_what_the_file_states(self, tmp_path):
        assert read_units(self.write(tmp_path / 'a.tif', ['m', '', 'm<2>&'])) == ['m', '', 'm<2>&']

    def test_a_sidecar_is_not_the_file(self, tmp_path):
        path = self.write(tmp_path / 'a.tif', [''])
        (tmp_path / 'a.tif.aux.xml').write_text(
            '<PAMDataset><PAMRasterBand band="1"><UnitType>ft</UnitType></PAMRasterBand></PAMDataset>',
            encoding='utf-8')
        assert gdal.Open(str(path)).GetRasterBand(1).GetUnitType() == 'ft'
        assert read_units(path) == ['']

    def test_the_first_alpha_band_can_be_left_out(self, tmp_path):
        ds = gdal.GetDriverByName('MEM').Create('', 8, 8, 3)
        set_units(ds, ['m', 'alpha', 'm2'])
        ds.GetRasterBand(2).SetColorInterpretation(gdal.GCI_AlphaBand)
        assert get_units(ds) == ['m', 'alpha', 'm2'] and get_units(ds, without_alpha=True) == ['m', 'm2']

    @pytest.mark.parametrize('written,meant', [(['m'], ['m']), (['metre'], ['Metre']), (['metre'], ['']), ([''], [''])])
    def test_what_arrived(self, written, meant):
        check_written_units(written, meant, 'out.tif')

    @pytest.mark.parametrize('written,meant,bands', [
        ([''], ['m'], ['band 1']), (['metre'], ['m'], ['band 1']), (['m', ''], ['m', 'm2'], ['band 2']),
        ([], ['m', 'm'], ['band 1', 'band 2']),
    ])
    def test_what_did_not(self, written, meant, bands):
        with pytest.raises(ProcessingStepFailedError) as error:
            check_written_units(written, meant, 'out.tif')
        assert [f'band {i}' for i in (1, 2) if f'band {i}' in str(error.value)] == bands

    def test_one_line_for_the_log(self):
        assert describe_units(['m', 'm']) == 'm' and describe_units(['', '']) == 'none'
        assert describe_units(['m', '', 'K']) == 'm, none, K'
