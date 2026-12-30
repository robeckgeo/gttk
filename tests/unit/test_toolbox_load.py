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
Load the ArcGIS toolbox the way ArcGIS Pro does -- by executing the ``.pyt`` -- and
build every dialog, with ``arcpy`` replaced by a stub that records what the toolbox
asks of it.

Nothing else in the suite executes the ``.pyt``, so until now a load-time error was
only ever discovered inside ArcGIS Pro.  Each scenario runs in a subprocess because
the toolbox may deliberately drop ``gttk`` from ``sys.modules`` (see
``_prefer_this_checkout``), which must not touch the modules this process holds.
"""

import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from osgeo import gdal

from gttk.utils.section_registry import ALL_SECTIONS, ANALYST_SECTIONS, PRODUCER_SECTIONS
from tests.fixtures.mock_geotiff_factory import MockGeoTIFF

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PYT = ROOT / 'toolbox' / 'GTTK_Toolbox.pyt'

# Executed in a subprocess: a minimal arcpy, then the toolbox, then the scenario.
HARNESS = textwrap.dedent('''
    import copy, importlib.util, json, os, sys, types
    from importlib.machinery import SourceFileLoader

    class _Filter:
        def __init__(self): self.type = None; self.list = []

    class Parameter:
        def __init__(self, displayName=None, name=None, datatype=None, parameterType=None,
                     direction=None, category=None, multiValue=False):
            self.displayName, self.name, self.parameterType = displayName, name, parameterType
            self.category, self.filter, self.value, self.enabled = category, _Filter(), None, True
            self.direction, self.message = direction, None
        @property
        def value(self): return self._value
        @value.setter
        def value(self, value):             # a parameter is altered until it is emptied again
            self._value, self.altered, self.hasBeenValidated = value, value not in (None, ""), False
        @property
        def valueAsText(self):
            return None if self.value is None else ";".join(map(str, self.value)) if isinstance(self.value, list) else str(self.value)
        def setErrorMessage(self, m): self.message = ["error", m]
        def setWarningMessage(self, m): self.message = ["warning", m]
        def clearMessage(self): self.message = None

    messages = []
    arcpy = types.ModuleType('arcpy')
    arcpy.Parameter = Parameter
    arcpy.AddMessage = lambda m: messages.append(('message', m))
    arcpy.AddWarning = lambda m: messages.append(('warning', m))
    arcpy.AddError = lambda m: messages.append(('error', m))
    sys.modules['arcpy'] = arcpy

    class Messages:
        def __init__(self): self.said = []
        def addMessage(self, message): self.said.append(["message", message])
        def addWarningMessage(self, message): self.said.append(["warning", message])
        def addErrorMessage(self, message): self.said.append(["error", message])

    # How ArcGIS Pro treats a tool: measured with Pro 3.7.1 for a script, and as Esri documents
    # it for a dialog. Every step gets a tool object of its own.
    EMPTY = (None, "", "#")                     # in a script all three ask for the default

    def check(cls, params, validated):
        cls().updateParameters(params)
        cls().updateMessages(params)
        for p in params: p.hasBeenValidated = validated

    def open_dialog(cls):
        params = cls().getParameterInfo()
        for p in params: p.altered = False                      # a default is no choice
        check(cls, params, validated=True)
        return params

    def enter(cls, params, index, value):
        """The user changes one field."""
        params[index].value = value
        check(cls, params, validated=True)

    def execute(cls, params):
        said = Messages()
        cls().execute(params, said)
        return said.said

    def call_from_script(cls, params=None, **values):
        """Three checks, then the run. What the script gave is put in again before the second
        check, whatever the first made of it. In the third all of it counts as validated."""
        if params is None:
            params = cls().getParameterInfo()
            for p in params: p.altered = False
        for number in (1, 2, 3):
            for p in params:
                if number < 3 and values.get(p.name) not in EMPTY: p.value = values[p.name]
                if number > 1: p.altered = p.value not in EMPTY
            check(cls, params, validated=number > 1)
        return execute(cls, params)

    def form_from_history(cls, values):
        """The form of an earlier run: all of its values are there before the first check."""
        params = cls().getParameterInfo()
        for index, value in values.items(): params[index].value = value
        for p in params: p.altered = p.value not in EMPTY
        return params

    def press_run(cls, params, checks="as in a script"):
        """How a dialog hands its form over could not be measured, so there are three ways."""
        params = copy.deepcopy(params)
        for p in params: p.hasBeenValidated = False
        if checks == "as in a script":
            return call_from_script(cls, params, **{p.name: p.value for p in params})
        if checks == "once more":
            check(cls, params, validated=True)
        return execute(cls, params)

    def load(pyt):
        loader = SourceFileLoader('GTTK_Toolbox', pyt)
        spec = importlib.util.spec_from_loader('GTTK_Toolbox', loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    SCENARIO
''')


def run(scenario, env=None):
    script = HARNESS.replace('SCENARIO', textwrap.dedent(scenario))
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                            cwd=ROOT, env={**dict(__import__('os').environ), **(env or {})},
                            timeout=300)
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


class TestToolboxLoads:
    @pytest.mark.parametrize('lang', ['en', 'es'])
    def test_every_dialog_builds_in_each_language(self, lang):
        report = run(f'''
            module = load({str(PYT)!r})
            toolbox = module.Toolbox()
            dialogs = {{}}
            for cls in toolbox.tools:
                tool = cls()
                params = tool.getParameterInfo()
                dialogs[cls.__name__] = [tool.label, len(params),
                                         all(isinstance(p.displayName, str) and p.displayName for p in params)]
            print(json.dumps({{"language": module.LANG, "toolbox": toolbox.label, "dialogs": dialogs,
                               "errors": [m for kind, m in messages if kind == "error"]}}))
        ''', env={'GTTK_LANG': lang})
        assert report['errors'] == []
        assert report['language'] == lang
        assert {name: n for name, (_, n, _) in report['dialogs'].items()} == {
            'OptimizeCompression': 29, 'ReadMetadata': 30, 'CompareCompression': 6,
            'TestCompression': 8, 'ValidateMetadata': 11}
        assert all(ok for _, _, ok in report['dialogs'].values())
        expected_label = 'Optimizar compresión' if lang == 'es' else 'Optimize Compression'
        assert report['dialogs']['OptimizeCompression'][0] == expected_label

    def test_no_dialog_opens_with_a_path_that_a_new_clone_lacks(self):
        """ArcGIS refuses to run a tool while a folder in its form does not exist: ERROR 000732.
        Test Compression opened with ``temp`` in the checkout, which git ignores."""
        paths = run(f'''
            module = load({str(PYT)!r})
            print(json.dumps([[cls.__name__, p.name, p.value] for cls in module.Toolbox().tools
                              for p in open_dialog(cls) if p.direction == "Input" and isinstance(p.value, str) and os.path.isabs(p.value)]))
        ''')
        assert [(tool, name) for tool, name, _ in paths] == [('ValidateMetadata', 'rules_dir')]
        for tool, name, path in paths:
            assert subprocess.run(['git', 'ls-files', path], cwd=ROOT, capture_output=True, text=True).stdout, f'{name} of {tool}: {path}'

    def test_product_type_drives_the_optimize_dialog(self):
        report = run(f'''
            module = load({str(PYT)!r})
            PT, CA = module.PT, module.CA
            tool = module.OptimizeCompression
            params = open_dialog(tool)
            opening = params[6].value
            enter(tool, params, 2, module.PRODUCT_TYPE.label(PT.IMAGE.value))
            imagery = params[6].value
            enter(tool, params, 2, "Modelo de error")    # a Spanish label in an English session
            error = [params[8].value, params[23].value]
            enter(tool, params, 8, "2 - Diferenciación horizontal")
            print(json.dumps({{"opening": opening, "imagery": imagery, "error": error,
                               "settled": [params[2].value, params[8].value],
                               "nodata_enabled_for_imagery": params[5].enabled}}))
        ''', env={'GTTK_LANG': 'en'})
        assert report['opening'] == 'DEFLATE'
        assert report['imagery'] == 'JPEG'
        assert report['error'] == ['1 - None', 'NEAREST']
        assert report['settled'] == ['Error Model', '2 - Horizontal differencing']

    def test_thematic_data_leave_the_raster_type_to_the_input(self, tmp_path):
        """What the dialog hands over counts as the user's choice and would override the
        input's PixelIsPoint, so the box stays empty until somebody picks a value."""
        source = tmp_path / 'mask.tif'
        MockGeoTIFF(width=16, height=16, data_type=gdal.GDT_Byte).save_to_file(source)
        report = run(f'''
            module = load({str(PYT)!r})
            PT, given, report = module.PT, [], {{}}
            module.oc.optimize_compression = given.append
            tool = module.OptimizeCompression
            params = open_dialog(tool)
            enter(tool, params, 0, {str(source)!r})
            enter(tool, params, 1, {str(tmp_path / 'out.tif')!r})
            enter(tool, params, 4, params[4].filter.list[0])
            for name, product_type, choice in (("dem", PT.DEM, None), ("thematic", PT.THEMATIC, None),
                                               ("chosen", PT.THEMATIC, "PixelIsArea")):
                enter(tool, params, 2, module.PRODUCT_TYPE.label(product_type.value))
                if choice:
                    enter(tool, params, 3, choice)
                press_run(tool, params)
                report[name] = [params[3].value, "raster_type" in given[-1].explicit_fields]
            print(json.dumps(report))
        ''', env={'GTTK_LANG': 'en'})
        assert report == {'dem': ['PixelIsPoint', True], 'thematic': [None, False], 'chosen': ['PixelIsArea', True]}


