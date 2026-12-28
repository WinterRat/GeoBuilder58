# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded read-ahead over shared memory or binary pipes. Children never write terrain files.
The coordinator owns the row-order seam, validity, journal and CUDA contexts.
"""
from collections import deque,Counter
from contextlib import ExitStack
import mmap,sys,uuid
import queue,time
from .shards import WAIT
from .engine import np,check_stop
from .performance import share
from .memory import MIB,physical

DEM_BYTES=257*257*4

def stream(pipe,source,lookup,poll,c,n,cache,info,pool):
    ram=physical()
    depth=max(n,min(64,pipe.depth,ram[1]//32 if ram else 16))
    # Each job keeps its slot until it has been consumed in row order.
    # A GPU job only transfers the DEM. CPU bilinear may also return RGBA.
    stride=DEM_BYTES+(0 if pipe.raster.mode!='cpu' else 4*512*512)
    with ExitStack() as stack:
        shared=spec=None
        if sys.platform=='win32':
            tag='Geo58_'+uuid.uuid4().hex
            try:
                shared=stack.enter_context(mmap.mmap(-1,stride*depth,tagname=tag))
                spec=(tag,stride,depth)
            except (OSError,MemoryError):pass
        info.update(prefetchLimit=depth,sharedMiB=round(stride*depth/MIB,2) if spec else 0)
        try:
            yield from ordered(pool,pipe,iter(source),lookup,poll,c,n,cache,info,shared,spec,depth)
        finally:pool.close()

def ordered(pool,pipe,source,lookup,poll,c,n,cache,info,shared,spec,depth):
    gpu=pipe.raster.mode!='cpu'
    configs=share(c,n,pipe.cpus,cache.limit/MIB,logical=pipe.threads)
    # Reserve half of the cache budget for the main process and its image reads.
    sizes=Counter()
    info.update(requested=n,used=0,replayed=0,reason=pool.reason)
    ready={}
    def receive():
        check_stop()
        try:w,msg=pool.inbox.get(timeout=.05)
        except queue.Empty:
            poll()
            if time.monotonic()-pool.began>WAIT:
                for w in pool.active():
                    if not w.ready:w.process.kill()
            return
        if msg is None:
            w.alive=False
            if not w.finished:
                info['reason']=w.why or w.tail() or 'DEM worker exited'
            return
        if 'error' in msg:raise ValueError(msg['error'])
        if 'ready' in msg:
            from .engine import gdal
            if msg['ready']!=gdal.VersionInfo():
                w.why='GDAL version mismatch'
                w.process.kill()
                return
            cfg=configs[pool.workers.index(w)]
            budget=cfg['threads']
            cfg.update(_budget=budget,threads=max(1,(budget+1)//2) if gpu else budget)
            cfg['_cacheCap']=max(1,cache.limit//n)
            w.send(config=cfg,ring=spec,terrainPool=True,separateImage=gpu,bounds=pipe.bounds,
                   mosaics=[pipe.dem.state(),pipe.image.state()])
            w.ready=True
        elif 'slot' in msg:
            ready[msg['slot']]=msg
            sizes[pool.workers.index(w)]+=1
        elif 'terrainStats' in msg:
            w.finished=True
            info['gdalMax']=max(info.get('gdalMax',1),msg['terrainStats']['gdalMax'])
            info['workerSeconds']=round(info.get('workerSeconds',0)+msg['seconds'],4)
    while any(not w.ready for w in pool.active()):receive()
    ahead=deque()
    serial=0
    prime=hasattr(pipe,"shared_levels")
    while True:
        while len(ahead)<depth:
            check_stop()
            job=next(source,None)
            if job is None:break
            saved=lookup(job) if lookup else None
            live=pool.active()
            w=None
            photo=None
            if not saved and live:
                w=live[serial%len(live)]
                w.send(jobs=[(serial,*job)])
                if job[4] and gpu:
                    photo=pipe.pool.submit(pipe._timed,'prepare',pipe.photo_only,job)
            ahead.append((serial,job,saved,w,photo))
            serial+=1
        if prime:
            prime=False
            yield None  # Allow independent pyramid leaves to advance while DEM jobs run.
        if not ahead:break
        idx,job,saved,w,photo=ahead.popleft()
        if saved:
            yield job,{'cached':saved}
            continue
        if w and w.alive and idx not in ready:
            start=time.perf_counter()
            while w.alive and idx not in ready:receive()
            if pipe.observer:pipe.observer.blocked('DEM',time.perf_counter()-start)
        msg=ready.pop(idx,None)
        if msg is None:
            info['replayed']+=1
            # Reuse any GPU ticket already in flight.
            task=pipe.pool.submit(pipe._prepare,(*job[:4],False) if photo else job)
            dem,im,covered=pipe.result(task,poll)
        else:
            raw=shared if spec else msg['raw']
            offset=(idx%depth)*spec[1] if spec else 0
            dem=np.frombuffer(raw,'<f4',257*257,offset=offset).reshape(257,257).copy()
            im=None
            if msg['image']:
                im=np.frombuffer(raw,'u1',4*512*512,offset+DEM_BYTES).reshape(4,512,512).copy()
            covered=msg['covered']
            if job[4] and not gpu:pipe.raster.counts['cpuTiles']+=1
        if photo:im=pipe.result(photo,poll,'IMG')
        yield job,(dem,im,covered)
    for w in pool.active():w.send(end=1)
    while pool.active():receive()
    info.update(used=len(sizes),perProcess=dict(sizes),prepared=sum(sizes.values()))

