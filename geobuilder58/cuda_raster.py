# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded CUDA image pipeline. Each worker owns its GDAL handles and output."""
from .i18n import tr
import math
import ctypes as ct
from threading import Lock,local
from contextlib import contextmanager,ExitStack
from collections import Counter
import numpy as np
from osgeo import gdal,osr
from .cuda_bc7 import driver,devices,P,I,D,ptr,Streams
from .engine import check,warp
from .raster_ptx import PTX
from .resident import Pages,Tiles,EXTRA,LARGEST
from .coverage import PTX as MASK

MAX_SIDE=2112
TILE=512*512*4
F=ct.c_double


class Unsupported(Exception):
    pass


def describe(ds):
    gt=ds.GetGeoTransform()
    crs=ds.GetSpatialRef()
    if gt[2] or gt[4] or gt[1]<=0 or gt[5]>=0 or not crs:
        raise Unsupported(tr('Rotated or projected CRS'))
    other=crs.Clone()
    other.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    def same(code):
        ref=osr.SpatialReference()
        ref.ImportFromEPSG(code)
        ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        return bool(other.IsSame(ref))
    mercator=not crs.IsGeographic() and same(3857)
    if not mercator:
        if not crs.IsGeographic():raise Unsupported(tr('Rotated or projected CRS'))
        if not same(4326):raise Unsupported(tr('CRS other than WGS84'))
    bands=[ds.GetRasterBand(k+1) for k in range(ds.RasterCount)]
    if any(b.DataType!=gdal.GDT_Byte for b in bands):raise Unsupported(tr('Data type other than 8-bit'))
    if any(b.GetMaskFlags() & gdal.GMF_PER_DATASET and not b.GetMaskFlags() & gdal.GMF_ALPHA
           or b.GetMaskFlags()==0 for b in bands):raise Unsupported(tr('Separate validity mask'))
    values=[b.GetNoDataValue() for b in bands[:3]]
    nd=-1
    if any(v is not None for v in values):
        if any(v is None or not 0<=v<=255 or int(v)!=v for v in values):
            raise Unsupported(tr('Special per-band NoData'))
        if len(values)==1:values*=3
        nd=sum(int(v)<<(k*8) for k,v in enumerate(values))
        if len(bands)==4:raise Unsupported(tr('NoData combined with alpha'))
    levels=[(ds.RasterXSize,ds.RasterYSize,-1)]
    for j in range(bands[0].GetOverviewCount()):
        ov=bands[0].GetOverview(j)
        if ov and all(b.GetOverviewCount()>j for b in bands):
            levels.append((ov.XSize,ov.YSize,j))
    return gt,levels,nd,mercator


def mercator_box(bb):
    """Express a tile in EPSG:3857 metres. Columns are linear. Rows are fitted at the tile
    edges and centre, which is accepted only while the error stays below 0.05 output pixel."""
    R=6378137.
    left,bottom,right,top=bb
    def y(lat):return R*math.asinh(math.tan(math.radians(lat)))
    if max(abs(top),abs(bottom))>85.05:raise Unsupported(tr('Outside the Web Mercator range'))
    a,b,mid=y(top),y(bottom),y((top+bottom)/2)
    bend=mid-(a+b)/2
    if abs(bend)>.1*(a-b)/512:raise Unsupported(tr('Web Mercator curvature at a low level'))
    return R*math.radians(left),b+bend/2,R*math.radians(right),a+bend/2



