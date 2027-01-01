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
Text in Reports, and XML to Markdown Table Conversion.

The reports are markdown that becomes HTML, and most of what they show is free text from a
file: tags, names, metadata records. `literal` makes such a text read exactly as it stands in
the file; `table_row` does so for every cell of a row, and `code_block` keeps a whole text in
one block. What GTTK writes itself as markup is `Markup`, which they leave alone.

The XML tables turn a hierarchical XML structure into a flat, readable table. They mimic the
visual style of Microsoft XML Notepad, using icons and indentation to represent the XML tree.
"""
from typing import List, Set, Dict, Any, Iterable, Optional
import lxml.etree as etree
from gttk.utils.xml_safety import untrusted_parser
from lxml.etree import ElementBase
from gttk.utils.contexts import output_format_context
import re
import sys


class Markup(str):
    """Markdown or HTML that GTTK wrote itself. `literal` returns it unchanged.

    Joined with other text it becomes a plain `str` again, so what is added to it is
    escaped: markup has to be wrapped as a whole, never in parts.
    """
    __slots__ = ()


# What markdown reads as markup: a backslash that escapes something or ends the text, code,
# emphasis, links and images, HTML, table cells and strikethrough, every underscore but a single
# one inside a word, an entity, and the number signs that end a heading.
_MARKUP = re.compile(r'\\(?=[!-/:-@\[-`{-~]|$)|[`*\[<|~]|(?<![^\W_])_|_(?![^\W_])|&(?=#?\w+;)|#+$')


def literal(value: Any) -> str:
    """
    A text as it stands in a file, for a table cell, a paragraph or a heading of a report.

    Every character that markdown would read as markup gets a backslash, so the text reads the
    same in the HTML report and in the markdown file. Lines are kept with `<br>`. A `Markup`
    is GTTK's own and stays as it is.

    Example:
        >>> print(literal('<b>5 m</b> | dem_1.tif'))
        \\<b>5 m\\</b> \\| dem_1.tif
        >>> literal('AREA_OR_POINT')
        'AREA_OR_POINT'
        >>> print(literal('__init__'))
        \\_\\_init\\_\\_
    """
    if isinstance(value, Markup):
        return str(value)
    return '<br>'.join(_MARKUP.sub(r'\\\g<0>', line) for line in str(value).splitlines())


def table_row(cells: Iterable[Any]) -> str:
    """
    One row of a markdown table, whose cells read exactly as given.

    Example:
        >>> print(table_row(['Unit', 'kg|m2', Markup('*none*')]))
        | Unit | kg\\|m2 | *none* |
    """
    return f"| {' | '.join(literal(cell) for cell in cells)} |"


def colored(text: Any, color: Optional[str]) -> Any:
    """The text of a cell in a color, or as it is without a color or without a text."""
    return Markup(f'<span style="color: {color}">{literal(text)}</span>') if color and text else text


def code_block(text: str, language: str = '') -> str:
    """
    A fenced code block that holds the whole text.

    The fence is longer than any run of backticks in the text, so that no line of it can
    end the block early.
    """
    fence = '`' * max(3, 1 + max((len(run) for run in re.findall('`+', text)), default=0))
    return f"{fence}{language}\n{text}\n{fence}"

SIMPLIFIABLE_CHILD_TAGS: Set[str] = {'characterstring', 'boolean', 'real', 'decimal', 'integer'}

ICONS: Dict[str, str] = {
    "attr": "＠",
    "number": "🔢",
    "date": "📅",
    "coord": "📍",
    "text": "📝",
    "uom": "📏",
    "bool": "☑️",
    "constraints": "⚠️",
    "code": "🔖",
    "url": "🔗",
    "parent": "📂",
    "default": "📝"
}

def get_icon_for_tag(tag_name: str) -> str:
    """
    Determines the icon based on the element or attribute tag name.
    """
    tag_lower = tag_name.lower()
    
    if 'date' in tag_lower or 'time' in tag_lower:
        return ICONS["date"]
    if tag_lower in ['integer', 'real', 'decimal']:
        return ICONS["number"]
    if tag_lower == 'pos':
        return ICONS["coord"]
    if tag_lower in ['uom', 'measure', 'distance']:
        return ICONS["uom"]
    if tag_lower == 'boolean':
        return ICONS["bool"]
    if 'constraints' in tag_lower or 'classification' in tag_lower:
        return ICONS["constraints"]
    if tag_lower.endswith('code') and not (tag_lower.endswith('zipcode') or tag_lower.endswith('postalcode')):
        return ICONS["code"]
    if tag_lower in ['link', 'linkage', 'url']:
        return ICONS["url"]
    if 'characterstring' in tag_lower or 'text' in tag_lower:
        return ICONS["text"]
        
    return ICONS["default"]

def format_tag_for_markdown(tag: str) -> str:
    """
    Removes the namespace from the tag for cleaner output.
    """
    return tag.rsplit('}', 1)[-1] if '}' in tag else tag

def _children(element: ElementBase) -> List[ElementBase]:
    """The child elements, without the comments and processing instructions between them."""
    return [child for child in element if isinstance(child.tag, str)]

def _text_of(element: ElementBase) -> str:
    """The text of a leaf, whole even where a comment or processing instruction splits it."""
    parts = [element.text] + [node.tail for node in element if not isinstance(node.tag, str)]
    return ''.join(part or '' for part in parts).strip()

_XML_ENTITIES = {'lt': '<', 'gt': '>', 'amp': '&', 'apos': "'", 'quot': '"'}
#: The characters that XML has. A lone surrogate, for one, could not even be written to a report.
_XML_CHARACTER = re.compile('[\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')

def _decoded(text: str) -> str:
    """
    The value of a GDAL_METADATA item as GDAL reads it.

    GDAL escapes a value itself before it writes it as XML, which escapes it once more, and
    undoes both when it reads. A number that names no character stays as it is.

    Example:
        >>> _decoded('R&amp;amp;G'), _decoded('5 &lt; 6 &#109;')
        ('R&amp;G', '5 < 6 m')
    """
    def character(match: re.Match) -> str:
        name = match[1]
        if name in _XML_ENTITIES:
            return _XML_ENTITIES[name]
        code = int(name[2:], 16) if name[1] in 'xX' else int(name[1:])
        return chr(code) if code <= sys.maxunicode and _XML_CHARACTER.match(chr(code)) else match[0]
    return re.sub(r'&(lt|gt|amp|apos|quot|#[xX][0-9a-fA-F]{1,8}|#[0-9]{1,8});', character, text)

def _indent(level: int, is_html: bool) -> str:
    # A browser collapses ordinary spaces.
    return ('\u00a0' * 4 if is_html else '  ') * level

def _create_attribute_rows(attributes: Dict[str, str], level: int, is_html: bool) -> List[str]:
    """Creates a list of markdown table rows for an element's attributes."""
    return [table_row([f"{_indent(level + 1, is_html)}{ICONS['attr']} {format_tag_for_markdown(attr)}", value])
            for attr, value in attributes.items()]