class TestTheOptimizeDialogRuns:
    """What the dialog hands over, and what it says afterwards."""

    def hand_over(self, tmp_path, runs, status=0, **run_settings):
        """Run the dialog for every entry of ``runs``: a product type, and the fields that the
        user changes, by position. The tool itself is replaced; it returns ``status``."""
        source = tmp_path / 'in.tif'
        MockGeoTIFF(width=16, height=16).save_to_file(source)
        return run(f'''
            module = load({str(PYT)!r})
            given, report = [], {{}}
            module.oc.optimize_compression = lambda args: given.append(args) or {status}
            tool = module.OptimizeCompression
            for name, (product_type, choices) in {runs!r}.items():
                params = open_dialog(tool)
                enter(tool, params, 0, {str(source)!r})
                enter(tool, params, 1, {str(tmp_path / 'out.tif')!r})
                enter(tool, params, 2, module.PRODUCT_TYPE.label(product_type))
                enter(tool, params, 4, params[4].filter.list[0])
                for index, value in choices.items():
                    enter(tool, params, index, value)
                said = press_run(tool, params, **{run_settings!r})
                args = given[-1]
                report[name] = {{**{{key: value for key, value in vars(args).items() if isinstance(value, (str, int, float, type(None)))}},
                                 "chosen": sorted(args.explicit_fields), "said": said}}
            print(json.dumps(report))
        ''', env={'GTTK_LANG': 'en'})

    def test_what_the_dialog_filled_in_is_no_choice(self, tmp_path):
        """The input can call for another value: a raster with a palette for NEAREST. That is
        an error when the user chose a kernel that blends, so a pre-filled one must not count."""
        report = self.hand_over(tmp_path, {
            'dem': ('dem', {}), 'error': ('error', {}), 'scientific': ('scientific', {}),
            'chosen': ('scientific', {8: '2 - Horizontal differencing', 23: 'AVERAGE'})})
        settings = {name: (values['predictor'], values['overview_resampling'],
                           [field for field in ('predictor', 'overview_resampling') if field in values['chosen']])
                    for name, values in report.items()}
        assert settings == {
            'dem': (2, 'BILINEAR', []), 'error': (1, 'NEAREST', []), 'scientific': (3, 'BILINEAR', []),
            'chosen': (2, 'AVERAGE', ['predictor', 'overview_resampling'])}

    def test_the_quality_in_the_box_is_no_choice(self, tmp_path):
        """JXL keeps floating-point values only at 100. A chosen quality below that fails the run,
        and the 90 that the dialog opens with would have failed every one."""
        report = self.hand_over(tmp_path, {'jpeg': ('image', {}), 'jxl': ('image', {6: 'JXL'}),
                                           'typed': ('image', {6: 'JXL', 7: 95}), 'dem': ('dem', {})})
        assert {name: (values['quality'], 'quality' in values['chosen']) for name, values in report.items()} == {
            'jpeg': (90, False), 'jxl': (90, False), 'typed': (95, True), 'dem': (None, False)}

    @pytest.mark.parametrize('checks', ['as in a script', 'once more', 'none'])
    def test_an_empty_box_says_no_rounding(self, tmp_path, checks):
        """It took the default instead, and no other field could turn the rounding off. ArcGIS
        may check the form again when it runs, which must not fill the box again."""
        rounding = lambda values: (values['decimals'], 'decimals' in values['chosen'])
        report = self.hand_over(tmp_path, {
            'dem': ('dem', {}), 'error': ('error', {}), 'scientific': ('scientific', {}), 'image': ('image', {}),
            'dem emptied': ('dem', {11: None}), 'error emptied': ('error', {11: None}), 'dem typed': ('dem', {11: 3}),
            'lerc': ('dem', {6: 'LERC'}), 'emptied, then another codec': ('dem', {11: None, 6: 'ZSTD'})}, checks=checks)
        assert {name: rounding(values) for name, values in report.items()} == {
            'dem': (2, False), 'error': (1, False), 'scientific': ('none', False), 'image': (None, False),
            'dem emptied': ('none', True), 'error emptied': ('none', True), 'dem typed': (3, True),
            'lerc': (None, False), 'emptied, then another codec': ('none', True)}

    def test_the_overviews_follow_the_predictor_that_nobody_chose(self, tmp_path):
        """Unrounded errors are floats of full precision, and their overviews too: predictor 3."""
        report = self.hand_over(tmp_path, {
            'rounded': ('error', {}), 'unrounded': ('error', {11: None}),
            'both shown': ('error', {8: '2 - Horizontal differencing'}), 'overviews only': ('error', {25: '2 - Horizontal differencing'})})
        assert {name: (values['predictor'], values['overview_predictor'], 'overview_predictor' in values['chosen'])
                for name, values in report.items()} == {
            'rounded': (1, 1, False), 'unrounded': (3, 3, False), 'both shown': (2, 1, True), 'overviews only': (1, 2, True)}

    def test_the_unit_is_handed_over_as_typed_and_an_empty_field_says_nothing(self, tmp_path):
        report = self.hand_over(tmp_path, {'empty': ('error', {}), 'cleared': ('error', {28: ''}),
                                           'typed': ('error', {28: 'm'}), 'two': ('scientific', {28: 'degree, percent'})})
        assert {name: (values['unit'], 'unit' in values['chosen']) for name, values in report.items()} == {
            'empty': (None, False), 'cleared': (None, False), 'typed': ('m', True), 'two': ('degree, percent', True)}

    @pytest.mark.parametrize('lang', ['en', 'es'])
    def test_a_blank_entry_in_the_unit_is_reported_at_the_field(self, lang):
        report = run(f'''
            module = load({str(PYT)!r})
            tool, report = module.OptimizeCompression(), {{}}
            for text in (None, "", "m", "m,none", "m,,ft"):
                params, said = tool.getParameterInfo(), []
                params[28].setErrorMessage = said.append
                params[28].value = text
                tool.updateMessages(params)
                report[str(text)] = said
            print(json.dumps(report))
        ''', env={'GTTK_LANG': lang})
        blank = report.pop('m,,ft')
        assert set(map(tuple, report.values())) == {()}
        assert len(blank) == 1 and "'m,,ft'" in blank[0] and "'none'" in blank[0]
        assert blank[0].startswith('La unidad' if lang == 'es' else 'The unit')

    def test_a_run_that_reports_a_failure_does_not_end_as_a_success(self, tmp_path):
        """A folder run goes on after a file that fails, and says so with its status."""
        said = self.hand_over(tmp_path, {'folder': ('error', {})}, status=1)['folder']['said']
        assert [message for kind, message in said if kind == 'error'] == [
            'Some files could not be optimized. The messages above name them.']
        assert not any('successfully' in message or 'to the map' in message for _, message in said)

        said = self.hand_over(tmp_path, {'file': ('error', {})})['file']['said']
        assert ['message', 'Tool completed successfully.'] in said and not any(kind == 'error' for kind, _ in said)


