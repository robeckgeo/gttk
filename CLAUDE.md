# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

GeoTIFF ToolKit (GTTK) is a Python toolkit for analyzing, optimizing, and compressing GeoTIFF files. It provides five CLI tools (`compare`, `optimize`, `test`, `read`, `validate`) and an ArcGIS Pro Python Toolbox.

## Build and Development Commands

```bash
# Environment setup
conda env create -f environment.yml
conda activate gttk
pip install -e ".[dev]"  # Development install, with the test tools

# Run all tests
pytest

# Run fast tests only (skip slow E2E)
pytest -m "not slow"

# Run specific test categories
pytest -m unit
pytest -m integration
pytest -m e2e

# Run specific test file/class/method
pytest tests/unit/test_data_models.py
pytest tests/unit/test_data_models.py::TestTiffTag
pytest tests/unit/test_data_models.py::TestTiffTag::test_instantiation

# Run tests matching pattern
pytest -k "statistics"

# Coverage report (opt-in: a plain `pytest` writes no coverage files)
pytest --cov=gttk --cov-report=html
```

## Architecture

### CLI Entry Point
- `gttk/main.py` - Parses CLI arguments and dispatches to tools
- Entry point: `gttk = "gttk.main:main"` (pyproject.toml)

### Five Core Tools
1. **Compare** (`gttk compare`) - `gttk/tools/compare_compression.py` - Validates compression by comparing files
2. **Optimize** (`gttk optimize`) - `gttk/tools/optimize_compression.py` - Creates Cloud-Optimized GeoTIFFs with intelligent defaults
3. **Test** (`gttk test`) - `gttk/tools/test_compression.py` - Benchmarks compression settings
4. **Read** (`gttk read`) - `gttk/tools/read_metadata.py` - Extracts and reports metadata
5. **Validate** (`gttk validate`) - `gttk/tools/validate_metadata.py` - Validates GeoTIFF metadata against TOML rule files

### Report Generation (Builder Pattern)
The toolkit separates report content from formatting:

1. **Data Models** (`gttk/utils/data_models.py`) - Strongly-typed dataclasses (`FileComparison`, `IfdInfo`, `StatisticsData`, etc.)
2. **Metadata Extractor** (`gttk/utils/metadata_extractor.py`) - Extract data from GeoTIFF files, return dataclass instances
3. **Report Builders** (`gttk/utils/report_builders.py`) - Determine WHAT sections to include (`MetadataReportBuilder`, `ComparisonReportBuilder`)
4. **Section Renderers** (`gttk/utils/section_renderers.py`) - Render individual sections to markdown
5. **Report Formatters** (`gttk/utils/report_formatters.py`) - Format complete reports (HTML or Markdown)

Text of a file (tags, metadata items, XML, names) never goes into a report as it is, because the page would run it:
use `table_row()`, `literal()` or `code_block()` of `gttk/utils/markdown_formatter.py`. `Markup` is for GTTK's own
markup only. The HTML converter is a second barrier and shows any other tag as text.

### Statistics Package
Located in `gttk/utils/statistics/`:
- **Dual-path strategy**: Fast (in-memory) vs blocked (chunked) processing based on file size
- **Memory-aware** with configurable thresholds via `config.toml`
- `calculator.py` - Core statistics calculator
- `online_accumulators.py` - Streaming calculations for large files
- `pam_writer.py` - PAM XML statistics file generation

### Validation Package
Located in `gttk/utils/validation/`:
- **TOML-based rules**: Product-specific validation rules with 7 section types (tag, geokey, gdal, geo, xmp, xml, projjson)
- **7 constraint types**: exact, enum, regex, range, ranges, exists, forbidden
- **On-demand statistics**: STATISTICS_* keys computed from raster data, not stored metadata
- **Extended data types**: date, datetime, url, email validation
- **Filename placeholders**: `{stem}`, `{name}` and the named groups of a product's `[PRODUCT.filename]` `pattern` in `expected` (`FilenamePattern` in `models.py`; `placeholder_names`/`substitute_placeholders` in `constraints.py`; resolved per file in `validator.py`, escaped inside `regex` constraints, rejected at load time when undefined); the bundled `TILE-PLACEHOLDERS-EXAMPLE` product shows the syntax
- `models.py` - ValidationRule, ValidationResult, ValidationSummary dataclasses
- `loader.py` - TOML rule file parser
- `extractors.py` - Value extraction from GeoTIFF sections with XPath/JSONPath support
- `validator.py` - ValidationEngine that applies constraints to extracted values
- `gpkg_writer.py` - GeoPackage output with spatial features

