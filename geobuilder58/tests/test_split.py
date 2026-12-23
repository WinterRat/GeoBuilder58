# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from geobuilder58.engine import inspect,rect,gdal
from geobuilder58.builder import build,verify
from geobuilder58.planning import suggest,plan
from geobuilder58.sample import example
from pathlib import Path
import tempfile
with tempfile.TemporaryDirectory() as td:
    c=example(Path(td)/'source')
    c.update(ilo=12,ihi=13,lo=13,hi=14,bc3=False,filter='cubic')
    f,m=build(c)
    assert m['buildingParts']==36 and m['schemaVersion']=='Geo58/2'
    assert m['terrainCount']!=m['imageCount'] and not (f/'gpu').exists()
    assert verify(f)['buildingParts']==36
    c.update(roi=[127.381,36.345,127.383,36.347],shape='',lo=14,hi=14,ilo=16,ihi=17,bc3=True,
             detail=[[127.3812,36.3452,127.3816,36.3456]]*2,filter='lanczos')
    info=inspect(c)
    expected=plan(c,info['boxes'])
    f,m=build(c)
    assert m['detailCount']==expected['detailCount']>0 and verify(f)['bc3']
    assert len(list(f.rglob('*.dds')))==m['imageCount']
    assert (f/'detail.vrt').is_file()
    assert m['tileCount']==m['imageCount']+m['terrainCount']
    next(f.rglob('*.dds')).write_bytes(b'corrupt')
    try:verify(f)
    except ValueError:pass
    else:raise AssertionError('DDS corruption')
    print('PASS: independent layer ranges, sparse Z18, overlapping detail, BC3 on/off, SHP, DDS corruption')
