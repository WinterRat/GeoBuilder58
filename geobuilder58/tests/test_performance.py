# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Automatic profile, coverage shortcuts, shared page cache and Web Mercator placement."""
from pathlib import Path
from tempfile import TemporaryDirectory
import math
import numpy as np
from geobuilder58.engine import gdal,osr,rect,Mosaic,Cancelled,clip
from geobuilder58.validity import Coverage
from geobuilder58.performance import profile,apply
from geobuilder58.checkpoint import settings
from geobuilder58.cuda_bc7 import devices
from geobuilder58.cuda_raster import Raster
from geobuilder58.builder import build,verify

GPU=dict(rasterBackend='cuda',bc7Backend='cuda',ddsOnly=True)

def raster(path,arr,gt,epsg=4326,nodata=None,options=()):
    ref=osr.SpatialReference()
    ref.ImportFromEPSG(epsg)
    kind={'u1':gdal.GDT_Byte,'i2':gdal.GDT_Int16,'f4':gdal.GDT_Float32}[arr.dtype.str[1:]]
    ds=gdal.GetDriverByName('GTiff').Create(str(path),arr.shape[2],arr.shape[1],len(arr),kind,options=list(options))
    ds.SetProjection(ref.ExportToWkt())
    ds.SetGeoTransform(gt)
    for k,a in enumerate(arr):
        band=ds.GetRasterBand(k+1)
        band.WriteArray(a)
        if nodata is not None:band.SetNoDataValue(nodata)
    band=ds=None
    return str(path)

def test_profile():
    small,large=profile(GPU,24,(65536,45000)),profile(GPU,64,(262144,200000))
    assert small['tile']==24 and large['tile']==32 and small['batch']==large['batch']==16
    assert profile(GPU,64,(8192,1024))['tile']==4          # low memory
    assert profile(dict(ddsOnly=True),64,(262144,200000))['tile']==60
    c=dict(GPU,maxPerf=True,threads=4,cores=4,vramMiB=-1)
    d=apply(c)
    assert c['threads']==4 and d['vramMiB']==-2 and d['_pools'] and not d['autoTune']
    assert apply(dict(c,vramMiB=0))['vramMiB']==0
    assert settings(c)==settings(d)==settings(dict(c,maxPerf=False)),'resume must accept another PC'