class TestTheFieldsThatFollow:
    """The dialog remembered the last product type for the whole session, in every window and script."""

    def test_every_dialog_opens_with_all_of_its_defaults(self):
        """The next one with the same product type had no overview settings."""
        report = run(f'''
            module = load({str(PYT)!r})
            tool, seen = module.OptimizeCompression, []
            for choice in ("image", "dem", None):
                params = open_dialog(tool)
                seen.append([p.value for p in params])
                enter(tool, params, 2, module.PRODUCT_TYPE.label(choice)) if choice else None
            enter(tool, params, 2, module.PRODUCT_TYPE.label("dem"))        # chosen, instead of untouched
            print(json.dumps({{"seen": seen, "dem": [p.value for p in params]}}))
        ''')
        assert report['seen'][0] == report['seen'][1] == report['seen'][2] == report['dem']
        assert None not in report['dem'][23:28]

    def test_a_new_codec_brings_its_level_and_its_overviews(self):
        """Overviews stayed with the old codec: floats of full precision under a LERC raster."""
        report = run(f'''
            module = load({str(PYT)!r})
            tool, report = module.OptimizeCompression, {{}}
            params = open_dialog(tool)
            enter(tool, params, 11, 3)
            for codec in ("ZSTD", "LERC", "LZW", "DEFLATE"):
                enter(tool, params, 6, codec)
                report[codec] = [params[index].value for index in (9, 24, 25, 11)]
            print(json.dumps(report))
        ''', env={'GTTK_LANG': 'en'})
        horizontal = '2 - Horizontal differencing'
        assert report == {'ZSTD': [9, 'ZSTD', horizontal, 3], 'LERC': [None, 'LERC', None, 3],
                          'LZW': [None, 'LZW', horizontal, 3], 'DEFLATE': [6, 'DEFLATE', horizontal, 3]}

    def test_a_form_that_is_opened_from_the_history_keeps_its_values(self):
        report = run(f'''
            module = load({str(PYT)!r})
            tool = module.OptimizeCompression
            open_dialog(tool)                                   # another window of the session, on DEM
            params = form_from_history(tool, {{2: module.PRODUCT_TYPE.label("error"), 6: "ZSTD", 9: 15, 11: None, 23: "AVERAGE"}})
            before = [p.value for p in params]
            check(tool, params, validated=True)
            print(json.dumps([before, [p.value for p in params]]))
        ''')
        assert report[0] == report[1]


