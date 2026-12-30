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
The unit of a raster's values, from the input to the output of an optimize run.

GDAL keeps a band's unit in an item of its own. Where there is none, it answers with the
unit of the vertical frame of a compound CRS. So a unit is either a statement about the
values, or only a consequence of the frame -- and then it goes when the frame goes, and
changes when the frame changes, although the values stay what they were. Both optimize paths
therefore settle the units here, from the input and before any work starts, write them last,
and read them back.

A unit is stated, never converted: nothing in this module touches a pixel.

Functions:
    parse_units: ``'m,m2'`` as a list, one unit per band.
    resolve_units: The unit each band of the output will state, and where it comes from.
    describe_units: A list of units on one line, for the log and the reports.
    get_units: The units of an open dataset, as GDAL reports them.
    set_units: State the units on the bands of an open dataset.
    read_units: The units a file states by itself, whatever its .aux.xml says.
    check_written_units: Raise when a unit did not arrive in the output.
"""

import logging
from itertools import zip_longest
from pathlib import Path
from typing import List, Optional, Sequence, Tuple, Union

from osgeo import gdal, osr

from gttk.utils.exceptions import ProcessingStepFailedError
from gttk.utils.optimize_constants import ProductType as PT

logger = logging.getLogger(__name__)

#: What ``--unit`` takes for "state no unit", as ``--decimals none`` rounds nothing.
NO_UNIT = 'none'

FOOT = 0.3048
US_SURVEY_FOOT = 1200 / 3937

#: Lengths by the names in use for them, in lower case, as factors to the meter. Only an
#: elevation model needs them: its unit has to agree with its vertical frame.
UNIT_TO_METER = {name: factor for factor, names in {
    1.0: ('m', 'metre', 'metres', 'meter', 'meters'),
    0.1: ('dm', 'decimetre', 'decimetres', 'decimeter', 'decimeters'),
    0.01: ('cm', 'centimetre', 'centimetres', 'centimeter', 'centimeters'),
    0.001: ('mm', 'millimetre', 'millimetres', 'millimeter', 'millimeters'),
    1000.0: ('km', 'kilometre', 'kilometres', 'kilometer', 'kilometers'),
    FOOT: ('ft', 'foot', 'feet', 'international foot', 'international feet'),
    US_SURVEY_FOOT: ('ftus', 'us-ft', 'us_ft', 'us survey foot', 'us survey feet', 'us foot', 'foot_us', 'survey foot'),
}.items() for name in names}

#: Two factors this close are the same unit, written with fewer digits.
SAME_UNIT = 1e-7
#: The two feet differ by 2 parts per million, less than 2 cm on the highest mountain, and
#: many files say 'ft' for either: worth a warning, not a failure.
THE_TWO_FEET = 3e-6


def parse_units(text: str) -> List[str]:
    """
    The units of a ``--unit`` argument: one, or a list separated by commas.

    ``none`` stands for no unit and becomes an empty string, which is how GDAL says it.

    Raises:
        ValueError: when an entry is blank, which could mean either.

    Example:
        >>> parse_units('m'), parse_units('degree, percent'), parse_units('m,none')
        (['m'], ['degree', 'percent'], ['m', ''])
    """
    units = [entry.strip() for entry in str(text).split(',')]
    if not all(units):
        raise ValueError(f"--unit '{text}' has an empty entry. Use '{NO_UNIT}' for a band without a unit.")
    return ['' if unit.lower() == NO_UNIT else unit for unit in units]


def describe_units(units: Sequence[str]) -> str:
    """
    Units on one line: a single one where all bands agree, ``none`` where there is none.

    Example:
        >>> describe_units(['m', 'm']), describe_units(['m', 'm2', '']), describe_units([''])
        ('m', 'm, m2, none', 'none')
    """
    names = [unit or NO_UNIT for unit in units]
    return names[0] if len(set(names)) == 1 else ', '.join(names)


def _vertical_unit(srs: Optional[osr.SpatialReference]) -> Optional[Tuple[str, float]]:
    """Name and factor to the meter of the unit an SRS counts heights in, or None without heights."""
    if srs is None:
        return None
    if srs.IsCompound():
        return srs.GetAttrValue('VERT_CS|UNIT') or 'unknown', srs.GetTargetLinearUnits('VERT_CS')
    if srs.IsGeographic() and srs.GetAxesCount() == 3:
        # Ellipsoidal heights. GDAL reports no unit for this axis; EPSG has them in meters.
        return 'metre', 1.0
    return None


def _check_against_frame(unit: str, factor: Optional[float], srs: osr.SpatialReference) -> None:
    """The heights of an elevation model have to be in the unit its vertical frame counts in."""
    frame = _vertical_unit(srs)
    if frame is None or not unit or unit.lower() == frame[0].lower():
        return
    frame_unit, frame_factor = frame
    frame_name = srs.GetAttrValue('VERT_CS') or srs.GetName()
    if factor is None:
        logger.warning(f"GTTK does not know the unit '{unit}' and cannot compare it with the vertical frame "
                       f"'{frame_name}', which counts in {frame_unit}. It is written as stated.")
        return
    difference = abs(factor - frame_factor) / frame_factor
    if difference <= SAME_UNIT:
        return
    if difference <= THE_TWO_FEET:
        logger.warning(f"The heights are in '{unit}', and the vertical frame '{frame_name}' counts in {frame_unit}: "
                       f"2 parts per million apart, or 2 cm in 10 km. The unit is written as stated.")
        return
    raise ProcessingStepFailedError(
        f"The heights are in '{unit}', but the vertical frame '{frame_name}' counts in {frame_unit}: the output would "
        f"state wrong heights. Name the frame of these heights with --vertical-srs, or, if the unit is the wrong "
        f"statement, the right one with --unit.")


def resolve_units(product_type: Optional[str], stated: Optional[str], source_units: Sequence[str],
                  source_srs: Optional[osr.SpatialReference] = None,
                  target_srs: Optional[osr.SpatialReference] = None) -> Tuple[List[str], Optional[str]]:
    """
    The unit each band of the output will state; an empty string states none.

    Without ``--unit`` every band keeps the unit of the input. A unit GDAL knows only from
    the vertical frame is kept where the values are heights or errors of heights; for other
    products it would call class codes, colors or slopes meters, so it is left out.

    Args:
        product_type: One of the ``--product-type`` choices.
        stated: The ``--unit`` argument, or None when it was not given.
        source_units: The input's units as GDAL reports them, one for each band of the output.
        source_srs: The SRS of the input.
        target_srs: The SRS of the output.

    Returns:
        The units, and a note on their origin for the settings block, unless it is the usual
        "inherited from the input file".

    Raises:
        ProcessingStepFailedError: when the stated units do not fit the number of bands, or
            the unit of an elevation model contradicts its vertical frame.

    Example:
        >>> resolve_units('scientific', None, ['degree', ''])
        (['degree', ''], None)
        >>> resolve_units('scientific', 'degree,percent', ['', ''])
        (['degree', 'percent'], 'set by you; no value is converted')
    """
    source_frame = _vertical_unit(source_srs)
    note = None

    if stated is not None:
        units = parse_units(stated)
        if len(units) == 1:
            units = units * len(source_units)
        elif len(units) != len(source_units):
            raise ProcessingStepFailedError(
                f"--unit names {len(units)} units ({stated}), but the output has {len(source_units)} "
                f"band{'s' if len(source_units) != 1 else ''}. Name one for all bands, or one for each.")
        from_frame = [False] * len(units)
        note = 'set by you; no value is converted'
    else:
        units = list(source_units)
        from_frame = [bool(unit) and source_frame is not None and unit.lower() == source_frame[0].lower()
                      for unit in units]
        if any(from_frame) and product_type in (PT.DEM.value, PT.ERROR.value):
            note = "from the input's vertical frame"
        elif any(from_frame):
            logger.info(f"The unit '{source_frame[0]}' belongs to the input's vertical frame, not to the values of a "
                        f"'{product_type}' raster, and is not carried on. --unit states one.")
            note = "only the input's vertical frame has one"
            units = ['' if frame_only else unit for unit, frame_only in zip(units, from_frame)]

    if product_type == PT.DEM.value and target_srs is not None:
        for unit, frame_only in dict.fromkeys(zip(units, from_frame)):      # one message per unit, not per band
            factor = source_frame[1] if frame_only and source_frame else UNIT_TO_METER.get(unit.lower())
            _check_against_frame(unit, factor, target_srs)

    if product_type == PT.ERROR.value and not all(units):
        logger.warning("This error raster states no unit, so nothing in the file says what its numbers are. "
                       "State one with --unit, for example --unit m.")
    return units, note


def get_units(ds: gdal.Dataset, without_alpha: bool = False) -> List[str]:
    """
    The units of an open dataset as GDAL reports them, band by band.

    Args:
        ds: The dataset.
        without_alpha: Leave out the first alpha band, which becomes a mask in the output.
    """
    bands = [ds.GetRasterBand(i) for i in range(1, ds.RasterCount + 1)]
    if without_alpha:
        alpha = next((i for i, band in enumerate(bands) if band.GetColorInterpretation() == gdal.GCI_AlphaBand), None)
        if alpha is not None:
            del bands[alpha]
    return [band.GetUnitType() or '' for band in bands]


def set_units(ds: gdal.Dataset, units: Sequence[str]) -> None:
    """State one unit per band on an open dataset; an empty string removes the statement."""
    for index, unit in enumerate(units, start=1):
        ds.GetRasterBand(index).SetUnitType(unit)


def read_units(path: Union[str, Path]) -> List[str]:
    """The units a file states by itself: a sidecar beside it is not consulted."""
    with gdal.config_option('GDAL_PAM_ENABLED', 'NO'):
        ds = gdal.Open(str(path))
        if ds is None:
            raise ProcessingStepFailedError(f"Could not reopen {path} to check its units.")
        return get_units(ds)


def check_written_units(written: Sequence[str], meant: Sequence[str], path: Union[str, Path]) -> None:
    """
    Compare the units found in the output with the ones it was meant to state.

    Where none was meant there is nothing to compare: beside a vertical frame GDAL answers
    with the unit of the frame, as for every elevation model without an item of its own. Case
    does not count, because GDAL then also answers ``metre`` where ``Metre`` was written.

    Raises:
        ProcessingStepFailedError: naming every band whose unit is missing or different.

    Example:
        >>> check_written_units(['metre', 'metre'], ['Metre', ''], 'dem.tif')
        >>> check_written_units([''], ['m'], 'dem.tif')
        Traceback (most recent call last):
        ...
        gttk.utils.exceptions.ProcessingStepFailedError: The unit did not arrive in dem.tif, which itself was written: band 1 should state 'm' and states none.
    """
    wrong = [f"band {i} should state '{unit}' and states {repr(found) if found else 'none'}"
             for i, (found, unit) in enumerate(zip_longest(written, meant, fillvalue=''), start=1)
             if unit and found.lower() != unit.lower()]
    if wrong:
        raise ProcessingStepFailedError(
            f"The unit did not arrive in {path}, which itself was written: {'; '.join(wrong)}.")
