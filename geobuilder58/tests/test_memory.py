# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from tempfile import TemporaryDirectory
from pathlib import Path
from geobuilder58.memory import Cache,budget,MIB,gdal
from geobuilder58.builder import build,verify
from geobuilder58.sample import example
from PIL import Image

ram=(65536,45000)
old=gdal.GetCacheMax()
assert budget(-1,ram,old)==budget(1024,None,old)==old
assert budget(0,ram,old)==8192*MIB
assert budget(65536,ram,old)==22500*MIB
assert budget(8192,(16384,3072),old)==1024*MIB
assert budget(512,(16384,1800),old)<=256*MIB
try:
    with Cache(dict(cacheMiB=512)).apply() as cache:
        assert gdal.GetCacheMax()==cache.limit
        try:
            with Cache({}).apply():raise AssertionError('concurrent cache mutation')
        except RuntimeError:pass
        raise ValueError('test exception')
except ValueError as exc: assert str(exc)=='test exception'
assert gdal.GetCacheMax()==old
with TemporaryDirectory() as td:
    c=example(Path(td)/'sample')
    c.update(shape='',ilo=13,ihi=14,compression='BC3',quality='Fast',cacheMiB=256)
    seen=[]
    f,a=build(c,lambda f,msg:seen.append(msg))
    assert any('GDAL' in label for label in seen)
    assert a['performance']['tilesPerSecond']>0 and gdal.GetCacheMax()==old
    bpath,b=build(dict(c,fastPNG=True,cacheMiB=0))
    assert verify(bpath)['checksums']==b['checksums']
    assert a['checksums'].keys()==b['checksums'].keys()
    for key,h in a['checksums'].items():
        if key.endswith('.png'):
            with Image.open(f/key) as im, Image.open(bpath/key) as im2:
                assert im.tobytes()==im2.tobytes()
        else:assert b['checksums'][key]==h
    assert gdal.GetCacheMax()==old
print('PASS: cache budget, restoration, concurrency, PNG pixels, DDS parity and metrics')
