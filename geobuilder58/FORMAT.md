# Geo58 database format

A Geo58 database is a folder of tiles described by `manifest.json`. All numbers are little endian.

## Versions

| `schemaVersion` | Contents |
| --- | --- |
| `Geo58/1` | Terrain and PNG imagery share one level range |
| `Geo58/2` | Independent terrain and imagery ranges. PNG for every image tile, plus an optional DDS |
| `Geo58/3` | As `Geo58/2`, but imagery is stored as DDS only (`imageStorage` is `dds-only`) |

`Geo58/3` contains no PNG files and no `imagery.vrt` or `detail.vrt`. Each image tile has exactly one DDS file in `checksums`, and `imageCount` is the number of DDS files. Resume data is never part of a finished database.

## Tile grid

- WGS84 longitude and latitude in decimal degrees. The origin is the north-west corner, X grows east and Y grows south.
- Level `z` has 2^(z+1) columns and 2^z rows.
- With `d = 180 / 2^z`, the west edge is `-180 + x × d` and the north edge is `90 - y × d`.
- `bounds` is `[west, south, east, north]`. It encloses all covered areas and may contain gaps. Data outside it is marked as missing.
- Every level is resampled from the source data.

## Tile files

| File | Layout |
| --- | --- |
| `terrain/{z}/{x}/{y}.f32` | 257 × 257 float32 without a header, row by row from the north-west. Missing values are NaN |
| `valid/{z}/{x}/{y}.u8` | Same grid as uint8. 0 is missing, 1 is valid |
| `imagery/{z}/{x}/{y}.png` | 512 × 512 RGBA8. Alpha is 0 where there is no data |
| `gpu_bc1/{z}/{x}/{y}.dds` | 512 × 512 DXT1, 131,200 bytes |
| `gpu/{z}/{x}/{y}.dds` | 512 × 512 DXT5 (BC3), 262,272 bytes |
| `gpu_bc7/{z}/{x}/{y}.dds` | 512 × 512 DX10 `BC7_UNORM_SRGB` (99), 262,292 bytes |
| `buildings/{z}/{x}/{y}.bin` | Building meshes at the highest terrain level only |

DDS files have one mip level.

The vertex in column `i`, row `j` lies at longitude `west + d × i / 256` and latitude `north − d × j / 256`. Its UV is `(i / 256, j / 256)`. Each cell is split along the north-east to south-west diagonal. Do not draw triangles that touch a missing vertex.

Neighbouring terrain tiles share identical edge values. A terrain vertex is valid only if at least one of the four image pixels around it has alpha.

When terrain and imagery have different levels, use the nearest ancestor tile and the matching part of its heights or UV range.

## Manifest fields

| Field | Meaning |
| --- | --- |
| `checksums` | SHA-256 by path relative to the root. This is the authoritative list of tiles. `manifest.json` and preview VRTs are not listed |
| `terrainMin`, `terrainMax` | Terrain and mask levels. `minLevel` and `maxLevel` hold the same values |
| `imageMin`, `imageMax` | Regular imagery levels |
| `detailRegions`, `detailCount` | Rectangles that also have Z18 imagery, and the number of Z18 tiles |
| `terrainCount`, `imageCount`, `tileCount` | Written tiles. `tileCount` is the sum, and `imageCount` includes Z18 |
| `candidateTiles` | Tiles expected before the build |
| `texturePolicy` | `compression`, `quality`, `farZoom`, `rules` and `ddsOnly`. The last matching rule wins. If absent, use `bc3` |
| `formatCounts` | Image tiles per compression format |
| `gpuMemory` | `before` and `after` in bytes without headers, and `saving` in percent |
| `bc3` | True only if every image tile is BC3 |
| `verticalDatum` | `unknown`, `orthometric` or `ellipsoidal_WGS84` |
| `verticalConversion` | True only for the global preset. Otherwise source heights are unchanged |
| `sourceFiles` | Input file names in priority order. Later files win. `sources` keeps the first name of each type for older readers |
| `buildingsEnabled` | Whether the build used buildings. In older databases, check `sources.shape` and `buildingParts` |

Check the vertical datum before placing terrain in a globe that expects ellipsoidal heights.

### `stats`

Keys with a count of zero are omitted.

| Key | Meaning |
| --- | --- |
| `field`, `levels`, `fallback` | Buildings whose height came from a height field, a floor count, or the default |
| `outside`, `crossingExtent`, `missingGround`, `invalidOrEmpty` | Buildings that were skipped, by reason |
| `partialOrEmptyDemTiles` | Terrain tiles with at least one missing value. This is normal at the outer edge |
| `skippedEmptyTiles` | Candidate tiles without usable data |

### `performance`

This section is informative and readers can ignore it.

| Key | Meaning |
| --- | --- |
| `mode` | `maximum` or `manual` |
| `tilesPerSecond`, `rasterSeconds` | Raster stage throughput and duration |
| `pipeline` | Threads per stage, queue sizes, and the CPU warps that were skipped |
| `imagery` | GPU and CPU tile counts, resampled windows, page cache statistics, and `gdalReasons` for CPU fallbacks |
| `processes` | Worker processes that were started, finished or lost, and the last failure reason |
| `overviews` | Images whose overviews were built or reused, with their size and duration. Empty when the option is off |
| `bc7` | Requested encoder, device, tile counts per encoder, and the `fallback` reason |
| `workerSeconds` | Time per stage, summed over all threads |

After an automatic fallback, one database can contain BC7 tiles from both encoders.

## Building files

The file starts with a 12-byte header.

| Offset | Type | Value |
| ---: | --- | --- |
| 0 | char[4] | `GB58` |
| 4 | uint16 | Version, 1 |
| 6 | uint16 | Reserved, 0 |
| 8 | uint32 | Number of parts |

Each part follows as an 80-byte header, the vertex array and the triangle array. Read the fields one by one and do not rely on compiler padding.

| Offset | Type | Value |
| ---: | --- | --- |
| 0 | int64 | Feature ID in the Shapefile |
| 8 | uint32 | Polygon number within the feature, from 0 |
| 12 | uint8 | Height source: 1 height field, 2 floor count, 3 default |
| 13 | uint8[3] | Reserved |
| 16 | float64 | Building height in metres |
| 24 | float64 | Ground elevation in metres |
| 32 | float64 | Bottom of the foundation in metres |
| 40 | uint32 | Vertex count V |
| 44 | uint32 | Triangle count T |
| 48 | float64[4] | West, south, east, north |
| 80 | float64[V][3] | Longitude, latitude, height. Foundation vertices come first, then roof vertices |
| 80 + 24V | uint32[T][3] | Vertex indices within the part, for roof and walls |

The feature ID and polygon number identify a part within one database. A building is stored in one tile only and can extend past that tile, so use its own bounds for culling. Roofs are counter-clockwise in the longitude and latitude plane. There is no bottom face, UV set, material or texture.

## Preview files

`terrain.vrt`, `imagery.vrt` and `detail.vrt` join the tiles for display in QGIS. The `.vrt` files under `terrain` let GDAL read the `.f32` tiles. Keep the folder structure when moving a database. Engines should load only the paths listed in `checksums`.
