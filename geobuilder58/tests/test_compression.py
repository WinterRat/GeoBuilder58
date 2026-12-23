# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
from PIL import Image
from geobuilder58 import codec
from geobuilder58.engine import rows

bounds=[127.12,36.12,127.132,36.132]
focus=[[127.125,36.125,127.127,36.127]]
rule=dict(bounds=[127.12,36.12,127.123,36.132],format='BC3',lo=15,hi=17)
c=dict(ilo=12,ihi=17,compression='Hybrid',rules=[rule])
counts=codec.estimate(c,[bounds,bounds],focus*2)
assert counts=={'BC1':8,'BC3':64,'BC7':81,'None':16},counts
assert codec.memory(counts)==dict(before=169*2**20,after=int(53.25*2**20),saving=68.49)
c['rules'].append(dict(rule,format='None',lo=17))
p=codec.policy(c)
check=Counter(codec.at(p,z,x,y) for z in range(12,19)
              for y,xs in rows(focus if z==18 else [bounds],z) for x in xs)
assert codec.estimate(c,[bounds],focus)==check and check['None']>16
assert codec.at(codec.policy(dict(c,compression='BC7')),18,0,0)=='BC7'
assert codec.policy(dict(bc3=True))['compression']=='BC3'
assert codec.memory({})['saving']==0
with TemporaryDirectory() as td:
    a=np.random.default_rng(15).integers(0,256,(4,512,512),dtype='u1')
    a[3]=255
    a[3,:,:32]=0
    for fmt in codec.DIRS:
        if fmt=='BC7' and not codec.dll_path().is_file():
            print('SKIP BC7 binary test (set UE58_ROOT)')
            continue
        path=Path(td)/(fmt+'.dds')
        prev=float('inf')
        for q in codec.QUALITY:
            codec.encode(path,a,fmt,q)
            with Image.open(path) as img:
                b=np.asarray(img.convert('RGBA')).transpose(2,0,1)
            assert b.shape==a.shape
            if fmt!='BC1':
                assert b[3,:,:32].mean()<5 and b[3,:,32:].mean()>250
            if fmt!='BC7':
                err=np.mean((a[:3].astype('f8')-b[:3])**2)
                assert err<=prev
                prev=err
        bad=bytearray(path.read_bytes())
        bad[128 if fmt=='BC7' else 84]=0
        path.write_bytes(bad)
        try:codec.validate(path,fmt)
        except ValueError:pass
        else:raise AssertionError('Invalid '+fmt+' header accepted')
print('PASS: hybrid precedence, estimates, quality profiles, DDS decoding, invalid headers')
