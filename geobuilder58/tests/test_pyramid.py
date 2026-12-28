# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import numpy as np
from geobuilder58.tests.test_performance import raster
from geobuilder58.engine import rect,Cancelled
from geobuilder58.builder import build,verify
from geobuilder58.checkpoint import load_config
from geobuilder58.cuda_bc7 import devices,driver
from geobuilder58.resident import Ticket
from geobuilder58.pyramid import cpu_reduce
from geobuilder58.pyramid_gpu import Reducer

def test():
    w,s,e,n=rect(17,223600,39200)
    d=e-w
    rng=np.random.default_rng(777)
    with TemporaryDirectory(ignore_cleanup_errors=True) as t:
        p=Path(t)
        h=rng.integers(-30,700,(1,900,900),dtype='i2')
        h[:,250:350,250:390]=-9999
        a=raster(p/'dem.tif',h,(w+.1*d,d/100,0,n-.1*d,0,-d/100),nodata=-9999)
        rgb=rng.integers(1,255,(3,1800,1800),dtype='u1')
        i=raster(p/'img.tif',rgb,(w+.1*d,d/200,0,n-.1*d,0,-d/200),options=['TILED=YES'])
        base=dict(dem=[a],image=[i],lo=14,hi=15,ilo=14,ihi=17,detail=[],datum='unknown',
            compression='None',quality='Normal',filter='bilinear',rasterBackend='cpu',bottomUp=True,
            fastPNG=True,resumeEnabled=True,threads=8,cores=8,out=str(p/'out'))
        def run(cfg):
            folder,m=build(cfg)
            verify(folder)
            print(m['performance']['pyramid'],m['performance']['bc7'],flush=True)
            return m
        ref=run(dict(base))
        assert ref['performance']['pyramid']['cpuParents']
        cfg=dict(base)
        def stop(f,msg):
            if f>.33:raise Cancelled()
        try:build(cfg,stop)
        except Cancelled:pass
        else:raise AssertionError('cancel')
        resumed=run(dict(load_config(cfg['_journal']),threads=8,cores=8))
        assert resumed['performance']['reusedTiles'] and resumed['checksums']==ref['checksums']
        try:gpu=devices()
        except Exception:gpu=[]
        if gpu:
            print(gpu)
            cfg=dict(base,ilo=7,detail=[rect(17,223602,39202)],filter='lanczos',compression='BC7',bc7Backend='cuda',rasterBackend='cuda',
                     ddsOnly=True,cudaDevice=gpu[0][0],directGPU=True,vramMiB=512,tileBatch=8,processes=2)
            with patch.object(Ticket,'host',side_effect=AssertionError('readback')),patch.object(driver(),'MemcpyDtoDAsync_v2',side_effect=AssertionError('staging')):
                m=run(dict(cfg))
            assert m['performance']['bc7']['directTiles']==m['imageCount']
            assert m['performance']['pyramid']['cudaParents'] and not m['performance']['pyramid']['cpuParents']
            assert {int(k.split('/')[1]) for k in m['checksums'] if k.endswith('.dds')}==set(range(7,19))
            reduce4=Reducer.reduce
            def compare(self,children):
                out=reduce4(self,children)
                np.testing.assert_array_equal(out.host().transpose(2,0,1),cpu_reduce(children))
                return out
            with patch.object(Reducer,'reduce',compare):
                assert run(dict(cfg,processes=1))['checksums']==m['checksums']
        print('PASS pyramid')
if __name__=='__main__':test()