class TestTheOptimizeToolInAScript:
    """arcpy.gttk.OptimizeCompression(...), and a run that is copied as a Python command."""

    CALLS = {
        'the least': {}, 'codec': {'algorithm': 'ZSTD'}, 'codec without a level': {'algorithm': 'LERC'},
        'codec and decimals': {'algorithm': 'ZSTD', 'decimals': 3}, 'type': {'product_type': 'error'},
        'the same call again': {'product_type': 'error'},
        'type and codec': {'product_type': 'error', 'algorithm': 'ZSTD', 'decimals': 3},
        'codec and level': {'algorithm': 'ZSTD', 'level': 15},
        'type and level': {'product_type': 'scientific', 'level': 3, 'overview_resampling': 'AVERAGE'},
        'image': {'product_type': 'image'}, 'image, lossless': {'product_type': 'image', 'algorithm': 'ZSTD', 'level': 19},
        'classes': {'product_type': 'thematic', 'raster_type': 'point'}, 'classes, plain': {'product_type': 'thematic'},
        'the same type again': {'product_type': 'thematic'}, 'back to the least': {}}

    def test_a_call_does_what_the_command_line_does(self, tmp_path):
        """A second call with the same product type got the defaults of an elevation model, a level
        was lost when the codec was not the one of the type, and the overviews kept the old codec."""
        MockGeoTIFF(width=16, height=16).save_to_file(tmp_path / 'in.tif')
        report = run(f'''
            module = load({str(PYT)!r})
            from pathlib import Path
            from gttk.utils.script_arguments import OptimizeArguments
            given, wrong = [], {{}}
            module.oc.optimize_compression = lambda args: given.append(args) or 0
            paths = {{"input_path": {str(tmp_path / 'in.tif')!r}, "output_path": {str(tmp_path / 'out.tif')!r}}}
            points = {{"point": "PixelIsPoint", "area": "PixelIsArea"}}
            for name, values in {self.CALLS!r}.items():
                dem = values.get("product_type", "dem") == "dem"
                call = {{**paths, **values, "vertical_srs": "NAVD88" if dem else None}}
                if "product_type" in values: call["product_type"] = module.PRODUCT_TYPE.label(values["product_type"])
                if "raster_type" in values: call["raster_type"] = points[values["raster_type"]]
                call_from_script(module.OptimizeCompression, **call)
                expected = OptimizeArguments(**{{**{{key: Path(value) for key, value in paths.items()}}, "product_type": "dem", **values,
                                                "vertical_srs": "NAVD88" if dem else None, "write_pam_xml": True}})
                got, want = vars(given[-1]), vars(expected)
                differ = {{key: [str(got[key]), str(want[key])] for key in want if got[key] != want[key]
                          and key not in ("explicit_fields", "arc_mode", "geo_metadata", "report_suffix", "verbose")}}
                if differ: wrong[name] = differ
            print(json.dumps([len(given), wrong]))
        ''', env={'GTTK_LANG': 'en'})
        assert report == [len(self.CALLS), {}]

    def test_an_unknown_product_type_is_left_to_arcgis(self):
        """It names the valid ones itself, unless the tool's own check fails before."""
        assert run(f'''
            module = load({str(PYT)!r})
            tool = module.OptimizeCompression
            params = open_dialog(tool)
            before = [p.value for p in params]
            enter(tool, params, 2, "Elevation")
            print(json.dumps([p.value for p in params] == before[:2] + ["Elevation"] + before[3:]))
        ''')


