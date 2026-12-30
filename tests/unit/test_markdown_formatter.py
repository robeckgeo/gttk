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
Text from a file reads in a report exactly as it stands in the file.

A tag, a CRS name or a metadata record is free text, and the reports are markdown that
becomes HTML. What looks like markup in such a text is still text: it is neither run nor
formatted, and it does not open another table cell. Every check here goes through the
converter that the HTML reports use.
"""

import io
import random

import lxml.html
import pytest
import tifffile
from osgeo import gdal

from gttk.utils.markdown_formatter import Markup, code_block, literal, table_row, xml_to_markdown
from gttk.utils.report_formatters import HtmlReportFormatter

pytestmark = pytest.mark.unit

TEXTS = [
    '<script>alert(1)</script>', '<img src=x onerror=alert(1)>', '</td></tr></table><script>x</script>', '<!-- c -->',
    '<br>', '1 < 2 > 0', 'a | b', '|', '\\| \\', '*b* **b** _i_ __i__ ~~s~~', '`code` ``x``', '![x](https://e.org/x.png)',
    '[x](javascript:alert(1))', '<https://e.org>', '&lt;i&gt; &amp; &#42; &nbsp;', 'AT&T', '# no heading #', 'C #',
    'C:\\data\\_new\\*.tif', '\\\\server\\share', 'ends with a backslash\\', 'one\ntwo\r\nthree', "it's \"quoted\"",
]
PIECES = ['\\', '`', '```', '*', '**', '_', '__', '[', ']', '(', ')', '<', '>', '|', '~', '&', '&amp;', '&#42;', '#',
          '![', '](', 'http://x.y/', 'a', 'b1', ' ', '"', "'", '-', '.', ':', '{', '}', '$', '=', '<b>', '</td>',
          '<!--', '-->', '<br>', '\u00e9', '1', ';', '/', '^', '@', '%', '?', ',', '\n']


def to_html(markdown):
    return HtmlReportFormatter()._markdown_to_html(markdown)


def shown(element):
    """The text of an element as a browser shows it, line breaks included."""
    for line_break in element.iter('br'):
        line_break.tail = '\n' + (line_break.tail or '')
    return element.text_content().strip()


def in_a_cell(text):
    cells = lxml.html.fromstring(to_html(f'| A | B |\n|---|---|\n{table_row(["k", text])}')).xpath('//td')
    assert len(cells) == 2, 'the text opened or closed a cell'
    return cells[1]


def in_a_paragraph(text):
    return lxml.html.fromstring(to_html(f'**File:** {literal(text)}  ')).xpath('//p')[0]


def in_a_heading(text):
    return lxml.html.fromstring(to_html(f'## T: {literal(text)}')).xpath('//h2')[0]


def as_lines(text):
    return '\n'.join(text.splitlines()).strip()


class TestLiteral:

    @pytest.mark.parametrize('text', TEXTS)
    def test_reads_as_in_the_file(self, text):
        cell, paragraph, heading = in_a_cell(text), in_a_paragraph(text), in_a_heading(text)
        assert {element.tag for element in cell.iter()} <= {'td', 'br'}
        assert {element.tag for element in paragraph.iter()} <= {'p', 'strong', 'br'}
        assert {element.tag for element in heading.iter()} <= {'h2', 'br'}
        assert shown(cell) == as_lines(text)
        assert shown(paragraph) == f'File: {as_lines(text)}'
        assert shown(heading) == f'T: {as_lines(text)}'

    def test_any_mixture_of_markup_reads_as_in_the_file(self):
        rng = random.Random(7)
        for _ in range(500):
            text = as_lines(''.join(rng.choice(PIECES) for _ in range(rng.randint(1, 9))))
            if text:
                assert (shown(in_a_cell(text)), shown(in_a_paragraph(text)), shown(in_a_heading(text))) == (
                    text, f'File: {text}'.strip(), f'T: {text}'.strip()), repr(text)

    @pytest.mark.parametrize('text', [
        'AREA_OR_POINT', 'C:\\data\\dem_1.tif', 'WGS 84 / UTM zone 10N', 'AT&T', '-9999.0', '1.5 m (est.)', 'a - b + c = d',
        'https://example.org/a?b=c&d=e', '50% #2, "x"', '2026-12-30T10:00:00Z'])
    def test_ordinary_text_stays_readable_in_a_markdown_report(self, text):
        assert literal(text) == text

    def test_numbers_are_text_too(self):
        assert table_row([-1.5, 3, None]) == '| -1.5 | 3 | None |'

    def test_markup_of_gttk_itself_stays_markup(self):
        see_below = Markup('[*see below*](#esri)')
        assert literal(see_below) == see_below
        assert in_a_cell(see_below).xpath('.//a/@href') == ['#esri']
        assert literal(see_below + '<i>') != see_below + '<i>', 'what is added to it is text again'


class TestCodeBlock:

    @pytest.mark.parametrize('text', ['a\n```\n<script>x</script>', '````\n```', '`a`', 'plain', '```wkt', 'x\n~~~\ny',
                                      'ends with ```'])
    @pytest.mark.parametrize('language', ['', 'text'])
    def test_the_whole_text_is_one_block(self, text, language):
        page = lxml.html.fromstring(f'<div>{to_html(code_block(text, language))}</div>')
        assert [child.tag for child in page] == ['pre']
        assert {element.tag for element in page.iter()} == {'div', 'pre', 'code'}
        assert page.text_content().strip('\n') == text


class TestXmlTable:

    def rows(self, xml):
        table = lxml.html.fromstring(to_html(xml_to_markdown(xml)))
        assert {element.tag for element in table.iter()} <= {'table', 'thead', 'tbody', 'tr', 'th', 'td', 'br'}
        return [[shown(cell) for cell in row.xpath('td')] for row in table.xpath('//tbody/tr')]

    def values(self, xml):
        return [value for _, value in self.rows(xml) if value]

    @pytest.mark.parametrize('xml, values', [
        ('<a><b>&lt;i&gt;x&lt;/i&gt;</b></a>', ['<i>x</i>']),
        ('<a><b><![CDATA[<script>x</script>]]></b></a>', ['<script>x</script>']),
        ('<a b="&lt;i&gt;x|y&lt;/i&gt;"/>', ['<i>x|y</i>']),
        ('<a><b>kg|m2, *2*</b></a>', ['kg|m2, *2*']),
        ('<a><b>one\n  two</b></a>', ['one\n  two']),
        ('<a><someCode codeListValue="&lt;i&gt;x&lt;/i&gt;"/></a>', ['<i>x</i>']),
        ('<a><b><CharacterString>&lt;i&gt;x|y&lt;/i&gt;</CharacterString></b></a>', ['<i>x|y</i>']),
        ('<GDALMetadata><Item name="&lt;i&gt;n&lt;/i&gt;">&lt;b&gt;a|b&lt;/b&gt;</Item></GDALMetadata>', ['<b>a|b</b>']),
    ])
    def test_a_value_reads_as_in_the_record(self, xml, values):
        assert self.values(xml) == values

    @pytest.mark.parametrize('xml', [
        '<a><!-- a note --><b>1</b></a>', '<a><?target data?><b>1</b></a>', '<!-- first --><a><b>1</b></a>',
        '<a><b><!-- in a leaf -->1</b></a>', '<a><b>1<!-- behind the text --></b></a>'])
    def test_a_comment_does_not_hide_the_record(self, xml):
        """One comment put "An unexpected error occurred" in the place of the whole record."""
        assert self.values(xml) == ['1']
        assert [name.split()[-1] for name, _ in self.rows(xml)] == ['a', 'b']

    def test_a_comment_within_a_text_does_not_cut_it(self):
        assert self.values('<a><b>1<!-- c -->2</b></a>') == ['12']

    def test_a_metadata_item_reads_as_gdal_reads_it(self):
        """GDAL escapes a value itself before it writes the XML, which escapes it once more."""
        values = ['A & B', '<i>', 'say "hi"', "it's", '&nbsp;', '&lt;', '&#65;', '\u00e9', 'a|b']
        ds = gdal.GetDriverByName('GTiff').Create('/vsimem/items.tif', 4, 4)
        for i, value in enumerate(values):
            ds.SetMetadataItem(f'K{i}', value)
        ds = None
        try:
            with gdal.VSIFile('/vsimem/items.tif', 'rb') as file, tifffile.TiffFile(io.BytesIO(file.read())) as tiff:
                record = tiff.pages[0].tags[42112].value
            ds = gdal.Open('/vsimem/items.tif')
            assert [ds.GetMetadataItem(f'K{i}') for i in range(len(values))] == values
            assert dict(self.rows(record)) == {f'K{i}': value for i, value in enumerate(values)}
        finally:
            ds = None
            gdal.Unlink('/vsimem/items.tif')

    @pytest.mark.parametrize('number', ['&#xD800;', '&#1114112;', f'&#x{"F" * 40};', f'&#{"9" * 5000};', '&#0;', '&#x1b;'],
                             ids=['surrogate', 'too large', 'long', 'longer', 'zero', 'control'])
    def test_a_number_that_names_no_character_stays_as_it_is(self, number):
        """Decoded, a lone surrogate would stop the report when it is written to disk."""
        record = f'<GDALMetadata><Item name="K">5 &amp;lt; 6 {number.replace("&", "&amp;")}</Item></GDALMetadata>'
        assert self.rows(record) == [['K', f'5 < 6 {number}']]
