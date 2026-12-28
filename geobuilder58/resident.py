# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Device-local raster cache and handoff. CUDA allocations belong to the job context."""
from .i18n import tr
from collections import OrderedDict,Counter
from threading import RLock,Event
from time import perf_counter,sleep
import ctypes as ct
import numpy as np
from .cuda_bc7 import D,P,I,Z,ptr
from .engine import check,gdal,native,check_stop

MIB=1<<20
PAGE=512
LARGEST=16*MIB
SLAB=64*MIB
# Copy a planar sub-rectangle from a cached page into the window expected by Lanczos.
EXTRA=r"""
.visible .entry gather(.param .u64 page,.param .u64 dst,
.param .u32 sw,.param .u32 sh,.param .u32 dw,.param .u32 dh,
.param .u32 sx,.param .u32 sy,.param .u32 dx,.param .u32 dy,
.param .u32 w,.param .u32 h) {
.reg .b32 r<21>;
.reg .b64 a,b;
.reg .pred p;
mov.u32 r0,%ctaid.x;
mov.u32 r1,%tid.x;
mad.lo.u32 r0,r0,128,r1;
ld.param.u32 r1,[w];
ld.param.u32 r2,[h];
mul.lo.u32 r3,r1,r2;
setp.ge.u32 p,r0,r3;
@p ret;
mov.u32 r3,%ctaid.y;
rem.u32 r4,r0,r1;
div.u32 r5,r0,r1;
ld.param.u32 r6,[sw];
ld.param.u32 r7,[sh];
ld.param.u32 r8,[dw];
ld.param.u32 r9,[dh];
ld.param.u32 r10,[sx];
ld.param.u32 r11,[sy];
ld.param.u32 r12,[dx];
ld.param.u32 r13,[dy];
mad.lo.u32 r11,r3,r7,r11;
mad.lo.u32 r13,r3,r9,r13;
add.u32 r11,r11,r5;
add.u32 r13,r13,r5;
add.u32 r10,r10,r4;
add.u32 r12,r12,r4;
mad.lo.u32 r10,r11,r6,r10;
mad.lo.u32 r12,r13,r8,r12;
ld.param.u64 a,[page];
ld.param.u64 b,[dst];
.reg .b64 t;
cvt.u64.u32 t,r10;
add.u64 a,a,t;
cvt.u64.u32 t,r12;
add.u64 b,b,t;
ld.global.u8 r14,[a];
st.global.u8 [b],r14;
ret;
}
.visible .entry interleave(.param .u64 src,.param .u64 dst,
.param .u64 alphaMask,.param .u64 flag,.param .u32 useMask) {
.reg .b32 i,r,g,b,v,m,j,k;
.reg .b64 a,d,t,u,f;
.reg .pred p;
mov.u32 i,%ctaid.x;
mov.u32 j,%tid.x;
mad.lo.u32 i,i,128,j;
ld.param.u64 a,[src];
ld.param.u64 d,[dst];
ld.param.u64 u,[alphaMask];
ld.param.u64 f,[flag];
ld.param.u32 k,[useMask];
cvt.u64.u32 t,i;
add.u64 a,a,t;
add.u64 u,u,t;
mul.wide.u32 t,i,4;
add.u64 d,d,t;
ld.global.u8 r,[a];
ld.global.u8 g,[a+262144];
ld.global.u8 b,[a+524288];
ld.global.u8 v,[a+786432];
setp.ne.u32 p,k,0;
@p ld.global.u8 m,[u];
@p and.b32 v,v,m;
st.global.v4.u8 [d],{r,g,b,v};
setp.ne.u32 p,v,0;
vote.sync.ballot.b32 j,p,0xffffffff;
mov.u32 k,%laneid;
setp.eq.u32 p,k,0;
@p atom.global.or.b32 m,[f],j;
ret;
}
"""

class Page:
    __slots__=('addr','refs','ready','ok','slab')
    def __init__(self,addr,slab):
        self.addr,self.slab=addr,slab
        self.refs=1
        self.ready=Event()
        self.ok=False