### Key Utilities
- `gttk/utils/metadata_extractor.py` - GeoTIFF metadata extraction
- `gttk/utils/geotiff_processor.py` - GeoTIFF processing logic; `check_written_tiles()` fails an optimize run whose output lacks tiles, because GDAL only prints the errors of its compression threads and reports success
- `gttk/utils/srs_logic.py` - Spatial reference system handling (compound CRS, vertical datums)
- `gttk/utils/band_units.py` - The unit of the values, for both optimize paths: `resolve_units()` settles it from the *input*, before any work (`--unit`, the band's own item or, for `error`, the vertical frame that the output loses); `check_written_units()` reads it back from the output with PAM off. A `dem` whose unit contradicts its vertical frame fails
- `gttk/utils/script_arguments.py` - The arguments of each tool. `explicit_fields` names what the caller chose; `settle_for_input()` settles the defaults of an optimize run that depend on its raster (predictor, raster type, overview kernel, JXL quality), once per file. JXL keeps floating-point values only when it is lossless; a chosen lossy quality fails there
- `gttk/utils/gdal_runner.py` - GDAL subprocess wrapper for ArcGIS isolation
- `gttk/utils/esri_epsg_lookup.py` - Esri CRS name to EPSG code lookup
- `gttk/utils/preprocessor.py` - The optimize pipeline's preprocessing: `Workspace` holds the intermediates in `/vsimem` or, when they would not fit in memory, beside the output; `software_tag()` is the optional `TIFFTAG_SOFTWARE` stamp; rounding is strip by strip and never touches NoData or non-finite pixels; in an error raster no positive value becomes 0 (`error_floor()`) and a negative one fails the run (`refuse_negative_errors()`); a `--geo-metadata` record is embedded through `gttk/utils/geo_metadata_writer.py`, pretty-printed and C14N-verified
- `gttk/utils/gdal_env.py` - `gdal_env()`: GTTK's GDAL configuration for one operation, thread-local; the PROJ network flag is per process and counted under a lock; `UseExceptions()` is the host's call (the CLI makes it in `main()`)
- `gttk/main.py` - `main()` returns the exit status (a tool's own non-zero status is passed on; a batch with a failed file exits 1); `python -m gttk` and the console script both `sys.exit(main())`

### ArcGIS Pro Integration
- `gttk/tools/optimize_compression_arc.py` - Uses OSGeo4W GDAL via subprocess to avoid ArcGIS GDAL conflicts. The scripts it generates run under another interpreter, so they repeat the rounding of `gttk/utils/preprocessor.py`: change both; `test_gdal_scripts.py` compares the two bit for bit
- `toolbox/GTTK_Toolbox.pyt` - ArcGIS Pro Python Toolbox. A new product type, codec, reader type or source fills in the fields that depend on it, but none given in the same step (`_read_step()`): a script's call hands over the whole form at once. A tool remembers nothing on its class, which all dialogs and scripts of a session share. DEVELOPER.md states how ArcGIS Pro was measured to treat a tool
- OSGeo4W path configured in `config.toml`
- `gttk/i18n.py` - Toolbox language: detection (`GTTK_LANG` → `config.toml` `[gui] language` → Pro's `ARCGISPRO_UILANGID` registry value → Windows display language), `_()` over TOML catalogs in `gttk/resources/i18n/<lang>.toml` (keyed by the English string), `Picklist` for translated dialog choices that stay codes internally, and `sync_sidecars()` which copies `toolbox/i18n/<lang>/*.pyt.xml` beside the toolbox on load (copies are gitignored). Spanish user docs: `README.es.md`, `toolbox/README.es.md`

## Configuration Files
- `config.toml` - Runtime configuration (OSGeo4W path, toolbox language, statistics tuning). Found by `gttk/utils/config_loader.py`: `GTTK_CONFIG`, then the checkout root, then the packaged default `gttk/resources/config.toml`
- `pyproject.toml` - Package metadata, dependencies, entry point
- `pytest.ini` - Test configuration with markers (`slow`, `unit`, `integration`, `e2e`, `renderer`, `models`); no coverage flags, those live in `pyproject.toml` `[tool.coverage]`
- `.github/workflows/tests.yml` - CI: the fast suite (`-m "not slow"`) on every push and pull request, the full suite on `main`, `coverage.xml` kept as a run artifact
- `.gitattributes` - LF line endings on every checkout, Windows clones included
- `environment.yml` - Conda environment (Python 3.12+, GDAL 3.12+)

## Test Structure
2652 tests total (2035 unit, 403 integration, 71 E2E, 13 benchmark smoke, 130 doctests -- 121 in `gttk/`
and 9 in `tests/`, all run by `--doctest-modules`):
- `tests/unit/` - Isolated component tests including 365 validation tests
- `tests/integration/` - Component interaction tests
- `tests/e2e/` - Full CLI workflow tests
- `tests/benchmarks/` - The statistics and optimize benchmarks, hand-run at full size, and a smoke test that runs each at 256×256
- `tests/fixtures/` - Mock GeoTIFF factory (`mock_geotiff_factory.py`) and the fake OSGeo4W tree (`fake_osgeo4w.py`)
- `tests/conftest.py` - Mock GeoTIFF fixtures and assertion formatting
- `conftest.py` (repo root) - `PROJ_LIB` bootstrap, `gdal.UseExceptions()`, and the doctest sandbox

### Doctests

`pytest.ini` passes `--doctest-modules` and lists `gttk` in `testpaths`, so every
`Example:` block in a docstring is executed on every run. An example that stops being
true fails the suite.

A docstring example that needs a file just opens one by name:

```python
>>> with MetadataExtractor('example.tif') as extractor:
```

The root `conftest.py` builds a set of deterministic `MockGeoTIFF` rasters once per
session (`doctest_sample_dir`), and an autouse fixture copies them into a fresh
directory and `chdir`s each doctest into it. So the names are real, writes are
isolated per example, and nothing is left in the working tree. Available:
`example.tif`, `input.tif`, `baseline.tif`, `optimized.tif`, `compressed.tif`,
`image.tif` (3-band), `data.tif`, `dem_with_custom_vertical.tif`, `regular.tif`
(no CRS), `metadata.tif` (GEO_METADATA + XMP + sidecar + a GDAL item), and a
`tiles/` directory. Elevation rasters run 100.0 to 200.0, mean 150.0.

House rules, learned from the 52 examples that had to be repaired:

- **No `Path` reprs in expected output** - it is `PosixPath(...)` on Linux and
  `WindowsPath(...)` on Windows, and this project ships an ArcGIS Pro toolbox.
  Compare `p.name` or `p.as_posix()` instead.
- **No repo-relative paths.** `Path('gttk/resources/rules')` only resolves when
  pytest happens to run from the repo root; use `bundled_rules_dir()`.
- **Format floats explicitly** - `f"{x:.4f}"`, not a bare repr.
- **Sort anything unordered** before printing it.
- **Loop bodies use `...`, not `>>>`.**
- **Method examples need a receiver** - `extractor.extract_gdal(...)`, never a bare
  `extract_gdal(...)`.
- **Assert shape, not counts that churn** - `sorted(rules)` rather than
  `len(rules['tag'])`, which broke the moment a rule was added.
- **`# doctest: +ELLIPSIS` per example, and only when the value is genuinely
  unstable.** Setting `doctest_optionflags` turns off pytest's default of a blanket
  `ELLIPSIS`, on purpose: it lets an example trail off with `...` and pass without
  anyone comparing it to the real output, which is how several of these examples came
  to describe results the code had not produced in releases.
- **Keep a GDAL dataset alive** while you hold a band from it -
  `gdal.Open(f).GetRasterBand(1)` yields a band whose dataset is already collected.

`DEVELOPER.md`'s two worked examples are not reachable by `--doctest-modules`, so
`tests/unit/test_developer_guide.py` extracts and runs them instead.

Validation test coverage:
- `test_validation_models.py` - ValidationRule, ValidationResult, ValidationSummary
- `test_validation_loader.py` - TOML parsing and rule loading
- `test_validation_extractors.py` - Value extraction from all section types
- `test_validation_constraints.py` - All 7 constraint types
- `test_validation_validator.py` - ValidationEngine
- `test_validation_xml.py` - XPath extraction with namespace handling
- `test_validation_phase5.py` - JSONPath, extended data types
- `test_validation_report.py` - Report generation
- `test_validation_output.py` - Output folder, report and input-file path construction
- `test_validation_integration.py` - End-to-end validation workflows (in `tests/integration/`)

Toolbox language coverage:
- `test_i18n.py` - detection precedence, catalogs, `Picklist`, sidecar sync
- `test_i18n_catalog.py` - every `_()` string in the `.pyt` has a Spanish entry, no orphans, placeholders intact
- `test_toolbox_sidecars.py` - each language's `.pyt.xml` documents exactly the dialog's parameters and labels
- `test_optimize_arc_wiring.py` - the ArcGIS optimize path binds its GDAL options and logs to the GP pane
- `test_toolbox_load.py` - the `.pyt` loads under a fake `arcpy` in both languages, prefers its own checkout, and points PROJ at OSGeo4W's `proj.db` under both `PROJ_DATA` and `PROJ_LIB`; the Optimize dialog hands over the unit, but no default that it filled in itself, and an empty rounding box as no rounding; its fields follow the product type and the codec; a call from a script does what the command line does; a folder run with a failed file does not end as a success; Read Metadata does the same for a script in every session, Validate Metadata lists its products in every dialog, Test Compression keeps a typed path; no dialog opens with a path that a new clone lacks

ArcGIS path coverage (POSIX, through `tests/fixtures/fake_osgeo4w.py`, an OSGeo4W-shaped tree whose
tools are the conda environment's; skipped on Windows, where the real OSGeo4W is the fixture):
- `test_gdal_runner_fake_osgeo4w.py` - the isolated environment, command resolution, the stdin payload protocol and projection extraction, run for real
- `test_optimize_arc_on_linux.py` - `optimize-arc`'s orchestration end to end: a DEM to a COG with a compound CRS and PAM statistics, an RGBA image to an internal mask, an input named like a Python statement, a NaN-NoData DEM rounded with its producer's `TIFFTAG_SOFTWARE` kept, an explicit GEO_METADATA record embedded, a directory of masks that keep their own raster types, the units and the rules for error rasters, a directory with a file that fails; the same output as `gttk optimize` for rasters without a CRS, NoData that is NaN or infinite, masks, and images of 1 to 5 bands

Units and error rasters:
- `test_band_units.py` - parsing `--unit`, whose unit it is for each product type, the two feet, a unit against the vertical frame
- `test_band_unit.py` (integration) - the unit from input to output for each product type, COG and GeoTIFF, with a mask and with several bands; nothing else in the file changes
- `test_error_rasters.py` (integration) - overviews hold only errors of the raster, the predictor follows the rounding, no error becomes 0, a negative one fails, a one-byte raster with a palette comes through whole
- `test_gdal_scripts.py` - the generated scripts of the ArcGIS path round, lift and refuse as the library does, bit for bit
- `test_compare_compression.py` - the comparison report shows a unit, a predictor or a tolerance that one of the two files lacks

Reports show the text of a file and never run it:
- `test_markdown_formatter.py` - `literal()`, `code_block()` and the XML table: any mixture of markup reads as it stands in the file, in HTML and in Markdown; a comment does not hide an XML record
- `test_report_text.py` (integration) - a raster whose every text is markup, through `read`, `compare` and `validate`: no foreign element, every text visible, nothing loaded from outside; a banner does not stay on for the next report

Test cases and speeds of `gttk test`:
- `test_benchmark_cases.py` - the built-in cases can all run; a table in every form that Excel saves; a mistake is reported with its line before the first run; a note reaches the workbook as it was written
- `test_benchmark_speeds.py` (integration) - a ratio of speeds is one of times, whatever the size of the file; neither the report, in both optimize paths, nor the slow first write is on the clock; the read test decodes every pixel once, with one thread, and uses its memory again

Product headers and exit status:
- `test_product_header.py` (integration) - a producer's `TIFFTAG_SOFTWARE` survives `--software-stamp False`, the input's GEO_METADATA arrives byte for byte, a `--geo-metadata` record is embedded readable and C14N-equal, NoData posts keep their bits through rounding
- `test_raster_type.py` (integration) - thematic data keep the input's PixelIsPoint, per file in a directory run, and `--raster-type` has the last word
- `test_internal_masks.py` (integration) - what the input shows, the output shows: NoData, a mask or an alpha band, in one tile and in several, COG and GeoTIFF, pixel by pixel; the overviews show the pixels of the raster, whatever its NoData value
- `test_jpeg_bands.py` (integration) - an image with 1 to 5 bands comes through JPEG, COG and GeoTIFF, with and without a mask
- `test_jxl_images.py` (integration) - JXL keeps every floating-point value, NaN too, and refuses a lossy quality for them; a 16-bit image that leaves most of its range unused gives a warning
- `test_incomplete_output.py` (integration) - an output with tiles that are missing or cut off fails, whatever GDAL reported; empty areas are no missing tiles
- `test_geo_metadata_writer.py` - the record reader: pretty-printed, C14N-verified, UTF-8 whatever the file was, errors for a missing, malformed or oversize record
- `test_main_dispatch.py` - `main()` passes a tool's status on; a requested report, `.aux.xml` or record that is not produced raises
- `test_optimize_exit_codes.py` (E2E) - `python -m gttk optimize` exits non-zero on every failure path and 0 on a finished-product run whose header is checked tag by tag
- `test_concurrent_optimize.py` (integration) - two optimizations on two threads give the sequential outputs

Statistics accuracy:
- `test_statistics_passes.py` - `gttk optimize` computes statistics once, for the sidecar, and not at all without one; `--report` is what adds the other two
- `test_statistics_accuracy.py` - `OnlineStatistics` against NumPy, fed block by block
- `test_statistics_phase2_accuracy.py` - the blocked path against NumPy and against the fast path on four rasters

Packaging coverage:
- `test_dependency_manifests.py` - `pyproject.toml`, `requirements.txt` and `environment.yml` agree with what `gttk/` imports
- `test_installed_wheel.py` - the wheel built from what git ships works from a scratch virtual environment
- `test_shipped_resources.py` - every icon a report can ask for ships, and nothing ships that nothing asks for; no workbook tells where it was saved (folder, printer, document properties of an Office add-in), all of which Excel writes again when it saves the template

Documentation coverage:
- `test_developer_guide.py` - runs DEVELOPER.md's two worked examples straight out of the markdown
- `test_docs_pinned.py` - the counts and marker list in CLAUDE.md and tests/README.md against `--collect-only` and `pytest.ini`; every backticked path in the four documents exists and every `gttk.` name resolves
- `test_readme_option_tables.py` - every subcommand's option table in README.md against `build_parser()`: option, short flag, type, required, and the default as `--help` states it
- `test_versions.py` - `gttk.__version__` against `pyproject.toml`, `CITATION.cff`, both README badges and the changelog's newest release; no module carries a version of its own

## Key Dependencies
- **GDAL** (>=3.12) - Core geospatial operations; GEO_METADATA (tag 50909) embedding is verified on 3.12.1 and 3.12.2
- **tifffile** - Low-level TIFF manipulation
- **lxml** - XML processing (also used for XPath in validation)
- **numpy** (>=2.0) - Array operations; nothing needs a newer API, and the floor is what in-process hosts can meet
- **matplotlib** - Histogram generation
- **mistune** - Markdown to HTML conversion
- **jsonpath-ng** - JSONPath expressions for PROJJSON validation
- **psutil** - Memory monitoring for statistics calculator

## Data Flow
GeoTIFF file -> Metadata Extractor -> Data Models -> Report Builders -> Section Renderers -> Report Formatters -> Output (HTML/Markdown)