def read_window(ds,desc,bb,cached=False):
    gt,levels,nd,mercator=desc
    if mercator:bb=mercator_box(bb)
    left,bottom,right,top=bb
    sx=(right-left)/(512*gt[1])
    sy=(bottom-top)/(512*gt[5])
    width,height,_=levels[0]
    # Choose the closest reduction that does not undersample the requested grid.
    W,H,j=min((level for level in levels if level[2]<0 or
               (width/level[0]<=sx*1.001 and height/level[1]<=sy*1.001)),
              key=lambda v:v[0]*v[1])
    dx,dy=sx*W/width,sy*H/height
    rx,ry=math.ceil(3*max(1.,dx)),math.ceil(3*max(1.,dy))
    if max(rx,ry)>15:raise Unsupported(tr('Large reduction · overviews needed'))
    x0=(left-gt[0])/gt[1]*(W/width)+.5*dx-.5
    y0=(top-gt[3])/gt[5]*(H/height)+.5*dy-.5
    x,y=max(0,math.floor(x0)-rx),max(0,math.floor(y0)-ry)
    w=min(W,math.floor(x0+511*dx)+rx+1)-x
    h=min(H,math.floor(y0+511*dy)+ry+1)-y
    if min(w,h)<=0:return None
    if max(w,h)>MAX_SIDE:raise Unsupported(tr('Input window too large · overviews needed'))
    nb=ds.RasterCount
    args=(x0-x,y0-y,dx,dy,rx,ry,w,h,nb,nd)
    if cached:
        if j>=0:
            for k in range(nb):
                ov=ds.GetRasterBand(k+1).GetOverview(j)
                if not ov or (ov.XSize,ov.YSize)!=(W,H):raise Unsupported(tr('Overviews differ between bands'))
        return (x,y,w,h,W,H,j,nb),args
    if j<0:
        data=ds.ReadRaster(x,y,w,h)
    else:
        data=bytearray(nb*w*h)
        for k in range(nb):
            ov=ds.GetRasterBand(k+1).GetOverview(j)
            if not ov or (ov.XSize,ov.YSize)!=(W,H):raise Unsupported(tr('Overviews differ between bands'))
            band=ov.ReadRaster(x,y,w,h)
            check(band is not None and len(band)==w*h,tr('Overview read failed'))
            data[k*w*h:(k+1)*w*h]=band
    check(data is not None and len(data)==w*h*nb,tr('Source image read failed'))
    return np.frombuffer(data,dtype='u1'),(x0-x,y0-y,dx,dy,rx,ry,w,h,nb,nd)


