# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Reprojection, manual field choice, bounded output and disjoint extent."""
import tempfile
from pathlib import Path
from geobuilder58.engine import gdal,inspect
from geobuilder58.builder import build
from geobuilder58.sample import example
with tempfile.TemporaryDirectory() as td:
    here=Path(td)
    c=example(here/'input')
    dem=here/'dem_5179.tif'
    image=here/'image_3857.tif'
    shape=here/'footprint_5186.shp'
    gdal.Warp(str(dem),c['dem'],dstSRS='EPSG:5179',resampleAlg='bilinear').FlushCache()
    gdal.Warp(str(image),c['image'],dstSRS='EPSG:3857').FlushCache()
    gdal.VectorTranslate(str(shape),c['shape'],format='ESRI Shapefile',dstSRS='EPSG:5186').FlushCache()
    c.update(dem=str(dem),image=str(image),shape=str(shape),height='height',levels='levels',lo=14)
    info=inspect(c)
    assert info['features']==36,info
    folder,m=build(c)
    print('mixed CRS:',m['buildingParts'],m['stats'])
    assert m['buildingParts']==36
    c['roi']=[127.378,36.34,127.388,36.352]
    folder,m=build(c)
    print('subset:',m['buildingParts'],m['stats'])
    assert 0<m['buildingParts']<36 and m['stats']['crossingExtent']>0
    c['roi']=[-2,20,2,22]
    try:inspect(c)
    except ValueError:pass
    else:raise AssertionError('non-overlap')
    print('CRS PASS')
