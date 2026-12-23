# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Regression tests for topology, ETA, deterministic tiles and cancellation."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from geobuilder58.cpu import selection,capacity,detect
from geobuilder58.builder import build,verify
from geobuilder58.engine import Cancelled
from geobuilder58.sample import example
from geobuilder58.timing import Estimate,duration

def test():
    hybrid=((0,1),(2,3),(4,),(5,))
    assert capacity(hybrid,3)==5
    assert selection(hybrid,3,4)==(0,2,4,1)
    try:selection(hybrid,2,5)
    except ValueError:pass
    else:raise AssertionError('thread limit')
    e=Estimate(now=0)
    assert 'estimating' in e.text(now=.1)
    e.update(.25,5)
    wall=datetime(2026,12,15,23,59,55)
    assert '12/16 00:00:10' in e.text(now=5,wall=wall)
    assert '00:00:10 left' in e.text(now=10)
    assert 'recalculating' in e.text(now=25)
    e.update(.90,30)
    e.update(.95,35)
    assert 'Finishes at' in e.text(now=35)
    assert duration(90000)=='25:00:00'
    groups=detect()
    count=min(len(groups),4) if groups else 0
    with TemporaryDirectory() as folder:
        c=example(Path(folder)/'in')
        c.update(ilo=13,ihi=15,filter='cubic',bc3=True)
        p,a=build(dict(c,cores=1,threads=1))
        c.update(cores=count,threads=min(4,capacity(groups,count)))
        trace=[]
        q,b=build(c,lambda f,msg:trace.append(f))
        assert trace==sorted(trace) and trace[-1]==1.
        assert a['checksums']==b['checksums'] and b['buildingParts']==36
        assert verify(q)['tileCount']==a['tileCount']
        def stop(frac,label):
            if frac>.03:raise Cancelled()
        try:build(c,stop)
        except Cancelled:pass
        else:raise AssertionError('cancel')
        assert set(p.parent.iterdir())=={p,q}
    print('PASS: multi-worker parity, seams, SHP, DDS, progress, cancellation, ETA, CPU limits')

if __name__=='__main__':test()
