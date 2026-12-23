# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path
from tempfile import TemporaryDirectory
import json,sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from geobuilder58.world import load_links,configure
with TemporaryDirectory() as t:
    d=Path(t).resolve()
    for n in ('A','B'):
        (d/n).mkdir()
        (d/n/'manifest.json').write_text(json.dumps(dict(grid='geographic-2x1-NW',schemaVersion='Geo58/3',bounds=[0,0,1,1])))
    c=d/'WorldConfig.json'
    c.write_text('{"region":"A","regionOffsetMeters":3}')
    a,w=load_links(d)
    assert a[0]['offsetMeters']==3
    b=dict(path=str(d/'B'),offsetMeters=-2)
    configure(d,regions=[b,*a],width=125)
    rows,w=load_links(d)
    assert w==125 and rows[0]['path']==b['path'] and rows[1]['offsetMeters']==3
    before=c.read_bytes()
    for r,width in [([b,b],10),([b],-1),([b],float('nan')),([dict(path=str(d/'missing'))],10)]:
        try:configure(d,regions=r,width=width)
        except Exception:pass
        else:raise AssertionError()
        assert c.read_bytes()==before
    configure(d,regions=[],width=0)
    assert load_links(d)==([],0)
    print('PASS multi-region order, legacy, offsets, atomic validation and world-only')