def test_coverage(td):
    z,x,y=14,27950,4900
    w,s,e,n=rect(z,x,y)
    size=e-w
    rng=np.random.default_rng(5)
    dem=rng.integers(0,900,(1,700,700)).astype('i2')
    dem[0,300:303,420:424]=-9999
    dem=raster(td/'dem.tif',dem,(w-size*.4,size/200,0,n+size*.4,0,-size/200),nodata=-9999)
    gap=rng.random((1,300,300)).astype('f4')
    gap[0,40,40]=np.nan
    part=raster(td/'part.tif',gap,(w+size,size/100,0,n,0,-size/100))
    rgb=rng.integers(1,255,(3,900,1300),dtype='u1')
    gt=(w-size*.3,size/500,0,n+size*.3,0,-size/500)
    plain=raster(td/'plain.tif',rgb,gt)
    holes=raster(td/'holes.tif',rgb,gt,nodata=7)
    web=str(td/'web.tif')
    gdal.Warp(web,plain,dstSRS='EPSG:5186').FlushCache()
    a=Mosaic([dem,part],True)
    pictures=[Mosaic([p],False) for p in (plain,holes,web)]
    cover=Coverage()
    hits=[0,0]
    for level in range(13,18):
        f=1<<max(0,level-14)
        x0,y0=(x*f,y*f) if level>=14 else (x//2,y//2)
        for dx in range(-1,2*f+1):
            for dy in range(-1,f+2):
                bb=rect(level,x0+dx,y0+dy)
                if level==17 and (dx+dy)%3:continue
                if cover.heights(a,bb):
                    hits[0]+=1
                    assert np.isfinite(a.render(bb)).all(),(level,dx,dy)
                for m in pictures:
                    if cover.opaque(m,bb):
                        hits[1]+=1
                        assert (m.render(bb)[3]>0).all(),(m.paths,level,dx,dy)
    assert hits[0]>40 and hits[1]>40,hits
    assert not cover.source(pictures[1],pictures[1].paths[0]).solid
    print('coverage shortcuts',hits)

def test_mercator(td,index):
    z,x,y=15,55900,9800
    w,s,e,n=rect(z,x,y)
    R=6378137.
    def shade(lon,lat):
        u,v=(lon-w)/(e-w),(n-lat)/(n-s)
        return 120+50*np.sin(u*23)*np.cos(v*19)+40*np.sin((u+v)*31)
    X=lambda lon:R*np.radians(lon)
    Y=lambda lat:R*np.arcsinh(np.tan(np.radians(lat)))
    step=(X(e)-X(w))/800
    left,top=X(w)-60*step,Y(n)+60*step
    N=1150
    lon=np.degrees((left+(np.arange(N)+.5)*step)/R)
    lat=np.degrees(np.arctan(np.sinh((top-(np.arange(N)+.5)*step)/R)))[:,None]
    img=np.repeat(np.rint(shade(lon,lat)).astype('u1')[None],3,axis=0)
    web=raster(td/'mercator.tif',img,(left,step,0,top,0,-step),3857)
    m=Mosaic([web],False)
    with Raster(dict(rasterBackend='cuda',filter='lanczos',cudaDevice=index)) as gpu:
        out=gpu.render(m,(w,s,e,n),'lanczos')
        lons=w+(np.arange(512)+.5)*(e-w)/512
        lats=(n-(np.arange(512)+.5)*(n-s)/512)[:,None]
        err=abs(out[0]-shade(lons,lats))
        print('mercator error',err.mean(),err.max())
        assert out[3].all() and err.max()<=2 and err.mean()<.6
        assert gpu.counts['lanczosSources']==1
        try:gpu.render(m,rect(6,x>>9,y>>9),'lanczos')
        except (RuntimeError,ValueError):pass
        else:raise AssertionError('low level curvature')

def test_build(td,index):
    z,x,y=15,55900,9800
    w,s,e,n=rect(z,x,y)
    size=e-w
    rng=np.random.default_rng(11)
    dem=np.cumsum(rng.integers(-2,3,(1,500,900)),axis=2).astype('i2')
    dem[0,200:220,300:330]=-9999
    dem=raster(td/'d.tif',dem,(w-.1*size,size/200,0,n+.1*size,0,-size/200),nodata=-9999)
    rgb=rng.integers(0,256,(3,1600,2600),dtype='u1')
    gt=(w-.07*size,size/900,0,n+.03*size,0,-size/900)
    strip=raster(td/'strip.tif',rgb,gt,options=['COMPRESS=DEFLATE'])
    tiled=raster(td/'tiled.tif',rgb[:,300:1100,500:1700],(gt[0]+500*gt[1],gt[1],0,gt[3]+300*gt[5],0,gt[5]),nodata=0,
                 options=['TILED=YES','BLOCKXSIZE=256','BLOCKYSIZE=256'])
    vrt=str(td/'mosaic.vrt')
    gdal.BuildVRT(vrt,[strip]).FlushCache()
    out=td/'out'
    base=dict(GPU,cudaDevice=index,filter='lanczos',dem=[dem],lo=z-1,hi=z,ilo=z-1,ihi=z+1,datum='unknown',out=str(out),
              compression='BC7',quality='Normal',fastPNG=True,resumeEnabled=True,vramMiB=-1)
    for images in ([strip,tiled],[vrt,tiled]):
        c=dict(base,image=images)
        _,ref=build(dict(c,threads=1,cores=1,vramMiB=0,directGPU=False,resumeEnabled=False))
        for opts in (dict(maxPerf=True),dict(maxPerf=True,ddsOnly=False),dict(threads=8,cores=4,vramMiB=5)):
            folder,m=build(dict(c,**opts))
            assert {k:v for k,v in m['checksums'].items() if not k.endswith('.png')}==ref['checksums'],opts
            assert m['stats']==ref['stats'] and m['elevationRange']==ref['elevationRange']
            verify(folder,threads=8)
            p=m['performance']
            assert p['bc7']['directTiles']==m['imageCount'] and p['pipeline']['skippedDemWarps']>0
            # Every chosen thread must be a tile worker, whatever else is running.
            if 'threads' in opts:assert p['pipeline']['tileThreads']==opts['threads']
    # Interrupt on one setting, continue on the other.
    def stop(f,label):
        if f>.3:raise Cancelled()
    c=dict(base,image=[strip],maxPerf=True)
    try:build(c,stop)
    except Cancelled:pass
    else:raise AssertionError('cancel')
    assert Path(c['_journal']).is_file()
    from geobuilder58.checkpoint import load_config
    state=load_config(c['_journal'])
    folder,m=build(dict(state,threads=2,cores=1))
    _,ref=build(dict(c,maxPerf=False,threads=1,cores=1,resumeEnabled=False))
    assert m['checksums']==ref['checksums'] and m['performance']['reusedTiles']>0
    print('PASS build parity',p['pipeline'],p['imagery']['deviceCache'])

def test():
    test_profile()
    with TemporaryDirectory(ignore_cleanup_errors=True) as t:
        test_coverage(Path(t))
        try:gpu=devices()
        except (OSError,AttributeError,RuntimeError):gpu=[]
        if gpu:
            test_mercator(Path(t),gpu[0][0])
            test_build(Path(t),gpu[0][0])
        else:print('SKIP CUDA part')
    print('PASS automatic profile, coverage shortcuts, Web Mercator, page shapes, resume across modes')
if __name__=='__main__':test()
