# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Short per-build calibration. Only select among actual measured configurations."""
from .i18n import tr
import time,statistics
from concurrent.futures import ThreadPoolExecutor
from .cuda_bc7 import Encoder,driver,ptr,Z,batch_size
from .engine import np,check
from .memory import physical

def reserve(dev,c,backend):
    target=int(c.get('vramMiB',0))
    if target==0:return 0
    free,total=Z(),Z()
    with dev.lanes.lease():
        dev.api.MemGetInfo_v2(ptr(free),ptr(total))
    # Reserve space for outstanding jobs and a driver/display margin. Never prefill the cache.
    mib=free.value//1048576
    share=c.get('_share',1)     # processes using this device
    depth=c.get('_depth') or 2*max(int(c.get('threads',1)),backend.batch if backend else 1)
    if target==-2:
        # Full use: 48 GB boards keep about 34 GiB of imagery resident, 12 GB boards about 7 GiB.
        return max(0,min(mib*3//4,mib-1536-2*depth*share))//share
    cap=max(0,mib-max(512,mib//5)-(2*depth+4)*share)
    return min(cap, min(4096,mib//4) if target<0 else target)//share

def measure(c,bc,raster,batch,lanes,pixels):
    from .cuda_raster import Device
    enc=dev=None
    try:
        idx=int(c.get('cudaDevice',0))
        if bc:enc=Encoder(idx,batch,lanes)
        if raster:dev=Device(idx,enc.context if enc else None,lanes)
        direct=bool(bc and raster and c.get('directGPU',True))
        quality=c.get('quality','Normal')
        sample=np.ascontiguousarray(pixels[:,:512,:512].transpose(1,2,0))
        def work(n):
            items=[]
            try:
                for _ in range(n):
                    if dev:
                        with dev.tile():
                            dev.add(pixels,(.25,.25,1.5,1.5,5,5,768,768,4,-1),True)
                            item=dev.tiles.pack(None) if direct else dev.result().transpose(1,2,0)
                        if direct and not c.get('ddsOnly',False):item.host()
                    else:item=sample
                    items.append(item)
                if enc:enc.run_batch(items,quality)
            finally:
                if direct:
                    for item in items:item.release()
        with ThreadPoolExecutor(max_workers=lanes) as pool:
            list(pool.map(work,[1]*lanes))
            times=[]
            for _ in range(3):
                count=max(16,lanes*batch)
                start=time.perf_counter()
                list(pool.map(work,[batch]*(count//batch)))
                times.append((count//batch*batch)/(time.perf_counter()-start))
            return round(statistics.median(times),2)
    finally:
        try:
            if dev:dev.close()
        finally:
            if enc:enc.close()

# Profiles are kept only in this QGIS process. Refresh the VRAM budget for each job.
from copy import deepcopy
from threading import Lock
_trials={}
_guard=Lock()

def apply_trial(c,profile):
    from .performance import attach
    if 'streams' in profile:
        p=dict(c['_pools'])
        p.update(lanes=profile['streams'],encoders=profile['streams'],batch=profile['batch'])
        c['tileBatch']=p['batch']
        attach(c,p)
    return c,profile

def select(cfg,needed,progress):
    c=dict(cfg)
    bc=needed and c.get('bc7Backend','cpu')!='cpu'
    raster=c.get('rasterBackend','cpu')!='cpu'
    streams=int(c.get('cudaStreams',0))
    batch=int(c.get('tileBatch',0))
    check(0<=streams<=8 and 0<=batch<=16,tr('Check the CUDA batch and stream range.'))
    check(-2<=int(c.get('vramMiB',0))<=131072,tr('VRAM cache setting error'))
    if streams:c['_lanes']=streams
    profile=dict(enabled=False,requestedCacheMiB=c.get('vramMiB',0),trials=[])
    hw=c.get('_hardware',{})
    workstation=bool(hw.get('profile')=='RTX A6000' and hw.get('freeVRAMMiB',0)>=4096 and
                     c.get('_workload',0)>=512 and (hw.get('availableMiB') or 0)>=4096)
    if not (bc or raster) or not (c.get('autoTune') or workstation) or (streams and (batch or not bc)):return c,profile
    if workstation:
        cache_key=(hw['ordinal'],hw['gpu'],c['threads'],bc,raster,c.get('ddsOnly'),c.get('quality'),
                   c['_lanes'],batch,c.get('filter'),hw['freeVRAMMiB']//8192)
        with _guard:cached=deepcopy(_trials.get(cache_key))
        if cached:
            cached['cached']=True
            return apply_trial(c,cached)
    profile['enabled']=True
    progress(0,tr('Measuring CPU tile preparation'))
    threads=max(1,int(c.get('threads',1)))
    avail=physical()
    low=bool(avail and avail[1]<2048)
    pixels=np.random.default_rng(23).integers(0,256,(4,768,768),dtype='u1')
    pixels[3]=255
    def stage(_):
        # Representative CPU memory copies and DEM validity work, not a disk speed estimate.
        tmp=pixels.copy()
        valid=np.isfinite(tmp[0,:257,:257].astype('f4'))
        return valid.all()
    with ThreadPoolExecutor(max_workers=min(threads,16)) as pool:
        list(pool.map(stage,range(8)))
        t=time.perf_counter()
        list(pool.map(stage,range(64)))
        cpu=64/(time.perf_counter()-t)
    profile['cpuTilesPerSec']=round(cpu,2)
    available=threads if c.get('ddsOnly') else max(1,threads-min(threads-1,int(c.get('pngThreads',0)) or max(1,threads//2)))
    ceiling=min(8,max(1,available//2) if bc else available)
    if low:ceiling=1
    choices=[streams] if streams else [x for x in (1,2,4,8) if x<=ceiling]
    batches=[batch or 1] if batch or not bc or low else [1,4,8,16]
    if workstation:
        choices=[x for x in (1,2,4,8) if x<=min(ceiling,c['_lanes'])]
        batches=sorted({min(batch,x) for x in (4,8,16)}) if bc else [1]
        profile['cached']=False
    best=0
    for n in choices:
        for b in batches:
            if workstation and bc and (n,b) not in {(1,batches[0]),(choices[-1],batches[-1]),
                    (min(2,choices[-1]),min(8,batches[-1])),(min(4,choices[-1]),batches[-1])}:continue
            progress(0,tr('CUDA benchmark · batch of {0} · {1} streams',b,n))
            try:rate=measure(c,bc,raster,b,n,pixels)
            except Exception as exc:
                profile['trials'].append(dict(batch=b,streams=n,error=str(exc)[:240]))
                if not best:break
                continue
            # Rank by GPU throughput alone. Clamping to the synthetic CPU figure made every
            # combination tie on fast boards and always kept a single stream.
            score=rate
            profile['trials'].append(dict(batch=b,streams=n,tilesPerSec=rate))
            if score>best:
                best=score
                profile.update(batch=b,streams=n,estimatedTilesPerSec=score)
        if not best:break
    if best:
        c['_lanes']=profile['streams']
        if bc:c['tileBatch']=profile['batch']
    else:profile['fallback']=tr('Benchmark failed · retrying the device with the previous settings')
    if workstation:
        if best:
            with _guard:
                if len(_trials)>32:_trials.clear()
                _trials[cache_key]=deepcopy(profile)
        return apply_trial(c,profile)
    return c,profile
