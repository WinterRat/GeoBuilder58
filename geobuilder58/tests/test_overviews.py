# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Automatic overviews: parity with GDAL, partial areas, mosaics, reuse, cancellation and builds."""
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import numpy as np
from geobuilder58 import overviews
from geobuilder58.engine import gdal,rect,Mosaic,Cancelled
from geobuilder58.overviews import prepare,pyramid,depth,estimate,FOLDER
from geobuilder58.cuda_bc7 import devices
from geobuilder58.builder import build,verify
from geobuilder58.tests.test_performance import raster

quiet=lambda *a:None
Z,X,Y=15,55900,9800
W,S,E,N=rect(Z,X,Y)
SIZE=E-W

def picture(w,h,bands=3,seed=2):
    x,y=np.arange(w),np.arange(h)[:,None]
    noise=np.random.default_rng(seed).integers(-20,21,(h,w))
    return np.stack([np.clip(120+(50-9*k)*np.sin(x/(37+k))*np.cos(y/41)+noise,1,250) for k in range(bands)]).astype('u1')

def gdaladdo(path,n):
    ds=gdal.Open(str(path),gdal.GA_Update)
    ds.BuildOverviews('AVERAGE',[2**(k+1) for k in range(n)])

def view(path,band,k):
    ds=gdal.Open(str(path))
    return ds.GetRasterBand(band).GetOverview(k).ReadAsArray().astype(int)

def test_plan():
    assert depth(1e-5,(9000,9000),1,17)==0
    step=180/2**17/512
    assert depth(step,(9000,9000),1,15)==0 and depth(step,(9000,9000),1,14)==3      # 4x is still read directly
    assert depth(step,(9000,9000),8,14)==0 and depth(step,(9000,9000),2,13)==4      # enough / too few overviews
    assert depth(step,(1500,1500),1,10)==0
    full=pyramid((4001,2999),(0,0,4001,2999),3)
    assert [v[0] for v in full]==[(2001,1500),(1001,750),(501,375)] and full[0][1]==(0,0,2001,1500)
    part=pyramid((40000,40000),(9000,9000,12000,11000),5)
    for (size,area),(_,below) in zip(part,part[1:]):
        assert all(area[k]<=2*below[k] for k in (0,1)) and all(area[k]>=min(size[k-2],2*below[k]) for k in (2,3))
    assert overviews.volume(part,3)<overviews.volume(pyramid((40000,40000),(0,0,40000,40000),5),3)/50

def test_parity(td):
    gt=(W,SIZE/900,0,N,0,-SIZE/900)
    rgb=picture(3601,2501)
    hole=rgb.copy();hole[:,700:911,333:1200]=0
    alpha=np.concatenate((rgb,np.full((1,2501,3601),255,'u1')));alpha[3,:333]=0;alpha[3,:,3000:]=0
    cases=dict(rgb=(rgb,{}),grey=(picture(3600,2500,1),{}),hole=(hole,dict(nodata=0)),alpha=(alpha,{}),strip=(rgb,dict(options=['COMPRESS=DEFLATE'])))
    for name,(arr,kw) in cases.items():
        path=Path(raster(td/f'{name}.tif',arr,gt,**kw))
        if name=='alpha':
            ds=gdal.Open(str(path),gdal.GA_Update);ds.GetRasterBand(4).SetColorInterpretation(gdal.GCI_AlphaBand);ds=None
        copy=td/f'{name}_reference.tif'
        shutil.copy(path,copy)
        before=path.read_bytes()
        m=Mosaic([path],False)
        out=td/('out_'+name)
        r=prepare(m,12,m.boxes[0],out,3,(),0,quiet)
        n=depth(*m.pyramids[0][:3],12)
        assert r['built']==1 and n==3 and not m.tips
        gdaladdo(copy,n)
        joined=m.proxy[path.resolve()]
        for k in range(n):
            for band in range(1,len(arr)+1):
                a,b=view(joined,band,k),view(copy,band,k)
                assert a.shape==b.shape and abs(a-b).max()<=1 and (a!=b).mean()<.002,(name,band,k,abs(a-b).max())
        one,two=gdal.Open(str(joined)),gdal.Open(str(path))
        assert np.array_equal(one.ReadAsArray(),two.ReadAsArray())
        assert [one.GetRasterBand(k+1).GetMaskFlags() for k in range(len(arr))]==[two.GetRasterBand(k+1).GetMaskFlags() for k in range(len(arr))]
        one=two=None
        assert path.read_bytes()==before and sorted(p.name for p in td.glob(name+'.*'))==[name+'.tif']
        # A second mosaic reuses the files. A changed source does not.
        again=Mosaic([path],False)
        assert prepare(again,12,m.boxes[0],out,3,(),0,quiet)['reused']==1
        if name=='rgb':
            raster(path,255-arr,gt)
            r=prepare(Mosaic([path],False),12,m.boxes[0],out,3,(),0,quiet)
            assert r['built']==1 and r['reused']==0
            broken=next((out/FOLDER).glob('*/2.tif'));broken.write_bytes(b'')
            assert sum(prepare(q,12,m.boxes[0],out,3,(),0,quiet)['built'] for q in [Mosaic([path],False),Mosaic([path],False)])<=1

def pixels(folder,m):
    out={}
    for key in m['checksums']:
        if key.startswith('imagery/'):
            a=gdal.Open(str(folder/key)).ReadAsArray()
            a[:3,a[3]==0]=0
            out[key]=a
    return out

