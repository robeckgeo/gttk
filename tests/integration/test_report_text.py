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
A report shows the text of a file and never runs it.

Two rasters differ only in their texts: file name, TIFF tags, CRS and band names, unit,
metadata items, embedded and external XML records, and the texts of a rule. In one of them
every text is full of markup, in the other it is a run of letters of the same length. Their
reports must have the same elements, and show each text equally often: then nothing in a
text was read as markup, and nothing of it was lost.
"""

import re
from collections import Counter
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

import lxml.html
import mistune
import numpy as np
import pytest
from osgeo import gdal

from gttk.tools.compare_compression import compare_compression
from gttk.tools.read_metadata import read_metadata
from gttk.tools.validate_metadata import validate_metadata
from gttk.utils.geo_metadata_writer import write_geo_metadata
from gttk.utils.script_arguments import CompareArguments, ReadArguments, ValidateArguments
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF

pytestmark = pytest.mark.integration

# In a CRS name GDAL would end the name at a pipe, and in a file name Windows allows neither
# < nor |. Both texts of a pair have the same length, so that a report shortens them alike.
MARKUP = {'text': '<img src=x onerror=y>|*b*|`c`|[d](e)', 'name': '<script>x</script>*b*`c`[d](e)&lt;',
          'file': 'r_[d](e)&amp;'}
LETTERS = {key: letter * len(MARKUP[key]) for key, letter in (('text', 'Q'), ('name', 'N'), ('file', 'F'))}

WKT = ('PROJCS["{name}",GEOGCS["{name}",DATUM["{name}",SPHEROID["{name}",6378137,298.257]],PRIMEM["Greenwich",0],'
       'UNIT["degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],PARAMETER["latitude_of_origin",0],'
       'PARAMETER["central_meridian",-123],PARAMETER["scale_factor",0.9996],PARAMETER["false_easting",500000],'
       'PARAMETER["false_northing",0],UNIT["metre",1]]')
RULES = '''[T]
title = "Rules"
description = "Rules of a test"

[[T.tag]]
tag = 270
description = {description}
data_type = "string"
constraint = "exact"
expected = "something else"
'''


def record(text):
    """An XML record; one of its texts has a line that would end a code block."""
    return (f'<?xml version="1.0" encoding="UTF-8"?>\n<metadata note={quoteattr(text)}><!-- {escape(text)} -->'
            f'<title>{escape(text)}</title><lines>one\n```\n{escape(text)}</lines></metadata>\n')


def make_raster(folder, texts):
    folder.mkdir()
    text, path = texts['text'], folder / f"{texts['file']}.tif"
    pixels = np.random.default_rng(7).uniform(100, 500, (2, 48, 48)).astype(np.float32)
    MockGeoTIFF(width=48, height=48, bands=2, crs='EPSG:32610', tiled=True, tile_size=16, compression='DEFLATE',
                pixel_data=pixels).save_to_file(path)
    ds = gdal.Open(str(path), gdal.GA_Update)
    ds.SetProjection(WKT.format(name=texts['name']))
    for tag in ('IMAGEDESCRIPTION', 'ARTIST', 'COPYRIGHT', 'DOCUMENTNAME'):
        ds.SetMetadataItem(f'TIFFTAG_{tag}', text)
    ds.SetMetadataItem('ITEM', text)
    for i in (1, 2):
        ds.GetRasterBand(i).SetDescription(texts['name'] + str(i))
        ds.GetRasterBand(i).SetUnitType(text)
    source = folder / 'record.xml'
    source.write_text(record(text), encoding='utf-8')
    write_geo_metadata(ds, source)
    source.unlink()
    ds.SetMetadata([f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><x:title>{escape(text)}</x:title></x:xmpmeta>'], 'xml:XMP')
    ds = None
    path.with_suffix('.xml').write_text(record(text), encoding='utf-8')
    return path


def read(path, texts, report_format, reader_type, xml_type):
    assert read_metadata(ReadArguments(input_path=path, reader_type=reader_type, xml_type=xml_type, banner=texts['text'],
                                       report_format=report_format, open_report=False, write_pam_xml=False)) == 0
    return path.with_name(f'{path.stem}_meta.{report_format}')


def compare(path, texts, report_format):
    return compare_compression(CompareArguments(input_path=path, output_path=path, open_report=False,
                                                report_format=report_format))


def validate(path, texts, report_format):
    rules, out = path.parent / 'rules', path.parent / f'out_{report_format}'
    rules.mkdir(exist_ok=True)
    out.mkdir()
    (rules / 't.toml').write_text(RULES.format(description="'''" + texts['text'] + "'''"), encoding='utf-8')
    validate_metadata(ValidateArguments(input_path=path, product='T', rules_dir=rules, output_dir=out,
                                        report_format=report_format, open_report=False))
    return next(report for report in out.rglob(f'*.{report_format}'))


def parse(report):
    """The page of a report; a markdown file as a viewer shows it that lets all HTML through."""
    source = Path(report).read_text(encoding='utf-8-sig')
    if str(report).endswith('.md'):
        source = f"<html><body>{mistune.create_markdown(escape=False, plugins=['table'])(source)}</body></html>"
    page = lxml.html.fromstring(source)
    for line_break in page.iter('br'):
        line_break.tail = '\n' + (line_break.tail or '')
    return page


def elements(page):
    """How often each kind of element occurs. The source view of a record wraps by length: its spans only by kind."""
    kinds = Counter((e.tag, e.get('class'), tuple(sorted(e.attrib))) for e in page.iter() if isinstance(e.tag, str))
    return {kind: 1 if kind[0] in ('span', 'div') else count for kind, count in kinds.items()}


def links(page):
    return {href for href in page.xpath('//a/@href') if not href.startswith('#')}


def shown(page, text):
    return re.sub(r'\s+', ' ', page.text_content()).count(text)


@pytest.fixture(scope='module')
def rasters(tmp_path_factory):
    folder = tmp_path_factory.mktemp('report_text')
    return {kind: (make_raster(folder / kind, texts), texts)
            for kind, texts in (('markup', MARKUP), ('letters', LETTERS))}


@pytest.mark.parametrize('make_report', [
    pytest.param(lambda *a: read(*a, 'producer', 'table'), id='read-producer-table'),
    pytest.param(lambda *a: read(*a, 'analyst', 'text'), id='read-analyst-text'),
    pytest.param(compare, id='compare'),
    pytest.param(validate, id='validate'),
])
@pytest.mark.parametrize('report_format', ['html', 'md'])
class TestTextOfAFile:

    def test_is_shown_as_it_stands_and_never_read_as_markup(self, rasters, make_report, report_format):
        pages = {kind: parse(make_report(path, texts, report_format)) for kind, (path, texts) in rasters.items()}
        assert elements(pages['markup']) == elements(pages['letters'])
        assert links(pages['markup']) <= {'https://github.com/robeckgeo/gttk'}
        counts = {key: shown(pages['letters'], text) for key, text in LETTERS.items()}
        assert counts['file'] and (counts['text'] or counts['name']), 'the report shows no text, so this test shows nothing'
        for key, text in MARKUP.items():
            # The view of an XML record as text shows its source: there a text is escaped,
            # and a value of GDAL twice.
            forms = {text, escape(text), escape(escape(text))}
            assert sum(shown(pages['markup'], form) for form in forms) == counts[key], key


def test_the_banner_of_a_report_is_not_on_the_next_one(rasters):
    """In ArcGIS Pro all tools run in one process: the banner of one file marked the report of another."""
    path, texts = rasters['letters']
    for report_format in ('html', 'md'):
        assert shown(parse(read(path, texts, report_format, 'producer', 'table')), texts['text'] + ' ')
        with_banner = parse(compare(path, texts, report_format))
        without = parse(compare(path, texts, report_format))
        assert elements(with_banner) == elements(without)
        assert not with_banner.xpath('//div[contains(@class, "banner")] | //center')


def test_a_page_loads_nothing_from_outside(rasters):
    path, texts = rasters['markup']
    for report in (read(path, texts, 'html', 'producer', 'table'), compare(path, texts, 'html')):
        page = parse(report)
        loaded = [(e.tag, value) for e in page.iter() if isinstance(e.tag, str) for name, value in e.attrib.items()
                  if name in ('src', 'srcset', 'data', 'poster', 'background') or (name == 'href' and e.tag != 'a')]
        assert loaded and all(value.startswith('data:') for _, value in loaded)
        assert not re.search(r'@import|url\(', ''.join(page.xpath('//style/text()')))
