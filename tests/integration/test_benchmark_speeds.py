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
What the speeds of ``gttk test`` say.

They are there to compare codecs, and four things kept them from it. The comparison report was on
the clock. A speed was the size of the compressed file over the time, so a codec that compresses
better looked slower. The read test decoded an overview, but counted the whole file. And the
reference, on which all ratios rest, was the first file to be written, which takes longer.
"""

import itertools
import os
import time

import numpy as np
import pytest
from openpyxl import load_workbook
from osgeo import gdal

import gttk.tools.optimize_compression as in_process
import gttk.tools.optimize_compression_arc as through_osgeo4w
import gttk.tools.test_compression as tc
from gttk.utils.config_loader import config
from gttk.utils.gdal_env import gdal_env
from gttk.utils.script_arguments import TestArguments
from tests.fixtures.fake_osgeo4w import build_fake_osgeo4w

pytestmark = pytest.mark.integration


def write_raster(path, width=1200, height=900, bands=1, data_type=gdal.GDT_Float32, options=()):
    """Terrain with noise, so that each codec makes a file of another size."""
    y, x = np.mgrid[0:height, 0:width] / 100
    noise = np.random.default_rng(1).normal(0, 0.01, (height, width))
    ds = gdal.GetDriverByName('GTiff').Create(str(path), width, height, bands, data_type, list(options))
    ds.SetGeoTransform((500000, 1, 0, 4000000, 0, -1))
    ds.SetProjection('EPSG:32610')
    for band in range(1, bands + 1):
        ds.GetRasterBand(band).WriteArray(100 + 50 * np.sin(x * band) * np.cos(y) + noise)
    ds = None
    return path


@pytest.mark.parametrize('path_of', [
    in_process, pytest.param(through_osgeo4w, marks=pytest.mark.skipif(os.name == 'nt', reason='the fake OSGeo4W is POSIX-only'))],
    ids=['gttk optimize', 'ArcGIS'])
def test_the_report_is_not_on_the_clock(tmp_path, monkeypatch, path_of):
    """A report that takes an hour, by the clock of this process."""
    now, ahead = time.perf_counter, []
    write_report = path_of.generate_report_for_datasets
    monkeypatch.setattr(time, 'perf_counter', lambda: now() + sum(ahead))
    monkeypatch.setattr(path_of, 'generate_report_for_datasets', lambda *args: ahead.append(3600) or write_report(*args))
    if path_of is through_osgeo4w:
        tree = str(build_fake_osgeo4w(tmp_path / 'OSGeo4W'))
        monkeypatch.setattr(config, 'get', lambda key, default=None: tree if key == 'paths.osgeo4w' else default)

    seconds, done, problem = tc._call_optimize_geotiff(
        write_raster(tmp_path / 'in.tif', 128, 128), tmp_path / 'out.tif', 'scientific', {'algorithm': 'DEFLATE'},
        arc_mode=path_of is through_osgeo4w)

    assert done, problem
    assert ahead == [3600] and (tmp_path / 'out_comp.html').exists()
    assert 0 < seconds < 3600


def test_a_ratio_compares_times(tmp_path, monkeypatch):
    """Half the time is twice the speed, whatever the size of the file."""
    seconds = [19, 10, 5, 20, 10]           # the first write of all, which is slow; the reference; three cases
    optimize, ticks = tc._call_optimize_geotiff, itertools.count()
    monkeypatch.setattr(tc, '_call_optimize_geotiff', lambda *args, **more: (seconds.pop(0), *optimize(*args, **more)[1:]))
    monkeypatch.setattr(time, 'perf_counter', lambda: float(next(ticks)))       # one second to read any of them
    (tmp_path / 'cases.csv').write_text(
        'type,algorithm,max_z_error\nscientific,LZW,\nscientific,ZSTD,\nscientific,LERC,1\n', encoding='utf-8')

    assert tc.test_compression(TestArguments(
        input_path=write_raster(tmp_path / 'in.tif'), output_path=tmp_path / 'out.xlsx', csv_path=tmp_path / 'cases.csv',
        open_report=False)) == 0

    sheet = load_workbook(tmp_path / 'out.xlsx').active
    size, *speeds = zip(*[[sheet.cell(row, column).value for column in (12, 16, 17, 18, 19)] for row in range(3, 8)])
    raster = 1200 * 900 * 4 / 2 ** 20
    assert len(set(size)) == 5, 'the files differ in size'
    assert [[value and round(value, 6) for value in column] for column in speeds] == [
        [None, *(round(raster / taken, 6) for taken in (10, 5, 20, 10))], [None, 1, 2, 0.5, 1],
        [round(raster, 6)] * 5, [None, 1, 1, 1, 1]]
    assert [sheet['P2'].value, sheet['R2'].value] == ['MB/s', 'MB/s']


def test_every_tile_is_read(tmp_path):
    """The last tile is damaged, and no overview knows."""
    path = write_raster(tmp_path / 'in.tif', 2048, 2048, data_type=gdal.GDT_Byte, options=['TILED=YES', 'COMPRESS=DEFLATE'])
    ds = gdal.Open(str(path), gdal.GA_Update)
    ds.BuildOverviews('AVERAGE', [2, 4])
    ds = None
    assert tc._measure_read_speed(path)[1] == ''
    ds = gdal.Open(str(path))
    offset, size = (int(ds.GetRasterBand(1).GetMetadataItem(f'BLOCK_{what}_7_7', 'TIFF')) for what in ('OFFSET', 'SIZE'))
    ds = None
    with open(path, 'r+b') as file:
        file.seek(offset)
        file.write(b'\xff' * size)
    speed, problem = tc._measure_read_speed(path)
    assert speed == 0 and 'in.tif' in problem


@pytest.mark.parametrize('seconds, counts', [
    ([1, 2.5, 0.5, 0.75, 1.5], 1), ([4, 2], 3), ([12], 12), ([0.01] + [0.125] * 24, 0.125)],
    ids=['until five seconds have gone by', 'two', 'a slow one is read once', 'no more than 25'])
def test_the_middle_read_counts(tmp_path, monkeypatch, seconds, counts):
    """Other programs disturb some of the reads."""
    path = write_raster(tmp_path / 'in.tif')
    stops = list(itertools.accumulate(seconds, initial=0))
    clock = iter([time_ for pair in zip(stops, stops[1:]) for time_ in pair])
    monkeypatch.setattr(time, 'perf_counter', lambda: next(clock))
    speed, problem = tc._measure_read_speed(path)
    assert not problem and speed == pytest.approx(1200 * 900 * 4 / 2 ** 20 / counts)
    assert next(clock, None) is None


@pytest.mark.parametrize('shape', [
    dict(width=700, height=500, bands=3, data_type=gdal.GDT_UInt16, options=['TILED=YES', 'INTERLEAVE=PIXEL']),
    dict(width=700, height=500, bands=5, data_type=gdal.GDT_Byte, options=['TILED=YES', 'INTERLEAVE=BAND']),
    dict(width=5000, height=300, options=['TILED=YES', 'BLOCKXSIZE=512', 'BLOCKYSIZE=512']),
    dict(width=300, height=1100, options=['BLOCKYSIZE=1']), dict(width=300, height=1100, options=['BLOCKYSIZE=1100'])],
    ids=['by pixel', 'by band', 'wide', 'in strips', 'in one strip'])
def test_all_pixels_count_once(tmp_path, shape):
    path = write_raster(tmp_path / 'in.tif', **shape)
    size = shape['width'] * shape['height'] * shape.get('bands', 1) * {gdal.GDT_Byte: 1, gdal.GDT_UInt16: 2}.get(shape.get('data_type'), 4)
    assert tc._read_every_pixel(path) == size
    assert tc._raster_size_mb(path) == size / 2 ** 20


def test_one_thread_reads(tmp_path, monkeypatch):
    """With all cores, the figure would tell how well GDAL spreads the tiles, and not how fast a codec is."""
    path, given, open_ex = write_raster(tmp_path / 'in.tif'), [], gdal.OpenEx
    monkeypatch.setattr(gdal, 'OpenEx', lambda *args, **more: given.append(more.get('open_options')) or open_ex(*args, **more))
    with gdal_env():
        tc._read_every_pixel(path)
    assert given == [['NUM_THREADS=1']]


def test_the_memory_is_used_again(tmp_path, monkeypatch):
    """Fresh memory for a whole raster can take longer than its codec, and it depends on the process who needs it."""
    path, held, read = write_raster(tmp_path / 'in.tif', 4096, 1024, options=['TILED=YES']), [], gdal.Dataset.ReadRaster
    monkeypatch.setattr(gdal.Dataset, 'ReadRaster', lambda *args: held.append(gdal.GetCacheUsed()) or read(*args))
    tc._read_every_pixel(path)
    assert len(held) == 8 and set(held) == {held[0]}, 'the cache holds nothing of the windows before'
    assert [file.name for file in tmp_path.iterdir()] == ['in.tif'], 'nothing is written beside the raster'
