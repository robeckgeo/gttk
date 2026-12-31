**English** | [Español](README.es.md)

# GeoTIFF ToolKit (GTTK): GeoTIFF Analysis and Optimization Tools

<p align="left">
  <img src="https://img.shields.io/badge/version-0.14.0-orange" alt="Version">
  <img src="https://img.shields.io/badge/license-MIT-green" alt="License">
</p>

A Python toolkit for analyzing, optimizing, and compressing GeoTIFF files. GTTK provides a modular command-line interface (`gttk`) with five core tools designed for professional geospatial workflows, while an ArcGIS Pro Python toolbox provides Esri software users a convenient way to run each tool in a GUI while leveraging the full potential of GDAL.

## Table of Contents

- [What is GTTK?](#what-is-gttk)
- [Why Use GTTK?](#why-use-gttk)
- [Installation](#installation)
  - [Prerequisites](#prerequisites)
  - [Recommended: Conda Environment](#recommended-conda-environment)
  - [Module Installation](#module-installation)
  - [Key Dependencies](#key-dependencies)
- [Usage Guide](#usage-guide)
  - [The `gttk` Command](#the-gttk-command)
  - [Tool: Compare Compression](#tool-compare-compression-gttk-compare)
  - [Tool: Optimize Compression](#tool-optimize-compression-gttk-optimize)
  - [Tool: Test Compression](#tool-test-compression-gttk-test)
  - [Tool: Read Metadata](#tool-read-metadata-gttk-read)
  - [Tool: Validate Metadata](#tool-validate-metadata-gttk-validate)
- [ArcGIS Pro Toolbox](#arcgis-pro-toolbox)
  - [Toolbox Language](#toolbox-language)
- [Configuration](#configuration)
- [Advanced Tools: `gttk optimize-arc`](#advanced-tools-gttk-optimize-arc)
- [User Recommendations & Best Practices](#user-recommendations--best-practices)
  - [Compression Best Practices](#compression-best-practices)
  - [LERC Compression Warning](#️-lerc-compression-warning-for-hydro-conditioned-dems)
  - [Understanding JXL Quality Settings](#understanding-jxl-quality-settings)
- [Testing](#testing)

---

## What is GTTK?

GTTK is a comprehensive suite of tools accessible through a single `gttk` command-line interface or ArcGIS toolbox. It provides five specialized modules:

1. **Compare Compression** (`gttk compare`): Validate compression results with side-by-side analysis
2. **Optimize Compression** (`gttk optimize`): Compress and create Cloud-Optimized GeoTIFFs (COGs) with intelligent defaults
3. **Test Compression** (`gttk test`): Benchmark multiple compression settings to find optimal configurations
4. **Read Metadata** (`gttk read`): Generate detailed metadata reports in HTML or Markdown format
5. **Validate Metadata** (`gttk validate`): Validate GeoTIFF metadata against product-specific rules

All tools feature automated report generation, intelligent data-aware processing, and seamless integration with ArcGIS Pro via the included Python Toolbox.

## Why Use GTTK?

GTTK is more than a compression script—it's an optimization engine that combines multiple best practices into a cohesive, easy-to-use toolkit.

**Solves the Vertical Datum Problem**: For elevation data, GTTK handles compound coordinate systems natively, preventing common errors that can lead to vertical shifts of several meters. Assign vertical datums by name (e.g., `NAVD88`, `EGM2008`, `CGVD2013`), EPSG code (e.g. `EPSG:5703`), or WKT string. For Mexican data choose **NAVD88 (EPSG:5703)**, the vertical datum established by INEGI's *Norma Técnica para el Sistema Geodésico Nacional*; the GGM10 and GGM25 geoid models are transformations between ellipsoidal and orthometric heights, not datums, which is why they are not on the list (see the [example report](example_reports/INEGI_f13a35e4_ms_NEW_meta.html)).

**Fast and Efficient**: Intermediate steps are held in memory, using GDAL's virtual file system, so a processing chain writes nothing between its stages. When the intermediates would not fit -- a gigapixel orthophoto needs tens of gigabytes of them -- they are written beside the output instead, which is slower than memory and far faster than the pagefile.

**Expert-Level Automation**: Intelligent, data-aware defaults make optimal choices for you. GTTK automatically selects the right predictor for compression algorithms, chooses appropriate resampling methods, and adapts workflows based on data type.

**Prevents Common Mistakes**: Built-in safeguards prevent errors like assigning the wrong raster type (PixelIsArea vs. PixelIsPoint) or failing to embed the vertical SRS in DEMs. The `compare` tool validates results, and the `test` tool helps you find the perfect balance between file size and performance for your products.

**Benchmarking and Validation**: The `compare` tool validates data integrity after compression. The `test` tool measures file size, compression efficiency, write speed, and read speed across multiple settings, helping you identify optimal configurations.

**Auto-Standardizes Non-Standard CRS**: GeoTIFFs from Esri software often lack EPSG codes. GTTK automatically detects these cases and uses an included Esri-to-EPSG lookup table to ensure better interoperability.

## Installation

### Prerequisites

- **Python 3.12+**
- **GDAL 3.12+**: Required for all geospatial operations. Embedding a record in the
  GEO_METADATA tag (50909), which product pipelines rely on, is exercised by the test suite and
  has been verified on GDAL 3.12.1 and 3.12.2; older releases are not tested

### Recommended: Conda Environment

Using Conda ensures all dependencies (especially GDAL) are properly managed:

```bash
# Create environment from the provided environment.yml
conda env create -f environment.yml

# Activate the environment
conda activate gttk
```

### Module Installation

**Activate the environment first.** GTTK's remaining dependencies install with pip, but
GDAL does not, and the two steps are not interchangeable:

```bash
conda activate gttk     # <- not optional; see the note below
pip install -e .        # editable install for development
# or: pip install .     # for production
```

This makes the `gttk` command available within your Conda environment.

> **Why GDAL is not a pip dependency.** The `gdal` package on PyPI is a source
> distribution of the *Python bindings* only — installing it compiles them against a
> GDAL C++ library that must already be on the machine. Run `pip install -e .` outside
> the Conda environment and pip will spend several minutes building before failing with
> `fatal error C1083: Cannot open include file: 'gdal.h'`, which is a confusing way to be
> told the environment was not activated. GDAL is therefore declared in
> `environment.yml` and left out of `pyproject.toml`'s dependencies, so pip fails fast
> and GTTK reports the problem in plain language instead. If the GDAL library *and* its
> development headers are already installed, `pip install ".[gdal]"` will build the
> bindings.

### Key Dependencies

The `environment.yml` includes:

- `python>=3.12`
- `gdal>=3.12` – from conda-forge, not pip (see above)
- `jsonpath-ng`
- `lxml`
- `matplotlib`
- `mistune`
- `numpy>=2.0`
- `openpyxl`
- `tifffile`
- `psutil`

## Usage Guide

GTTK provides five specialized command-line tools, each designed for a specific workflow in GeoTIFF analysis and optimization. Every tool generates comprehensive reports to document results and validate changes.

The [`example_reports/`](example_reports/) directory contains sample HTML reports demonstrating each tool's output format. These examples are referenced below in the tool descriptions to illustrate real-world applications and results.

### The `gttk` Command

GTTK provides a unified command-line interface with five specialized tools, plus `optimize-arc`, the ArcGIS Pro variant of `optimize`. Use the `--help` flag to see available tools and options:

```bash
# Show all available tools
gttk --help

# Show help for a specific tool
gttk compare --help
gttk optimize --help
gttk optimize-arc --help
gttk test --help
gttk read --help
gttk validate --help
```

### Tool: Compare Compression (`gttk compare`)

#### Description

**Purpose**: Validate compression results by comparing baseline and processed GeoTIFF files.

Compression reports provide side-by-side comparison of baseline (input) and comparison (output) GeoTIFF files, including:

- File size reduction metrics
- Compression algorithm and settings comparison
- Data integrity validation (min/max/mean comparison)
- The unit of the values in both files, when either states one
- COG validation comparison
- Metadata changes summary
- Performance implications
- Visual quality assessment guidance

A compression report is also generated each time `gttk optimize` is run, comparing the input and output files to gauge the effectiveness of the optimization and break down the changes in data content and file structure.

#### Command-Line Arguments

| Argument | Short | Type | Required | Default | Description |
| -------- | ----- | ---- | -------- | ------- | ----------- |
| `--input` | `-i` | Path | Yes | - | The baseline (or original) GeoTIFF for comparison; `--baseline` is an alias |
| `--output` | `-o` | Path | Yes | - | The comparison (or processed) GeoTIFF; `--comparison` is an alias |
| `--report-format` | `-f` | str | No | `html` | Output format for the report file (`html` or `md`); the historic spelling `--report_format` still works |
| `--open-report` | - | bool | No | `True` | Open the report automatically after generation |
| `--verbose` | `-v` | flag | No | `False` | Enable verbose logging |

#### Example Usage

```bash
# Compare original DEM with compressed version
gttk compare -i original_dem.tif -o compressed_dem.tif

# Generate Markdown report instead of HTML
gttk compare -i baseline.tif -o optimized.tif --report-format md
```

---

#### Example Reports

**1. [Pix4DMapper_ebee_ortho_JXL_comp.html](example_reports/Pix4DMapper_ebee_ortho_comp.html)**

**Description**: Pix4DMapper orthomosaic processed from ebee drone imagery

- The original image used LZW compression with an 8-bit alpha band, which is very inefficient for imagery.
- The alpha band used for masking areas outside the mosaic was replaced with a transparency mask that also fixed edge effects while reducing file size.
- YCbCr JPEG compression at quality=90 (visually lossless) reduced the image size by 86% relative to the input LZW compression.
- The input histogram displays the alpha band on a different axis so its bimodal distribution doesn't flatten the RGB bands.

**2. [USGS_1M_11_x33y541_WA_NorthCentral_2021_B21_comp.html](example_reports/USGS_1M_11_x33y541_WA_NorthCentral_2021_B21_comp.html)**

**Description**: A one-meter-resolution DEM produced through the USGS 3D Elevation Program (3DEP) in northern Washington State, available at [this link](https://www.sciencebase.gov/catalog/item/66726a21d34e84915adbb360).

- The source USGS DEM, already a COG with overviews, reduced in size by 49% simply by switching from LZW to DEFLATE, rounding to 1 cm, and using Predictor 2 instead of 3.

### Tool: Optimize Compression (`gttk optimize`)

#### Description

**Purpose**: Create optimized, compressed GeoTIFF files with intelligent defaults and COG compliance.

This powerful tool combines multiple optimization techniques into a single, streamlined workflow:

- **Intermediates in memory** (GDAL's virtual file system) when they fit, beside the output when they would not
- **Automatic predictor selection** for optimal lossless compression (LZW/DEFLATE/ZSTD)
- **Native compound CRS handling** for elevation data with vertical datums
- **Alpha-to-mask conversion** for imagery (RGBA → RGB + internal mask)
- **Precision control via rounding** for floating-point data
- **Intelligent data-aware defaults** that adapt to product type
- **Multi-algorithm support**: JPEG, JXL, LZW, DEFLATE, ZSTD, LERC, and uncompressed
- **Lossy and lossless modes** with controlled quality/error thresholds
- **Cloud-Optimized GeoTIFF (COG) creation** with proper internal structure
- **Internal overview generation** with optimized tiling and resampling
- **NoData value remapping** and validation for data type compatibility
- **Custom vertical datum support** (EPSG codes, names, or WKT strings)
- **PixelIsPoint vs PixelIsArea** automatic assignment by product type with override option; masks of an elevation model stay on its posts
- **Metadata preservation and enhancement** including external XML embedding
- **Units that stay with their values**: every band keeps the unit of the input or gets the one stated with `--unit`, and the output is checked for it
- **GeoTIFF v1.1 compliance** with WKT2 spatial reference encoding
- **Esri compatibility**: Automatic EPSG code lookup for non-standard CRS
- **Statistics calculation** with optional PAM .aux.xml generation
- **Automated comparison reports** showing before/after compression analysis

#### Command-Line Arguments

| Argument | Short | Type | Required | Default | Description |
| -------- | ----- | ---- | -------- | ------- | ----------- |
| `--input` | `-i` | Path | Yes | - | Input source GeoTIFF file path |
| `--output` | `-o` | Path | Yes | - | Output COG file path |
| `--product-type` | `-t` | str | Yes | - | Type of GeoTIFF product (`dem`, `image`, `error`, `scientific`, `thematic`) |
| `--raster-type` | `-r` | str | No | Profile | Override raster type (`point` for PixelIsPoint, `area` for PixelIsArea) |
| `--algorithm` | `-a` | str | No | Profile | Compression algorithm (`JPEG`, `JXL`, `LZW`, `DEFLATE`, `ZSTD`, `LERC`, `NONE`) |
| `--vertical-srs` | `-s` | str | Varies | - | Vertical SRS for elevation products: required for `dem`, ignored for every other type |
| `--unit` | `-u` | str | No | inherited from the input file | Unit of the values, e.g. `m`: one for all bands, or a comma-separated list with one for each (`none` states no unit). It is stated as given, and no value is converted; see [Units of the Values](#units-of-the-values) |
| `--nodata` | `-n` | float | No | inherited from the input file | NoData value, for any product type; `nan` selects NaN |
| `--decimals` | `-d` | int or `none` | No | Profile | Decimal places to round DEM/error/scientific data, or `none` (also `off`, `keep`) to keep full precision |
| `--predictor` | `-p` | int | No | Profile | Predictor for LZW/DEFLATE/ZSTD compression (1, 2, or 3) |
| `--max-z-error` | `-z` | float | No | Profile | Max Z error for LERC compression |
| `--level` | `-l` | int | No | 6 (DEFLATE), 9 (ZSTD) | Compression level for DEFLATE or ZSTD |
| `--quality` | `-q` | int | No | `90` | JPEG/JXL quality (75-100) for image products; floating-point values in JXL are always lossless |
| `--geo-metadata` | `-g` | bool or path | No | `False` | Embed an XML metadata record in the GEO_METADATA tag: `True` embeds the external XML file found beside the input, a path embeds that record. The record is pretty-printed without being changed |
| `--software-stamp` | - | bool | No | `True` | Append " - optimized by GeoTIFF ToolKit v<version>" to `TIFFTAG_SOFTWARE`, or set it when the input has none. `False` leaves the input's tag as it is, for a product header the pipeline has already written |
| `--write-pam-xml` | `-w` | bool | No | `True` | Write an Esri-compatible .aux.xml PAM statistics file |
| `--tile-size` | - | int | No | `512` | Tile size in pixels for primary layer and overviews |
| `--mask-alpha` | - | bool | No | Profile | Convert alpha band to internal mask (RGB+mask) vs. preserve RGBA; `True` except for `thematic` |
| `--mask-nodata` | - | bool | No | Profile | Add NoData pixels to transparency mask |
| `--cog` | - | bool | No | `True` | Create a Cloud Optimized GeoTIFF |
| `--overviews` | - | bool | No | `True` | Generate internal overviews |
| `--overview-resampling` | - | str | No | Profile | Resampling kernel for overviews (`NEAREST`, `AVERAGE`, `BILINEAR`, `CUBIC`, `CUBICSPLINE`, `LANCZOS`, `MODE`, `RMS`, `GAUSS`) |
| `--overview-compress` | - | str | No | same as `--algorithm` | Compression for overviews |
| `--overview-predictor` | - | int | No | same as `--predictor` | Predictor for overviews |
| `--num-threads` | - | str | No | `ALL_CPUS` | Worker threads for compression; lower it when running several `gttk` processes at once |
| `--report` | - | bool | No | `True` | Generate the before/after comparison report. Set `False` for batch runs |
| `--report-format` | `-f` | str | No | `html` | Output format for the report file (`html` or `md`) |
| `--report-suffix` | - | str | No | `_comp` | Suffix for the report filename |
| `--open-report` | - | bool | No | `True` | Open the report automatically after generation |
| `--show-defaults` | - | str, optional | No | - | Print every setting that would be used for a product type (or for all of them), and where each one comes from, then exit |
| `--verbose` | `-v` | flag | No | `False` | Enable verbose logging |

#### Product-Type Profiles

`Profile` in the table above means the value is chosen from `--product-type` when you
omit the flag. These are those values — exactly what a bare
`gttk optimize -t TYPE -i in.tif -o out.tif` produces:

| `-t` | `-a` | `-p` | `-d` | `-z` * | `--mask-nodata` | `--mask-alpha` | `--overview-resampling` | `--raster-type` † |
|---|---|---|---|---|---|---|---|---|
| `dem` | DEFLATE | 2 | 2 | 0.01 | False | True | BILINEAR | Point |
| `error` | DEFLATE | 1 | 1 | 0.1 | False | True | NEAREST | Point |
| `scientific` | DEFLATE | 3 | none | 0 | False | True | BILINEAR | Point |
| `image` | JPEG | - | - | n/a | True | True | NEAREST | Area |
| `thematic` | DEFLATE | 1 | - | 0 | False | False | NEAREST | Area |

\* `-z` applies only when you select `-a LERC`; the column shows what LERC would use.
LERC is not offered for `image`, and must stay lossless (`0`) for `thematic` — a
non-zero tolerance merges adjacent class codes and is rejected.

† `thematic` data keep the `Point` of their input: a mask of an elevation model has the model's
posts, and as `Area` its outer cells would reach half a cell into the neighboring tiles.

Some defaults follow the codec rather than the product type: `-p` and `-d` apply to
LZW/DEFLATE/ZSTD only, `-q` (`90`) to JPEG/JXL only, and `-l` is `6` for DEFLATE and
`9` for ZSTD. `-p 3` is the floating-point predictor and falls back to `2` on integer
data. `--overview-compress` and `--overview-predictor` inherit `--algorithm` and
`--predictor`. Two defaults follow the raster: an `error` raster of floats that is not
rounded (`-d none`) gets `-p 3`, and a raster with a palette gets `NEAREST` overviews
whatever its type.

The same table is printed at the end of `gttk optimize --help`. To see every resolved
value for one product type, with a note of where each one came from:

```bash
gttk optimize --show-defaults dem
```


#### Example Usage

```bash
# Compress a DEM with ZSTD, rounding to 2 decimal places
gttk optimize -i source_dem.tif -o output_dem.tif -t dem -a ZSTD \
  -s EGM2008 --decimals 2

# Compress an orthomosaic with JPEG
gttk optimize -i ortho.tif -o ortho_compressed.tif -t image -a JPEG -q 90

# Compress a thematic raster with DEFLATE
gttk optimize -i landcover.tif -o landcover_cog.tif -t thematic -a DEFLATE --nodata 0

# Compress an error raster (the standard deviation of the height at each post) and state its unit
gttk optimize -i dem_error.tif -o dem_error_cog.tif -t error --unit m

# High-precision compression with LERC (1 cm max error for elevation in meters)
gttk optimize -i scientific.tif -o scientific_lerc.tif -t scientific -a LERC \
  --max-z-error 0.01
```

#### Example Reports

**1. [INEGI_f13a35e4_ms_comp.html](example_reports/INEGI_f13a35e4_ms_comp.html)**

**Description**: A 1.5m Digital Surface Model (DSM) over Mazatlán, Mexico produced and distributed by the Instituto Nacional de Estadística y Geografía (INEGI) on their [portal](https://www.inegi.org.mx/contenidos/productos/prod_serv/contenidos/espanol/bvinegi/productos/geografia/imagen_cartografica/1_10_000/lidar/1_5m/Superficie/889463844341_t.zip).The producer-grade (`--reader-type=producer`) [OLD](example_reports/INEGI_f13a35e4_ms_OLD_meta.html) and [NEW](example_reports/INEGI_f13a35e4_ms_NEW_meta.html) metadata reports are provided for context.

- The sidecar XML file packaged with the OLD file was written to the internal GEO_METADATA TIFF Tag (#50909) in the NEW file.
- For comparison, the OLD report shows the XML in `text` format and the NEW report shows it in `table` format.
- GTTK translated the ISO-8859-1 (Latin-1) character encoding to UTF-8, preserving the special characters.
- The input NoData value (-3.402823466385289e+38) is problematic because it is read as `-inf` by software, causing calculation errors; mapping those pixels to NaN solved the problem.
- The NEW file carries the vertical datum that INEGI's *Norma Técnica para el Sistema Geodésico Nacional* defines for Mexico, NAVD88 height (EPSG:5703), in the compound CRS "Mexico ITRF2008 / UTM zone 13N + NAVD88 height". GeoTIFF 1.1 stores it as `ProjectedCRSGeoKey` 6368 and `VerticalGeoKey` 5703, so it reads back intact in every GIS. INEGI's geoid model GGM10 is the *transformation* between ITRF2008 ellipsoidal heights and NAVD88 orthometric heights, not a datum, and is not written into the file: PROJ and Esri both already apply it when asked to move between the two.
- The Esri Projection Engine (PE) String in the OLD header was removed from the NEW header because the 2D Projected CS was replaced with the 3D Compound CRS with NAVD88 height.
- Updating from GeoTIFF v1.0 to v1.1 ([OGC GeoTIFF Standard](https://www.ogc.org/standards/geotiff/)) reduced the GeoKey Directory complexity, dropping GeoKey count from 17 to 4 for the *horizontal components* and removing the "User-Defined" `GeographicCSTypeGeoKey`/`ProjectedCSTypeGeoKey` types assigned by Esri for the "Mexico ITRF2008 / UTM zone 13N" projected CRS.
- The `Tiling and Overviews` section includes pyramids in the external `.ovr` file as the only IFD is the main image. (Note: The `.ovr` files are NOT factored into the file size or space savings calculations).

**2. [USGS_ortho_054-083_comp.html](example_reports/USGS_ortho_054-083_comp.html)**

**Description**: 2015 East West Gateway 6-inch, 4-band Orthophotography over the Gateway Arch and downtown St. Louis, Missouri, USA. The analyst-grade (`--reader-type=analyst`) [OLD](example_reports/USGS_ortho_054-083_OLD_meta.html) and [NEW](example_reports/USGS_ortho_054-083_NEW_meta.html) metadata reports are included for context.

- The original image distributed on the [USGS EarthExplorer website](https://earthexplorer.usgs.gov/scene/metadata/full/5e83a2397d63a400/3827956_054083/) is uncompressed.
- JXL compression at quality=90 (visually lossless) reduced the 4-band Color Near-Infrared (CNIR) image size by 88% (8.2x).
- The tiling and overviews were optimized and standardized: 128px (main image) and 64px (overview) tiles were replaced with 512px tiles everywhere.
- This reduced the tile count from 5,716 to 409 (a 93% decrease) and levels from 8 to 5.
- The output image is a valid COG, which is consistent with [earlier efforts](https://www.usgs.gov/news/technical-announcement/usgs-digital-elevation-models-dem-switching-new-distribution-format) by the USGS to distribute more of its content in that format.

---

### Tool: Test Compression (`gttk test`)

#### Description

**Purpose**: Benchmark multiple compression settings to find optimal configurations.

Compression Test reports benchmark multiple compression settings - chosen based on the product type or provided by the user as a custom list - to help identify optimal configurations. These metrics are compared to both the input GeoTIFF and a temporary uncompressed GeoTIFF that serves as a benchmark for performance. Each Excel spreadsheet includes:

- Test parameters for each compression configuration
- File size metrics (original size, compressed size, compression ratio)
- Write performance (how fast `gttk optimize` makes the file, without its comparison report)
- Read performance (how fast one thread decodes every pixel at full resolution, once the file is in memory)
- Compression efficiency rankings
- Recommended optimal settings

File Size and Compression sections also include a `Delta (%)` column, which is the value relative to the original file. This apples-to-apples comparison helps to determine whether any compression configurations provide a substantial benefit, or the original file is good enough to keep unchanged.

Both speeds are megabytes of *uncompressed* pixels per second, so they depend on the time alone and not on how small the file became. The `Ratio` columns compare them with the uncompressed reference: 0.5 means that it took twice as long. Run the test on a computer that has little else to do, because writing uses all of its cores. Each file is written only once, so a difference of 10% between two write speeds can be chance. Workbooks made before version 0.14.0 measured something else, and their speeds cannot be compared with these.

#### Command-Line Arguments

| Argument | Short | Type | Required | Default | Description |
| -------- | ----- | ---- | -------- | ------- | ----------- |
| `--input` | `-i` | Path | Yes | - | Source GeoTIFF file or directory for testing |
| `--output` | `-o` | Path | No | derived from the input name, alongside the input | Path to save the output report table in Excel format (.xlsx) |
| `--csv-params` | `-c` | Path | Excl.¹ | - | Path to CSV file with compression parameters to test |
| `--product-type` | `-t` | str | Excl.¹ | - | Use preset template for product type (`dem`, `image`, `error`, `scientific`, `thematic`) |
| `--temp-dir` | - | Path | No | a `<input stem>_gttk_test` directory beside the output workbook | Directory for the temporary compressed GeoTIFFs; each run uses a `run_*` subdirectory of it |
| `--log-file` | - | Path | No | `test_compression_debug.log` in the temporary directory | Path to a log file for debugging |
| `--delete-test-files` | - | bool | No | `True` | Delete the temporary compressed GeoTIFFs after the test; each candidate's comparison report stays in the run directory |
| `--open-report` | - | bool | No | `True` | Open the Excel report automatically after generation |
| `--arc-mode` | - | bool | No | `False` | Route log messages to the ArcGIS Pro geoprocessing pane (set by the toolbox) |
| `--optimize-script` | - | Path | No | the installed gttk package is used directly | Run the candidates with this `optimize_compression.py` instead of the installed package |
| `--verbose` | `-v` | flag | No | `False` | Enable verbose logging |

*¹ Mutually exclusive: Either `--csv-params` or `--product-type` must be provided.*

#### Test Cases of Your Own

`--csv-params` takes a CSV file, as Excel saves it, with one test case per row:

```csv
type,algorithm,level,predictor,decimals,max_z_error,vertical_srs,comment
dem,DEFLATE,9,2,2,,EPSG:5703,"our setting so far, for comparison"
dem,ZSTD,15,3,none,,EPSG:5703,all decimals
dem,LERC_ZSTD,,,,0.01,EPSG:5703,
```

`type` and `algorithm` are required, and a `dem` needs its `vertical_srs`. The other columns are
`level`, `predictor`, `decimals`, `max_z_error`, `quality`, `nodata`, `tile_size`, `cog` and
`overviews`, with the meaning of the options of `gttk optimize`, and `comment` for a note, which
appears in the last column of the workbook. A text with a comma in it needs quotes, as Excel writes
them. An empty cell leaves the default in place. A mistake in the table is reported with its line
before the first test runs.

#### Example Usage

```bash
# Test DEM compression with preset DEM template options -
# see: gttk/resources/templates/compression_options_dem.csv
gttk test -i source_dem.tif -t dem

# Test all GeoTIFF files in a directory (assumes all are valid image products)
# see: gttk/resources/templates/compression_options_image.csv
gttk test -i input_directory/ -t image

# Test with custom CSV parameters
gttk test -i ortho.tif -c custom_params.csv
```

#### Example Reports

The speeds in both workbooks are medians of three runs on a laptop with eight cores.

**1. [Pix4DMapper_ebee_ortho_test.xlsx](example_reports/Pix4DMapper_ebee_ortho_test.xlsx)**

**Description**: Pix4DMapper orthomosaic processed from ebee drone imagery

- Removing the predictor (1=None) reduced the compression by 20%.
- DEFLATE and ZSTD increase efficiency ~20%, but the lossless predictive algorithms don't come close to JPEG and JXL!
- Visually lossless (Quality=90) JPEG with YCbCr colorspace is 85.5% more efficient than LZW (92.4% total).
- Visually lossless JXL is 89.1% more efficient than LZW (94.2% total).
- True JXL lossless is still twice as efficient as LZW (75.1% total).
- In this example, JXL is ~25% more efficient than JPEG with fewer visual artifacts, but takes 2.8 times as long to write and 4.7 times as long to read. Lossless JXL is by far the slowest: about 30 milliseconds to decode a tile of 512 x 512 pixels.

**2. [USGS_1M_11_x33y541_WA_NorthCentral_2021_B21_test.xlsx](example_reports/USGS_1M_11_x33y541_WA_NorthCentral_2021_B21_test.xlsx)**

**Description**: A one-meter-resolution DEM produced through the USGS 3D Elevation Program (3DEP) in northern Washington State, available at [this link](https://www.sciencebase.gov/catalog/item/66726a21d34e84915adbb360).

- Changing from LZW (the input algorithm) to DEFLATE reduced file size by ~20%.
- Changing Predictor from 3 (Floating-point) to 2 (Horizontal differencing) after rounding to 1 cm reduced it by another ~20%.
- Using Predictor 2 *without* rounding increased file size by 13 to 20%, indicating Predictor 3 is better for full-precision data.
- ZSTD is 2 to 8% more efficient than DEFLATE and loads 12 to 60% faster into memory.
- Lossless LERC (Max Z Error = 0) achieves only ~5% compression, making it the least efficient algorithm.
- Controlled lossy LERC with 1 cm precision (Max Z Error = 0.01) achieves the highest compression at ~75% (55% improvement over unrounded LZW). It also loads more than twice as fast as DEFLATE and ZSTD, and takes no longer to write than an uncompressed file.
- LZW is the slowest to read, followed by DEFLATE. This difference has no performance impact in GIS browsers with tiled COGs, as even LZW decodes a tile of 512 x 512 pixels in less than 3 milliseconds on a modern processor.

---

### Tool: Read Metadata (`gttk read`)

#### Description

**Purpose**: Extract and display comprehensive metadata from GeoTIFF files.

Metadata reports provide comprehensive information about a single GeoTIFF file, including:

- File overview (size, dates, compression efficiency, and transparency type)
- "Compact" (essential) or "Complete" (everything) TIFF tag listing with numeric values and text descriptions
- Embedded XML metadata (formatted or syntax-highlighted)
- GeoKeys (projection, datum, ellipsoid, raster type, etc.)
- Spatial Reference (a readable summmary of the projection information for analysts)
- Spatial Extent rendered in Bounding Box, GeoTransform and Geographic Extent sections
- Syntax-highlighted Well Known Text 2 (WKT2) and PROJJSON strings
- Band statistics and histograms
- Tables with detailed Tiling and Overview breakdowns
- Table listing Image File Directory (IFD) properties including transparency mask and overviews with compression details
- COG validation status
- Internal and external XML metadata as a syntax-highlighted XML string or table

#### Command-Line Arguments

| Argument | Short | Type | Required | Default | Description |
| -------- | ----- | ---- | -------- | ------- | ----------- |
| `--input` | `-i` | Path | Yes | - | Path to the input GeoTIFF file |
| `--page` | `-p` | int | No | `0` | Image File Directory (IFD) page to read |
| `--banner` | `-b` | str | No | no banner | Text for a banner at the top/bottom of report (e.g., classification) |
| `--reader-type` | `-r` | str | Excl.¹ | `producer` | Target reader type (`analyst` or `producer`) |
| `--sections` | `-s` | str[] | Excl.¹ | the set implied by `--reader-type` | Specific metadata sections to include in the report |
| `--xml-type` | `-x` | str | No | `table` | Present metadata as `table` or syntax-highlighted `text` |
| `--tag-scope` | `-t` | str | No | `complete` | Level of detail for TIFF tags (`complete` or `compact`) |
| `--write-pam-xml` | `-w` | bool | No | `False` | Write an Esri-compatible .aux.xml PAM statistics file |
| `--report-format` | `-f` | str | No | `html` | Format for the output report (`html` or `md`) |
| `--report-suffix` | - | str | No | `_meta` | Suffix to append to the output report filename |
| `--open-report` | - | bool | No | `True` | Open the report automatically after generation |
| `--arc-mode` | - | bool | No | `False` | Route log messages to the ArcGIS Pro geoprocessing pane (set by the toolbox) |
| `--verbose` | `-v` | flag | No | `False` | Enable verbose logging |

*¹ Mutually exclusive: If `--sections` is not provided, defaults to use `--reader-type`.*

#### External XML Metadata

`gttk read`, `gttk validate` (its `xml` section), `gttk optimize` and `gttk optimize-arc` look
for an external XML metadata file by name and use the first match: `<stem>.xml`, then
`<stem>_meta.xml`, beside the raster; then the same two names in the raster's parent
directory; then `<stem>.xml` in a `metadatos/` directory beside the raster's directory, which
is INEGI's delivery layout. A batch run over a directory therefore reads XML from one level
above the directory it was pointed at, on purpose.

#### The GEO_METADATA Tag and Product Headers

`gttk optimize` can embed an XML metadata record (ISO 19115/19139, FGDC, an agency profile)
in the GEO_METADATA tag (50909): `--geo-metadata True` embeds the external file found as
above, `--geo-metadata PATH` embeds that record. Either way the record is pretty-printed, so
that `gdalinfo` and a QGIS layer's properties show it readably, and the formatting is checked
to have changed nothing: the formatted record and the file canonicalize (C14N) to the same
bytes, or lxml's own indentation is used instead. The text is embedded as UTF-8 whatever the
file's encoding was. A record that cannot be read or is not well-formed XML fails the run.

A record that is already in the input's GEO_METADATA tag is never touched: it reaches the
output byte for byte, as do every GDAL metadata item and `TIFFTAG_*` value the input carries.
The one tag GTTK writes on its own is `TIFFTAG_SOFTWARE`, to which it appends
` - optimized by GeoTIFF ToolKit v<version>` (or which it sets when the input has none);
`--software-stamp False` leaves it exactly as the producer wrote it, for a product header a
pipeline has already finished.

#### Example Usage

```bash
# Generate comprehensive metadata report
gttk read -i example.tif

# Generate compact report for analysts
gttk read -i example.tif --reader-type analyst --tag-scope compact

# Generate Markdown report with custom banner
gttk read -i classified.tif --report-format md --banner "UNCLASSIFIED"
```

#### Example Reports

**1. [ASTER_PCA_bands1-9_meta.html](example_reports/ASTER_PCA_bands1-9_meta.html)**

**Description**: A multi-band Principal Component Analysis (PCA) over the Gobi Desert in Mongolia, constructed from all 9 VNIR and SWIR bands of the Advanced Spaceborne Thermal Emission & Reflectance Radiometer (ASTER) satellite. Raw data are from granule `AST_07XT_00404082004040535_20250325113927` (LP DAAC, `s3://lp-prod-protected/AST_07XT.004/`).

- Synchronizes font and patch colors between band-specific GDAL metadata, Statistics columns and Histogram chart.
- Displays a layered histogram with all bands in one chart for contrast and to reduce real estate.
- Main "image" rounded to 3 decimals to preserve calculation precision, warranting use of Predictor 3.
- Overviews are NOT rounded because GDAL doesn't support rounding of masked overviews.

**2. [us_nga_egm08_1_meta.html](example_reports/us_nga_egm08_1_meta.html)**

**Description**: The Earth Gravitational Model of 2008 (EGM2008) at 1 arc minute resolution. EGM2008 is a product of the U.S. National Geospatial-Intelligence Agency (NGA) [Office of Geomatics](https://earth-info.nga.mil/).

- Reports the essential metadata required for the [Geodetic TIFF Grid (GTG)](https://proj.org/en/stable/specifications/geodetictiffgrids.html) specification used by PROJ.
- Uses Spatial Reference, Bounding Box, and WKT sections to describe the 3D Geographic WGS 84 CRS (`EPSG:4979`)
- Confirms that the EGM is a COG - a critical requirement for a GTG, supporting near-instant retrieval of geoid height anywhere in the world.

---

### Tool: Validate Metadata (`gttk validate`)

#### Description

**Purpose**: Validate GeoTIFF metadata against user-defined rules for quality assurance and compliance checking.

The Validate Metadata tool enables automated validation of GeoTIFF files against product-specific requirements, supporting:

- **TIFF Tag validation**: Verify bit depth, compression, sample format, and other core metadata
- **GeoKey validation**: Check spatial reference parameters (CRS codes, raster type, datum)
- **GDAL Metadata validation**: Validate statistics, area/point designation, and custom metadata
- **XML Metadata validation**: Validate embedded (GEO_METADATA, XMP) or external XML using XPath
- **PROJJSON validation**: Validate coordinate reference system definitions using JSONPath
- **Extended data types**: Validate date, datetime, URL, and email formats
- **Batch processing**: Validate entire directories with filename pattern filtering

Rules are defined in TOML format and organized by data product (e.g., 3DEP, NAIP, GLO-30). See [`gttk/utils/validation/README.md`](gttk/utils/validation/README.md) for comprehensive documentation on creating validation rules.

A rule can compare a value with the file's own name: `{stem}` and `{name}` are always
available in `expected`, and a product's `[PRODUCT.filename]` `pattern` (a regular expression
matched against the file stem) adds its named groups, so a tile's identifier or the record it
embeds can be held to the geocell in its filename. The bundled `TILE-PLACEHOLDERS-EXAMPLE`
product shows the syntax.

#### Command-Line Arguments

| Argument | Short | Type | Required | Default | Description |
| -------- | ----- | ---- | -------- | ------- | ----------- |
| `--input` | `-i` | Path | Yes | - | Input GeoTIFF file or directory to validate |
| `--product` | `-p` | str | Yes | - | Product name to validate against (must exist in rules file) |
| `--rules-dir` | `-r` | Path | No | the rules bundled with GTTK | Directory containing TOML validation rule files |
| `--sections` | `-s` | str[] | No | all sections with rules | Specific sections to validate (e.g., `tag geokey gdal`) |
| `--name-filter` | `-n` | str | No | no filter | Filter files by name substring (directory mode only) |
| `--output-dir` | `-o` | Path | No | `<basename>_validation/` beside the input | Parent directory for validation output folder |
| `--write-reports` | `-w` | bool | No | `True` | Write individual HTML/MD reports for each file |
| `--report-format` | `-f` | str | No | `html` | Output format for individual reports (`html` or `md`) |
| `--open-report` | - | bool | No | `True` | Open the JSON results file after generation |
| `--verbose` | `-v` | flag | No | `False` | Enable verbose logging |

#### Output Structure

When validation completes, GTTK creates an output folder containing:

- **`validation_results.json`**: Complete validation results with file metadata, statistics, and rule outcomes
- **`validation_map.gpkg`**: GeoPackage with file footprints and validation status for GIS visualization
- **Individual reports** (if `--write-reports` is enabled): HTML or Markdown reports with `_PASS` or `_FAIL` suffix

The output folder is named `{input_basename}_validation/` and placed alongside the input by default, or in the directory specified by `--output-dir`.

#### Example Usage

```bash
# Validate a single file against DGED5 product rules
gttk validate -i elevation.tif -p DGED5

# Validate all files in a directory
gttk validate -i /data/dems/ -p 3DEP

# Filter files by name substring (directory mode)
gttk validate -i /data/ -p NAIP --name-filter "ortho"

# Use custom rules directory and specify output location
gttk validate -i input.tif -p GLO-30 -r /path/to/rules/ -o /reports/

# Generate Markdown reports instead of HTML
gttk validate -i input.tif -p 3DEP --report-format md

# Validate specific sections only
gttk validate -i input.tif -p DGED5 -s tag geokey gdal
```

#### Example Reports

<!-- TODO: Add example report links here -->

---

## ArcGIS Pro Toolbox

The GTTK ArcGIS Pro Toolbox stored in `toolbox/GTTK_Toolbox.pyt` provides a complete GUI interface for GIS analysts who prefer point-and-click workflows over command-line interfaces. The toolbox abstracts the complexity of 20+ command-line arguments into intuitive, validated parameter dialogs with smart defaults and dynamic updates.

**Key Benefits**:

- **Visual parameter selection** with validation and helpful descriptions
- **Dynamic UI updates** that adjust available options based on product type and algorithm
- **Integrated with ArcGIS workflows** - add outputs directly to maps
- **Automatic report generation** with options to open results immediately
- **Five complete tools** matching all CLI capabilities

<p align="center">
  <img src="images/arcgis_toolbox_panels.png" alt="GTTK Toolbox parameter dialogs for all five tools" width="800">
  <br>
  <em>All five parameter dialogs, showing intelligent parameter organization and dynamic updates. The toolbox also displays in Spanish -- see <a href="#toolbox-language">Toolbox Language</a>.</em>
</p>

**Quick Start for Existing QGIS/OSGeo4W Users**: If you already have QGIS installed, you likely have OSGeo4W configured. Look for "OSGeo4W Shell" in your Windows Start menu to confirm.

### Setup Requirements

The ArcGIS Pro Toolbox requires:
1. **OSGeo4W with GDAL** - A standalone GDAL environment isolated from ArcGIS Pro's internal GDAL
2. **Python environment with tifffile** - A cloned ArcGIS Pro conda environment with the `tifffile` and `jsonpath-ng` packages installed, made the active environment

For detailed installation and configuration instructions, see the **[Toolbox Setup Guide](toolbox/README.md)**.

### Toolbox Language

The toolbox displays in English or Spanish. When ArcGIS Pro loads it, the toolbox picks
the language in this order and says so in the first line of every run's messages
(`Language: es (source: ...)`):

1. The `GTTK_LANG` environment variable (`en` or `es`).
2. `config.toml` -- `[gui] language = "auto"` (default), `"en"` or `"es"`.
3. The display language chosen in ArcGIS Pro's **Options > Language** (only offered once
   an Esri language pack is installed).
4. The Windows display language.

Labels, choices, validation messages, run messages and the parameter help panel follow
the language; reports, GDAL's own output and the CLI stay in English. To force a
language, set `language = "es"` in `config.toml` and right-click the toolbox in the
Catalog pane → **Refresh** -- no restart needed. ArcGIS Pro's own interface needs Esri's
language pack to change language; the toolbox does not.

Translations live in `gttk/resources/i18n/` (strings) and `toolbox/i18n/` (help
sidecars); see [DEVELOPER.md](DEVELOPER.md#translating-the-toolbox) to edit or add one.
There is also a Spanish guide: [README.es.md](README.es.md).

---

## Configuration

GTTK uses a `config.toml` file for system-specific settings. This is primarily relevant for ArcGIS Pro Toolbox users who need to configure the OSGeo4W path.

### Key Settings

```toml
[paths]
# Path to OSGeo4W installation (required for ArcGIS Toolbox)
osgeo4w = "C:/OSGeo4W"

[gui]
# Language of the ArcGIS Pro toolbox: "auto" (follow ArcGIS Pro, then Windows), "en" or "es"
language = "auto"

[statistics]
# Tuning for the statistics calculator; the file lists every key with its meaning
max_pixels_fast_path = 0
```

### When to Edit

- **ArcGIS Pro Users**: Update `osgeo4w` path in `config.toml` to match your OSGeo4W installation; set `language` to force the toolbox's language
- **CLI Users**: Generally no configuration needed; all settings can be passed as command-line arguments
- **Large rasters**: the `[statistics]` keys choose between in-memory and blocked statistics and size the blocks

**Location**: GTTK reads the first of these that applies:

1. The file named by the `GTTK_CONFIG` environment variable (it must exist).
2. `config.toml` at the root of a source checkout, when GTTK runs from one -- the file the ArcGIS Pro toolbox reads.
3. The packaged default, `gttk/resources/config.toml`, for an installed copy.

### Environment Variables

| Variable | Effect |
|---|---|
| `GTTK_CONFIG` | Path of the `config.toml` to use, ahead of a checkout's own and the packaged default |
| `GTTK_LANG` | Language of the ArcGIS Pro toolbox, `en` or `es`, ahead of `config.toml` |
| `PROJ_DATA` (or the older `PROJ_LIB`) | Directory holding PROJ's `proj.db`. A conda-forge environment sets it on activation; `gttk` warns at startup when neither is set, because EPSG lookups fail without it |

---

## Advanced Tools: `gttk optimize-arc`

### Overview

`gttk optimize-arc` is a specialized variant of the `gttk optimize` command designed for environments that require GDAL command-line utilities instead of Python API bindings. While primarily used by the ArcGIS Pro Toolbox, it's also available as a standalone CLI tool.

### Key Differences from `gttk optimize`

| Feature | `gttk optimize` | `gttk optimize-arc` |
| ------- | --------------- | ------------------- |
| **Execution Method** | GDAL Python API (in-memory) | GDAL CLI utilities (subprocess) |
| **Performance** | Faster (no subprocess overhead) | Slightly slower (subprocess calls) |
| **ArcGIS Compatibility** | Limited (ArcGIS GDAL conflicts) | Full (isolated environment) |
| **Command Logging** | Not available | Logs all GDAL commands executed |
| **Use Case** | General CLI use, batch scripts | ArcGIS Toolbox, debugging GDAL workflows |

### Why Use `gttk optimize-arc`?

1. **ArcGIS Pro Integration**: Required for the ArcGIS Toolbox to work correctly
2. **Command Logging**: Generates a log of all GDAL commands for debugging or learning
3. **Developer Tool**: Understand the GDAL workflow by examining logged commands
4. **Reproducibility**: Commands can be extracted and run independently

### Usage

The command-line interface is identical to `gttk optimize`:

```bash
# Standard usage - identical to gttk optimize
gttk optimize-arc -i input.tif -o output.tif -t dem -a ZSTD -s EGM2008 --decimals 2

# Batch processing
gttk optimize-arc -i input_dir/ -o output_dir/ -t image -a JPEG -q 90
```

#### Command-Line Arguments

Every `gttk optimize` option applies, with the same defaults; `optimize-arc` adds one:

| Argument | Short | Type | Required | Default | Description |
| -------- | ----- | ---- | -------- | ------- | ----------- |
| `--arc-mode` | - | bool | No | `True` | Route log messages to the ArcGIS Pro geoprocessing pane; the toolbox sets it, a shell run may pass `False` |

### Command Log Output

When using `gttk optimize-arc`, all GDAL commands are logged before they run. This is the
log of `gttk optimize-arc -i dem.tif -o dem_cog.tif -t dem -s EPSG:5703` on a Float32 DEM
with NoData; the compound CRS passed to `-a_srs` is abbreviated here. The three `python`
steps run generated scripts. The first two round the values and the overviews. The third
states the units of the bands, and embeds a `--geo-metadata` record if there is one, in the
virtual file that the output is written from: `gdal_translate -stats` would drop the units.
The last command reads back which units arrived:

```text
GDAL commands staged. Total commands: 8
---------------------------------------

> gdal_translate --config OSR_WKT_FORMAT WKT2_2019 --config GTIFF_WRITE_SRS_WKT2 YES --config GTIFF_SRS_SOURCE WKT -of GTiff -co TILED=YES -co BIGTIFF=YES -mo AREA_OR_POINT=Area -mo TIFFTAG_SOFTWARE=GeoTIFF ToolKit v0.13.0 -mo AREA_OR_POINT=Point -b 1 -a_nodata -9999.0 dem.tif /tmp/gttk_otfb47w6/preprocessed.tif

> python /tmp/gttk_otfb47w6/round_data.py /tmp/gttk_otfb47w6/preprocessed.tif

> gdaladdo -r BILINEAR -ro --config OSR_WKT_FORMAT WKT2_2019 --config GTIFF_WRITE_SRS_WKT2 YES --config GTIFF_SRS_SOURCE WKT --config COMPRESS_OVERVIEW NONE --config TILED YES --config BLOCKXSIZE 512 --config BLOCKYSIZE 512 /tmp/gttk_otfb47w6/preprocessed.tif 2

> python /tmp/gttk_otfb47w6/round_overviews.py /tmp/gttk_otfb47w6/preprocessed.tif

> gdal_translate --config OSR_WKT_FORMAT WKT2_2019 --config GTIFF_WRITE_SRS_WKT2 YES --config GTIFF_SRS_SOURCE WKT -of VRT -mo AREA_OR_POINT=Point -stats -a_nodata -9999.0 -a_srs COMPOUNDCRS["WGS 84 / UTM zone 10N + NAVD88 height",PROJCRS["WGS 84 / UTM zone 10N",...],VERTCRS["NAVD88 height",...]] /tmp/gttk_otfb47w6/preprocessed.tif /tmp/gttk_otfb47w6/output.vrt

> python /tmp/gttk_otfb47w6/describe_output.py /tmp/gttk_otfb47w6/output.vrt

> gdal_translate --config OSR_WKT_FORMAT WKT2_2019 --config GTIFF_WRITE_SRS_WKT2 YES --config GTIFF_SRS_SOURCE WKT -of COG -co GEOTIFF_VERSION=1.1 -co BIGTIFF=IF_SAFER -co NUM_THREADS=ALL_CPUS -co COMPRESS=DEFLATE -co BLOCKSIZE=512 -co OVERVIEWS=FORCE_USE_EXISTING -co OVERVIEW_COMPRESS=DEFLATE -co OVERVIEW_PREDICTOR=2 -co PREDICTOR=2 -co LEVEL=6 /tmp/gttk_otfb47w6/output.vrt dem_cog.tif

> gdalinfo --config GDAL_PAM_ENABLED NO -json -nomd -norat -noct dem_cog.tif

---------------------------------------
```

### Technical Details

- **Isolated Environment**: Executes in OSGeo4W environment via `gdal_runner.py`
- **Temporary Files**: Uses disk-based temporary files (vs in-memory for `gttk optimize`)
- **Output Reports**: Generates identical comparison reports to `gttk optimize`

### When to Use Each Tool

- **Use `gttk optimize`** (standard):
  - CLI workflows outside ArcGIS Pro
  - Best performance for large files
  - Python scripting integration
  
- **Use `gttk optimize-arc`**:
  - ArcGIS Pro Toolbox (automatic)
  - Debugging GDAL workflows
  - Learning GDAL command patterns
  - Need reproducible command logs

---

## User Recommendations & Best Practices

### Compression Best Practices

Modern datasets are increasingly large, and cloud storage costs are directly proportional to data volume. This section provides practical guidance for optimizing GeoTIFF compression using GTTK.

#### General Best Practices

1. **Avoid External Compression**: Never zip GeoTIFF files. Software cannot read files inside compressed archives, and Cloud Optimized GeoTIFFs (COGs) cannot be streamed via HTTP when containerized.

2. **Quality Checks**: Always perform quality checks before and after compression using `gttk compare` to ensure data integrity.

3. **Visual Inspection**: When using lossy compression (JPEG, JXL, or lossy LERC), conduct visual inspections to verify quality requirements are met.

4. **Documentation**: Document all compression settings and processes in metadata and accompanying reports (GTTK does this automatically in comparison reports).

5. **Test First**: Use `gttk test` to determine optimal compression settings for your specific data types and use cases before processing large datasets.

6. **Consistency**: For time-series or multi-temporal datasets, use consistent compression approaches across all files to maintain comparability.

7. **Clear Distribution Info**: When distributing data, provide information about compression methods used (GTTK reports include this automatically).

#### Algorithm Selection Guide

**For Multi-Band Imagery:**

- **Primary Choice**: JPEG with `--quality=90` for photographic/satellite imagery
- **Alternative**: JXL with `--quality=90` for better compression (~25% better than JPEG), for 8-bit imagery and for 16-bit imagery that uses the whole range. With 11 or 12 bits in a 16-bit file, and with floating-point values, use lossless JXL (`--quality=100`); see [Understanding JXL Quality Settings](#understanding-jxl-quality-settings)
- **Considerations**:
  - Use `--mask-alpha=True` (default) to convert RGBA to RGB+mask
  - Use `--mask-nodata=True` (default) for imagery with NoData values
  - YCbCr color space is automatically applied by GTTK for JPEG images with three bands

**For Elevation and Scientific Data:**

*DEFLATE (Zip):*

```bash
gttk optimize -i input.tif -o output.tif -t dem -a DEFLATE -s EPSG:5703 --predictor=3
```

- **Strengths**: Good compression, widely supported, stable
- **Weaknesses**: Slower to read and less efficient than ZSTD/LERC
- **Use Case**: General-purpose lossless compression with broad compatibility (the default)

*LZW (Lempel-Ziv-Welch):*

```bash
gttk optimize -i input.tif -o output.tif -t dem -a LZW -s EPSG:5703 --predictor=2
```

- **Strengths**: Lossless, widely supported, predictable performance
- **Weaknesses**: Less efficient than DEFLATE/ZSTD, and slower to read than both
- **Use Case**: Legacy software compatibility required

*ZSTD (ZStandard):*

```bash
gttk optimize -i input.tif -o output.tif -t dem -a ZSTD -s EPSG:5703 --predictor=3
```

- **Strengths**: Excellent compression, fast to read, flexible compression levels (1-22)
- **Weaknesses**: May not be supported in legacy software
- **Use Case**: Recommended for elevation/scientific data when software supports it

*LERC (Limited Error Raster Compression):*

```bash
# Near-lossless (1 cm max error for elevation in meters) -- this is the dem default,
# so selecting LERC without --max-z-error gives you this, not lossless
gttk optimize -i input.tif -o output.tif -t dem -a LERC -s EPSG:5703

# Lossless -- ask for it explicitly
gttk optimize -i input.tif -o output.tif -t dem -a LERC -s EPSG:5703 --max-z-error=0

# Class rasters: lossless only, and a non-zero tolerance is rejected
gttk optimize -i classes.tif -o classes_lerc.tif -t thematic -a LERC
```

- **Strengths**: Excellent compression for floating-point data, quantifiable error tolerance, fast to read and write
- **Weaknesses**: Not supported in all legacy software, not optimal for integer data
- **Use Case**: Floating-point scientific data where controlled precision loss is acceptable
- **Availability**: `dem`, `error`, `scientific`, and `thematic`. Esri writes lossless LERC
  widely, so `thematic` is supported — but only at `--max-z-error=0`: a lossy tolerance
  quantises neighbouring values together and merges adjacent class codes, the same way an
  interpolating overview kernel invents them. LERC is not offered for `image`, where its
  block bit-packing buys little on 8-bit RGB and its lossy mode is beaten by JPEG/JXL at
  every quality.
- **Error rasters**: LERC stores the values of a small block in steps of twice the tolerance,
  counted from the smallest value in the block. The default of `0.1` therefore means steps of
  0.2, twice as coarse as `--decimals 1`. Small errors would suffer most and could become 0,
  "no error", so GTTK raises positive errors below the tolerance to it first and says how many.
  None becomes 0, but larger ones can still come out up to 0.1 smaller. Where that matters,
  choose a smaller `--max-z-error`; at `0.05` LERC takes about as much space as DEFLATE.
- **⚠️ Warning**: See section below regarding hydro-conditioned DEMs

#### Predictor Optimization (LZW, DEFLATE, ZSTD)

GTTK automatically selects optimal predictors, but you can override:

- **Predictor 1 (None)**: Data compressed as-is. Generally suboptimal for most geospatial data, but right where neighbors differ by noise and not by a slope: class codes, and errors rounded to a few steps. GTTK's default for thematic data and Error Models.
- **Predictor 2 (Horizontal Differencing)**: Highly effective for integer data and smooth or rounded floating-point data. GTTK's default for DEMs, with rounding to 2 decimals.
- **Predictor 3 (Floating-Point)**: Designed for floating-point data. Best for unrounded floating-point data with high variability (noise). GTTK's default for scientific data, and for Error Models that are not rounded (`--decimals none`).

**Recommendation**: Use `gttk test` to compare Predictor 2 vs. 3 for your specific floating-point datasets.

#### Overview Resampling (and why categorical data and errors need `NEAREST`)

Overviews are generated by resampling, and most kernels *blend* neighboring pixels. That is right
for a continuous surface and wrong for a categorical one: averaging class code `2` with class code
`4` produces `3`, a code that means something entirely different and was never in the data. On a
land-cover raster you get invented classes; on a provenance mask you get invented sources.

An *error raster* looks continuous, but a blend of its values is the error of no post:

- Ground that was filled from another source often has one constant error, say 4 m, next to errors
  of 0.5 m. A blended overview makes up errors of 2 and 3 m all along the edge.
- The largest errors shrink. In a test raster the 99th percentile was 4.0 m, and 3.1 m in the third
  `BILINEAR` overview. With `NEAREST` it stays 4.0 m.
- Zero can mean "no error", and integers can point into a table. Neither may be averaged.
- The mean of standard deviations is not even the right average: errors combine as variances. For a
  summary instead of a sample, `--overview-resampling RMS` is the average that fits errors.

In a *raster with a palette*, GDAL averages the colors and takes the entry closest to the result,
which can stand for any value.

GTTK picks the kernel from `--product-type` – `NEAREST` for `thematic`, `image` and `error`,
`BILINEAR` for `dem` and `scientific` – and builds the overviews of a raster with a palette with
`NEAREST` whatever its type. It refuses an interpolating kernel for `thematic` products and for
palettes. This matters because GDAL's COG driver defaults to `CUBIC` for any band without a color
table, so the safe choice has to be stated rather than assumed:

```bash
# Categorical: class codes are preserved exactly at every pyramid level
gttk optimize -i landcover.tif -o landcover_cog.tif -t thematic -a ZSTD

# MODE is also safe for categorical data, and often looks better when zoomed out
gttk optimize -i landcover.tif -o landcover_cog.tif -t thematic -a ZSTD --overview-resampling MODE
```

Overviews also inherit `--algorithm` unless `--overview-compress` says otherwise; without that the
COG driver would write LZW pyramids inside a ZSTD file.

#### Units of the Values

A raster of heights, errors or slopes should say by itself what its numbers are. GTTK keeps the unit
of every band and checks that it arrived in the output. `--unit` states one where the input has none,
or a wrong one:

```bash
# The standard deviations of heights, in meters
gttk optimize -i dem_error.tif -o dem_error_cog.tif -t error --unit m

# Two bands with a unit each
gttk optimize -i slope.tif -o slope_cog.tif -t scientific --unit degree,percent
```

- **`--unit` is a statement, not a conversion.** No value changes.
- **An elevation model** counts its heights in the unit of its vertical frame. A unit that contradicts
  it, such as `ft` with NAVD88 height in meters, fails the run before any work is done: either
  `--vertical-srs` names another frame, or `--unit` the right unit. International and US survey feet
  are 2 parts per million apart, which only gives a warning.
- **A unit that only the vertical frame has** is written into `error` rasters, because their numbers
  are errors of those heights. For other types it would call a slope or a class code meters, so it is
  left out, and the log says so.
- **An error raster without a unit** gets a warning.

#### Batch Runs

Three options matter when scripting over many files:

- `--report False` skips report generation. Each report costs two full metadata passes, a complete
  COG validation of both files and a histogram render, which is worth it for one file and
  prohibitive for thousands.
- `--write-pam-xml False` skips the `.aux.xml` sidecar and the pass over the raster that computes its
  statistics. The statistics that GDAL writes into a COG stay.
- `--num-threads N` caps the compression threads per file. The default `ALL_CPUS` is right for a
  single run and oversubscribes badly when you run several `gttk` processes in parallel.

Directory input never auto-opens reports, whatever `--open-report` says.

#### Exit Status

`gttk optimize` (and `python -m gttk optimize`) exits 0 only when everything asked for was
produced. It exits 1 when the output could not be written or lacks some of its tiles, when a
requested report or `.aux.xml` was not written, when an overview could not be rounded, when the
unit of a band did not arrive in the output, or when a `--geo-metadata` record could not be
embedded. It also exits 1, and writes no output, when the unit of an elevation model contradicts
its vertical frame, when an error raster holds negative values, when `--overview-resampling`
would blend the colors of a palette, or when JXL gets a `--quality` below 100 for floating-point
values. A directory run finishes every file first and then exits 1 if any of them failed, naming
them in the log; `gttk optimize-arc` does the same. Argument errors exit 2. `-g True` with no
sidecar to find is not an error, and neither is a report that could not be opened.

#### Running GTTK in Parallel

Several `gttk` processes may run at once; cap `--num-threads` as above. Several threads in
one process may too: each operation applies its GDAL configuration to its own thread only,
keeps its state in its own objects, and names its intermediates uniquely. Two things stay
per process, by GDAL's and PROJ's design: `gdal.UseExceptions()`, which the command line
enables once at startup and a library host decides for itself, and PROJ's network access,
which is switched off while any GTTK operation runs. Concurrent runs in one process share
the console, so give them `arc_mode=True` (no progress bar) or keep batch work in processes.

#### Rounding for Improved Compression

For floating-point elevation data, rounding to a sensible precision can significantly improve
compression efficiency. `--decimals` accepts a non-negative integer, or `none` to disable rounding
and preserve the source values exactly:

```bash
# Round DEM to 2 decimal places (1 cm precision)
gttk optimize -i input.tif -o output.tif -t dem -a ZSTD -s EPSG:5703 --decimals=2 --predictor=2

# Round error model more aggressively (1 decimal = 10 cm precision)
gttk optimize -i error.tif -o error_compressed.tif -t error -a DEFLATE --decimals=1

# Keep full precision -- no rounding (the default for the `scientific` type)
gttk optimize -i data.tif -o data_compressed.tif -t scientific -a ZSTD --decimals=none
```

**Benefits of Rounding:**

- Removes pseudo-precision beyond sensor/software accuracy
- Increases data repetition, improving dictionary-based compression (LZW/DEFLATE/ZSTD)
- Creates more identical adjacent values in smooth terrain
- Results in cleaner, easier-to-read data queries

**Guidelines (defaults in parentheses):**

- DEM data: 2 decimal places, ~1 cm precision (default)
- Error models: 1 decimal place, ~10 cm precision (default)
- Scientific data: `none` — keep full precision (default)
- Bathymetry: Match the precision of your sonar equipment
- Document rounding or decimal precision in metadata (GTTK does this automatically)

**Error rasters: no error gets lost.** In an error raster 0 means "no error", so rounding must not
make it up. For `-t error`, GTTK handles the values accordingly, in the raster and in its overviews:

- A positive error that would round to 0 becomes the smallest step instead, 0.1 at one decimal. A
  warning gives their number and share. Zeros of the input stay 0. If many errors are affected, they
  are finer than the step, and one more decimal keeps them apart.
- `--decimals 2` is also right for a raster that marks an area, such as water, with a constant like
  0.11 m. Values in steps of 0.1 m stay as they are.
- A negative value fails the run, because a standard deviation cannot be negative. The usual cause is
  a NoData value that the file does not declare; `--nodata` names it. Signed differences are
  `-t scientific`.

> **Float32 precision caveat:** a 32-bit float holds only ~7 significant digits, so at elevation
> magnitudes it can resolve roughly 3–5 decimal places (fewer at higher elevations). Requesting more
> decimals than the data type can represent does nothing useful — GTTK treats it as `none` and logs a
> notice. Prefer `--decimals none` to say "keep full precision" explicitly rather than passing an
> arbitrarily large number (e.g. `--decimals 8`), which used to add noise and bloat the file.

#### Cloud Optimized GeoTIFF (COG) Settings

GTTK creates COGs by default (`--cog=True`). Key parameters:

- **Tile Size**: Default 512×512 pixels (`--tile-size=512`). Recommended: 256 for web mapping, 1024 for very large images or processing workflows.
- **Overviews**: Enabled by default (`--overviews=True`). Required for efficient visualization and web streaming.
- **Internal Structure**: GTTK automatically creates proper internal tiling and overview structure for COG compliance.

**Validation**: GTTK automatically validates COG structure and reports compliance in comparison reports.

### ⚠️ LERC Compression Warning for Hydro-Conditioned DEMs

While **lossy** LERC (Limited Error Raster Compression) is highly efficient and allows for controlled near-lossless compression, **it is not suitable for hydro-conditioned Digital Elevation Models (DEMs)** used in hydrologic modeling software.

**Why This Matters:**

- Hydrologic models rely on precise stream elevations and flow directions
- Even a small elevation change (e.g., 1 cm) can alter stream flow direction or create artificial sinks
- This primarily impacts smaller drainages with monotonic stream increments given the 8x8 pixel LERC block size
- The effect cannot be ruled out entirely for any hydro-conditioned dataset

**Recommendations:**

- For hydro-conditioned DEMs: Use **lossless LERC** (`--max-z-error=0`) or lossless algorithms like DEFLATE, ZSTD, or LZW (note: lossless LERC is the **least** efficient algorithm)
- For general-purpose terrain models, error models and scientific data: Lossy LERC with appropriate `--max-z-error` values is acceptable
- When in doubt, use `gttk test` to benchmark different settings and validate results with `gttk compare`

### Understanding JXL Quality Settings

The `--quality` argument for JPEG XL (JXL) compression bridges the gap between the scientific, psychovisual parameters of modern codecs and the familiar "Quality 0-100" scale from legacy JPEG.

**JXL Algorithm Parameters:**

The JXL codec uses three key parameters that GTTK manages automatically based on your `--quality` setting:

1. **JXL_DISTANCE**: Controls perceptual image quality based on the Butteraugli score, a psychovisual metric where 1.0 equals one "Just Noticeable Difference" (JND).
2. **JXL_ALPHA_DISTANCE**: Controls alpha channel compression. Hardcoded to `-1` to match the `JXL_DISTANCE` value, ensuring the alpha channel degrades at the same rate as RGB channels, preventing "halos" around masked objects. This is optimal for data with strict masks (0 or 255 values).
3. **JXL_EFFORT**: Controls encoding speed vs. file size balance. Hardcoded to `7` to provide the best balance between encoding speed and file compression density.

**Quality to Distance Mapping: "The Rule of Ten"**
GTTK uses a linear formula to convert your intuitive quality setting into JXL_DISTANCE:

```python
distance = (100 - quality) × 0.1
```

**Implementation Table:**

| Quality | Logic | JXL_LOSSLESS | JXL_DISTANCE | Result Description |
| ------- | ----- | ------------ | ------------ | ----------------- |
| 100 | Perfect | YES | N/A | Mathematically lossless. Pixel-for-pixel identical. |
| 95-99 | High | NO | 0.1 - 0.5 | Near-lossless. Artifacts statistically present but invisible to the human eye. |
| 90 | Standard | NO | 1.0 | **Visually lossless** (the "sweet spot"). Artifacts at the threshold of human perception (1 JND). |
| 80-89 | Med-High | NO | 1.1 - 2.0 | High quality. Artifacts may be visible upon zooming/diffing, but image looks clear. |
| 75 | Medium | NO | 2.5 | Web quality. Comparable to standard JPEG q75. Great compression, acceptable artifacts. |

**Quality and Data Type:**

JXL judges an error on a fixed scale, not by the range that an image uses:

| Data | Scale | What GTTK does |
| ---- | ----- | -------------- |
| 8-bit | 0 to 255 | Takes any quality. |
| 16-bit | 0 to 65535 | Takes any quality, and warns when the values stay below 16384. |
| Floating-point | 0 to 1 | Always lossless. A quality below 100 fails the run. |

An image of 11 bits in a 16-bit file is nearly black on that scale. In a synthetic test image, quality 90 changed the values by 6.3% of their range on average, against 1.1% for the same image over all 16 bits. Floating-point values far above 1 are cut off: 0 to 255 came back as 0 to 8. With `--quality=100` every value comes back exactly as it was, NaN included.

**Recommendation**: For 8-bit imagery, and for 16-bit imagery that uses the whole range, use `--quality=90` (the default) for visually lossless results with excellent compression.

---

## Testing

GTTK includes a comprehensive test suite with **1,445 tests** covering unit, integration, end-to-end, and validation scenarios. The testing infrastructure ensures code quality, reliability, and maintainability for professional use in enterprise and government environments.

### Test Suite Overview

| Category | Test Count | Percentage | Description |
| -------- | --------- | ---------- | ----------- |
| **Unit Tests** | 1,240 | 86% | Isolated component tests |
| **Doctests** | 98 | 7% | Every `Example:` block in a docstring, executed |
| **Integration Tests** | 51 | 4% | Component interaction tests |
| **E2E Tests** | 56 | 4% | Full CLI workflow tests |
| **TOTAL** | **1,445** | **100%** | |

**Test Coverage Includes:**
- Core tools: Compare, Optimize, Test, Read, Validate
- GeoTIFF processing and metadata extraction
- SRS logic and coordinate reference systems
- Validation engine with all constraint types
- Extended data types (date, datetime, url, email)
- XPath and JSONPath extraction
- Report generation and formatting
- Every documented example: docstring `Example:` blocks run under `--doctest-modules`,
  and the two worked examples in `DEVELOPER.md` are executed straight out of the markdown

### Documentation

For detailed information about testing, including:

- Test organization and structure
- Writing new tests
- Testing fixtures and mock data
- Troubleshooting guide
- Contributing guidelines

see the comprehensive testing documentation:

- **[`tests/README.md`](tests/README.md)**: Complete testing guide for developers
- **[`plans/testing_plan.md`](plans/testing_plan.md)**: Initial testing strategy covering the first 247 tests
- **[`plans/testing_expansion_plan.md`](plans/testing_expansion_plan.md)**: Testing roadmap and Phase 1 completion report

---
