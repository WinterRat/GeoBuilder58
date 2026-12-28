# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Overviews for images that have none, stored beside the output and reused by later builds.

Source files and folders are never changed. Each image gets one folder with a GeoTIFF per
reduction and a small VRT that joins them to the untouched original. The mosaic then opens the
VRT, so full resolution pixels still come from the source.

GDAL builds overviews with one decoding thread. Here every worker decodes and averages its own
part, using the same GDAL averaging, so NoData handling and pixel weights match gdaladdo.
"""
from .i18n import tr
from collections import deque
from concurrent.futures import ThreadPoolExecutor,wait
from .engine import set_stop,stop_event,check_stop,abortable
from pathlib import Path
from threading import get_ident
from xml.etree import ElementTree
import hashlib,json,math,os,re,shutil,time,uuid
from .engine import np,gdal,osr,check,intersection,native
from .cpu import bind

FOLDER='Geo58_overviews'
VERSION=1
BLOCK=512
MARGIN=12       # texels around the output area, enough for Lanczos at the largest leftover reduction
LARGEST=4.      # a level may shrink its source by this much before low levels leave the GPU
SMALL=2048      # smaller images are cheap to read in full
NARROW=1024     # rows this short are cheap to decode more than once


def depth(step,size,coarsest,level):
    """Number of halvings the lowest output level needs, or 0 when the source is good enough."""
    ratio=180/(1<<level)/512/step
    if max(size)<=SMALL or ratio/coarsest<=LARGEST:return 0
    return min(math.floor(math.log2(ratio)+1e-9),math.ceil(math.log2(max(size))))


def pyramid(size,window,n):
    """Size and required texels of each reduction, finest first.

    Every reduction is averaged from the one before it, so its area must cover the coarser one."""
    dims=[(-(-size[0]//(1<<k)),-(-size[1]//(1<<k))) for k in range(n+1)]
    areas=[]
    below=None
    for k in range(n,0,-1):
        w,h=dims[k]
        fx,fy=w/size[0],h/size[1]
        box=[window[0]*fx-MARGIN,window[1]*fy-MARGIN,window[2]*fx+MARGIN,window[3]*fy+MARGIN]
        if below:
            rx,ry=w/dims[k+1][0],h/dims[k+1][1]
            box=[min(box[0],below[0]*rx-2),min(box[1],below[1]*ry-2),max(box[2],below[2]*rx+2),max(box[3],below[3]*ry+2)]
        below=(max(0,math.floor(box[0])),max(0,math.floor(box[1])),min(w,math.ceil(box[2])),min(h,math.ceil(box[3])))
        areas.append(below)
    areas.reverse()
    x0,y0,x1,y1=areas[0]
    if 2*(x1-x0)*(y1-y0)>dims[1][0]*dims[1][1]:
        # Mostly covered. A complete pyramid also serves later builds with another area.
        areas=[(0,0,w,h) for w,h in dims[1:]]
    return list(zip(dims[1:],areas))


def volume(levels,bands):
    return sum((x1-x0)*(y1-y0) for _,(x0,y0,x1,y1) in levels)*bands


def estimate(info,level,bounds):
    """Count and size of missing pyramids for the summary. Sizes are before compression."""
    count=total=0
    for step,size,coarsest,bands,box in info:
        area=intersection(box,bounds)
        n=depth(step,size,coarsest,level) if area else 0
        if not n:continue
        fx,fy=size[0]/(box[2]-box[0]),size[1]/(box[3]-box[1])
        window=((area[0]-box[0])*fx,(box[3]-area[3])*fy,(area[2]-box[0])*fx,(box[3]-area[1])*fy)
        count+=1
        total+=volume(pyramid(size,window,n),bands)
    return count,total


def footprint(ds,bounds):
    """Source pixels covered by the output area."""
    crs=ds.GetSpatialRef().Clone()
    ref=osr.SpatialReference()
    ref.ImportFromEPSG(4326)
    for r in (crs,ref):r.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    w,s,e,n=bounds
    edge=[p for k in range(65) for t in [k/64] for p in
          ((w+t*(e-w),s),(w+t*(e-w),n),(w,s+t*(n-s)),(e,s+t*(n-s)))]
    inverse=gdal.InvGeoTransform(ds.GetGeoTransform())
    size=ds.RasterXSize,ds.RasterYSize
    try:pts=[gdal.ApplyGeoTransform(inverse,*p[:2]) for p in osr.CoordinateTransformation(ref,crs).TransformPoints(edge)]
    except RuntimeError:return (0,0,*size)
    if not all(math.isfinite(v) for p in pts for v in p):return (0,0,*size)
    xs,ys=zip(*pts)
    return max(0,min(xs)),max(0,min(ys)),min(size[0],max(xs)),min(size[1],max(ys))


def supported(ds):
    """Alpha and NoData travel with the bands. A separate mask file would need its own overviews."""
    flags=[ds.GetRasterBand(k+1).GetMaskFlags() for k in range(ds.RasterCount)]
    return not any(f&gdal.GMF_PER_DATASET and not f&gdal.GMF_ALPHA for f in flags)


def signature(path,ds,levels):
    files=[]
    for name in sorted(set(ds.GetFileList() or [str(path)])):
        s=os.stat(name)
        files.append([str(Path(name).resolve()),s.st_size,s.st_mtime_ns])
    text=json.dumps([VERSION,str(path),files,levels])
    stem=re.sub(r'[^\w-]+','_',path.stem)[:40]
    return stem+'_'+hashlib.sha256(text.encode()).hexdigest()[:16]


def usable(vrt,levels):
    try:
        ds=gdal.Open(str(vrt))
        band=ds.GetRasterBand(ds.RasterCount)
        if band.GetOverviewCount()!=len(levels):return False
        for k,((w,h),(x0,y0,_,_)) in enumerate(levels):
            ov=band.GetOverview(k)
            if (ov.XSize,ov.YSize)!=(w,h) or ov.ReadRaster(x0,y0,1,1) is None:return False
        return True
    except (RuntimeError,AttributeError):return False


class Reader:
    """Averages one part of a level. Each worker thread owns its dataset handle."""
    def __init__(self,path,size,cpus):
        self.path,self.size,self.cpus=str(path),size,cpus
        self.handles={}

    def open(self):
        key=get_ident()
        ds=self.handles.get(key)
        if ds is None:
            bind(self.cpus)
            gdal.SetThreadLocalConfigOption('GDAL_NUM_THREADS','1')
            gdal.SetThreadLocalConfigOption('VRT_NUM_THREADS','1')
            ds=self.handles[key]=gdal.Open(self.path,gdal.GA_ReadOnly)
        return ds

    def part(self,box,area):
        """Return whole blocks. Texels outside the required area stay empty."""
        check_stop()
        ds=self.open()
        nb=ds.RasterCount
        W,H=ds.RasterXSize,ds.RasterYSize
        w,h=self.size
        rx,ry=W/w,H/h
        x0,y0,x1,y1=max(box[0],area[0]),max(box[1],area[1]),min(box[2],area[2]),min(box[3],area[3])
        # GDAL clips a window to whole pixels. When a texel does not cover exactly two pixels,
        # one spare texel keeps the weights right at the joins.
        u,v=int(W!=2*w),int(H!=2*h)
        a0,b0,a1,b1=max(0,x0-u),max(0,y0-v),min(w,x1+u),min(h,y1+v)
        left,top=a0*rx,b0*ry
        window=(left,top,min(W,a1*rx)-left,min(H,b1*ry)-top)
        data=ds.ReadAsArray(*window,buf_xsize=a1-a0,buf_ysize=b1-b0,resample_alg=gdal.GRIORA_Average,**abortable())
        check(data is not None,tr('Source image read failed'))
        data=data.reshape(nb,b1-b0,a1-a0)[:,y0-b0:y1-b0,x0-a0:x1-a0]
        if nb==4:
            # Averaging would turn a hard image border half transparent and open seams in the mosaic.
            i,j=math.floor(left),math.floor(top)
            alpha=ds.GetRasterBand(4).ReadAsArray(i,j,min(W,math.ceil(a1*rx))-i,min(H,math.ceil(b1*ry))-j)
            if ((alpha==0)|(alpha==255)).all():data[3]=np.where(data[3]>0,255,0)
        out=np.empty((nb,box[3]-box[1],box[2]-box[0]),'u1')
        for k in range(nb):
            nodata=ds.GetRasterBand(k+1).GetNoDataValue()
            out[k]=0 if nodata is None else int(min(255,max(0,nodata)))
        blank=out[:,:1,:1].copy()
        out[:,y0-box[1]:y1-box[1],x0-box[0]:x1-box[0]]=data
        return None if (out==blank).all() else out


def options(threads):
    listed=gdal.GetDriverByName('GTiff').GetMetadataItem('DMD_CREATIONOPTIONLIST') or ''
    method=['COMPRESS=ZSTD','ZSTD_LEVEL=1'] if 'ZSTD' in listed else ['COMPRESS=DEFLATE','ZLEVEL=1']
    # Overview bands are read one at a time, so they are stored one at a time.
    return ['TILED=YES',f'BLOCKXSIZE={BLOCK}',f'BLOCKYSIZE={BLOCK}','INTERLEAVE=BAND','PREDICTOR=2',
            'BIGTIFF=IF_SAFER','SPARSE_OK=TRUE',f'NUM_THREADS={threads}',*method]


def shrink(src,path,target,size,area,threads,cpus,tick,limit):
    """Write one level. Workers read, the calling thread writes, GDAL threads compress."""
    nb=src.RasterCount
    (bw,bh),width=native(src)
    x0,y0,x1,y1=area
    left,top=x0//BLOCK*BLOCK,y0//BLOCK*BLOCK
    exact=(src.RasterXSize,src.RasterYSize)==(2*size[0],2*size[1]) and src.GetDriver().ShortName!='VRT'
    # Blocks cut by the edge of a part are decoded twice, so parts are larger when edges cut blocks.
    wide=high=(2 if exact else 4)*BLOCK
    if bw>=width>NARROW and bh<=BLOCK:
        # Strips hold full rows. Splitting a row would decode it once per part.
        wide,high=-(-(x1-left)//BLOCK)*BLOCK,BLOCK
    each=4*wide*high*nb
    threads=max(1,min(threads,int(limit//(2*each))))
    gdal.ErrorReset()
    out=gdal.GetDriverByName('GTiff').Create(str(target),*size,nb,gdal.GDT_Byte,options=options(threads))
    check(out is not None,tr('Overview creation failed'))
    for k in range(nb):
        a,b=src.GetRasterBand(k+1),out.GetRasterBand(k+1)
        if a.GetNoDataValue() is not None:b.SetNoDataValue(a.GetNoDataValue())
        if nb==4 and k==3:b.SetColorInterpretation(gdal.GCI_AlphaBand)
    b=None
    reader=Reader(path,size,cpus)
    waiting=deque()
    def finish():
        box,task=waiting.popleft()
        while not wait((task,),timeout=.05).done:check_stop()
        check_stop()
        data=task.result()
        if data is not None:
            failed=out.WriteRaster(box[0],box[1],box[2]-box[0],box[3]-box[1],data.tobytes())
            check(not failed,tr('Overview creation failed')+' · '+gdal.GetLastErrorMsg())
        tick((min(x1,box[2])-max(x0,box[0]))*(min(y1,box[3])-max(y0,box[1]))*nb)
    try:
        with ThreadPoolExecutor(threads,thread_name_prefix='Geo58Overview',initializer=set_stop,initargs=(stop_event(),)) as pool:
            try:
                for y in range(top,y1,high):
                    for x in range(left,x1,wide):
                        box=(x,y,min(size[0],x+wide),min(size[1],y+high))
                        waiting.append((box,pool.submit(reader.part,box,area)))
                        if len(waiting)>=2*threads:finish()
                while waiting:finish()
            except BaseException:
                pool.shutdown(wait=True,cancel_futures=True)
                raise
        out.FlushCache()
    finally:
        # An error keeps this frame alive. Windows cannot remove or rename files that are still open.
        reader.handles.clear()
        src=a=b=out=None
    # QGIS may use GDAL without Python exceptions. A full disk shows up here.
    check(gdal.GetLastErrorType()<gdal.CE_Failure,tr('Overview creation failed')+' · '+gdal.GetLastErrorMsg())


def join(ds,vrt,levels):
    """VRT of the untouched source with explicit links to the reduced files."""
    copy=gdal.Translate(str(vrt),ds,format='VRT')
    check(copy is not None,tr('Overview creation failed'))
    copy=None
    tree=ElementTree.parse(vrt)
    for band in tree.getroot().findall('VRTRasterBand'):
        for old in band.findall('Overview'):band.remove(old)
        for k in range(len(levels)):
            item=ElementTree.SubElement(band,'Overview')
            ElementTree.SubElement(item,'SourceFilename',relativeToVRT='1').text=f'{k+1}.tif'
            ElementTree.SubElement(item,'SourceBand').text=band.get('band')
    for old in tree.getroot().findall('OverviewList'):tree.getroot().remove(old)
    tree.write(vrt,encoding='utf-8')


def publish(part,final):
    # Virus scanners can hold a new file for a moment on Windows.
    for wait in range(20):
        try:
            if final.exists():shutil.rmtree(final)
            os.replace(part,final)
            return
        except OSError:
            if wait==19:raise
            time.sleep(.25)


def prepare(images,level,bounds,out,threads,cpus,reserve,progress):
    """Build or reuse pyramids and attach them to the mosaic. Returns figures for the manifest."""
    began=time.monotonic()
    folder=Path(out)/FOLDER
    tasks=[]
    reused=0
    skipped=set()
    for path,(step,size,coarsest,bands,box) in zip(images.paths,images.pyramids):
        if not intersection(box,bounds) or not depth(step,size,coarsest,level):continue
        ds=gdal.Open(str(path),gdal.GA_ReadOnly)
        if not supported(ds):
            skipped.add(path)
            continue
        levels=pyramid(size,footprint(ds,bounds),depth(step,size,coarsest,level))
        target=folder/signature(path,ds,levels)
        ds=None
        if usable(target/'source.vrt',levels):
            images.proxy[path]=target/'source.vrt'
            reused+=1
        else:tasks.append((path,target,levels,volume(levels,bands)))
    total=sum(t[3] for t in tasks)
    if tasks:
        folder.mkdir(parents=True,exist_ok=True)
        check(shutil.disk_usage(folder).free>total+reserve,
              tr('Not enough free space for overviews and tiles. Free up {0:,.1f} GiB, or turn off automatic overviews.',
                 (total+reserve-shutil.disk_usage(folder).free)/2**30+.1))
    done=0
    shown=0.
    for n,(path,target,levels,_) in enumerate(tasks):
        def tick(size=0):
            nonlocal done,shown
            done+=size
            now=time.monotonic()
            if size and now-shown<.1:return
            shown=now
            progress(min(1.,done/max(1,total)),tr('Building overviews  {0} / {1} · {2}',n+1,len(tasks),path.name))
        tick()
        for old in folder.glob(target.name+'.*.part'):
            # Left behind by a crash or power loss.
            if time.time()-old.stat().st_mtime>86400:shutil.rmtree(old,ignore_errors=True)
        part=folder/f'{target.name}.{uuid.uuid4().hex[:6]}.part'
        part.mkdir()
        try:
            try:
                previous=path
                for k,(size,area) in enumerate(levels):
                    src=gdal.Open(str(previous),gdal.GA_ReadOnly)
                    shrink(src,previous,part/f'{k+1}.tif',size,area,threads,cpus,tick,gdal.GetCacheMax())
                    src=None
                    previous=part/f'{k+1}.tif'
                ds=gdal.Open(str(path),gdal.GA_ReadOnly)
                join(ds,part/'source.vrt',levels)
                ds=None
            except (RuntimeError,OSError) as exc:
                raise ValueError(tr('Overview creation failed')+f' · {path.name} · {exc}') from exc
            publish(part,target)
            check(usable(target/'source.vrt',levels),tr('Overview creation failed')+' · '+path.name)
        finally:
            src=ds=None
            if part.exists():shutil.rmtree(part,ignore_errors=True)
        images.proxy[path]=target/'source.vrt'
    used=[p.parent for p in images.proxy.values()]
    if not skipped:images.tips.discard('overview')
    return dict(built=len(tasks),reused=reused,skipped=len(skipped),seconds=round(time.monotonic()-began,3),
                bytes=sum(f.stat().st_size for d in used for f in d.iterdir()))
