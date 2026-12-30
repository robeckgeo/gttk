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
`gttk compare` releases both datasets on every path, and shows the unit of both files.

It opened the baseline and the comparison back to back and released them at the end of
the try body; an exception between the two left the first open until the frame was
collected, which on Windows is a lock on the file.

Its report used to say nothing about units, so nobody saw in it that every COG written by
`gttk optimize` had lost the unit of its input.
"""

import logging
import re
from pathlib import Path

import pytest
from osgeo import gdal

import gttk.tools.compare_compression as cc
from gttk.utils.script_arguments import CompareArguments
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF

pytestmark = pytest.mark.unit


def test_a_comparison_that_will_not_open_is_reported_and_releases_the_baseline(tmp_path, monkeypatch, caplog):
    base, comp = tmp_path / 'a.tif', tmp_path / 'b.tif'
    for path in (base, comp):
        MockGeoTIFF(width=16, height=16, crs='EPSG:32610').save_to_file(path)
    real_open = gdal.Open
    opened = []

    def opener(path, *args, **kwargs):
        ds = real_open(path, *args, **kwargs)
        opened.append(ds)
        return None if str(path).endswith('b.tif') else ds

    monkeypatch.setattr(cc.gdal, 'Open', opener)
    args = CompareArguments(input_path=base, output_path=comp, open_report=False)
    with caplog.at_level(logging.ERROR):
        assert cc._compare_compression_inner(args) is None
    assert 'Could not open one or both' in caplog.text


def compare(base, comp, report_format='md'):
    """The first table of the comparison report, as rows of cells; the whole text of an HTML report."""
    report = cc.compare_compression(CompareArguments(input_path=base, output_path=comp, open_report=False,
                                                     report_format=report_format))
    text = Path(report or comp.with_name(f'comp_comp.{report_format}')).read_text(encoding='utf-8')
    if report_format == 'html':
        return text
    lines = [line for line in text.splitlines() if line.startswith('|')][:4]
    return [[cell.strip() for cell in re.split(r'(?<!\\)\|', line)[1:-1]] for line in lines]


@pytest.mark.parametrize('swapped', [False, True])
def test_predictor_and_tolerance_are_shown_for_the_file_that_has_them(tmp_path, swapped):
    paths = tmp_path / 'base.tif', tmp_path / 'comp.tif'
    settings = [['COMPRESS=LERC_ZSTD', 'MAX_Z_ERROR=0.00005'], ['COMPRESS=DEFLATE', 'PREDICTOR=3']]
    for path, options in zip(paths, reversed(settings) if swapped else settings):
        with gdal.GetDriverByName('GTiff').Create(str(path), 32, 32, 1, gdal.GDT_Float32, options) as ds:
            ds.SetProjection('EPSG:32610')
            ds.GetRasterBand(1).Fill(1.5)
    headers, _, *rows = compare(*paths)
    shown = [(row[headers.index('Predictor')], row[headers.index('Max Z Error')]) for row in rows]
    assert shown == ([('3-Float', ''), ('', '0.00005')] if swapped else [('', '0.00005'), ('3-Float', '')])


class TestTheUnitOfBothFiles:
    """The table at the top of the report has a column for it when either file states one."""

    @staticmethod
    def table(tmp_path, base_units, comp_units, report_format='md'):
        """Compare two files with these units per band; the first table of the report, as rows of cells."""
        paths = tmp_path / 'base.tif', tmp_path / 'comp.tif'
        for path, units in zip(paths, (base_units, comp_units)):
            MockGeoTIFF(width=16, height=16, bands=len(units), crs='EPSG:32610').save_to_file(path)
            ds = gdal.Open(str(path), gdal.GA_Update)
            for i, unit in enumerate(units, start=1):
                ds.GetRasterBand(i).SetUnitType(unit)
            ds = None
        return compare(*paths, report_format)

    def units_shown(self, *args):
        headers, _, *rows = self.table(*args)
        assert all(len(row) == len(headers) for row in rows)
        return [row[headers.index('Unit')] for row in rows] if 'Unit' in headers else None

    @pytest.mark.parametrize('base_units, comp_units, shown', [
        (['m'], [''], ['m', '-']),                          # what 0.13.0 did to every COG
        ([''], ['m'], ['-', 'm']),                          # stated with --unit
        (['m'], ['m'], ['m', 'm']),
        (['degree', 'percent'], ['degree', ''], ['degree, percent', 'degree, none']),
        ([''], [''], None),
        (['kg|m2'], ['kg|m2'], [r'kg\|m2', r'kg\|m2']),     # a pipe would open another cell
    ])
    def test_a_unit_that_one_file_lacks_shows(self, tmp_path, base_units, comp_units, shown):
        assert self.units_shown(tmp_path, base_units, comp_units) == shown

    def test_a_sidecar_does_not_hide_that_the_file_has_no_unit(self, tmp_path):
        """GDAL answers with the sidecar's unit, which does not travel with the file."""
        self.table(tmp_path, ['m'], [''])
        (tmp_path / 'comp.tif.aux.xml').write_text(
            '<PAMDataset><PAMRasterBand band="1"><UnitType>m</UnitType></PAMRasterBand></PAMDataset>',
            encoding='utf-8')
        ds = gdal.Open(str(tmp_path / 'comp.tif'))
        assert ds.GetRasterBand(1).GetUnitType() == 'm', 'the sidecar says nothing, so this test would say nothing'
        ds = None
        assert self.units_shown(tmp_path, ['m'], ['']) == ['m', '-']

    def test_the_text_of_a_unit_is_no_markup_in_the_html_report(self, tmp_path):
        report = self.table(tmp_path, ['<b>m</b>'], ['kg|m2'], 'html')
        assert '<b>m</b>' not in report and '&lt;b&gt;m&lt;/b&gt;' in report
        assert '<td>kg|m2</td>' in report
