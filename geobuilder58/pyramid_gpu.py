# SPDX-License-Identifier: GPL-2.0-or-later
"""One CUDA thread per parent texel. Inputs and output are packed RGBA8 device addresses."""
import ctypes as ct
from .resident import Ticket
from .cuda_bc7 import D,P,ptr

def kernel():
    code=r"""
.visible .entry reduce4(.param .u64 nw, .param .u64 ne, .param .u64 sw, .param .u64 se,
                       .param .u64 target, .param .u64 flag) {
.reg .b64 a,b,c,d,o,f,off;
.reg .u32 i,x,y,j,v,r,g,u,w,s,ar,ag,ab,aa,h,t;
.reg .pred p,q;
ld.param.u64 a,[nw];
ld.param.u64 b,[ne];
ld.param.u64 c,[sw];
ld.param.u64 d,[se];
ld.param.u64 o,[target];
ld.param.u64 f,[flag];
mov.u32 i,%ctaid.x;
mov.u32 j,%tid.x;
mad.lo.u32 i,i,128,j;
mul.wide.u32 off,i,4;
add.u64 o,o,off;
and.b32 x,i,511;
shr.u32 y,i,9;
setp.ge.u32 p,x,256;
setp.ge.u32 q,y,256;
selp.b64 a,b,a,p;
selp.b64 c,d,c,p;
selp.b64 a,c,a,q;
setp.eq.u64 p,a,0;
mov.u32 v,0;
@p bra STORE;
and.b32 x,x,255;
and.b32 y,y,255;
mad.lo.u32 j,y,512,x;
mul.wide.u32 off,j,8;
add.u64 a,a,off;
mov.u32 ar,0;
mov.u32 ag,0;
mov.u32 ab,0;
mov.u32 aa,0;
"""
    for off in (0,4,2048,2052):
        code+=f"""
ld.global.v4.u8 {{r,g,u,w}},[a+{off}];
mad.lo.u32 ar,r,w,ar;
mad.lo.u32 ag,g,w,ag;
mad.lo.u32 ab,u,w,ab;
add.u32 aa,aa,w;
"""
    code+="""
shr.u32 h,aa,1;
max.u32 s,aa,1;
add.u32 ar,ar,h;
add.u32 ag,ag,h;
add.u32 ab,ab,h;
div.u32 ar,ar,s;
div.u32 ag,ag,s;
div.u32 ab,ab,s;
add.u32 aa,aa,2;
shr.u32 aa,aa,2;
setp.eq.u32 p,aa,0;
@p bra STORE;
shl.b32 v,aa,24;
shl.b32 ab,ab,16;
shl.b32 ag,ag,8;
or.b32 v,v,ar;
or.b32 v,v,ag;
or.b32 v,v,ab;
STORE:
st.global.u32 [o],v;
setp.ne.u32 p,v,0;
vote.sync.ballot.b32 t,p,0xffffffff;
mov.u32 j,%laneid;
setp.eq.u32 p,j,0;
@p atom.global.or.b32 s,[f],t;
ret;
}
"""
    return code

class Reducer:
    def __init__(self,device):
        self.device=device
        self.fn=P()
        self.module=P()
        with device.current():
            api=device.api
            api.ModuleLoadData(ptr(self.module),('.version 7.0\n.target sm_70\n.address_size 64\n'+kernel()).encode('ascii'))
            api.ModuleGetFunction(ptr(self.fn),self.module,b'reduce4')

    def reduce(self,children):
        d=self.device
        args=[item.addr if item is not None else D(0) for item in children]
        with d.tile(),d.lanes.lease() as b:
            d.local.slot=b
            dest=d.tiles.reserve(b)
            d.api.MemsetD8Async(b.src,0,4,b.stream)
            d.launch(self.fn,2048,1,*args,dest,b.src)
            d.api.MemcpyDtoHAsync_v2(b.download,b.src,4,b.stream)
            d.api.StreamSynchronize(b.stream)
            return Ticket(d.tiles,dest,ct.c_uint.from_address(b.download.value).value!=0)

