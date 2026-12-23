# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path
import tempfile
import numpy as np
from osgeo import gdal
from geobuilder58.sample import example
from geobuilder58.engine import inspect
from geobuilder58.builder import build,verify
with tempfile.TemporaryDirectory() as folder:
    c = example(Path(folder)/'시험 원본')  # non-ASCII path on purpose
    del c['shape']
    for p in Path(folder).rglob('buildings.*'):
        p.unlink()
    assert not inspect(c)['features']
    root,m=build(c)
    assert tuple(verify(root)["bounds"])==tuple(m["bounds"])
    assert m['buildingParts']==0 and m['sourceFeatures']==0 and m['buildingsEnabled'] is False
    assert not (root/'buildings').exists() and 'shape' not in m['sources']
    assert not list(root.rglob('*.bin'))
    assert len(m['checksums'])==3*m['tileCount']==18
    relocated=root.with_name('결과 폴더')
    root.rename(relocated)
    dem=gdal.Open(str(relocated/'terrain.vrt')).ReadAsArray()
    img=gdal.Open(str(relocated/'imagery.vrt')).ReadAsArray()
    assert img.shape==(4,1024,1024) and dem.shape==(513,513)
    assert np.isnan(dem[25,25]) and np.isfinite(dem[100,100])
    assert np.all(img[3]==255)
    c['shape']=''
    c['lo']=c['hi']=14
    c['roi']=[127.379,36.34,127.391,36.345]
    root,m=build(c)
    assert m['tileCount']==4 and verify(root)['bounds']==c['roi']
    img=gdal.Open(str(root/'imagery.vrt')).ReadAsArray()
    assert img[3].min()==0 and img[3].max()==255
    print('PASS: no SHP on disk, optional inputs, relocated VRT, mask, clipping')
