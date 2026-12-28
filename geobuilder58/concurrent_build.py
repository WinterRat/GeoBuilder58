# SPDX-License-Identifier: GPL-2.0-or-later
"""Two bounded producers. Only the coordinator touches the journal and DEM seams."""
from collections import deque
import numpy as np
from .engine import rows,check_stop,tile_path

def terrain_jobs(c,boxes,focus):
    """Shared levels follow the image postorder. Both axes remain monotone per row/column."""
    from .pyramid import events
    lo,hi=c['lo'],c['hi']
    end=min(hi,c['ihi'])
    def level(z):
        for y,xs in rows(boxes,z):
            for x in xs:yield z,x,y,True,False
    def separate():
        for z in range(lo,hi+1):
            if c['ilo']<=z<=end or (z==18 and focus):continue
            yield from level(z)
    extra=separate()
    if end>=max(lo,c['ilo']):
        for job,*_ in events(dict(c,ihi=end),boxes,[],None):
            if job[0]<lo:continue
            other=next(extra,None)
            if other:yield other
            yield (*job[:3],True,False)
    yield from extra
    if hi==18 and focus:yield from level(18)

class Edges:
    """Retain right/bottom edges per level, row and column across subtree boundaries."""
    def __init__(self,root):
        self.root=root
        self.right={}
        self.bottom={}
    def keep(self,z,x,y,dem=None):
        self.right[z,y]=(x,None if dem is None else dem[:,-1].copy())
        self.bottom[z,x]=(y,None if dem is None else dem[-1,:].copy())
    def apply(self,z,x,y,dem):
        def load(x,y):
            return np.fromfile(tile_path(self.root,'terrain',z,x,y,'f32'),'<f4').reshape(257,257)
        left=self.right.pop((z,y),None)
        top=self.bottom.pop((z,x),None)
        if left and left[0]==x-1:
            dem[:,0]=left[1] if left[1] is not None else load(x-1,y)[:,-1]
        if top and top[0]==y-1:
            dem[0,:]=top[1] if top[1] is not None else load(x,y-1)[-1,:]

def threaded(pipe,source,lookup,poll):
    pending=deque()
    prime=True
    while True:
        while len(pending)<min(64,pipe.depth):
            check_stop()
            job=next(source,None)
            if job is None:break
            saved=lookup(job) if lookup else None
            future=None if saved else pipe.land.submit(pipe._timed,'terrainRead',pipe._prepare,job)
            pending.append((job,saved,future))
        if prime:
            prime=False
            yield None  # Prefetch started. No need to wait for the first DEM yet.
        if not pending:return
        job,saved,future=pending.popleft()
        yield job,({'cached':saved} if saved else pipe.result(future,poll,'DEM'))

class Join:
    """Hold at most one mask. New masks need no file round trip, cached ones are verified."""
    def __init__(self,pipe,land,c,stats):
        self.pipe,self.land,self.c,self.stats=pipe,land,c,stats
        self.head=None
        self.ended=False
        self.extras=any(not c['ilo']<=z<=c['ihi'] and not (z==18 and c.get('detail'))
                        for z in range(c['lo'],c['hi']+1))
        self.mask=None
        stats.update(concurrent=True,terrainPrepared=0,imageryPrepared=0,sharedMasks=0)
    def next_land(self):
        if not self.ended and self.head is None:
            self.head=next(self.land,None)
            self.ended=self.head is None
        return self.head
    def take(self):
        job,result=self.head
        self.head=None
        self.stats['terrainPrepared']+=1
        yield job,result
    def before(self,job,need):
        c=self.c
        z=job[0]
        self.stats['imageryPrepared']+=1
        if not c['lo']<=z<=c['hi']:
            # Advance independent levels while high-resolution leaves are being encoded.
            if not self.extras or self.stats['imageryPrepared']==1:return
            item=self.next_land()
            if item and not c['ilo']<=item[0][0]<=c['ihi']:
                if item[0][0]!=18 or not c.get('detail'):yield from self.take()
            return
        while self.next_land():
            key=self.head[0][:3]
            if key!=job[:3]:
                if c['ilo']<=key[0]<=c['ihi']:raise RuntimeError('DEM/image traversal mismatch')
                yield from self.take()
                continue
            yield from self.take()
            if need:
                self.stats['sharedMasks']+=1
                mask=self.pipe.last_mask
                if mask is None:
                    mask=np.fromfile(tile_path(self.pipe.root,'valid',*key,'u8'),'u1').reshape(257,257).astype(bool)
                self.mask=mask
            return
        raise RuntimeError('Missing terrain job for imagery')
    def finish(self):
        while self.next_land():yield from self.take()

