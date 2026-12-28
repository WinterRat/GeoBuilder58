# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded two-stage pipeline. Only the coordinator commits shared DEM edges."""
from .i18n import tr
from collections import deque
import hashlib,uuid
from itertools import count
from concurrent.futures import ThreadPoolExecutor,wait
from copy import copy
from threading import local,Lock
from time import perf_counter

from .cpu import bind,detect,selection,spread
from .engine import np,gdal,rect,render_pair,clip,tile_path,write_png
from .validity import Coverage,FLAT
from .planning import write_bc3
from . import codec
from .resident import Ticket


from .engine import stop_event,set_stop,check_stop

class Pipeline:
    def __init__(self,c,dem,image,bounds,root,digest,backend=None,raster=None):
        from threading import Event
        self.abort=Event()
        self.parent_stop=stop_event()
        self.observer=None
        self.world=c.get("worldB",False)
        self.raster=raster
        self.backend=backend
        self.threads=int(c.get('threads',1))
        self.cores=int(c.get('cores',self.threads))
        pools=c.get('_pools')
        # The automatic mode leaves placement to the operating system, which also moves
        # work between P and E cores. Manual mode keeps the selected cores.
        self.cpus=tuple(c.get('_cpus',())) if pools else selection(detect(),self.cores,self.threads)
        from .cpu import classes
        self.fast,self.slow=classes(self.cpus)
        self.budget=int(c.get('_budget',self.threads))
        self.active=0
        self.inner_busy=0
        self.gdal_max=1
        self.serial=count(c.get('_first',0))
        self.coverage=Coverage()
        self.method=c.get('filter','bilinear')
        self.policy=codec.policy(c if 'ilo' in c else {})
        self.legacy='compression' not in c
        self.engine=c.get('ueRoot','')
        self.bottom=bool(c.get('bottomUp'))
        self.dem,self.image,self.bounds=dem,image,bounds
        self.root,self.digest=root,digest
        self.work=local()
        self.ready=deque()
        self.pending=deque()
        self.depth=2*self.threads
        self.png_level=None if self.policy['ddsOnly'] else 1 if c.get('fastPNG') else 6
        self.timing_lock=Lock()
        self.seconds={'write':0.,'prepare':0.,'png':0.,'dds':0.,'hash':0.,'terrain':0.}
        requested=int(c.get('pngThreads',0))
        if requested<0:raise ValueError(tr('PNG worker thread setting error'))
        self.batch=backend.batch if backend and backend.gpu else 1
        if pools:
            self.png_threads=pools['png'] if self.png_level is not None else 0
            self.gpu_threads=backend.streams if backend and backend.gpu else 0
            self.writers=pools['writers']
            self.tilers=self.threads
            self.depth=c['_depth']
        else:
            # The chosen count is the number of tile workers, which carry the CPU load.
            # GPU, file and PNG threads are added on top: taking them out of the count left
            # only two or three of twelve threads reading. A single thread stays sequential.
            solo=self.threads==1
            self.png_threads=0 if solo or self.png_level is None else min(self.threads-1,requested or self.threads//2)
            self.gpu_threads=backend.streams if backend and backend.gpu and not solo else 0
            self.writers=min(8,self.threads//2) if self.gpu_threads and self.threads>=4 else 0
            self.tilers=self.threads
            self.depth=3*self.threads
        self.depth=max(self.depth,2*self.batch)
        self.land=None
        if self.bottom and c.get('_concurrentLand'):
            land_threads=max(1,self.threads//3)
            self.tilers=max(1,self.threads-land_threads)
            self.land=ThreadPoolExecutor(max_workers=land_threads,thread_name_prefix='Geo58DEM')
            self.seconds['terrainRead']=0.
        self.group=[]
        self.peak=0
        self.made=set()
        self.writer=(ThreadPoolExecutor(max_workers=self.writers,thread_name_prefix='Geo58Write')
                     if self.writers else None)
        self.pool=ThreadPoolExecutor(max_workers=self.tilers,thread_name_prefix='Geo58Tile')
        self.png_pool=(ThreadPoolExecutor(max_workers=self.png_threads,thread_name_prefix='Geo58PNG')
                       if self.png_threads else self.pool)

        self.encoder=(ThreadPoolExecutor(max_workers=self.gpu_threads,thread_name_prefix='Geo58BC7')
                      if self.gpu_threads else self.pool)

    def metrics(self):
        return dict(gdalMax=self.gdal_max,performanceCPUs=len(self.fast),efficientCPUs=len(self.slow),
                    batchLimit=self.batch,queueLimit=self.depth,peakQueued=self.peak,
                    tileThreads=self.tilers,writeThreads=self.writers,
                    encoderThreads=self.gpu_threads,pngThreads=self.png_threads,
                    skippedDemWarps=self.coverage.skipped['dem'],skippedImageWarps=self.coverage.skipped['image'])

    def __enter__(self):return self
    def __exit__(self,kind,*_):
        pools=list(dict.fromkeys(p for p in (self.pool,self.png_pool,self.encoder,self.writer,self.land) if p))
        if kind is not None:
            # Signal private workers on errors too, without marking a Qt task as cancelled.
            self.abort.set()
        for p in pools:p.shutdown(wait=False,cancel_futures=True)
        for p in pools:p.shutdown(wait=True)
        self.group.clear()
        self.pending.clear()
        self.ready.clear()

    def is_set(self):
        return self.abort.is_set() or bool(self.parent_stop and self.parent_stop.is_set())

    def _init_thread(self):
        set_stop(self)
        check_stop()
        if hasattr(self.work,'dem'):return
        try:
            from threading import current_thread
            io=current_thread().name.startswith(('Geo58Write','Geo58PNG'))
            if self.slow and io:bind(self.slow)
            elif self.fast and current_thread().name.startswith('Geo58BC7'):bind(self.fast)
            elif self.fast and self.threads<=len(self.fast):bind(self.fast)
            elif self.cpus:bind(self.cpus)
            else:spread(next(self.serial))
        except OSError as exc:
            raise RuntimeError(tr('Could not assign cores to the tile threads. {0}',exc)) from exc
        # Start with one decoder per reader. Adjust each warp independently.
        gdal.SetThreadLocalConfigOption('GDAL_NUM_THREADS','1')
        gdal.SetThreadLocalConfigOption('VRT_NUM_THREADS','1')
        self.work.dem=copy(self.dem)
        self.work.image=copy(self.image)
        self.work.dem.opened={}
        self.work.image.opened={}

    def _timed(self,name,func,*args):
        start=perf_counter()
        result=func(*args)
        with self.timing_lock:
            self.seconds[name]+=perf_counter()-start
        return result

    def photo_only(self,job):
        self._init_thread()
        z,x,y=job[:3]
        bb=rect(z,x,y)
        direct=self.raster.direct and (self.bottom or (self.backend.gpu is not None and codec.at(self.policy,z,x,y)=='BC7'))
        im=self.raster.render(self.work.image,bb,self.method,direct)
        if not isinstance(im,Ticket):clip(im,self.bounds,bb)
        return im

    def _prepare(self,job):
        self._init_thread()
        with self.timing_lock:
            self.active+=1
            # At low occupancy let GDAL split a large warp. Limit nesting under load.
            inner=max(1,min(4,self.budget//self.active,self.budget-self.inner_busy))
            self.inner_busy+=inner
            self.gdal_max=max(self.gdal_max,inner)
        try:
            gdal.SetThreadLocalConfigOption('GDAL_NUM_THREADS',str(inner))
            return self._read(job)
        finally:
            with self.timing_lock:
                self.active-=1
                self.inner_busy-=inner
            gdal.SetThreadLocalConfigOption('GDAL_NUM_THREADS','1')

    def _read(self,job):
        self._init_thread()
        z,x,y,terrain,photo=job
        if self.world:
            from .world import tile
            return tile(self.work,job)
        bb=rect(z,x,y)
        a,i=self.work.dem,self.work.image
        # The bilinear image of a terrain tile only supplies its coverage mask unless it is also
        # the final picture. Skip that warp, and DEM warps for image-only tiles, when the source
        # metadata already proves full coverage.
        discard=not photo or self.method!='bilinear' or bool(self.raster and self.raster.mode!='cpu')
        if terrain and discard and self.coverage.opaque(i,bb):
            dem=a.render(bb)
            clip(dem,self.bounds,bb,True)
            im=None
            has_image=self._touches(bb)
        elif not terrain and self.bottom and self.raster and getattr(self,'shared_levels',None) and z in self.shared_levels:
            # Same-level mask will be supplied by the seam coordinator.
            dem,im,has_image=FLAT,None,False
        elif not terrain and self.coverage.heights(a,bb):
            dem,im,has_image=FLAT,None,False
        elif terrain:
            dem,im=render_pair(a,i,self.bounds,bb)
            has_image=bool(im[3].any())
        else:
            dem=a.render(bb)
            im=None
            has_image=False
        if photo and self.raster and self.raster.mode!='cpu':
            im=self.photo_only(job)
        elif photo and (not terrain or self.method!='bilinear'):
            im=i.render(bb,self.method)[:,1:-1,1:-1]
            clip(im,self.bounds,bb)
        if photo and self.raster and self.raster.mode=='cpu':
            with self.raster.guard:self.raster.counts['cpuTiles']+=1
        return dem,im if photo else None,has_image

    def _touches(self,bb):
        """Is any image pixel centre inside the export bounds?"""
        b=self.bounds
        if bb[0]>=b[0] and bb[1]>=b[1] and bb[2]<=b[2] and bb[3]<=b[3]:return True
        probe=np.full((4,512,512),255,'u1')
        clip(probe,b,bb)
        return bool(probe[3].any())

    def _terrain(self,job,dem,good):
        self._init_thread()
        out={}
        for kind,ext,data in [('terrain','f32',dem.tobytes()),('valid','u8',good.astype('u1').tobytes())]:
            path=tile_path(self.root,kind,*job[:3],ext)
            if path.write_bytes(data)!=len(data):raise OSError(tr('Terrain write length error'))
            out[f'{kind}/{job[0]}/{job[1]}/{job[2]}.{ext}']=hashlib.sha256(data).hexdigest()
        return out

    def _png(self,job,im):
        self._init_thread()
        if isinstance(im,Ticket):
            try:rgba=im.host()
            finally:im.release()
            im=rgba.transpose(2,0,1)
        z,x,y=job[:3]
        png=tile_path(self.root,'imagery',z,x,y,'png')
        # Compress and hash in RAM. Write once, then verify disk bytes in the final audit.
        tmp='/vsimem/geo58_'+uuid.uuid4().hex+'.png'
        try:
            write_png(tmp,im,self.png_level)
            data=gdal.VSIGetMemFileBuffer_unsafe(tmp)
            try:
                h=hashlib.sha256(data).hexdigest()
                if png.write_bytes(data)!=len(data):raise OSError(tr('PNG write length error'))
            finally:del data
        finally:
            if gdal.VSIStatL(tmp) is not None:gdal.Unlink(tmp)
        return {png.relative_to(self.root).as_posix():h}

    def _dds(self,job,im,fmt):
        self._init_thread()
        z,x,y=job[:3]
        dds=tile_path(self.root,codec.DIRS[fmt],z,x,y,'dds')
        if self.legacy:self._timed('dds',write_bc3,dds,im)
        else:self._timed('dds',codec.encode,dds,im,fmt,self.policy['quality'],self.engine,self.backend)
        return {dds.relative_to(self.root).as_posix():self._timed('hash',self.digest,dds)}

    def result(self,future,poll,stage='READ'):
        check_stop()
        if not future.done():
            start=perf_counter()
            while not wait((future,),timeout=.05).done:poll()
            if self.observer:self.observer.blocked(stage,perf_counter()-start)
        return future.result()

    def batches(self,source,poll,lookup=None):
        source=iter(source)
        def fill():
            while len(self.pending)<self.depth:
                check_stop()
                job=next(source,None)
                if job is None:break
                saved=lookup(job) if lookup else None
                task={'cached':saved} if saved else self.pool.submit(self._timed,'prepare',self._prepare,job)
                self.pending.append((job,task))
        fill()
        while self.pending:
            job,f=self.pending.popleft()
            yield job,f if isinstance(f,dict) else self.result(f,poll)
            fill()

    def _encode_batch(self,items):
        self._init_thread()
        images=[im if isinstance(im,Ticket) else im.transpose(1,2,0) for job,im in items]
        try:data=self.backend.compress_batch(images,self.policy['quality'])
        finally:
            for im in images:
                if isinstance(im,Ticket):im.release()
        if len(items)!=len(data):raise RuntimeError(tr('BC7 batch count mismatch'))
        if self.writer:return data
        return [self._store(job,payload) for (job,_),payload in zip(items,data)]

    def _write_after(self,job,task,idx):
        self._init_thread()
        return self._timed('write',self._store,job,task.result()[idx])

    def _store(self,job,payload):
        path=tile_path(self.root,codec.DIRS['BC7'],*job[:3],'dds')
        if len(payload)!=262292 or path.write_bytes(payload)!=len(payload):
            raise OSError(tr('BC7 DDS write length error'))
        return {f"{codec.DIRS['BC7']}/{job[0]}/{job[1]}/{job[2]}.dds":hashlib.sha256(payload).hexdigest()}

    def dispatch(self):
        if not self.group:return
        items=[(job,im) for job,im,tasks in self.group]
        task=self.encoder.submit(self._timed,'dds',self._encode_batch,items)
        for idx,(job,_,tasks) in enumerate(self.group):
            tasks[-1]=((self.writer.submit(self._write_after,job,task,idx),None)
                       if self.writer else (task,idx))
        self.group.clear()

    def directory(self,kind,job):
        # Concurrent creation of the same directory can fail on Windows.
        key=kind,job[0],job[1]
        if key not in self.made:
            (self.root/kind/str(job[0])/str(job[1])).mkdir(parents=True,exist_ok=True)
            self.made.add(key)

    def enqueue(self,job,im,hashes,ground=None):
        check_stop()
        tasks=[]
        if ground:
            self.directory('terrain',job)
            self.directory('valid',job)
            tasks.append(((self.writer or self.pool).submit(self._timed,'terrain',self._terrain,job,*ground),None))
        if im is not None:
            if isinstance(im,Ticket) and (not self.backend.gpu or codec.at(self.policy,*job[:3])!='BC7'):
                ticket=im
                im=ticket.host().transpose(2,0,1)
                ticket.release()
            if self.png_level is not None:
                png=im.share() if isinstance(im,Ticket) else im
                self.directory("imagery",job)
                tasks.append((self.png_pool.submit(self._timed,'png',self._png,job,png),None))
            fmt=codec.at(self.policy,*job[:3])
            if fmt!='None':self.directory(codec.DIRS[fmt],job)
            if fmt=='BC7' and self.backend and (self.backend.gpu or isinstance(im,Ticket)):
                tasks.append((None,None))
                # Keep device batches homogeneous so CPU fallback tiles never force GPU staging.
                if self.group and isinstance(im,Ticket)!=isinstance(self.group[0][1],Ticket):self.dispatch()
                self.group.append((job,im,tasks))
                if len(self.group)>=self.batch:self.dispatch()
            elif fmt!='None':tasks.append((self.pool.submit(self._dds,job,im,fmt),None))
        self.ready.append((job,hashes,tasks))
        self.peak=max(self.peak,len(self.ready))

    def collect(self,poll,flush=False):
        if flush:self.dispatch()
        while self.ready:
            job,hashes,tasks=self.ready[0]
            if not flush and len(self.ready)<self.depth:
                if not all(f is not None and f.done() for f,_ in tasks):break
            if any(f is None for f,_ in tasks):self.dispatch()
            self.ready.popleft()
            for f,index in tasks:
                result=self.result(f,poll,'ENC/IO')
                hashes.update(result if index is None else result[index])
            yield job,hashes