# Few slot sizes serve every page shape, so evicted slots are reusable.
SLOTS=[k*MIB//4 for k in (3,4,6,8,12,16,24,32,48,64)]


class Pages:
    """LRU source pages in VRAM.

    Pages are carved from slabs because cuMemAlloc serialises the whole device.
    Reads run without a render lane: slow storage must never keep the GPU waiting.
    """
    def __init__(self,device,limit):
        self.device=device
        self.limit=int(limit)*MIB
        self.used=0
        self.lock=RLock()
        self.tables={}      # slot size -> OrderedDict(key -> Page)
        self.free={}        # slot size -> [(address, slab)]
        self.slabs={}       # slab address -> (slot size, bytes)
        self.layouts={}
        self.stats=Counter()
        self.seconds=0.

    def snapshot(self):
        with self.lock:
            return dict(self.stats,limitMiB=self.limit//MIB,residentMiB=round(self.used/MIB,3),
                        readSeconds=round(self.seconds,3))

    def layout(self,ds,key,j,W,H,nb):
        """Match pages to the file's own blocks so no worker decodes a block twice."""
        shape=self.layouts.get((key,j))
        if shape:return shape
        band=ds.GetRasterBand(1)
        if j>=0:band=band.GetOverview(j)
        bw,bh=band.GetBlockSize()
        width=W
        least=PAGE
        if ds.GetDriver().ShortName=='VRT' and j<0:
            # The image may be opened through a VRT that only adds overviews. Ask the original.
            real=gdal.Open(str(key))
            (bw,bh),width=native(real)
            # Blocks of a mosaic rarely line up with its grid. Larger pages share the cut blocks.
            if real.GetDriver().ShortName=='VRT':least=2*PAGE
        pw=ph=PAGE
        if bw>=width and width>PAGE and bh<=PAGE:
            # Strips hold full rows. Read whole rows once instead of once per page and thread.
            while ph>64 and W*ph*nb>LARGEST:ph//=2
            ph=max(ph,bh)//bh*bh
            pw=min(W,LARGEST//(ph*nb))
        elif max(bw,bh)<=2048:
            pw=-(-least//bw)*bw
            ph=-(-least//bh)*bh
        if pw*ph*nb>max(PAGE*PAGE*nb,min(LARGEST,self.limit//32)):pw=ph=PAGE
        self.layouts[key,j]=shape=(pw,ph,next(v for v in SLOTS if v>=pw*ph*nb))
        return shape

    def slot(self,size):
        """Return a free address. Called with the lock held and the context current."""
        free=self.free.setdefault(size,[])
        if free:return free.pop()
        api=self.device.api
        count=min(max(1,SLAB//size),(self.limit-self.used)//size)
        if count>0:
            addr=D()
            try:api.MemAlloc_v2(ptr(addr),count*size)
            except RuntimeError:
                self.stats['allocationBypass']+=1
                self.limit=self.used     # another application holds the rest
            else:
                base=addr.value
                self.slabs[base]=(size,count*size)
                self.used+=count*size
                self.stats['slabs']+=1
                free.extend((base+k*size,base) for k in range(count))
                return free.pop()
        table=self.tables.setdefault(size,OrderedDict())
        old=next((k for k,v in table.items() if not v.refs),None)
        if old is not None:
            page=table.pop(old)
            self.stats['evictions']+=1
            return page.addr.value,page.slab
        # A different page shape owns the budget. Give back one idle slab and retry.
        if self.reclaim(size):return self.slot(size)
        self.stats['busyBypass']+=1

    def reclaim(self,keep=None):
        """Free one slab without pinned pages. Returns False when every slab is in use."""
        for other,rows in self.tables.items():
            if other==keep:continue
            busy={v.slab for v in rows.values() if v.refs}
            base=next((b for b,(n,_) in self.slabs.items() if n==other and b not in busy),None)
            if base is None:continue
            n=self.slabs.pop(base)[1]
            gone=[k for k,v in rows.items() if v.slab==base]
            for k in gone:del rows[k]
            self.free[other]=[v for v in self.free[other] if v[1]!=base]
            self.device.api.MemFree_v2(D(base))
            self.used-=n
            self.stats['evictions']+=len(gone)
            return True
        return False

    def shrink(self):
        """Another program took VRAM during the build. Prefer working buffers over cached pages."""
        with self.lock:
            done=self.reclaim()
            self.limit=self.used
            return done

    def fetch(self,ds,key,box):
        """Pin all pages of a window, or return None to read it directly.

        A page that another worker is loading is skipped first, so workers that share
        a window decode different pages at the same time.
        """
        x,y,w,h,W,H,j,nb=box
        pw,ph,size=self.layout(ds,key,j,W,H,nb)
        todo=[(left,top) for top in range(y//ph*ph,y+h,ph) for left in range(x//pw*pw,x+w,pw)]
        held=[]
        refs=self.device.local.refs
        with self.device.current():
            while todo:
                check_stop()
                own=None
                with self.lock:
                    table=self.tables.setdefault(size,OrderedDict())
                    for pos in list(todo):
                        page=table.get((key,j)+pos)
                        if page is None:
                            if own:continue
                            got=self.slot(size)
                            if got is None:return None
                            page=table[(key,j)+pos]=Page(D(got[0]),got[1])
                            own=pos,page
                            self.stats['misses']+=1
                        else:
                            page.refs+=1
                            table.move_to_end((key,j)+pos)
                            self.stats['hits']+=1
                            self.stats['reusedPageBytes']+=min(pw,W-pos[0])*min(ph,H-pos[1])*nb
                        refs.append(page)
                        held.append((pos,page))
                        todo.remove(pos)
                if own:self.load(ds,own[1],*own[0],min(pw,W-own[0][0]),min(ph,H-own[0][1]),j,nb)
            for _,page in held:
                while not page.ready.wait(.05):check_stop()
                if not page.ok:return None
        return [(left,top,min(pw,W-left),min(ph,H-top),page.addr) for (left,top),page in held]

    def load(self,ds,page,left,top,sw,sh,j,nb):
        try:
            start=perf_counter()
            if j<0:data=ds.ReadRaster(left,top,sw,sh)
            else:data=b''.join(ds.GetRasterBand(i+1).GetOverview(j).ReadRaster(left,top,sw,sh) for i in range(nb))
            spent=perf_counter()-start
            n=sw*sh*nb
            check(data is not None and len(data)==n,tr('Source cache read error'))
            arr=np.frombuffer(data,'u1')
            api=self.device.api
            with self.device.uploads.lease() as b:
                ct.memmove(b.upload,arr.ctypes.data,n)
                api.MemcpyHtoDAsync_v2(page.addr,b.upload,n,b.stream)
                api.StreamSynchronize(b.stream)
            with self.lock:
                self.stats['uploadBytes']+=n
                self.seconds+=spent
            page.ok=True
        finally:page.ready.set()

    def release(self):
        with self.lock:
            for page in self.device.local.refs:page.refs-=1
            self.device.local.refs=[]

    def place(self,pages,box):
        """Assemble pinned pages into the lane's source window. GPU work only."""
        x,y,w,h=box[:4]
        nb=box[7]
        dev=self.device
        for left,top,sw,sh,addr in pages:
            xx,yy=max(x,left),max(y,top)
            nw,nh=min(x+w,left+sw)-xx,min(y+h,top+sh)-yy
            dev.launch(dev.gather,(nw*nh+127)//128,nb,addr,dev.local.slot.src,
                       *map(I,(sw,sh,w,h,xx-left,yy-top,xx-x,yy-y,nw,nh)))

class Ticket:
    """One packed RGBA tile. Owned until the encoder stream has completed."""
    def __init__(self,pool,addr,nonempty):
        self.pool,self.addr,self.nonempty=pool,addr,nonempty
        self.users=1
    def share(self):
        with self.pool.lock:self.users+=1
        return self
    def release(self):
        with self.pool.lock:
            self.users-=1
            if self.users<=0 and self.addr is not None:
                self.pool.free.append(self.addr)
                self.addr=None
    def host(self):
        d=self.pool.device
        with d.current():
            a=np.empty((512,512,4),'u1')
            d.api.MemcpyDtoH_v2(a.ctypes.data,self.addr,MIB)
        return a

class Tiles:
    def __init__(self,device):
        self.device=device
        self.lock=RLock()
        self.free=[]
        self.allocated=0
    def reserve(self,b):
        """Reuse or allocate one tile. Under memory pressure cached pages are dropped first,
        then this worker's own pins, then finished tiles are awaited."""
        d=self.device
        pinned=True
        for wait in range(1000):
            check_stop()
            with self.lock:
                if self.free:return self.free.pop()
            try:addr=d.lanes.alloc(MIB)
            except RuntimeError:
                if d.pages.shrink():continue
                if pinned:
                    d.api.StreamSynchronize(b.stream)
                    d.pages.release()
                    pinned=False
                    continue
                if wait==999:raise
                sleep(.01)
            else:
                with self.lock:self.allocated+=1
                return addr

    def pack(self,mask):
        d=self.device
        b=d.local.slot
        addr=self.reserve(b)
        # The raster input buffer is no longer needed once the composite finishes.
        # Use its first 4 bytes for occupancy, then the optional one-byte-per-pixel mask.
        if mask is not None:
            d.api.StreamSynchronize(b.stream)
            ct.memmove(b.upload,mask.ctypes.data,262144)
            d.api.MemcpyHtoDAsync_v2(D(b.src.value+4),b.upload,262144,b.stream)
        d.api.MemsetD8Async(b.src,0,4,b.stream)
        d.launch(d.interleave,2048,1,b.dst,addr,D(b.src.value+4),b.src,I(mask is not None))
        d.api.MemcpyDtoHAsync_v2(b.download,b.src,4,b.stream)
        d.api.StreamSynchronize(b.stream)
        return Ticket(self,addr,ct.c_uint.from_address(b.download.value).value!=0)
