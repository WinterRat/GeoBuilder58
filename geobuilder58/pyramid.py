# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded postorder traversal of the regular imagery tree. Z18 detail stays independent."""
from collections import deque
import numpy as np
from .engine import rows,span,rect,clip,check_stop
from .validity import FLAT
from .coverage import settle
from .resident import Ticket
from .pyramid_gpu import Reducer

def events(c,boxes,focus,lookup):
    lo,hi=c['ilo'],c['ihi']
    spans={z:[span(b,z) for b in boxes] for z in range(lo+1,hi+1)}
    def walk(z,x,y,required=False):
        job=z,x,y,False,True
        saved=lookup(job) if lookup else None
        need=required or not saved
        keys=[]
        if z<hi:
            for dy in (0,1):
                for dx in (0,1):
                    key=z+1,x*2+dx,y*2+dy
                    keys.append(key)
                    if any(l<=key[1]<=r and t<=key[2]<=b for l,t,r,b in spans[z+1]):
                        yield from walk(*key,need)
        yield job,saved,need,required,keys
    for z,areas in ((lo,boxes),(18,focus)):
        for y,xs in rows(areas,z):
            for x in xs:yield from walk(z,x,y)

def cpu_reduce(children):
    result=np.zeros((4,512,512),'u1')
    for index,child in enumerate(children):
        if child is None:continue
        if isinstance(child,Ticket):child=child.host().transpose(2,0,1)
        v=child.astype('uint32').reshape(4,256,2,256,2)
        v[:3]*=v[3]
        sums=v.sum(axis=(2,4),dtype='uint32')
        a=sums[3]
        y,x=divmod(index,2)
        out=result[:,256*y:256*y+256,256*x:256*x+256]
        out[3]=(a+2)//4
        out[:3]=(sums[:3]+a//2)//np.maximum(1,a)
        out[:3,out[3]==0]=0
    return result

def release(items):
    for item in items:
        if isinstance(item,Ticket):item.release()

def generate(pipe,c,boxes,focus,lookup,poll,stats,join):
    held={}
    pending=deque()
    source=events(c,boxes,focus,lookup)
    depth=min(96,max(4,pipe.depth))
    stats.update(sourceTiles=0,cudaParents=0,cpuParents=0,emptyGroups=0,
                 peakHeld=0,deviceChildReads=0,prefetch=depth)
    primed=False
    reducer=None
    if pipe.raster.direct and c['ihi']>c['ilo']:
        try:reducer=Reducer(pipe.raster.gpu)
        except Exception as exc:
            if pipe.raster.mode=='cuda':raise
            stats['fallback']=str(exc)[:200]
    def combine(keys):
        nonlocal reducer
        children=[held.pop(k,None) for k in keys]
        present=[v for v in children if v is not None]
        if not present:
            stats['emptyGroups']+=1
            return None
        try:
            if reducer and all(isinstance(v,Ticket) for v in present):
                try:out=reducer.reduce(children)
                except Exception as exc:
                    check_stop()
                    if pipe.raster.mode=='cuda':raise
                    stats['fallback']=str(exc)[:200]
                    reducer=None
                else:
                    stats['cudaParents']+=1
                    stats['deviceChildReads']+=len(present)
                    return out
            stats['cpuParents']+=1
            return cpu_reduce(children)
        finally:release(children)
    try:
        while True:
            while len(pending)<depth:
                check_stop()
                ev=next(source,None)
                if ev is None:break
                task=None
                if ev[2] and not ev[4]:
                    task=pipe.pool.submit(pipe._timed,'prepare',pipe._prepare,ev[0])
                pending.append((ev,task))
            if not primed:
                if next(join.land) is not None:raise RuntimeError('DEM prefetch protocol')
                primed=True
            if not pending:
                yield from join.finish()
                break
            (job,saved,need,required,keys),task=pending.popleft()
            yield from join.before(job,need)
            if need:
                z,x,y=job[:3]
                if task:
                    dem,im,_=pipe.result(task,poll)
                    stats['sourceTiles']+=1
                else:
                    dem=FLAT
                    im=combine(keys)
                    if isinstance(im,np.ndarray):clip(im,pipe.bounds,rect(z,x,y))
                if im is not None:
                    if c['lo']<=z<=c['hi']:
                        good=join.mask
                    else:good=np.isfinite(dem)
                    im=settle(im,pipe.bounds,job,good,not good.all())
                if required and im is not None:
                    held[job[:3]]=im.share() if isinstance(im,Ticket) else im
                    stats['peakHeld']=max(stats['peakHeld'],len(held))
                if saved:release([im])
            yield job,({'cached':saved} if saved else (FLAT,im,True))
    finally:
        release(held.values())
        join.land.close()

