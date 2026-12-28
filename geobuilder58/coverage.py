# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Apply final DEM and ROI coverage after the ordered DEM seam commit."""
import numpy as np
import ctypes as ct
from .cuda_bc7 import D
from .engine import rect

PTX=r"""
.visible .entry remask(.param .u64 src,.param .u64 mask,.param .u64 flag) {
.reg .b32 i,v,m,j,k;
.reg .b64 a,t,u,f;
.reg .pred p;
mov.u32 i,%ctaid.x;
mov.u32 j,%tid.x;
mad.lo.u32 i,i,128,j;
ld.param.u64 a,[src];
ld.param.u64 u,[mask];
ld.param.u64 f,[flag];
cvt.u64.u32 t,i;
add.u64 u,u,t;
mul.wide.u32 t,i,4;
add.u64 a,a,t;
ld.global.u8 v,[a+3];
ld.global.u8 m,[u];
and.b32 v,v,m;
st.global.u8 [a+3],v;
setp.ne.u32 p,v,0;
vote.sync.ballot.b32 j,p,0xffffffff;
mov.u32 k,%laneid;
setp.eq.u32 p,k,0;
@p atom.global.or.b32 m,[f],j;
ret;
}
"""

def settle(im,bounds,job,good,limit):
    """Cut an image to its final coverage. Returns None when nothing is left of it."""
    if im is None:return None
    if hasattr(im,'addr'):
        if apply(im,bounds,job,good,limit):return im
        im.release()
        return None
    if limit:
        adjacent=good[:-1,:-1]|good[1:,:-1]|good[:-1,1:]|good[1:,1:]
        im[3,~adjacent.repeat(2,0).repeat(2,1)]=0
    return im if im[3].any() else None

def apply(ticket,bounds,job,good,limit):
    if not ticket.nonempty:return False
    a,b,r,t=rect(*job[:3])
    edge=not (a>=bounds[0] and b>=bounds[1] and r<=bounds[2] and t<=bounds[3])
    if not edge and not limit:return True
    if limit:
        adjacent=good[:-1,:-1]|good[1:,:-1]|good[:-1,1:]|good[1:,1:]
        mask=adjacent.repeat(2,0).repeat(2,1)
    else:mask=np.ones((512,512),bool)
    if edge:
        u=(np.arange(512)+.5)/(512/(r-a))
        x,y=a+u,t-u
        mask&=(x>=bounds[0])&(x<=bounds[2])&((y>=bounds[1])&(y<=bounds[3]))[:,None]
    if not mask.any():return False
    if mask.all():return True
    mask=mask.astype('u1')*255
    d=ticket.pool.device
    with d.lanes.lease() as slot:
        ct.memmove(slot.upload,mask.ctypes.data,mask.nbytes)
        d.api.MemcpyHtoDAsync_v2(slot.src,slot.upload,mask.nbytes,slot.stream)
        d.api.MemsetD8Async(slot.dst,0,4,slot.stream)
        d.local.slot=slot
        try:d.launch(d.remask,2048,1,ticket.addr,slot.src,slot.dst)
        finally:d.local.slot=None
        d.api.MemcpyDtoHAsync_v2(slot.download,slot.dst,4,slot.stream)
        d.api.StreamSynchronize(slot.stream)
        return bool(ct.c_uint.from_address(slot.download.value).value)
