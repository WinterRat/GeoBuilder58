# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""End-to-end equivalence on real CUDA. Exercises overlaps, padded windows, masks and eviction."""
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
from geobuilder58.engine import gdal,osr,rect,Cancelled
from geobuilder58.cuda_bc7 import devices
from geobuilder58.builder import build,verify
from geobuilder58.tuning import select
from unittest.mock import patch

def test():
    manual=dict(cudaStreams=2,tileBatch=6,autoTune=True,rasterBackend='cuda')
    c,prof=select(manual,True,lambda *a:None)
    assert c['_lanes']==2 and c['tileBatch']==6 and not prof['enabled']
    with patch('geobuilder58.tuning.measure',side_effect=lambda c,bc,r,b,s,p:100-(b-4)**2-(s-2)**2):
        c,prof=select(dict(threads=8,autoTune=True,bc7Backend='auto',ddsOnly=True),True,lambda *a:None)
        assert c['_lanes']==2 and c['tileBatch']==4 and prof['cpuTilesPerSec']>0
    try:gpu=devices()
    except Exception:gpu=[]
    if not gpu:
        print('SKIP GPU handoff test');return
    with TemporaryDirectory(ignore_cleanup_errors=True) as td:
        z,x,y=15,55900,9800
        w,s,e,n=rect(z,x,y)
        size=e-w
        ref=osr.SpatialReference()
        ref.ImportFromEPSG(4326)
        def create(name,arr,step,left=0):
            path=str(Path(td)/(name+'.tif'))
            bands,h,width=arr.shape
            ds=gdal.GetDriverByName('GTiff').Create(path,width,h,bands,gdal.GDT_Byte)
            ds.SetProjection(ref.ExportToWkt())
            ds.SetGeoTransform((w+(left+.07)*size,size/step,0,n-.032*size,0,-size/step))
            for k in range(bands):
                band=ds.GetRasterBand(k+1)
                band.WriteArray(arr[k])
                if bands>1:band.SetColorInterpretation(gdal.GCI_RedBand+k)
                else:band.SetNoDataValue(0)
            if bands==3:ds.BuildOverviews('AVERAGE',[2])
            band=ds=None
            return path
        rng=np.random.default_rng(32)
        dem=np.full((1,601,1170),65,'u1')
        dem[:,130:195,240:330]=0
        dem=create('dem',dem,256)
        base=create('base',rng.integers(0,256,(3,1803,3510),dtype='u1'),768)
        overlay=rng.integers(0,256,(4,500,1024),dtype='u1')
        overlay[3]=255
        overlay[3,100:400,200:500]=0
        over=create('over',overlay,370,.35)
        cfg=dict(cudaDevice=gpu[0][0],rasterBackend='cuda',filter='lanczos',out=td,dem=[dem],image=[base,over],
            lo=z-1,hi=z,ilo=z-1,ihi=z,datum='unknown',compression='BC7',quality='Normal',bc7Backend='cuda',
            threads=8,cores=4,tileBatch=4,cudaStreams=2,ddsOnly=True,fastPNG=True,resumeEnabled=True)
        def run(**opts):
            folder,m=build(dict(cfg,**opts))
            verify(folder)
            return {k:v for k,v in m['checksums'].items() if k.endswith(('.dds','.f32','.u8'))},m['performance']
        refhash,_=run(directGPU=False,vramMiB=0)
        for opts in [dict(vramMiB=64,autoTune=True,cudaStreams=0,tileBatch=0),
                     dict(vramMiB=2,ddsOnly=False),dict(vramMiB=0,tileBatch=1,cudaStreams=1)]:
            hashes,p=run(**opts)
            cache=p['imagery']['deviceCache']
            print('device',p['bc7'],cache,'CPU',p['tuning'].get('cpuTilesPerSec'),'trials',len(p['tuning']['trials']))
            assert hashes==refhash,[(k,v,refhash.get(k)) for k,v in hashes.items() if refhash.get(k)!=v][:3]
            assert p['bc7']['directTiles']==p['bc7']['cudaTiles']>0
            assert cache['residentMiB']<=opts['vramMiB']
            if opts['vramMiB']==64:assert cache['hits']>0 and p['tuning']['streams']>=1
            if opts['vramMiB']==2:assert cache['evictions']>0
        print('PASS resident parity, overview, masks, cache, eviction, tuning, PNG, DDS-only')
if __name__=='__main__':test()
