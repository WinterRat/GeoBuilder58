# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Global preset B. Download only from the fixed upstream catalogue."""
from .i18n import tr
from pathlib import Path
import urllib.request, time, re, threading
from concurrent.futures import ThreadPoolExecutor
from osgeo import gdal
NASA='https://assets.science.nasa.gov/content/dam/science/esd/eo/images/bmng/bmng-base/august/'
NOAA='https://www.ngdc.noaa.gov/mgg/global/relief/ETOPO2022/data/30s/'
OCEAN='https://naturalearth.s3.amazonaws.com/10m_physical/ne_10m_ocean.zip'
DEM=NOAA+'30s_surface_elev_gtif/ETOPO_2022_v1_30s_N90W180_surface.tif'
GEOID=NOAA+'30s_geoid_gtif/ETOPO_2022_v1_30s_N90W180_geoid.tif'
IMAGES=[NASA+'world.200408.3x21600x21600.'+col+row+'_geo.tif' for row in '12' for col in 'ABCD']
URLS=[DEM,GEOID,OCEAN]+IMAGES

def name(url):return url.rsplit('/',1)[1]

def validate(path,url):
    if url==OCEAN:
        from zipfile import ZipFile
        with ZipFile(path) as z:
            if z.testzip() or 'ne_10m_ocean.shp' not in z.namelist():raise ValueError(path.name)
        return
    ds=gdal.Open(str(path))
    dims=(21600,21600) if url in IMAGES else (43200,21600)
    if not ds or (ds.RasterXSize,ds.RasterYSize)!=dims:raise ValueError(tr('Unexpected size ')+path.name)
    for b in range(1,ds.RasterCount+1):
        if ds.GetRasterBand(b).ReadRaster(dims[0]-1,dims[1]-1,1,1) is None:raise ValueError(path.name)

