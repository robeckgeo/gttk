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
The test cases of `gttk test`: the built-in ones, and a CSV of the user's own.

A CSV comes out of Excel, a script or an editor. Each of them writes the same table a little
differently, and none of that may change a setting without a word. What the table gets wrong
is reported with its line before the first of many runs, not after the last good one. What it
says for the reader, in the column `comment`, reaches the workbook.
"""

import csv
import logging
from pathlib import Path

import pytest
from openpyxl import load_workbook

import gttk.tools.test_compression as tc
from gttk.utils.exceptions import CSVLoadError
from gttk.utils.optimize_constants import ProductType
from gttk.utils.script_arguments import TestArguments

pytestmark = pytest.mark.unit

PLAIN = ('type,algorithm,level,predictor,decimals,max_z_error,nodata,vertical_srs,tile_size,cog,overviews\n'
         'dem,DEFLATE,9,3,none,,-9999,EPSG:5703,256,True,False\n'
         'error,LERC,,,,0.05,,,512,False,True\n'
         'image,JPEG,,,,,,,,,\n')


def cases_from(tmp_path, text, encoding='utf-8'):
    path = tmp_path / 'cases.csv'
    path.write_bytes(text.encode(encoding))
    return tc._read_test_cases_from_csv(path)


def settings(case):
    """What the optimizer gets for a case."""
    args = vars(tc._optimize_arguments(None, None, case['type'], case, False))
    return {name: args[name] for name in ('product_type', 'algorithm', 'level', 'predictor', 'decimals', 'max_z_error',
                                          'quality', 'nodata', 'vertical_srs', 'tile_size', 'cog', 'overviews')}


@pytest.mark.parametrize('product_type', [p.value for p in ProductType])
def test_the_built_in_cases_can_all_run(product_type):
    cases = tc._load_compression_options(product_type)
    assert len(cases) > 10
    assert {settings(case)['product_type'] for case in cases} == {product_type}


def test_a_custom_csv_needs_no_product_type(tmp_path):
    """Each row names its own; asking for one made every run with --csv-params fail."""
    raster, table = tmp_path / 'in.tif', tmp_path / 'cases.csv'
    raster.touch()
    table.write_text(PLAIN, encoding='utf-8')
    args = TestArguments(input_path=raster, csv_path=table)
    assert (args.csv_path, args.product_type) == (table, None)


class TestWaysToSaveATable:

    @pytest.fixture
    def plain(self, tmp_path):
        return [settings(case) for case in cases_from(tmp_path, PLAIN)]

    def test_the_settings_of_a_plain_file(self, plain):
        assert [(s['product_type'], s['algorithm'], s['level'], s['predictor'], s['decimals'], s['max_z_error'],
                 s['nodata'], s['tile_size'], s['cog'], s['overviews']) for s in plain] == [
            ('dem', 'DEFLATE', 9, 3, 'none', None, -9999.0, 256, True, False),
            ('error', 'LERC', None, None, None, 0.05, None, 512, False, True),
            ('image', 'JPEG', None, None, None, None, None, 512, True, True)]   # empty cells: the defaults

    @pytest.mark.parametrize('name, change', [
        ('Excel, "CSV UTF-8"', lambda text: '\ufeff' + text.replace('\n', '\r\n')),
        ('Excel, rows that were cleared', lambda text: text.replace('\n', '\r\n') + ',,,,,,,,,,\r\n' * 3),
        ('Excel, where the comma is the decimal sign', lambda text: text.replace(',', ';')),
        ('spaces after the commas', lambda text: text.replace(',', ', ')),
        ('spaces before the commas', lambda text: text.replace(',', ' ,')),
        ('blank lines', lambda text: text.replace('\n', '\n\n')),
        ('more empty cells than columns', lambda text: text.replace(',\n', ',,,\n')),
        ('capitals', lambda text: text.replace('dem', 'DEM').replace('error,L', 'Error,L').replace('type', 'Type')),
        ('small letters', lambda text: text.replace('DEFLATE', 'deflate').replace('LERC', 'Lerc')),
        ('quotes', lambda text: text.replace('dem', '"dem"').replace('none', '"none"')),
        ('Excel writes TRUE', lambda text: text.replace('True', 'TRUE').replace('False', 'FALSE')),
    ])
    def test_give_the_same_settings(self, tmp_path, plain, name, change):
        assert [settings(case) for case in cases_from(tmp_path, change(PLAIN))] == plain

    @pytest.mark.parametrize('encoding', ['utf-8', 'cp1252'])       # "CSV UTF-8" and plain "CSV" in Excel
    def test_a_note_in_another_language_is_no_obstacle(self, tmp_path, encoding):
        text = PLAIN.replace('nodata', 'comment', 1).replace('-9999', 'prueba \u00f1')
        assert cases_from(tmp_path, text, encoding)[0]['comment'] == 'prueba \u00f1'


def test_what_the_readme_says_about_a_table(tmp_path):
    """Its example can be read, and it names every column but the one that is an experiment."""
    readme = (Path(__file__).resolve().parents[2] / 'README.md').read_text(encoding='utf-8')
    section = readme.split('#### Test Cases of Your Own')[1].split('\n####')[0]
    table = tmp_path / 'cases.csv'
    table.write_text(section.split('```csv\n')[1].split('```')[0], encoding='utf-8')
    assert [case['algorithm'] for case in tc._read_test_cases_from_csv(table)] == ['DEFLATE', 'ZSTD', 'LERC_ZSTD']
    assert [column for column in tc.CSV_COLUMNS if f'`{column}`' not in section] == ['discard_lsb']


def test_two_columns_are_enough(tmp_path):
    """The help of the ArcGIS dialog says so."""
    case, = cases_from(tmp_path, 'type,algorithm\nthematic,DEFLATE\n')
    assert [settings(case)[name] for name in ('level', 'tile_size', 'cog', 'overviews')] == [6, 512, True, True]


class TestANote:
    """A free text for whoever reads the workbook. It was read, checked and dropped."""

    @staticmethod
    def in_the_workbook(tmp_path, note, problem=''):
        """The last cell of a case that has this note in its table, and that ran into this problem."""
        with (tmp_path / 'cases.csv').open('w', encoding='utf-8', newline='') as file:
            csv.writer(file).writerows([['type', 'algorithm', 'comment'], ['error', 'ZSTD', note]])
        case, = tc._read_test_cases_from_csv(tmp_path / 'cases.csv')
        result, reference = (tc.TestResultMetrics(size_mb=size, write_speed_mb_s=1.0, read_speed_mb_s=1.0) for size in (1.0, 2.0))
        result.success_flag, result.processing_error_msg = not problem, problem
        writer = tc.ExcelWriter(tmp_path / 'out.xlsx')
        writer.write_row(tc._format_output_row('in_error_aZSTD.tif', case, result, reference, 2.0, 50.0))
        writer.save()
        return load_workbook(tmp_path / 'out.xlsx').active.cell(3, len(tc.OUTPUT_COLUMNS))

    @pytest.mark.parametrize('note', [
        'smaller, but slow', '=> best', '007', 'nan', '#N/A', 'prueba \u00f1'],
        ids=['a comma', 'no formula', 'no number', 'nor this one', 'no error', 'another language'])
    def test_reaches_the_workbook_as_it_was_written(self, tmp_path, note):
        cell = self.in_the_workbook(tmp_path, note)
        assert (cell.value, cell.data_type) == (note, 's')

    @pytest.mark.parametrize('note, problem, text', [
        ('a note', 'It failed.', 'a note; It failed.'), ('', 'It failed.', 'It failed.'), ('', '', None)],
        ids=['both', 'no note', 'neither'])
    def test_comes_before_what_went_wrong(self, tmp_path, note, problem, text):
        assert self.in_the_workbook(tmp_path, note, problem).value == text

    @pytest.mark.parametrize('note, text', [
        ('two\r\nlines', 'two lines'), ('pasted\x0bfrom a letter', 'pasted from a letter')], ids=['line break', 'control character'])
    def test_stands_in_one_line(self, tmp_path, note, text):
        """Excel would show 'twolines'. A control character would end the run, with the first case computed."""
        assert self.in_the_workbook(tmp_path, note).value == text


class TestWhatATableGetsWrong:

    @pytest.mark.parametrize('row, words', [
        ('dme,DEFLATE,,,,,,,,,', ["line 3", "unknown type 'dme'", 'scientific']),
        ('error,DEFLAT,,,,,,,,,', ["line 3", "unknown algorithm 'DEFLAT'", 'LERC_ZSTD']),
        (',DEFLATE,,,,,,,,,', ['line 3', 'no type']),
        ('error,,,,,,,,,,', ['line 3', 'no algorithm']),
        ('error,DEFLATE,six,,,,,,,,', ['line 3', "level 'six'"]),
        ('error,DEFLATE,,,1.5,,,,,,', ['line 3', "decimals '1.5'"]),
        ('error,DEFLATE,,,,,,,,maybe,', ['line 3', "cog 'maybe'"]),
        ('dem,DEFLATE,,,,,,,,,', ['line 3', 'Vertical SRS']),
        ('dem,JPEG,,,,,,EPSG:5703,,,', ['line 3', 'imagery']),
        ('image,JPEG,,,,,,,,,,smaller, but slow', ['line 3', 'more cells', 'quotes']),
    ])
    def test_is_reported_with_its_line_before_anything_runs(self, tmp_path, row, words):
        header, first = PLAIN.splitlines()[:2]
        with pytest.raises(CSVLoadError) as failure:
            cases_from(tmp_path, f'{header}\n{first}\n{row}\n')
        assert all(word in str(failure.value) for word in words), failure.value

    def test_is_no_unexpected_error(self, tmp_path, caplog):
        """The message is for the author of the table, who can do nothing with a traceback."""
        raster, table = tmp_path / 'in.tif', tmp_path / 'cases.csv'
        raster.touch()
        table.write_text('type,algorithm,level\nerror,DEFLATE,six\n', encoding='utf-8')
        assert tc.test_compression(TestArguments(input_path=raster, output_path=tmp_path / 'out.xlsx', csv_path=table,
                                                 open_report=False)) == 1
        said, = [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]
        assert said.endswith("line 2: level 'six' is not valid")

    def test_a_missing_column_is_named(self, tmp_path):
        with pytest.raises(CSVLoadError, match='missing essential headers: algorithm$'):
            cases_from(tmp_path, 'type,cog,overviews\ndem,True,True\n')

    def test_an_unknown_column_is_named(self, tmp_path, caplog):
        with caplog.at_level(logging.WARNING):
            cases = cases_from(tmp_path, 'type,algorithm,cog,overviews,predicter,comment\nerror,ZSTD,,,3,a note\n')
        assert "'predicter'" in caplog.text and 'comment' not in caplog.text
        assert settings(cases[0])['predictor'] != 3, 'the column was read after all'

    def test_a_table_without_rows_is_an_error(self, tmp_path):
        with pytest.raises(CSVLoadError, match='no data rows'):
            cases_from(tmp_path, 'type,algorithm,cog,overviews\r\n,,,\r\n')
