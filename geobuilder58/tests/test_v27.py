# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import numpy as np
from geobuilder58.tests.test_performance import raster
from geobuilder58.engine import rect,Cancelled
from geobuilder58.builder import build,verify
from geobuilder58.checkpoint import load_config
from geobuilder58 import shards
from geobuilder58.cuda_bc7 import devices

def test():
    w,s,e,n=rect(14,27950,4900)
    d=e-w
    rng=np.random.default_rng(777)
    with TemporaryDirectory(ignore_cleanup_errors=True) as t:
        p=Path(t)
        h=rng.integers(-30,700,(1,900,900),dtype='i2')
        h[:,250:350,250:390]=-9999
        a=raster(p/'dem.tif',h,(w+.1*d,d/100,0,n-.1*d,0,-d/100),nodata=-9999)
        rgb=rng.integers(1,255,(3,1800,1800),dtype='u1')
        i=raster(p/'img.tif',rgb,(w+.1*d,d/200,0,n-.1*d,0,-d/200),options=['TILED=YES'])
        base=dict(dem=[a],image=[i],lo=13,hi=14,ilo=14,ihi=14,detail=[],datum='unknown',
            compression='None',quality='Normal',filter='bilinear',rasterBackend='cpu',
            fastPNG=True,resumeEnabled=True,threads=8,cores=8,out=str(p/'out'))
        try:gpu=devices()
        except Exception:gpu=[]
        cases=[base,dict(base,ilo=12,ihi=12,filter='cubic')]
        if gpu:cases.append(dict(base,filter='lanczos',compression='BC7',bc7Backend='cuda',
            rasterBackend='cuda',ddsOnly=True,cudaDevice=gpu[0][0],directGPU=True,vramMiB=512))
        for case in cases:
            _,ref=build(dict(case,processes=1))
            cfg=dict(case,processes=3)
            def same(c):
                folder,m=build(c)
                verify(folder)
                for key in ('checksums','stats','elevationRange','tileCount','imageCount','terrainCount'):
                    assert m[key]==ref[key],key
                perf=m['performance']
                print(case['filter'],perf['terrainProcesses'],perf['stages'],perf['tilesPerSecond'],ref['performance']['tilesPerSecond'],perf['bc7'].get('directTiles'),flush=True)
                return perf
            perf=same(cfg)
            assert perf['terrainProcesses']['used']==3
            assert sum(v['tiles'] for v in perf['stages'].values())==ref['candidateTiles']
            if case is not base:continue
            original=shards.Worker.send
            killed=[]
            def fail(worker,**kw):
                original(worker,**kw)
                if 'jobs' in kw and not killed:
                    killed.append(True)
                    worker.process.kill()
            with patch.object(shards.Worker,'send',fail):
                assert same(cfg)['terrainProcesses']['replayed']>0
            def stop(f,msg):
                if f>.23:raise Cancelled()
            try:build(cfg,stop)
            except Cancelled:pass
            else:raise AssertionError('cancel')
            assert same(dict(load_config(cfg['_journal']),processes=3,threads=8,cores=8))['reusedTiles']>0
    print('PASS v2.7',bool(gpu))

if __name__=='__main__':test()
