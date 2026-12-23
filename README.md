# GeoBuilder 58

A QGIS plugin that turns GeoTIFF imagery and DEM / DTED elevation into a tiled terrain database for Unreal Engine 5.8.

It mosaics any number of elevation and image files, resamples them into a shared WGS84 tile grid, compresses the imagery to GPU formats (BC1, BC3, BC7), and verifies every file it writes. Imagery can be resampled and compressed on an NVIDIA GPU. The CUDA driver is called directly, so no CUDA Toolkit, CuPy or compiler is needed.

<img src="docs/panel.png" alt="GeoBuilder 58 panel in QGIS" width="420">

## Features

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

1. Download `GeoBuilder58_QGIS_2.4.0.zip` from the [Releases page](https://github.com/WinterRat/GeoBuilder58/releases).
2. In QGIS, open **Plugins → Manage and Install Plugins → Install from ZIP** and select the file.
3. Restart QGIS if an earlier version was installed.

Do not use GitHub's "Download ZIP" or the source archives of a release. Their folder layout does not match what QGIS expects.

To install from source, copy the `geobuilder58` folder into `python/plugins` inside your QGIS profile folder (**Settings → User Profiles → Open Active Profile Folder**), restart QGIS and enable the plugin.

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

**Maximum performance** is on by default. It uses all logical cores (up to 32 tile threads with a GPU) and up to 75% of free VRAM for cached source pages. Turn it off to set each value yourself or to keep the PC responsive for other work.

What matters most is usually the source data:

- **Build overviews.** Without them, low levels read the full-resolution source and fall back to the CPU. The panel shows a warning when overviews are missing.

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
```

Each file in `geobuilder58/tests` is a standalone script that uses synthetic data. GPU sections are skipped when no CUDA device is found.

| Module | Role |
| --- | --- |
| `plugin.py`, `world_panel.py` | QGIS panel and dialogs |
| `builder.py` | Build coordination, manifest and verification |
| `workers.py`, `performance.py` | Worker pools and automatic sizing |
| `engine.py`, `validity.py` | Raster reading, mosaics and coverage checks |
| `cuda_raster.py`, `raster_ptx.py`, `resident.py` | GPU resampling and VRAM page cache |
| `cuda_bc7.py`, `kernel.py`, `subsets.py` | GPU BC7 encoder |
| `checkpoint.py` | Resume journal |
| `world.py` | Global base DB |

### Test status of 2.4

The 2.4 scheduler was tested on Linux with an emulated CUDA driver. WGS84 output matched 2.3 checksums in seven configurations. The GPU kernels are unchanged from 2.3. Speed on real GPUs has not been measured for this version yet, so reports are welcome.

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