def test_build(td,gpu):
    rgb=picture(7000,5200)
    gt=(W-2.2*SIZE,SIZE/800,0,N+2.1*SIZE,0,-SIZE/800)
    plain=raster(td/'plain.tif',rgb,gt,options=['TILED=YES','COMPRESS=DEFLATE'])
    left=raster(td/'left.tif',rgb[:,:,:3500],gt,options=['COMPRESS=DEFLATE'])
    right=raster(td/'right.tif',rgb[:,:,3500:],(gt[0]+3500*gt[1],*gt[1:]))
    mosaic=str(td/'mosaic.vrt');gdal.BuildVRT(mosaic,[left,right]).FlushCache()
    utm=str(td/'utm.tif');gdal.Warp(utm,plain,dstSRS='EPSG:5186',dstAlpha=True).FlushCache()
    height=(np.add.outer(np.arange(400),np.arange(500))%300).astype('i2')[None]
    dem=raster(td/'dem.tif',height,(W-2.4*SIZE,SIZE/50,0,N+2.4*SIZE,0,-SIZE/50))
    c=dict(dem=[dem],lo=12,hi=13,ilo=11,ihi=15,datum='unknown',compression='None',quality='Normal',filter='lanczos',fastPNG=True,
           rasterBackend='cuda' if gpu else 'cpu',bc7Backend='cpu',cudaDevice=gpu[0][0] if gpu else 0,threads=3,cores=2,resumeEnabled=True)
    small=[W-.3*SIZE,S+.2*SIZE,W+.6*SIZE,N+.1*SIZE]
    for name,image in dict(plain=plain,mosaic=mosaic,utm=utm).items():
        cfg=dict(c,image=[image],out=str(td/('db_'+name)),autoOverviews=True)
        if name=='utm':cfg['rasterBackend']='cpu'
        trace=[]
        folder,m=build(cfg,lambda f,l:trace.append(f))
        assert m['performance']['overviews']['built']==1 and trace==sorted(trace) and not m['performance']['sourceTips']
        assert not m['performance']['imagery']['gdalReasons'],m['performance']['imagery']['gdalReasons']
        verify(folder)
        # Full resolution levels never touch the overviews.
        _folder,_m=build(dict(cfg,autoOverviews=False,rasterBackend='auto' if gpu and name!='utm' else 'cpu'))
        top={k for k in m['checksums'] if '/15/' in k}
        assert top and all(m['checksums'][k]==_m['checksums'][k] for k in top) and _m['performance']['overviews']=={}
        low,plainlow=pixels(folder,m),pixels(_folder,_m)
        # A slanted alpha border can move by about one pixel, as it does with gdaladdo.
        edge=[((low[k][3]>0)!=(plainlow[k][3]>0)).mean() for k in low]
        assert set(low)==set(plainlow) and max(edge)<=(.01 if name=='utm' else 0),(name,max(edge))
        assert max(abs(low[k].astype(int)-plainlow[k]).mean() for k in low)<9
        # A small area reads only its share, and its pixels match the complete pyramid.
        cut,mc=build(dict(cfg,roi=small,maxPerf=True))
        assert mc['performance']['overviews']['built']==1 and mc['performance']['overviews']['bytes']<m['performance']['overviews']['bytes']/2
        whole=Mosaic([image],False)
        parts=pixels(cut,mc)
        for key,a in parts.items():
            valid=(a[3]>0)&(low[key][3]>0)
            gap=abs(a.astype(int)-low[key])[:,valid]     # rounding of a tie may differ by one
            assert valid.any() and gap.max()<=1 and (gap>0).mean()<.002,(name,key,gap.max())
        assert build(cfg)[1]['performance']['overviews']['reused']==1
    # Stop while overviews are being built, then while tiles are written, and continue.
    cfg=dict(c,image=[plain],out=str(td/'stop'),autoOverviews=True)
    def early(f,label):
        if .02<f<.15:raise Cancelled()
    def late(f,label):
        if f>.5:raise Cancelled()
    try:build(cfg,early)
    except Cancelled:pass
    else:raise AssertionError('cancel')
    store=td/'stop'/FOLDER
    assert not any(store.iterdir()) and Path(cfg['_journal']).is_file()
    from geobuilder58.checkpoint import load_config
    state=load_config(cfg['_journal'])
    assert state['autoOverviews'] is True
    state.update(threads=2,cores=1)
    try:build(state,late)
    except Cancelled:pass
    else:raise AssertionError('cancel')
    folder,m=build(dict(load_config(cfg['_journal']),threads=4,cores=2))
    _,ref=build(dict(cfg,out=str(td/'fresh')))
    assert m['checksums']==ref['checksums'] and m['performance']['reusedTiles']>0 and m['performance']['overviews']['reused']==1
    # Not enough space is reported before anything is written.
    usage=overviews.shutil.disk_usage
    overviews.shutil.disk_usage=lambda p:type(usage(p))(1,1,1)
    try:prepare(Mosaic([plain],False),11,(W,S,E,N),td/'full',2,(),0,quiet)
    except ValueError as exc:assert 'GiB' in str(exc)
    else:raise AssertionError('disk space')
    finally:overviews.shutil.disk_usage=usage
    count,size=estimate(Mosaic([plain,mosaic],False).pyramids,11,(W-3*SIZE,S-5*SIZE,E+7*SIZE,N+3*SIZE))
    assert count==2 and .3<size/(2*rgb.size)<.36

def test():
    test_plan()
    with TemporaryDirectory(ignore_cleanup_errors=True) as t:
        test_parity(Path(t))
        try:gpu=devices()
        except (OSError,AttributeError,RuntimeError):gpu=[]
        test_build(Path(t),gpu)
    print('PASS overviews: gdaladdo parity, partial areas, mosaics, projections, reuse, resume, disk space',f'GPU {bool(gpu)}')
if __name__=='__main__':test()
