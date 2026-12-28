# GeoBuilder 58

**Version 3.0.0** · [Download the QGIS plugin](https://github.com/WinterRat/GeoBuilder58/raw/refs/heads/main/dist/GeoBuilder58_QGIS_3.0.0.zip) · [한국어 설치 및 사용 안내](geobuilder58/README_KO.md)

A QGIS plugin that turns GeoTIFF imagery and DEM / DTED elevation into a tiled terrain database for Unreal Engine 5.8.

It mosaics any number of elevation and image files, resamples them into a shared WGS84 tile grid, compresses the imagery to GPU formats (BC1, BC3, BC7), and verifies every file it writes. Imagery can be resampled and compressed on an NVIDIA GPU. The CUDA driver is called directly, so no CUDA Toolkit, CuPy or compiler is needed.

<img src="docs/panel.png" alt="GeoBuilder 58 panel in QGIS" width="420">

## Features

- **Concurrent terrain and imagery.** With GPU Bottom-Up Pyramid enabled, both pipelines start on the selected overlap. Each shared level uses the matching terrain validity mask once its edges are aligned.
- **Bottom-up imagery.** Four uncompressed child tiles produce a parent using alpha-weighted averaging. CUDA passes GPU pointers directly to the reducer and BC7 encoder. Z18 detail comes from the original imagery.
- **Many-to-many inputs.** DEM and image files do not have to match in count, extent, resolution or CRS. Files lower in the list win where they overlap.
- **Independent levels.** Separate zoom ranges for terrain and imagery (up to Z17), plus Z18 for areas you draw on the map.
- **CUDA pipeline.** Lanczos resampling, mosaicking and BC7 encoding run on the GPU, with source pages cached in VRAM. CPU paths take over when a source or device is not supported.
- **Automatic performance setup.** Threads, streams, batch size and VRAM cache are sized for the PC the plugin runs on.
- **Resumable builds.** An interrupted build continues from its last recorded tile. Reused tiles are checked against their checksums.
- **Verified output.** SHA-256 for every tile, plus checks on DDS headers, validity masks and shared terrain edges.
- **Optional buildings.** Extrudes a polygon Shapefile into meshes, including courtyards.
- **Global base DB.** Builds a Z0–6 globe from public NASA, NOAA and Natural Earth data and links regional DBs to it with blended borders.

## Requirements

| Component | Version |
| --- | --- |
| QGIS | 3.40 or later, including 4.x |
| GDAL | 3.8 or later (included with QGIS) |
| NumPy | Included with QGIS |
| Pillow | Needed for BC1 / BC3 output and for the sample data. It must be able to write DXT DDS files |
| GEOS | 3.11 or later, only for buildings |
| NVIDIA GPU | Optional. Compute capability 7.0 or later and a current driver |
| Unreal Engine 5.8 | Optional. Supplies the Intel ISPC encoder used for BC7 on the CPU |

The plugin is developed for Windows x64. The Unreal Engine viewer is a separate project and is not part of this repository. The [format specification](geobuilder58/FORMAT.md) describes everything a reader needs.

## Installation

1. Download [GeoBuilder58_QGIS_3.0.0.zip](https://github.com/WinterRat/GeoBuilder58/raw/refs/heads/main/dist/GeoBuilder58_QGIS_3.0.0.zip) and keep it zipped.
2. In QGIS, open **Plugins → Manage and Install Plugins → Install from ZIP** and select the file.
3. Restart QGIS if an earlier version was installed.

Do not use GitHub's "Download ZIP" or the source archives of a release. Their folder layout does not match what QGIS expects.

To install from source, copy the `geobuilder58` folder into `python/plugins` inside your QGIS profile folder (**Settings → User Profiles → Open Active Profile Folder**), restart QGIS and enable the plugin.

The SHA-256 checksum of the 3.0.0 installer is `b4eee6771f00f0b45d0157244a6ab2776090532c4b302d494b85474cf27a6f29`.

Previous installer · [GeoBuilder58_QGIS_2.8.0.zip](https://github.com/WinterRat/GeoBuilder58/raw/refs/heads/main/dist/GeoBuilder58_QGIS_2.8.0.zip)

## Quick start

1. Open **GeoBuilder 58** from the toolbar or the Plugins menu.
2. Choose an output folder at the bottom of the panel and click **Open sample**. This creates small synthetic inputs, so you can try a build without your own data.
3. Click **Create DB**. The result is added to the map when verification finishes. With **Save DDS only**, only the DEM is shown in QGIS.

For your own data:

1. Add DEM / DTED and image files. Both need a CRS and a geotransform.
2. Click **Apply recommended levels**, or set the levels yourself.
3. Choose the full common extent, the current map view, or a drawn rectangle.
4. Choose a compression format. BC7 at Normal quality is a good default for high-resolution imagery.
5. Check the estimated tile count and disk space, then click **Create DB**. Start with a small area.

### Stop and resume a build

Choose **Save and stop** and wait for the saved progress message. **Resume saved build** reopens the last checkpoint. After restarting QGIS, use **Resume an interrupted DB…** and select `resume.json` from the relevant `Geo58_resume_…` folder. Keep the inputs and the checkpoint folder in place.

**Clear status** resets the panel and keeps the checkpoint. Use **Close result previews** to unload the result layers this panel added to QGIS before moving the output folder.

### Language

The interface is in English by default. Choose **Language → 한국어** at the top of the panel for Korean, then restart QGIS.

To add a language, copy `geobuilder58/i18n/ko.json`, translate the values, and add its code to `LANGUAGES` in `geobuilder58/i18n/__init__.py`. Run `test_language` to find missing entries.

## Input data

| Input | Requirements |
| --- | --- |
| Elevation | First band in metres. Integer or floating point, with NoData where values are missing |
| Imagery | 8-bit RGB, RGBA or greyscale. Convert multispectral or palette images first |
| Buildings | Polygon `.shp` with matching `.shx`, `.dbf` and `.prj` files |

- Black pixels count as valid data. Set NoData or an alpha band to hide black borders.
- Heights are stored as they are. The plugin records the vertical datum you select but does not convert between geoid and ellipsoid. The global preset is the exception and applies EGM2008.
- No colour balancing or feathering is applied between images.

## Compression

| Format | Size of a 512×512 tile | Use |
| --- | ---: | --- |
| None | 1 MiB in GPU memory, stored as PNG | Lossless reference |
| BC1 | 128 KiB | Distant, opaque imagery |
| BC3 | 256 KiB | Imagery with alpha |
| BC7 | 256 KiB | High-quality imagery |
| Hybrid | Varies | Chooses a format by level and by regions you draw |

## Performance

**Maximum performance** is on by default. At build time, GeoBuilder checks CPU topology, available RAM and the selected CUDA device's free VRAM. It sizes the worker pools and can use up to 75% of free VRAM for source pages. Turn it off for manual control.

### RTX A6000 setup

On a new installation, GeoBuilder prefers an RTX A6000 when available. To replace settings saved on a previous installation, click **Detect hardware and apply automatic settings**. This rescans GPUs and resets process count, memory caches and processing backends to automatic. It keeps your inputs, output location and compression format.

On an RTX A6000 with at least 4 GiB each of available RAM and free VRAM, builds with at least 512 imagery tiles and a GPU stage benchmark up to four batch and stream combinations. The fastest measured combination is reused for matching jobs in the same QGIS session. Check `performance.hardware` and `performance.tuning` in `manifest.json` for the applied settings and measurements.

### Process count and source data

**GPU Bottom-Up Pyramid** is enabled by default. At Z7–17, the plugin reads Z17 imagery and builds Z16 through Z7 as nearby children become available. The overview check uses the highest regular image level. Disable the option to resample each level independently. On resume, missing parents may require rebuilding raw children from source.

In pyramid mode, **Worker processes** controls terrain workers. Imagery threads share one GPU context. The panel reports DEM and IMG counts with combined throughput. See `performance.pyramid` in the manifest for CUDA and CPU parent counts. Outside pyramid mode, process settings apply separately to terrain and image stages. Automatic mode considers multiple processes from 3,000 jobs per stage, subject to available RAM and thread count. Select 1 for a single process. Small builds can finish faster with a single process.

The panel displays throughput by stage and system load during tile generation. The manifest records recent samples and coordinator wait times under `performance`. For paired tiles, each terrain and image output counts separately.

Source layout also affects throughput.

- **Build missing overviews automatically** creates reusable pyramids under `Geo58_overviews` in your output folder. You can also prepare overviews yourself with GDAL.

  ```
  gdaladdo -r average --config GDAL_NUM_THREADS ALL_CPUS image.vrt 2 4 8 16 32 64
  ```

- **Use EPSG:4326 or EPSG:3857.** Only north-up images in these systems are resampled on the GPU. Others, such as UTM, are reprojected by GDAL on the CPU.
- **Prefer internally tiled GeoTIFFs** (`-co TILED=YES`) on a fast local drive.

The GPU is often faster than the disk and the decoder, so utilisation below 100% is normal. Windows Task Manager shows only 3D load by default. Switch a graph to **Cuda**, or run `nvidia-smi dmon`.

Timings, cache hits and the reasons for any CPU fallback are written to `performance` in `manifest.json`.

## Output

```
Geo58_<date>_<id>/
├── manifest.json      bounds, levels, checksums, performance
├── terrain/z/x/y.f32  257×257 float32 heights
├── valid/z/x/y.u8     257×257 validity mask
├── gpu_bc7/z/x/y.dds  512×512 imagery (gpu_bc1, gpu for BC3)
├── imagery/z/x/y.png  lossless imagery, unless DDS only is on
├── buildings/z/x/y.bin
└── terrain.vrt        preview layer for QGIS
```

See [FORMAT.md](geobuilder58/FORMAT.md) for the tile grid, binary layouts and manifest fields.

## Development

Run tests with a Python that can import `osgeo` and `qgis`, from the repository root:

```
python -m geobuilder58.tests.test_pipeline
python -m geobuilder58.tests.test_performance
python -m geobuilder58.tests.test_language
python -m geobuilder58.tests.test_hardware
python -m geobuilder58.tests.test_v27
python -m geobuilder58.tests.test_pyramid
python -m geobuilder58.tests.test_concurrent
```

These tests use synthetic data and skip GPU sections when no CUDA device is found. On a CUDA workstation, run `python -m geobuilder58.tests.stop_smoke` in a separate QGIS Python process to exercise the stop, resume and preview controls.

| Module | Role |
| --- | --- |
| `plugin.py`, `world_panel.py` | QGIS panel and dialogs |
| `builder.py` | Build coordination, manifest and verification |
| `hardware.py`, `tuning.py` | CPU and GPU detection, memory budgets and CUDA benchmark selection |
| `workers.py`, `performance.py`, `cpu.py` | Worker pools, thread placement and automatic sizing |
| `shards.py`, `worker.py`, `terrain_pool.py` | Multiprocess preparation and ordered terrain delivery |
| `monitor.py`, `overviews.py` | Live diagnostics and image pyramids |
| `engine.py`, `validity.py` | Raster reading, mosaics and coverage checks |
| `cuda_raster.py`, `raster_ptx.py`, `resident.py` | GPU resampling and VRAM page cache |
| `cuda_bc7.py`, `kernel.py`, `subsets.py` | GPU BC7 encoder |
| `checkpoint.py` | Resume journal |
| `world.py` | Global base DB |

### Tested configuration

Version 3.0.0 was tested on Windows with QGIS 4.2.2 and a GeForce RTX 4070. Five synthetic comparisons against 2.9.0 matched all 693 output checksums. Tests also covered concurrent processing, Z7–18 CUDA output, cancellation and resume. RTX A6000 selection and memory limits were tested using simulated device inventories. Performance on a physical RTX A6000 remains unverified.

Version 2.7.1 was tested on Windows with QGIS 4.2.2 and an NVIDIA GeForce RTX 4070. Synthetic tests covered CPU and CUDA processing, cancellation, checkpoint reuse and recovery after a worker exited. Resumed builds produced the same tile checksums as uninterrupted builds with the same inputs and encoding settings.

## Known limitations

- Output imagery has a single mip level.
- GPU and CPU BC7 encoders produce different, equally valid blocks.
- EPSG:3857 imagery resampled on the GPU can differ slightly from GDAL output.
- Changing the interface language needs a QGIS restart.

## Data credits

The global preset downloads its sources from the original providers and stores the credits in the manifest: NASA Earth Observatory Blue Marble Next Generation, NOAA NCEI ETOPO 2022, and Natural Earth. No imagery or elevation data is included in this repository.

## License

Copyright (C) 2026 TaeYeong Kim

GeoBuilder 58 is free software. You can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 2 of the License, or (at your option) any later version. It is distributed without any warranty. See [LICENSE](LICENSE) for details.