def traverse_and_print(element: ElementBase, level: int = 0, is_html: bool = False) -> List[str]:
    """
    Recursively traverses the XML tree and returns a list of table rows.
    """
    rows: List[str] = []
    indent = _indent(level, is_html)
    tag = format_tag_for_markdown(element.tag)
    children = _children(element)

    # Simplification for code attributes
    is_code_simplifiable = (
        tag.lower().endswith('code') and
        'codeListValue' in element.attrib
    )

    # Check for simplification: element with a single child of a specific type and no attributes on the child
    is_child_simplifiable = (
        len(children) == 1 and
        format_tag_for_markdown(children[0].tag).lower() in SIMPLIFIABLE_CHILD_TAGS and
        not children[0].attrib and not _children(children[0])
    )

    if is_code_simplifiable:
        icon = get_icon_for_tag(tag)
        rows.append(table_row([f"{indent}{icon} {tag}", element.attrib['codeListValue']]))

    elif is_child_simplifiable:
        # Treat as a leaf node with the child's text
        child = children[0]
        child_tag = format_tag_for_markdown(child.tag)
        icon = get_icon_for_tag(child_tag) # Use child's tag for the icon
        if 'link' in tag or 'url' in tag or 'href' in tag:
            icon = ICONS['url']
        rows.append(table_row([f"{indent}{icon} {tag}", _text_of(child)]))
        rows.extend(_create_attribute_rows(element.attrib, level, is_html))

    elif children:
        # Element with children (parent node)
        rows.append(table_row([f"{indent}{ICONS['parent']} {tag}", '']))
        rows.extend(_create_attribute_rows(element.attrib, level, is_html))

        # Recursively process children
        for child in children:
            rows.extend(traverse_and_print(child, level + 1, is_html))
            
    else:
        # Element with no children (leaf node)
        icon = get_icon_for_tag(tag)
        rows.append(table_row([f"{indent}{icon} {tag}", _text_of(element)]))
        rows.extend(_create_attribute_rows(element.attrib, level, is_html))

    return rows