class TestReadMetadataTool:
    """The reader type fills in the views and the sections, and a choice of these makes it 'Custom'."""

    #: What a script gives, and what the report is made of: reader type, tag scope, XML view, sections.
    CALLS = {
        'nothing': ({}, 'analyst', 'compact', 'table', ANALYST_SECTIONS),
        'producer': ({'reader_type': 'Producer'}, 'producer', 'complete', 'text', PRODUCER_SECTIONS),
        'producer, short tags': ({'reader_type': 'Producer', 'tag_scope': 'compact'}, 'producer', 'compact', 'text', PRODUCER_SECTIONS),
        'producer, no WKT': ({'reader_type': 'Producer', 'section_wkt': False}, None, 'complete', 'text',
                             [section for section in PRODUCER_SECTIONS if section != 'wkt']),
        'no tags': ({'section_tags': False}, None, 'compact', 'table', ANALYST_SECTIONS[1:]),
        'all tags': ({'tag_scope': 'complete'}, None, 'complete', 'table', ANALYST_SECTIONS),
        'raw XML': ({'xml_type': 'text'}, 'analyst', 'compact', 'text', ANALYST_SECTIONS),
        'custom': ({'reader_type': 'Custom', **{f'section_{section}': section in ('tags', 'cog') for section in ALL_SECTIONS}},
                   None, 'compact', 'table', ['tags', 'cog']),
    }

    @pytest.mark.parametrize('order', [list(CALLS), list(CALLS)[::-1]], ids=['one session', 'another'])
    def test_a_call_from_a_script_does_the_same_in_every_session(self, tmp_path, order):
        """The first call of a session set what counted as a change. After that call, or in it, the
        sections that a script left out were in the report, and a producer got the short tag table."""
        MockGeoTIFF(width=16, height=16).save_to_file(tmp_path / 'in.tif')
        report = run(f'''
            module = load({str(PYT)!r})
            from gttk.utils.section_registry import get_section_ids_from_args
            given, seen = [], []
            module.rm.read_metadata = lambda args: given.append(args) or 0
            for values in {[self.CALLS[name][0] for name in order for _ in range(2)]!r}:
                call_from_script(module.ReadMetadata, input_geotiff={str(tmp_path / 'in.tif')!r}, **values)
                args = given[-1]
                seen.append([args.reader_type, args.tag_scope, args.xml_type, get_section_ids_from_args(args)])
            print(json.dumps(seen))
        ''', env={'GTTK_LANG': 'en'})
        assert report == [list(self.CALLS[name][1:]) for name in order for _ in range(2)]

    def test_the_fields_follow_the_reader_type_and_it_follows_them(self):
        report = run(f'''
            module = load({str(PYT)!r})
            tool, seen = module.ReadMetadata, []
            params = open_dialog(tool)
            first = [p.name for p in params].index("section_tags")
            def note(): seen.append([p.value for p in params[8:11]] + [[p.name[8:] for p in params[first:] if p.value]])
            note()
            for index, value in ((8, "Producer"), (first, False), (8, "Analyst"), (9, "complete"), (8, "Analyst"), (10, "text"), (8, "Custom")):
                enter(tool, params, index, value)
                note()
            print(json.dumps(seen))
        ''', env={'GTTK_LANG': 'en'})
        assert report == [
            ['Analyst', 'compact', 'table', ANALYST_SECTIONS], ['Producer', 'complete', 'text', PRODUCER_SECTIONS],
            ['Custom', 'complete', 'text', PRODUCER_SECTIONS[1:]], ['Analyst', 'compact', 'table', ANALYST_SECTIONS],
            ['Custom', 'complete', 'table', ANALYST_SECTIONS], ['Analyst', 'compact', 'table', ANALYST_SECTIONS],
            ['Analyst', 'compact', 'text', ANALYST_SECTIONS], ['Custom', 'compact', 'text', ANALYST_SECTIONS]]

    def test_a_form_that_is_opened_from_the_history_keeps_its_values(self):
        """Producer with the short tag table, after a dialog with the analyst's view."""
        report = run(f'''
            module = load({str(PYT)!r})
            tool = module.ReadMetadata
            open_dialog(tool)
            params = form_from_history(tool, {{8: "Producer", 9: "compact", 10: "table"}})
            before = [p.value for p in params]
            check(tool, params, validated=True)
            print(json.dumps([before, [p.value for p in params]]))
        ''', env={'GTTK_LANG': 'en'})
        assert report[0][8:11] == report[1][8:11] == ['Producer', 'compact', 'table']

    def test_an_empty_suffix_names_the_report_that_is_written(self, tmp_path):
        """The report went to in_meta.html, and the tool gave inNone.html as its result."""
        MockGeoTIFF(width=16, height=16).save_to_file(tmp_path / 'in.tif')
        report = run(f'''
            module = load({str(PYT)!r})
            tool = module.ReadMetadata
            params = open_dialog(tool)
            for index, value in ((0, {str(tmp_path / 'in.tif')!r}), (2, None), (4, False), (5, False)):
                enter(tool, params, index, value)
            said = [text for _, text in press_run(tool, params, checks="none")]
            print(json.dumps([params[3].value, [text.split(": ", 1)[1] for text in said if text.startswith("Report generated")]]))
        ''', env={'GTTK_LANG': 'en'})
        written = [str(path) for path in tmp_path.glob('*.html')]
        assert written == [str(tmp_path / 'in_meta.html')] == [report[0]] == report[1]


