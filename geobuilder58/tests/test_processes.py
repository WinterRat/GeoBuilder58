# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Worker processes: identical output, crash recovery, fallback, cancellation and resume."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import numpy as np
from geobuilder58 import shards
from geobuilder58.engine import rect,Cancelled
from geobuilder58.performance import processes,share
from geobuilder58.shards import merge
from geobuilder58.cuda_bc7 import devices
from geobuilder58.builder import build,verify
from geobuilder58.checkpoint import load_config,settings
from geobuilder58.tests.test_performance import raster

def test_rules():
    ram=(65536,48000)
    big=dict(maxPerf=True,processes=0)
    assert [processes(big,99999,n,ram) for n in (4,12,16,32,64,128)]==[1,1,2,4,6,6]
    assert processes(big,1000,32,ram)==1 and processes(big,99999,32,(16384,7000))==2
    assert processes(dict(threads=12),99999)==1 and processes(dict(threads=12,processes=3),99999)==3
    parts=share(dict(big,ddsOnly=True,_journal='x'),4,cache=4096,logical=32)
    assert [p['threads'] for p in parts]==[8]*4 and [p['_first'] for p in parts]==[0,8,16,24]
    assert parts[0]['_share']==4 and parts[0]['cacheMiB']==1024 and '_journal' not in parts[0]
    assert settings(big)==settings(dict(big,processes=4))
    assert merge(dict(n=2,streams=3,d=dict(x=1),s=''),dict(n=5,streams=2,d=dict(x=4,y=1),s='a'),False)==dict(n=7,streams=3,d=dict(x=5,y=1),s='a')

def test():
    test_rules()
    try:gpu=devices()
    except (OSError,AttributeError,RuntimeError):gpu=[]
    z,x,y=15,55900,9800
    w,s,e,n=rect(z,x,y)
    size=e-w
    rng=np.random.default_rng(4)
    with TemporaryDirectory(ignore_cleanup_errors=True) as t:
        td=Path(t)
        height=rng.integers(0,300,(1,300,300)).astype('i2')
        height[0,120:150,100:160]=-9999
        dem=raster(td/'dem.tif',height,(w-.4*size,size/100,0,n+.4*size,0,-size/100),nodata=-9999)
        gt=(w-.2*size,size/700,0,n+.3*size,0,-size/700)
        image=raster(td/'image.tif',rng.integers(1,255,(3,1300,1500),dtype='u1'),gt,options=['TILED=YES'])
        c=dict(dem=[dem],image=[image],lo=14,hi=14,ilo=14,ihi=17,detail=[],datum='unknown',compression='BC7' if gpu else 'None',quality='Normal',
               ddsOnly=bool(gpu),filter='lanczos',rasterBackend='cuda' if gpu else 'cpu',bc7Backend='cuda',cudaDevice=gpu[0][0] if gpu else 0,
               fastPNG=True,resumeEnabled=True,threads=4,cores=2,vramMiB=-1,out=str(td/'out'))
        _,ref=build(c)
        assert ref['performance']['processes']==dict(used=1)
        def same(m):
            assert m['checksums']==ref['checksums'] and m['stats']==ref['stats']
            assert all(m[k]==ref[k] for k in ('imageCount','terrainCount','tileCount','elevationRange'))
            return m['performance']
        trace=[]
        folder,m=build(dict(c,processes=2),lambda f,l:trace.append(f))
        p=same(m)
        assert p['processes']==dict(used=2,started=2,lost=0,reason=''),p['processes']
        assert trace==sorted(trace)
        if gpu:assert p['bc7']['cudaTiles']==ref['performance']['bc7']['cudaTiles'] and p['imagery']['cudaTiles']==ref['performance']['imagery']['cudaTiles']
        verify(folder)
        same(build(dict(c,processes=3,maxPerf=True))[1])
        # One worker dies in the middle: its tiles go to the other one.
        feed=shards.Worker.send
        killed=[]
        def fragile(self,**message):
            feed(self,**message)
            if 'jobs' in message and not killed:
                killed.append(1)
                self.process.kill()
        with patch.object(shards.Worker,'send',fragile):
            p=same(build(dict(c,processes=2))[1])
        assert p['processes']['lost']==1 and p['processes']['used']==1
        # No worker can start: this process builds everything and says why.
        with patch.object(shards,'interpreter',lambda:None):
            p=same(build(dict(c,processes=2))[1])
        assert p['processes']['used']==0 and p['processes']['reason']
        # Inject immediate child exit on Windows as well as POSIX.
        import subprocess,sys
        popen=subprocess.Popen
        def exit_early(args,**kwargs):
            return popen([sys.executable,'-c','raise SystemExit(1)'],**kwargs)
        with patch.object(shards.subprocess,'Popen',exit_early):
            assert same(build(dict(c,processes=2))[1])['processes']['lost']==2
        # Stop and continue.
        half=dict(c,processes=2)
        def stop(f,label):
            if f>.45:raise Cancelled()
        try:build(half,stop)
        except Cancelled:pass
        else:raise AssertionError('cancel')
        _,m=build(dict(load_config(half['_journal']),threads=4,cores=2,processes=2))
        assert same(m)['reusedTiles']>0
        # A source error is reported like in a single process.
        broken=td/'broken.tif'
        data=bytearray(Path(raster(broken,rng.integers(1,255,(3,1300,1500),dtype='u1'),gt,options=['TILED=YES','COMPRESS=DEFLATE'])).read_bytes())
        data[len(data)//2:len(data)//2+200000]=bytes(200000)
        broken.write_bytes(data)
        try:build(dict(c,image=[str(broken)],processes=2,lo=14,hi=14,ilo=16,ihi=17))
        except (ValueError,RuntimeError):pass
        else:raise AssertionError('broken source')
    print('PASS worker processes: parity, crash recovery, fallback, resume, errors',f'GPU {bool(gpu)}')

if __name__=='__main__':test()