class Device:
    def __init__(self,num,shared=None,count=1):
        self.api=api=driver()
        self.owned=shared is None
        self.ctx=P() if self.owned else shared
        self.lanes=Streams(api,self.ctx)
        self.uploads=Streams(api,self.ctx)
        self.module=P()
        self.pages=Pages(self,0)
        self.tiles=Tiles(self)
        self.gather,self.interleave,self.remask=P(),P(),P()
        self.weights,self.merge=P(),P()
        self.local=local()
        dev=next((item for item in devices() if item[0]==num),None)
        if dev is None:raise RuntimeError(tr('Check the CUDA device.'))
        self.name=dev[1]
        d=I()
        api.DeviceGet(ptr(d),num)
        if self.owned:api.CtxCreate_v2(ptr(self.ctx),4,d)
        else:api.CtxPushCurrent_v2(self.ctx)
        try:
            try:
                api.ModuleLoadData(ptr(self.module),(PTX+EXTRA+MASK).encode('ascii'))
                api.ModuleGetFunction(ptr(self.weights),self.module,b'weights')
                api.ModuleGetFunction(ptr(self.merge),self.module,b'composite')
                for fn,name in [(self.gather,b'gather'),(self.interleave,b'interleave'),(self.remask,b'remask')]:
                    api.ModuleGetFunction(ptr(fn),self.module,name)
                for _ in range(count):self.lanes.add(4*MAX_SIDE**2,TILE,2*512*128)
            finally:api.CtxPopCurrent_v2(ptr(P()))
        except BaseException:
            self.close()
            raise

    @contextmanager
    def current(self):
        """Make the context usable on this thread without occupying a lane."""
        self.api.CtxPushCurrent_v2(self.ctx)
        try:yield
        finally:self.api.CtxPopCurrent_v2(ptr(P()))

    def cache(self,limit,readers):
        self.pages=Pages(self,limit)
        if self.pages.limit:
            with self.current():
                for _ in range(readers):self.uploads.add_upload(LARGEST)
        return self.pages

    @contextmanager
    def tile(self):
        # Every source window is ready before the first add() leases a lane. Preserve overlay order.
        self.local.refs=[]
        try:
            with ExitStack() as stack:
                self.local.stack=stack
                try:yield
                finally:self.local.slot=self.local.stack=None
        finally:self.pages.release()

    def launch(self,fn,gx,gy,*values):
        args=(P*len(values))(*(ct.addressof(v) for v in values))
        self.api.LaunchKernel(fn,gx,gy,1,128,1,1,0,self.local.slot.stream,args,None)

    def add(self,data,params,clear,pages=None):
        """Composite one source. Either host pixels or (pinned pages, window) from the cache."""
        api=self.api
        if clear:
            self.local.slot=self.local.stack.enter_context(self.lanes.lease())
        b=self.local.slot
        if clear:api.MemsetD8Async(b.dst,0,TILE,b.stream)
        if pages:self.pages.place(*pages)
        else:
            if not clear:api.StreamSynchronize(b.stream)  # reuse the pinned source for another layer
            check(data.nbytes<=4*MAX_SIDE**2 and data.flags.c_contiguous,tr('Invalid CUDA image input'))
            ct.memmove(b.upload,data.ctypes.data,data.nbytes)
            api.MemcpyHtoDAsync_v2(b.src,b.upload,data.nbytes,b.stream)
        if params:
            x,y,dx,dy,rx,ry,w,h,nb,nd=params
            self.launch(self.weights,8,1,b.table,F(x),F(y),F(dx),F(dy),I(rx),I(ry))
        else:
            w=h=512
            nb,nd,rx,ry=4,-1,0,0
        self.launch(self.merge,4,512,b.src,b.dst,b.table,I(w),I(h),I(2*rx),I(2*ry),I(nb),I(nd))

    def result(self):
        b=self.local.slot
        self.api.MemcpyDtoHAsync_v2(b.download,b.dst,TILE,b.stream)
        self.api.StreamSynchronize(b.stream)
        output=np.empty((4,512,512),'u1')
        ct.memmove(output.ctypes.data,b.download,TILE)
        return output

    def close(self):
        if self.ctx.value:
            try:
                self.lanes.close()
                self.uploads.close()
            finally:
                if self.owned:self.api.CtxDestroy_v2(self.ctx)
                self.ctx=P()