class TestValidateMetadataTool:

    def test_every_dialog_lists_the_products_of_its_rules(self, tmp_path):
        """The list was filled for a new rules directory only, and the second dialog of a session has
        the one of the first: it had no product to choose."""
        for folder, products in {'mine': ['MINE'], 'twice': ['SAME', 'OTHER'], 'nothing': []}.items():
            (tmp_path / folder).mkdir()
            for number, product in enumerate(products):
                (tmp_path / folder / f'{number}.toml').write_text(f"[['{product}'.tag]]\nid = 256\n", encoding='utf-8')
        (tmp_path / 'twice' / 'more.toml').write_text("[['SAME'.tag]]\nid = 256\n", encoding='utf-8')
        report = run(f'''
            module = load({str(PYT)!r})
            tool, seen = module.ValidateMetadata, {{}}
            for number in (1, 2, 3):
                params = open_dialog(tool)
                seen[f"dialog {{number}}"] = params[2].filter.list
            bundled = params[1].value
            for folder in ("mine", "twice", "nothing", "not there"):
                enter(tool, params, 1, os.path.join({str(tmp_path)!r}, folder))
                seen[folder] = [params[2].filter.list, params[1].message]
            enter(tool, params, 1, bundled)
            seen["back"] = params[2].filter.list
            print(json.dumps(seen))
        ''', env={'GTTK_LANG': 'en'})
        assert report['dialog 1'] == report['dialog 2'] == report['dialog 3'] == report['back']
        assert 'GLO-30' in report['back'] and report['back'] == sorted(report['back'])
        assert report['mine'] == [['MINE'], None]
        assert report['twice'][0] == [] and report['twice'][1][0] == 'warning' and "'SAME'" in report['twice'][1][1]
        assert report['nothing'] == [[], ['error', 'No TOML rule files found in directory']]
        assert report['not there'][0] == [] and report['not there'][1][0] == 'error'

    def test_a_script_is_checked_against_the_list_every_time(self, tmp_path):
        """ArcGIS names the valid products when a script asks for another one, if it knows them."""
        MockGeoTIFF(width=16, height=16).save_to_file(tmp_path / 'in.tif')
        report = run(f'''
            module = load({str(PYT)!r})
            tool, given, lists = module.ValidateMetadata, [], []
            module.vm.validate_metadata = given.append
            for number in (1, 2):
                params = tool().getParameterInfo()
                for p in params: p.altered = False
                call_from_script(tool, params, input_path={str(tmp_path / 'in.tif')!r}, product="GLO-30", output_dir={str(tmp_path)!r})
                lists.append(len(params[2].filter.list))
            print(json.dumps([lists, [args.product for args in given], [args.sections for args in given][0]]))
        ''', env={'GTTK_LANG': 'en'})
        assert report[0][0] == report[0][1] > 5
        assert report[1] == ['GLO-30', 'GLO-30'] and 'tag' in report[2]


