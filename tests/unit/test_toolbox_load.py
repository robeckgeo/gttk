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

from tests.fixtures.mock_geotiff_factory import MockGeoTIFF

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
PYT = ROOT / 'toolbox' / 'GTTK_Toolbox.pyt'

# Executed in a subprocess: a minimal arcpy, then the toolbox, then the scenario.
HARNESS = textwrap.dedent('''
    import importlib.util, json, os, sys, types
    from importlib.machinery import SourceFileLoader

    class _Filter:
        def __init__(self): self.type = None; self.list = []

    class Parameter:
        def __init__(self, displayName=None, name=None, datatype=None, parameterType=None,
                     direction=None, category=None, multiValue=False):
            self.displayName, self.name, self.parameterType = displayName, name, parameterType
            self.category, self.filter, self.value, self.enabled = category, _Filter(), None, True
        @property
        def valueAsText(self):
            return None if self.value is None else str(self.value)
        def setErrorMessage(self, m): pass
        def setWarningMessage(self, m): pass
        def clearMessage(self): pass

    messages = []
    arcpy = types.ModuleType('arcpy')
    arcpy.Parameter = Parameter
    arcpy.AddMessage = lambda m: messages.append(('message', m))
    arcpy.AddWarning = lambda m: messages.append(('warning', m))
    arcpy.AddError = lambda m: messages.append(('error', m))
    sys.modules['arcpy'] = arcpy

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

    def test_product_type_drives_the_optimize_dialog(self):
        report = run(f'''
            module = load({str(PYT)!r})
            PT, CA = module.PT, module.CA
            tool = module.OptimizeCompression()
            params = tool.getParameterInfo()
            tool.updateParameters(params)
            opening = params[6].value
            params[2].value = module.PRODUCT_TYPE.label(PT.IMAGE.value)
            tool.updateParameters(params)
            imagery = params[6].value
            params[2].value = "Modelo de error"          # a Spanish label in an English session
            tool.updateParameters(params)
            error = [params[8].value, params[23].value]
            params[8].value = "2 - Diferenciación horizontal"
            tool.updateParameters(params)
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
            class Messages:
                addMessage = addWarningMessage = addErrorMessage = lambda self, message: None
            tool = module.OptimizeCompression()
            params = tool.getParameterInfo()
            params[0].value, params[1].value = {str(source)!r}, {str(tmp_path / 'out.tif')!r}
            tool.updateParameters(params)
            for name, product_type, choice in (("dem", PT.DEM, None), ("thematic", PT.THEMATIC, None),
                                               ("chosen", PT.THEMATIC, "PixelIsArea")):
                params[2].value = module.PRODUCT_TYPE.label(product_type.value)
                params[4].value = params[4].filter.list[0]
                tool.updateParameters(params)
                params[3].value = choice or params[3].value
                tool.execute(params, Messages())
                report[name] = [params[3].value, "raster_type" in given[-1].explicit_fields]
            print(json.dumps(report))
        ''', env={'GTTK_LANG': 'en'})
        assert report == {'dem': ['PixelIsPoint', True], 'thematic': [None, False], 'chosen': ['PixelIsArea', True]}


class TestTheOptimizeDialogRuns:
    """What the dialog hands over, and what it says afterwards."""

    def hand_over(self, tmp_path, runs, status=0):
        """Run the dialog for every entry of ``runs``: a product type, and the fields that the
        user fills in, by position. The tool itself is replaced; it returns ``status``."""
        source = tmp_path / 'in.tif'
        MockGeoTIFF(width=16, height=16).save_to_file(source)
        return run(f'''
            module = load({str(PYT)!r})
            given, said, report = [], [], {{}}
            module.oc.optimize_compression = lambda args: given.append(args) or {status}
            class Messages:
                addMessage = lambda self, message: said.append(["message", message])
                addWarningMessage = lambda self, message: said.append(["warning", message])
                addErrorMessage = lambda self, message: said.append(["error", message])
            tool = module.OptimizeCompression()
            for name, (product_type, choices) in {runs!r}.items():
                params = tool.getParameterInfo()
                params[0].value, params[1].value = {str(source)!r}, {str(tmp_path / 'out.tif')!r}
                params[2].value = module.PRODUCT_TYPE.label(product_type)
                params[4].value = params[4].filter.list[0]
                tool.updateParameters(params)
                for index, value in choices.items():
                    params[index].value = value
                tool.updateParameters(params)
                said.clear()
                tool.execute(params, Messages())
                args = given[-1]
                report[name] = {{"predictor": args.predictor, "overview_resampling": args.overview_resampling,
                                 "unit": args.unit, "chosen": sorted(args.explicit_fields), "said": list(said)}}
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