def format_value(value: Any) -> str:
    """Formats a number for display; any other value becomes its text, unchanged."""
    if isinstance(value, int) :
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:z,.7g}"
    return str(value)

def citation_fields(text: Any) -> List[str]:
    """
    The fields of a GeoTIFF citation, which a pipe separates.

    Example:
        >>> citation_fields('NAD83 / UTM zone 10N|NAD83||')
        ['NAD83 / UTM zone 10N', 'NAD83']
    """
    return [field.strip() for field in str(text).split('|') if field.strip()]

def format_citation(text: Any) -> Markup:
    """Formats a citation for in-table display, one line per field."""
    return Markup('<br>'.join(literal(field) for field in citation_fields(text)))

def gdal_metadata_to_markdown_table(root: ElementBase, sample_color_map: Optional[Dict[str, str]] = None, enable_styling: bool = False) -> str:
    """
    Converts a GDALMetadata XML element into a flat Markdown table.
    """
    items_data: List[Dict[str, Any]] = []
    all_attrs: Set[str] = set()
    for item in root.findall('Item'):
        attrs = dict(item.attrib)
        all_attrs.update(attrs.keys())
        items_data.append({'attrs': attrs, 'value': _decoded(_text_of(item))})

    if not items_data:
        return ""

    # Define header order: 'name' first, then other attributes alphabetically, then 'value'
    other_attrs = sorted([attr for attr in all_attrs if attr != 'name'])
    headers: List[str] = []
    if 'name' in all_attrs:
        headers.append('name')
    headers.extend(other_attrs)
    headers.append('value')

    # Build table header and separator
    header_line = table_row(headers)
    separator_line = f"|{'|'.join(['---'] * len(headers))}|"
    
    # Build table rows
    table_rows: List[str] = [header_line, separator_line]
    for item in items_data:
        row_values = [item['attrs'].get(h, '') for h in headers if h != 'value'] + [item['value']]

        # Check for color application
        sample_val = item['attrs'].get('sample')
        color = None
        if sample_val and sample_color_map and enable_styling:
            sample_val = sample_val.strip()
            color = sample_color_map.get(sample_val)

        table_rows.append(table_row(colored(value, color) for value in row_values))
        
    return "\n".join(table_rows) + "\n"

def xml_to_markdown(xml_content: bytes | str, sample_color_map: Optional[Dict[str, str]] = None, enable_styling: bool = False) -> str:
    """
    Converts XML content (bytes or string) to a Markdown table.
    """
    try:
        # Determine output format from context
        is_html = output_format_context.get() == 'html'
        
        # Handle both bytes and string input
        parser = untrusted_parser(recover=True, remove_comments=False, remove_pis=False)
        if isinstance(xml_content, str):
            # If string, let lxml handle encoding
            
            # Ensure the XML declaration matches the UTF-8 encoding we are about to use.
            # If the original string had encoding="ISO-8859-1", lxml would misinterpret
            # our UTF-8 bytes as Latin-1, causing mojibake.
            if '<?xml' in xml_content[:100]:
                import re
                xml_string_for_parsing = re.sub(
                    r'(<\?xml[^>]+encoding\s*=\s*["\'])([^"\']+)(["\'][^>]*\?>)',
                    r'\g<1>utf-8\g<3>',
                    xml_content,
                    count=1,
                    flags=re.IGNORECASE
                )
            else:
                xml_string_for_parsing = xml_content

            root = etree.fromstring(xml_string_for_parsing.encode('utf-8'), parser=parser)
        else:
            # If bytes, lxml will detect encoding from XML declaration
            root = etree.fromstring(xml_content, parser=parser)

        if format_tag_for_markdown(root.tag) == 'GDALMetadata':
            return gdal_metadata_to_markdown_table(root, sample_color_map, enable_styling)

        header = "| Name | Value |\n|---|---|"
        table_rows = traverse_and_print(root, 0, is_html)
        
        return f"{header}\n" + "\n".join(table_rows) + "\n"

    except etree.XMLSyntaxError as e:
        return literal(f"Error parsing XML string: {e}")
    except Exception as e:
        return literal(f"An unexpected error occurred: {e}")