class TestTestCompressionTool:

    def test_without_a_folder_the_files_go_beside_the_workbook(self, tmp_path):
        """As on the command line, and the log with them. Nothing is made before the run."""
        MockGeoTIFF(width=16, height=16).save_to_file(tmp_path / 'in.tif')
        (tmp_path / 'chosen').mkdir()
        report = run(f'''
            module = load({str(PYT)!r})
            tool, given = module.TestCompression, []
            module.tc.test_compression = lambda args: given.append(args) or 0
            for folder in (None, {str(tmp_path / 'chosen')!r}):
                params = open_dialog(tool)
                enter(tool, params, 0, {str(tmp_path / 'in.tif')!r})
                enter(tool, params, 1, {str(tmp_path / 'results' / 'my.xlsx')!r})
                if folder: enter(tool, params, 5, folder)
                press_run(tool, params)
            print(json.dumps([[str(args.temp_dir), str(args.log_file), str(args.output_path)] for args in given]))
        ''', env={'GTTK_LANG': 'en'})
        workbook, beside = tmp_path / 'results' / 'my.xlsx', tmp_path / 'results' / 'in_gttk_test'
        assert report == [['None', str(beside / 'test_compression.log'), str(workbook)],
                          [str(tmp_path / 'chosen'), str(tmp_path / 'chosen' / 'test_compression.log'), str(workbook)]]
        assert sorted(path.name for path in tmp_path.iterdir()) == ['chosen', 'in.tif']

    def test_the_workbook_follows_the_raster_and_nothing_else(self, tmp_path):
        """A path that the user typed was lost when another dialog of the session had another raster."""
        report = run(f'''
            module = load({str(PYT)!r})
            tool, seen = module.TestCompression, []
            params = open_dialog(tool)
            enter(tool, params, 0, "/data/a.tif"); seen.append(params[1].value)
            enter(tool, params, 1, "/results/mine.xlsx")
            other = open_dialog(tool)
            enter(tool, other, 0, "/data/a.tif"); seen.append(other[1].value)
            enter(tool, other, 0, "/data/z.tif")
            enter(tool, params, 7, False); seen.append(params[1].value)
            enter(tool, params, 0, "/data/b.tif"); seen.append(params[1].value)
            saved = form_from_history(tool, {{0: "/data/c.tif", 1: "/results/older.xlsx"}})
            check(tool, saved, validated=True); seen.append(saved[1].value)
            print(json.dumps([path.replace(os.sep, "/") for path in seen]))
        ''', env={'GTTK_LANG': 'en'})
        assert report == ['/data/a_test.xlsx', '/data/a_test.xlsx', '/results/mine.xlsx', '/data/b_test.xlsx', '/results/older.xlsx']

    def test_a_script_can_leave_the_workbook_out(self, tmp_path):
        """It could in the first call for a raster; the second one had no output."""
        MockGeoTIFF(width=16, height=16).save_to_file(tmp_path / 'in.tif')
        report = run(f'''
            module = load({str(PYT)!r})
            given = []
            module.tc.test_compression = lambda args: given.append(args) or 0
            for values in ({{}}, {{}}, {{"output_file": {str(tmp_path / 'mine.xlsx')!r}}}, {{"product_type": "Error Model"}}):
                call_from_script(module.TestCompression, source_geotiff={str(tmp_path / 'in.tif')!r}, **values)
            print(json.dumps([[args.output_path.name, args.product_type] for args in given]))
        ''', env={'GTTK_LANG': 'en'})
        assert report == [['in_test.xlsx', 'dem'], ['in_test.xlsx', 'dem'], ['mine.xlsx', 'dem'], ['in_test.xlsx', 'error']]


