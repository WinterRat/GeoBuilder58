# SPDX-License-Identifier: GPL-2.0-or-later
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
import numpy as np
from geobuilder58.tests.test_performance import raster
from geobuilder58.engine import rect
from geobuilder58.workers import Pipeline
from geobuilder58.builder import build,verify

def test(reference=None):
    w,s,e,n=rect(17,223599,39199)
    d=e-w
    rng=np.random.default_rng(888)
    with TemporaryDirectory(ignore_cleanup_errors=True) as t:
        p=Path(t)
        h=rng.integers(-30,700,(1,700,700),dtype='i2')
        h[:,160:330,250:440]=-9999
        a=raster(p/'dem.tif',h,(w+.1*d,d/100,0,n-.1*d,0,-d/100),nodata=-9999)
        rgb=rng.integers(1,255,(3,800,800),dtype='u1')
        i=raster(p/'img.tif',rgb,(w+.3*d,d/120,0,n-.25*d,0,-d/120),options=['TILED=YES'])
        base=dict(dem=[a],image=[i],lo=14,hi=16,ilo=14,ihi=17,detail=[],datum='unknown',
            compression='None',quality='Normal',filter='bilinear',rasterBackend='cpu',bottomUp=True,
            fastPNG=True,resumeEnabled=True,threads=6,cores=6,out=str(p/'out'),processes=1)
        started=Event()
        image=Event()
        prepare,enqueue=Pipeline._prepare,Pipeline.enqueue
        def delayed(self,job):
            if job[3]:
                started.set()
                assert image.wait(10),'imagery blocked by terrain'
            else:assert started.wait(10),'terrain did not start'
            return prepare(self,job)
        def observe(self,job,im,*args):
            if job[4] and im is not None:image.set()
            return enqueue(self,job,im,*args)
        with patch.object(Pipeline,'_prepare',delayed),patch.object(Pipeline,'enqueue',observe):
            folder,m=build(dict(base))
        assert started.is_set() and image.is_set()
        assert m['performance']['pyramid']['sharedMasks']==m['terrainCount'] or m['stats'].get('skippedEmptyTiles')
        verify(folder)
        print('PASS terrain waited for imagery submission, no global barrier',flush=True)
        if reference:
            cases=[base,dict(base,lo=14,hi=14,ilo=16,ihi=16),
                   dict(base,lo=15,hi=17,ilo=16,ihi=17,processes=2),
                   dict(base,lo=17,hi=18,ilo=16,ihi=17,detail=[rect(17,223601,39201)],roi=(w+.4*d,n-3.6*d,w+3.6*d,n-.4*d)),
                   dict(base,ilo=7,filter='lanczos',compression='BC7',bc7Backend='cuda',
                        rasterBackend='cuda',ddsOnly=True,cudaDevice=0,vramMiB=256,tileBatch=4,processes=2)]
            for cfg in cases:
                old=reference(dict(cfg,processes=1))[1]
                new=m if cfg is base else build(dict(cfg))[1]
                for key in ('checksums','stats','terrainCount','imageCount','bounds','elevationRange'):
                    assert old[key]==new[key],(key,cfg)
                print('PASS 2.9 parity',cfg['lo'],cfg['hi'],cfg['ilo'],cfg['ihi'],cfg['compression'],len(new['checksums']),flush=True)

if __name__=='__main__':test()

