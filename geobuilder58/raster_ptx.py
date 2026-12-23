# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""PTX 7.0 kernels for 512x512 geographic colour tiles. Driver JIT, no toolkit."""
PTX=r"""
.version 7.0
.target sm_70
.address_size 64

// Each axis uses a 32-float record per output pixel. First source tap,
// nearest texel, then up to 30 scaled Lanczos-3 coefficients.
.visible .entry weights(.param .u64 table, .param .f64 x0, .param .f64 y0,
 .param .f64 stepX, .param .f64 stepY, .param .s32 rx, .param .s32 ry) {
.reg .pred p;
.reg .s32 i,j,k,r,n,t;
.reg .f32 x,angle,third,s1,s2,w,factor;
.reg .f64 coord,step,base,frac,pos;
.reg .u64 a,off;
mov.u32 i,%ctaid.x;
mov.u32 j,%tid.x;
mad.lo.s32 i,i,128,j;
ld.param.u64 a,[table];
mul.wide.u32 off,i,128;
add.u64 a,a,off;
setp.ge.s32 p,i,512;
@!p ld.param.f64 base,[x0];
@p ld.param.f64 base,[y0];
@!p ld.param.f64 step,[stepX];
@p ld.param.f64 step,[stepY];
@!p ld.param.s32 r,[rx];
@p ld.param.s32 r,[ry];
and.b32 i,i,511;
cvt.rn.f64.s32 pos,i;
fma.rn.f64 coord,pos,step,base;
cvt.rmi.s32.f64 j,coord;
add.f64 pos,coord,0.5;
cvt.rmi.s32.f64 k,pos;
sub.s32 j,j,r;
add.s32 j,j,1;
st.global.s32 [a],j;
st.global.s32 [a+4],k;
add.u64 a,a,8;
cvt.rn.f32.f64 factor,step;
max.f32 factor,factor,1.0;
rcp.approx.f32 factor,factor;
mul.lo.s32 n,r,2;
tap:
cvt.rn.f64.s32 pos,j;
sub.f64 frac,pos,coord;
cvt.rn.f32.f64 x,frac;
abs.f32 x,x;
mul.f32 x,x,factor;
mul.f32 angle,x,3.141592653589793;
mul.f32 third,angle,0.333333333333333;
sin.approx.f32 s1,angle;
sin.approx.f32 s2,third;
mul.f32 s1,s1,s2;
mul.f32 s2,angle,third;
max.f32 s2,s2,0.000000000001;
div.approx.f32 w,s1,s2;
setp.lt.f32 p,x,0.00001;
@p mov.f32 w,1.0;
setp.ge.f32 p,x,3.0;
@p mov.f32 w,0.0;
st.global.f32 [a],w;
add.u64 a,a,4;
add.s32 j,j,1;
sub.s32 n,n,1;
setp.gt.s32 p,n,0;
@p bra tap;
ret;
}

// Each launch adds one source, in list order. Invalid samples never erase
// an earlier valid source. Input and output are planar uint8.
.visible .entry composite(.param .u64 pixels, .param .u64 dest, .param .u64 coeff,
 .param .s32 width, .param .s32 height, .param .s32 nx, .param .s32 ny,
 .param .s32 bands, .param .s32 missing) {
.reg .pred p,q;
.reg .s32 x,y,ix,iy,w,h,dx,dy,n,m,plane,alpha,nd,off,nb,r,g,b,a,t,val,cr,cg,cb,mono;
.reg .f32 wx,wy,weight,fr,fg,fb,sw,f,inv;
.reg .u64 input,out,tab,tx,ty,u,v,z,ptr1,ptr2;
ld.param.u64 input,[pixels];
ld.param.u64 out,[dest];
ld.param.s32 w,[width];
ld.param.s32 h,[height];
ld.param.s32 nb,[bands];
ld.param.s32 nd,[missing];
ld.param.s32 n,[nx];
mov.u32 y,%ctaid.y;
mov.u32 x,%ctaid.x;
mov.u32 t,%tid.x;
mad.lo.s32 x,x,128,t;
mad.lo.s32 off,y,512,x;
cvt.u64.u32 z,off;
add.u64 out,out,z;
setp.eq.s32 p,n,0;
@p bra merge;
ld.param.u64 tab,[coeff];
mul.wide.u32 z,x,128;
add.u64 tx,tab,z;
mul.wide.u32 z,y,128;
add.u64 ty,tab,z;
add.u64 ty,ty,65536;
ld.global.s32 ix,[tx+4];
ld.global.s32 iy,[ty+4];
setp.ge.u32 p,ix,w;
setp.ge.u32 q,iy,h;
or.pred p,p,q;
@p ret;
mul.lo.s32 plane,w,h;
cvt.u64.u32 u,plane;
setp.eq.s32 p,nb,1;
@p mov.u64 u,0;
mad.lo.s32 off,iy,w,ix;
cvt.u64.u32 z,off;
add.u64 v,input,z;
ld.global.u8 cr,[v];
add.u64 v,v,u;
ld.global.u8 cg,[v];
add.u64 v,v,u;
ld.global.u8 cb,[v];
add.u64 v,v,u;
mov.s32 alpha,255;
setp.eq.s32 p,nb,4;
@p ld.global.u8 alpha,[v];
setp.eq.s32 p,alpha,0;
@p ret;
mad.lo.s32 t,cb,256,cg;
mad.lo.s32 t,t,256,cr;
setp.eq.s32 p,t,nd;
@p ret;
mov.f32 sw,0.0;
mov.f32 fr,0.0;
mov.f32 fg,0.0;
mov.f32 fb,0.0;
ld.global.s32 iy,[ty];
add.u64 ty,ty,8;
ld.param.s32 m,[ny];
row:
setp.ge.u32 p,iy,h;
@p bra nextrow;
ld.global.f32 wy,[ty];
ld.global.s32 ix,[tx];
add.u64 ptr1,tx,8;
ld.param.s32 n,[nx];
column:
setp.ge.u32 p,ix,w;
@p bra nextcol;
ld.global.f32 wx,[ptr1];
mul.f32 weight,wx,wy;
mad.lo.s32 off,iy,w,ix;
cvt.u64.u32 z,off;
add.u64 v,input,z;
ld.global.u8 r,[v];
add.u64 v,v,u;
ld.global.u8 g,[v];
add.u64 v,v,u;
ld.global.u8 b,[v];
add.u64 v,v,u;
mad.lo.s32 t,b,256,g;
mad.lo.s32 t,t,256,r;
setp.eq.s32 p,t,nd;
@p bra nextcol;
setp.eq.s32 p,nb,4;
@p ld.global.u8 a,[v];
@p cvt.rn.f32.s32 f,a;
@p mul.f32 weight,weight,f;
add.f32 sw,sw,weight;
cvt.rn.f32.s32 f,r;
fma.rn.f32 fr,f,weight,fr;
cvt.rn.f32.s32 f,g;
fma.rn.f32 fg,f,weight,fg;
cvt.rn.f32.s32 f,b;
fma.rn.f32 fb,f,weight,fb;
nextcol:
add.u64 ptr1,ptr1,4;
add.s32 ix,ix,1;
sub.s32 n,n,1;
setp.gt.s32 p,n,0;
@p bra column;
nextrow:
add.u64 ty,ty,4;
add.s32 iy,iy,1;
sub.s32 m,m,1;
setp.gt.s32 p,m,0;
@p bra row;
mov.s32 r,cr;
mov.s32 g,cg;
mov.s32 b,cb;
setp.le.f32 p,sw,0.00001;
@p bra writepixel;
rcp.approx.f32 inv,sw;
mul.f32 fr,fr,inv;
mul.f32 fg,fg,inv;
mul.f32 fb,fb,inv;
cvt.rni.s32.f32 r,fr;
cvt.rni.s32.f32 g,fg;
cvt.rni.s32.f32 b,fb;
max.s32 r,r,0;
max.s32 g,g,0;
max.s32 b,b,0;
min.s32 r,r,255;
min.s32 g,g,255;
min.s32 b,b,255;
bra writepixel;
merge:
add.u64 v,input,z;
ld.global.u8 alpha,[v+786432];
setp.eq.s32 p,alpha,0;
@p ret;
ld.global.u8 r,[v];
ld.global.u8 g,[v+262144];
ld.global.u8 b,[v+524288];
writepixel:
st.global.u8 [out],r;
st.global.u8 [out+262144],g;
st.global.u8 [out+524288],b;
st.global.u8 [out+786432],alpha;
ret;
}
"""