class TestThisCheckoutWins:
    """ArcGIS Pro keeps modules across Refreshes, and a `gttk` installed into the Pro
    conda environment registers an import finder that outranks sys.path.  Neither may
    answer the toolbox's imports."""

    @pytest.fixture
    def other_checkout(self, tmp_path):
        other = tmp_path / 'other' / 'gttk'
        other.mkdir(parents=True)
        (other / '__init__.py').write_text('', encoding='utf-8')
        return other

    def test_a_gttk_loaded_earlier_from_elsewhere_is_released(self, other_checkout):
        report = run(f'''
            import types
            stale = types.ModuleType('gttk')
            stale.__file__ = {str(other_checkout / '__init__.py')!r}
            stale.__path__ = [{str(other_checkout)!r}]
            sys.modules['gttk'] = stale
            sys.modules['gttk.stale_child'] = types.ModuleType('gttk.stale_child')
            module = load({str(PYT)!r})
            print(json.dumps({{"gttk_file": sys.modules['gttk'].__file__,
                               "stale_child_gone": 'gttk.stale_child' not in sys.modules,
                               "notice": [m for kind, m in messages if 'released a gttk' in m]}}))
        ''')
        assert Path(report['gttk_file']).resolve() == (ROOT / 'gttk' / '__init__.py').resolve()
        assert report['stale_child_gone']
        assert len(report['notice']) == 1

    def test_a_refresh_reimports_the_package_from_disk(self):
        """A Pro Refresh re-runs only the .pyt; the toolbox must not run against the
        generation of gttk that an earlier load left in memory."""
        report = run(f'''
            module = load({str(PYT)!r})
            first = sys.modules['gttk']
            first.stale_marker = True
            module = load({str(PYT)!r})
            print(json.dumps({{"fresh": not hasattr(sys.modules['gttk'], 'stale_marker'),
                               "same_file": sys.modules['gttk'].__file__ == first.__file__,
                               "notices": [m for kind, m in messages if 'released a gttk' in m]}}))
        ''')
        assert report['fresh'] and report['same_file']
        assert report['notices'] == []      # same checkout: nothing worth saying

    def test_an_installed_gttk_finder_is_unhooked(self, other_checkout):
        report = run(f'''
            import importlib.util
            class InstalledElsewhere:            # what `pip install -e` leaves in sys.meta_path
                @staticmethod
                def find_spec(fullname, path=None, target=None):
                    if fullname == 'gttk':
                        return importlib.util.spec_from_file_location(
                            'gttk', {str(other_checkout / '__init__.py')!r},
                            submodule_search_locations=[{str(other_checkout)!r}])
                    return None
            sys.meta_path.insert(0, InstalledElsewhere)
            module = load({str(PYT)!r})
            print(json.dumps({{"gttk_file": sys.modules['gttk'].__file__,
                               "finder_gone": InstalledElsewhere not in sys.meta_path,
                               "notice": [m for kind, m in messages if 'ignored a gttk installed' in m]}}))
        ''')
        assert Path(report['gttk_file']).resolve() == (ROOT / 'gttk' / '__init__.py').resolve()
        assert report['finder_gone']
        assert len(report['notice']) == 1


class TestProjConfiguration:
    """The toolbox points PROJ at OSGeo4W's proj.db before GDAL loads. It used to check and
    set PROJ_LIB only: a Pro process that exported PROJ_DATA -- the name PROJ 8+ reads first
    -- got PROJ_LIB pointed somewhere else and kept its own database, while the toolbox
    reported success. Both names are checked, and both are set together."""

    @pytest.fixture
    def osgeo4w(self, tmp_path):
        """A config naming a fake OSGeo4W root that has a proj.db."""
        (tmp_path / 'OSGeo4W' / 'share' / 'proj').mkdir(parents=True)
        (tmp_path / 'OSGeo4W' / 'share' / 'proj' / 'proj.db').write_bytes(b'')
        config = tmp_path / 'config.toml'
        config.write_text(f'[paths]\nosgeo4w = "{(tmp_path / "OSGeo4W").as_posix()}"\n', encoding='utf-8')
        return config

    @staticmethod
    def _scenario(config, **env):
        clear = "; ".join(f"os.environ.pop({k!r}, None)" for k in ('PROJ_DATA', 'PROJ_LIB'))
        setenv = "; ".join(f"os.environ[{k!r}] = {v!r}" for k, v in env.items())
        return f"""
            {clear}
            os.environ['GTTK_CONFIG'] = {str(config)!r}
            {setenv}
            module = load({str(PYT)!r})
            print(json.dumps({{"PROJ_DATA": os.environ.get("PROJ_DATA"), "PROJ_LIB": os.environ.get("PROJ_LIB"),
                               "warnings": [m for kind, m in messages if kind == "warning" and "PROJ" in m]}}))
        """

    def test_sets_both_names_from_the_config(self, osgeo4w):
        report = run(self._scenario(osgeo4w))
        expected = str(osgeo4w.parent / 'OSGeo4W' / 'share' / 'proj')
        assert (report['PROJ_DATA'], report['PROJ_LIB']) == (expected, expected)
        assert report['warnings'] == []

    def test_leaves_a_process_that_exported_proj_data_alone(self, osgeo4w):
        report = run(self._scenario(osgeo4w, PROJ_DATA='/pro/proj'))
        assert (report['PROJ_DATA'], report['PROJ_LIB']) == ('/pro/proj', None)

    def test_names_the_missing_proj_db(self, osgeo4w, tmp_path):
        (tmp_path / 'OSGeo4W' / 'share' / 'proj' / 'proj.db').unlink()
        report = run(self._scenario(osgeo4w))
        assert (report['PROJ_DATA'], report['PROJ_LIB']) == (None, None)
        assert any('proj.db not found' in w for w in report['warnings'])