def download(folder,step):
    folder=Path(folder)
    folder.mkdir(exist_ok=True,parents=True)
    stop=threading.Event()
    state={u:0. for u in URLS}
    def fetch(url):
        target=folder/name(url)
        if target.exists():
            validate(target,url)
            state[url]=1.
            return
        tmp=target.with_suffix(target.suffix+'.part')
        errors=0
        while not stop.is_set():
            start=tmp.stat().st_size if tmp.exists() else 0
            try:
                req=urllib.request.Request(url,headers={'Range':f'bytes={start}-{start+16*1024**2-1}'})
                with urllib.request.urlopen(req,timeout=55) as f:
                    if f.status==206:
                        a,b,total=map(int,re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',f.headers.get('Content-Range','')).groups())
                        if a!=start or b<a or b>=total:raise ValueError('Range error')
                    elif f.status==200:
                        start=0
                        total=int(f.headers.get('Content-Length',0))
                    else:raise ValueError(f.status)
                    with tmp.open('ab' if start else 'wb') as out:
                        while not stop.is_set():
                            data=f.read(1024**2)
                            if not data:break
                            out.write(data)
                            if total:state[url]=min(.999,out.tell()/total)
                    if stop.is_set():return
                    if tmp.stat().st_size<=start:raise ValueError('Empty response')
                    if not total or tmp.stat().st_size==total:
                        validate(tmp,url)
                        tmp.replace(target)
                        state[url]=1.
                        return
                    errors=0
            except Exception as exc:
                errors+=1
                if errors>=4:raise RuntimeError(name(url)+' '+str(exc)) from exc
                stop.wait(errors*2)
    with ThreadPoolExecutor(5) as pool:
        futures=[pool.submit(fetch,u) for u in URLS]
        try:
            while True:
                for f in futures:
                    if f.done():f.result()
                step(sum(state.values())/len(state),tr('Downloading global data · ')+str(sum(f.done() for f in futures))+'/11')
                if all(f.done() for f in futures):
                    for f in futures:f.result()
                    break
                time.sleep(.35)
        finally:stop.set()

import json,hashlib,shutil,os
import numpy as np
from osgeo import ogr
from .engine import check,Cancelled

def signature(paths):
    return hashlib.sha256(repr([(p.name,p.stat().st_size,p.stat().st_mtime_ns) for p in paths]).encode()).hexdigest()[:16]

def prepare_image(folder,out,k,step,side=16384):
    src=folder/name(IMAGES[k])
    dst=out/('rgb_%s_%d_%s.tif'%(k,side,signature([src])))
    if dst.exists():return str(dst)
    temp=dst.with_suffix('.tmp.tif')
    col,row=k%4,k//4
    ds=gdal.Open(str(src))
    gt=ds.GetGeoTransform()
    check(abs(gt[0]-(-180+90*col))<1.e-5 and abs(gt[3]-(90-90*row))<1.e-5 and
          abs(gt[1]*ds.RasterXSize-90)<1.e-5 and abs(gt[5]*ds.RasterYSize+90)<1.e-5 and
          ds.RasterCount==3,tr('Blue Marble grid mismatch ')+src.name)
    def cb(x,*_):
        try:step(x,'Blue Marble '+src.name)
        except Cancelled:return 0
        return 1
    t=gdal.Translate(str(temp),ds,format='GTiff',width=side,height=side,resampleAlg='average',
        outputBounds=[-180+90*col,90-90*row,-90+90*col,-90*row],outputSRS='EPSG:4326',
        creationOptions=['TILED=YES','BLOCKXSIZE=512','BLOCKYSIZE=512','BIGTIFF=IF_SAFER'],
        callback=lambda x,*a:cb(.75*x))
    check(t is not None,tr('Blue Marble conversion failed'))
    levels=[2**j for j in range(1,7) if side//(2**j)>=256]
    if levels:
        check(t.BuildOverviews('AVERAGE',levels,callback=lambda x,*a:cb(.75+.25*x))==0,tr('Overview creation failed'))
    t.FlushCache()
    t=None
    temp.replace(dst)
    return str(dst)

def prepare_dem(folder,out,step,h=16384):
    paths=[folder/name(u) for u in (DEM,GEOID,OCEAN)]
    w=h*2
    base=out/('earth_B2_%d_%s'%(h,signature(paths)))
    vrt=base.with_suffix('.vrt')
    raw=base.with_suffix('.f32')
    if vrt.exists() and raw.is_file() and raw.stat().st_size==(w+1)*(h+1)*4:return str(vrt)
    ds,geo=[gdal.Open(str(p)) for p in paths[:2]]
    W,H=ds.RasterXSize,ds.RasterYSize
    for d in [ds,geo]:
        check((d.RasterXSize,d.RasterYSize)==(W,H) and np.allclose(d.GetGeoTransform(),(-180,360/W,0,90,0,-180/H),rtol=0,atol=1e-8),tr('ETOPO extent error'))
    grid=(-180-180/w,360/w,0,90+90/h,0,-180/h)
    mask=gdal.GetDriverByName('MEM').Create('',w+1,h+1,1,gdal.GDT_Byte)
    mask.SetGeoTransform(grid)
    mask.SetProjection('EPSG:4326')
    coast=ogr.Open('/vsizip/'+paths[2].resolve().as_posix()+'/ne_10m_ocean.shp')
    check(coast is not None,tr('Ocean boundary is missing'))
    step(0,tr('Natural Earth ocean mask'))
    check(gdal.RasterizeLayer(mask,[1],coast.GetLayer(0),burn_values=[1])==0,tr('Ocean boundary processing failed'))
    # A longitude-wrapped, pixel-centred source is sampled at shared grid vertices.
    x=np.arange(w+1)*W/w-.5
    ix=np.floor(x).astype(int)
    dx=(x-ix).astype('f4')
    tmp=raw.with_suffix('.part')
    with tmp.open('wb') as stream:
        for j in range(0,h+1,64):
            step(j/(h+1),tr('ETOPO · applying sea level and the EGM2008 geoid'))
            y=np.clip(np.arange(j,min(j+64,h+1))*H/h-.5,0,H-1)
            iy=np.minimum(np.floor(y).astype(int),H-2)
            dy=(y-iy).astype('f4')[:,None]
            def sample(src):
                data=src.ReadAsArray(0,int(iy[0]),W,int(iy[-1]-iy[0]+2)).astype('f4')
                check(np.all(np.isfinite(data)) and np.abs(data).max()<13000,tr('ETOPO has missing or out-of-range values'))
                u=iy-iy[0]
                rows=data[u]*(1-dy)+data[u+1]*dy
                return rows[:,ix%W]*(1-dx)+rows[:,(ix+1)%W]*dx
            z=sample(ds)
            sea=mask.ReadAsArray(0,j,w+1,len(y))!=0
            # Ocean polygons end on the dateline and omit some narrow fjords.
            # Surface-only flight preset: reject residual deep bathymetry.
            sea[:,0]|=sea[:,1]|sea[:,-2]
            sea[:,-1]=sea[:,0]
            z[sea|(z < -500.)]=0.
            z+=sample(geo)
            z[:,-1]=z[:,0]
            if j==0:z[0]=z[0,:-1].mean()
            if j+len(y)==h+1:z[-1]=z[-1,:-1].mean()
            z.astype('<f4',copy=False).tofile(stream)
    tmp.replace(raw)
    text=(f'<VRTDataset rasterXSize="{w+1}" rasterYSize="{h+1}"><SRS dataAxisToSRSAxisMapping="2,1">EPSG:4326</SRS>'
          f'<GeoTransform>{",".join(map(str,grid))}</GeoTransform>'
          f'<VRTRasterBand dataType="Float32" band="1" subClass="VRTRawRasterBand"><SourceFilename relativeToVRT="1">{raw.name}</SourceFilename>'
          f'<ImageOffset>0</ImageOffset><PixelOffset>4</PixelOffset><LineOffset>{4*(w+1)}</LineOffset><ByteOrder>LSB</ByteOrder></VRTRasterBand></VRTDataset>')
    tmp.write_text(text,encoding='utf8')
    tmp.replace(vrt)
    return str(vrt)

def tile(work,job):
    z,x,y=job[:3]
    if not hasattr(work,'global_heights'):
        ds=work.dem.dataset(work.dem.paths[0])
        work.global_heights=np.memmap(work.dem.paths[0].with_suffix('.f32'),dtype='<f4',mode='r',
                                      shape=(ds.RasterYSize,ds.RasterXSize))
    data=work.global_heights
    stride=(data.shape[0]-1)//(256<<z)
    check(stride>=1,tr('Global grid error'))
    u=x*stride*256
    v=y*stride*256
    dem=data[v:v+stride*256+1:stride,u:u+stride*256+1:stride].copy()
    im=np.full((4,512,512),255,'u1')
    for j in range(1 if z else 2):
        for i in range(1 if z else 2):
            count=1<<max(0,z-1)
            k=(y//count+j)*4+(x//count if z else x*2)+i
            ds=work.image.dataset(work.image.paths[k])
            w=ds.RasterXSize//count
            side=512 if z else 256
            arr=ds.ReadAsArray((x%count)*w,(y%count)*w,w,w,buf_xsize=side,buf_ysize=side,resample_alg=gdal.GRIORA_Average)
            check(arr is not None and arr.shape==(3,side,side),tr('Blue Marble read failed'))
            im[:3,j*side:(j+1)*side,i*side:(i+1)*side]=arr
    return dem,im,True

def check_region(region):
    if region:
        m=json.loads((Path(region)/'manifest.json').read_text(encoding='utf-8-sig'))
        check(m.get('grid')=='geographic-2x1-NW' and m.get('schemaVersion') in ['Geo58/1','Geo58/2','Geo58/3']
              and m['bounds'][2]-m['bounds'][0]<359,tr('Select a regional DB that contains manifest.json.'))
        return m.get('verticalDatum','unknown')
    return ''

def normalize(rows,width):
    import math
    width=float(width)
    check(math.isfinite(width) and 0<=width<=5000,tr('Blend width must be 0 to 5000 m.'))
    seen=set()
    result=[]
    for row in rows:
        check(bool(row['path'].strip()),tr('A regional path is empty.'))
        p=Path(row['path']).resolve()
        check(p not in seen,tr('Duplicate regional DB · ')+str(p))
        seen.add(p)
        offset=float(row.get('offsetMeters',0))
        check(math.isfinite(offset) and abs(offset)<=500,tr('Height offsets must be within ±500 m.'))
        result.append(dict(path=str(p),offsetMeters=offset,datum=check_region(p)))
    return result

def load_links(root):
    cfg=Path(root)/'WorldConfig.json'
    if not cfg.is_file():return [],100
    o=json.loads(cfg.read_text(encoding='utf-8-sig'))
    rows=o.get('regions')
    if rows is None:
        rows=[dict(path=o['region'],offsetMeters=o.get('regionOffsetMeters',0))] if o.get('region') else []
    for r in rows:r['path']=str((cfg.parent/r['path']).resolve())
    return rows,o.get('blendMeters',100)

def configure(root,region='',offset=0,regions=None,width=100):
    rows=normalize(regions if regions is not None else ([dict(path=region,offsetMeters=offset)] if region else []),width)
    first=rows[0] if rows else {}
    spec=dict(version=2,world='.',regions=rows,blendMeters=float(width),region=first.get('path',''),
              regionOffsetMeters=first.get('offsetMeters',0),regionDatum=first.get('datum',''))
    path=Path(root)/'WorldConfig.json'
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(spec,ensure_ascii=False,indent=2),encoding='utf8')
    temp.replace(path)

def preset(out,dem,images,region='',offset=0,z=6):
    return dict(out=str(out),dem=[dem],image=images,shape='',roi=None,lo=0,hi=z,ilo=0,ihi=z,
        compression='BC1',quality='Fast',ddsOnly=True,detail=[],rules=[],filter='bilinear',
        datum='ellipsoidal_WGS84',worldB=True,region=region,regionOffset=offset,resumeEnabled=True)

def generate(c,step):
    from .builder import build
    src=Path(c['worldSource']).resolve()
    src.mkdir(exist_ok=True,parents=True)
    out=Path(c['out']).resolve()
    out.mkdir(exist_ok=True,parents=True)
    cache=out/'Geo58_cache_B'
    cache.mkdir(exist_ok=True)
    check_region(c.get('region'))
    import sqlite3
    check(shutil.disk_usage(out).free>6*1024**3,tr('Check the free space for the global DB.'))
    lock=sqlite3.connect(cache/'prepare.sqlite',timeout=0)
    try:
        lock.execute('BEGIN EXCLUSIVE')
        if c.get('download'):download(src,lambda f,m:step(.22*f,m))
        for url in URLS:
            p=src/name(url)
            check(p.is_file(),tr('Missing source file ')+str(p))
            validate(p,url)
        images=[prepare_image(src,cache,k,lambda f,m:step(.22+.24*(k+f)/8,m)) for k in range(8)]
        dem=prepare_dem(src,cache,lambda f,m:step(.46+.10*f,m))
        step(.56,tr('Preparing global Z0–6'))
        c.update(preset(out,dem,images,c.get('region',''),c.get('regionOffset',0)))
        return build(c,lambda f,m:step(.56+.44*f,m))
    finally:lock.close()

def overview(root):
    # A small cache-only preview decoded from the final DDS tiles.
    from PIL import Image
    root=Path(root)
    cache=root.parent/'Geo58_cache_B'
    cache.mkdir(exist_ok=True)
    dst=cache/(root.name+'_preview.tif')
    if dst.exists():return dst
    tmp=dst.with_suffix('.tmp.tif')
    ds=gdal.GetDriverByName('GTiff').Create(str(tmp),4096,2048,3,gdal.GDT_Byte,options=['TILED=YES'])
    ds.SetGeoTransform((-180,360/4096,0,90,0,-180/2048))
    ds.SetProjection('EPSG:4326')
    for y in range(4):
        for x in range(8):
            with Image.open(root/'gpu_bc1'/'2'/str(x)/(str(y)+'.dds')) as im:
                data=np.asarray(im.convert('RGB'))
                for b in range(3):ds.GetRasterBand(b+1).WriteArray(data[:,:,b],512*x,512*y)
    ds.FlushCache()
    ds=None
    tmp.replace(dst)
    return dst
