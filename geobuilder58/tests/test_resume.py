# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from geobuilder58.checkpoint import load_config
from geobuilder58.builder import build,verify
from geobuilder58.engine import Cancelled
from geobuilder58.sample import example
from pathlib import Path
from tempfile import TemporaryDirectory
import os,json
from unittest.mock import patch

def cancel(frac,text):
    if frac>.38:raise Cancelled()

def test():
    with TemporaryDirectory() as td:
        c=example(Path(td)/'data')
        c.update(ilo=13,ihi=15,compression='Hybrid',quality='Fast',farZoom=13,
                 rules=[dict(bounds=[127.375,36.33,127.4,36.36],lo=14,hi=15,format='BC3')],
                 threads=2,cores=1,fastPNG=True,resumeEnabled=True,ddsOnly=True)
        try:build(c,cancel)
        except Cancelled:pass
        else:raise AssertionError()
        path=Path(c['_journal'])
        assert path.exists()
        state=load_config(path)
        files=list((path.parent/'tiles').rglob('*.dds'))
        print('interrupted',len(files))
        assert files
        broken=sorted(files)[0]
        broken.write_bytes(b'bad')
        try:build(dict(state,quality='Normal'))
        except ValueError as exc:print('settings check',exc)
        else:raise AssertionError()
        from geobuilder58.checkpoint import Journal
        with patch('geobuilder58.checkpoint.sources',return_value='bad'):
            try:build(state)
            except ValueError as exc:print('source check',exc)
            else:raise AssertionError()
        resumed,a=build(state)
        assert not path.exists()
        assert verify(resumed)['schemaVersion']=='Geo58/3'
        assert a['performance']['reusedTiles']>0 and a['performance']['repairedJobs']>0,a['performance']
        assert not list(resumed.rglob('*.png')) and not (resumed/'imagery.vrt').exists()
        assert not (resumed/'imagery').exists() and (resumed/'terrain.vrt').exists()
        assert a['ddsBytes']==sum(p.stat().st_size for p in resumed.rglob('*.dds'))
        normal,b=build(dict(c,ddsOnly=False,resumeEnabled=False))
        assert (normal/'imagery.vrt').exists()
        assert b['buildSettings']['pngThreads']==1
        assert {k:v for k,v in b['checksums'].items() if not k.endswith('.png')}==a['checksums']
        assert a['stats']==b['stats'] and a['buildingParts']==36
        one=next(resumed.rglob('*.dds'))
        one.write_bytes(b'bad')
        try:verify(resumed)
        except ValueError:pass
        else:raise AssertionError()
        for opts in [dict(compression='None'),dict(rules=[dict(c['rules'][0],format='None')])]:
            try:build(dict(c,**opts))
            except ValueError:pass
            else:raise AssertionError('lossless conflict')
        print('PASS resume and repair',a['performance'])
if __name__=='__main__':test()