class Raster:
    def __init__(self,c,backend=None):
        self.backend=backend
        self.settings=c
        self.streams=c.get("_lanes") or min(2,max(1,int(c.get("threads",1))))
        self.mode=c.get('rasterBackend','cpu')
        if self.mode=='cuda' and c.get('filter','bilinear')!='lanczos':
            raise ValueError(tr('CUDA required mode needs the Lanczos filter.'))
        self.ordinal=int(c.get('cudaDevice',0))
        self.gpu=None
        self.local=local()
        self.guard=Lock()
        self.fail=''
        self.cache=None
        self.direct=False
        self.reasons=Counter()
        self.counts=Counter()

    def __enter__(self):
        if self.mode not in ('auto','cuda','cpu'):raise ValueError(tr('Image processing setting error'))
        if self.mode!='cpu':
            try:
                enc=self.backend.gpu if self.backend else None
                self.gpu=Device(self.ordinal,enc.context if enc else None,self.streams)
                self.direct=bool(self.settings.get('bottomUp') or (enc and self.settings.get('directGPU',True)))
                from .tuning import reserve
                readers=self.settings.get('_readers') or min(4,max(1,int(self.settings.get('threads',1))))
                self.cache=self.gpu.cache(reserve(self.gpu,self.settings,self.backend),readers)
            except Exception as exc:
                if self.gpu:self.gpu.close()
                self.gpu=None
                self.direct=False
                self.failure(exc)
        return self

    def failure(self,exc):
        from .engine import check_stop
        check_stop()
        if self.mode=='cuda':raise RuntimeError(tr('CUDA image processing failed · ')+str(exc)) from exc
        self.fail=str(exc)[:200] or type(exc).__name__

    def __exit__(self,*_):
        self.local=local()
        if self.gpu:self.gpu.close()

    def render(self,mosaic,bb,method,direct=False):
        if self.gpu and not self.fail:
            try:
                with self.gpu.tile():return self.process(mosaic,bb,method,direct)
            except Exception as exc:self.failure(exc)
        with self.guard:self.counts['cpuTiles']+=1
        return mosaic.render(bb,method)[:,1:-1,1:-1]

    def process(self,mosaic,bb,method,direct=False):
        if not hasattr(self.local,'info'):self.local.info={}
        pad=(bb[2]-bb[0])/512
        query=(bb[0]-pad,bb[1]-pad,bb[2]+pad,bb[3]+pad)
        filtered=0
        skipped=[]
        layers=[]
        # Finish all disk reads and CPU warps first. The lane below is held for GPU work only.
        from .engine import check_stop
        for path in mosaic.hits(bb):
            check_stop()
            ds=mosaic.dataset(path)
            data=params=pages=None
            if method=='lanczos':
                try:
                    desc=self.local.info.get(path)
                    if desc is None:
                        try:desc=describe(ds)
                        except Unsupported as exc:desc=Unsupported(str(exc))
                        self.local.info[path]=desc
                    if isinstance(desc,Unsupported):raise desc
                    cached=bool(self.cache.limit)
                    item=read_window(ds,desc,bb,cached)
                    if item is None:continue
                    if cached:
                        held=self.cache.fetch(ds,path,item[0])
                        if held:pages,params=(held,item[0]),item[1]
                        else:item=read_window(ds,desc,bb)
                    if not pages:data,params=item
                    filtered+=1
                except Unsupported as exc:
                    if self.mode=='cuda':raise ValueError(path.name+' · '+str(exc)) from exc
                    skipped.append(str(exc))
            if params is None:
                data=np.ascontiguousarray(warp(ds,query,514,method=method)[:,1:-1,1:-1])
            layers.append((data,params,pages))
        n=len(layers)
        if not n:return np.zeros((4,512,512),'u1')
        for k,(data,params,pages) in enumerate(layers):self.gpu.add(data,params,k==0,pages)
        out=self.gpu.tiles.pack(None) if direct and self.direct else self.gpu.result()
        with self.guard:
            self.counts.update(cudaTiles=1,lanczosSources=filtered,gdalSources=n-filtered,
                               mosaicTiles=int(n>1),inputWindows=n)
            self.reasons.update(skipped)
        return out

    def status(self):
        if self.mode=='cpu':return ''
        if self.fail:return tr(' · imagery on CPU')
        info=tr(' · CUDA imagery {0:,} tiles',self.counts['cudaTiles'])
        if self.cache and self.cache.limit:
            info+=tr('\nVRAM cache {0:,.0f}/{1:,} MiB · {2:,} hits',self.cache.used/1048576,self.cache.limit//1048576,self.cache.stats['hits'])
        if self.direct:info+=tr(' · {0:,} direct on GPU',self.backend.direct_count)
        return info

    def stats(self):
        return dict(deviceCache=self.cache.snapshot() if self.cache else {},handoffPoolMiB=self.gpu.tiles.allocated if self.gpu else 0,requested=self.mode,device=self.gpu.name if self.gpu else '',fallback=self.fail,
                    streams=self.streams if self.gpu else 0,gdalReasons=dict(self.reasons),**{k:self.counts[k] for k in
                    ('cudaTiles','cpuTiles','lanczosSources','gdalSources','mosaicTiles','inputWindows')})

