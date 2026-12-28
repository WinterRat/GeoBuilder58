# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Generate CUDA PTX at runtime without external compiler dependencies.
One thread owns a complete BC7 block. Keep the lowest-error quantized fit.
"""
def source():
    code=['''.version 7.0
.target sm_70
.address_size 64
.visible .entry encode(.param .u64 src, .param .u64 dst, .param .u32 level, .param .u32 indirect) {
.reg .pred p,q,flip,better;
.reg .u64 a,b,offset,idx,bestidx,bits,bestbits,word;
.reg .s32 tid,y,x,c,i,j,w,t,v,u,quality,iter,error,best,count;
.reg .f32 dist,maxd,norm,dot,weight,den,scale,tmp,ab,bb,aa,f,g;
ld.param.u64 a,[src];
ld.param.u64 b,[dst];
.reg .u32 tileId;
.reg .u64 tileOffset;
mov.u32 tileId,%ctaid.y;
.reg .pred useTable;
.reg .u32 tableFlag;
ld.param.u32 tableFlag,[indirect];
setp.ne.u32 useTable,tableFlag,0;
selp.u32 tableFlag,8,1048576,useTable;
mul.wide.u32 tileOffset,tileId,tableFlag;
add.u64 a,a,tileOffset;
@useTable ld.global.u64 a,[a];
.reg .u32 tileCount;
.reg .u64 scratch;
mov.u32 tileCount,%nctaid.y;
mul.wide.u32 tileOffset,tileCount,262144;
add.u64 scratch,b,tileOffset;
mul.wide.u32 tileOffset,tileId,65536;
add.u64 scratch,scratch,tileOffset;
mul.wide.u32 tileOffset,tileId,262144;
add.u64 b,b,tileOffset;
ld.param.u32 quality,[level];
mov.u32 y,%ctaid.x;
mov.u32 x,%tid.x;
mad.lo.s32 tid,y,128,x;
mul.wide.u32 tileOffset,tid,4;
add.u64 scratch,scratch,tileOffset;
mul.wide.u32 offset,tid,16;
add.u64 b,b,offset;
mad.lo.s32 t,y,8192,0;
mad.lo.s32 t,x,16,t;
cvt.u64.u32 offset,t;
add.u64 a,a,offset;
''']
    # Declare named channel registers before the first instruction.
    decl=[]
    for prefix in ('L','H','X','Y','mean','A','B','D','low','high'):
        decl.append('.reg .f32 '+prefix+'<4>;')
    for prefix in ('pixel','color'):
        decl.append('.reg .f32 '+prefix+'<64>;')
    decl+=['.reg .s32 lo<4>,hi<4>,raw<64>,diff<4>,par<2>;']
    code[0]=code[0].replace('ld.param.u64 a', '\n'.join(decl)+'\nld.param.u64 a')
    def put(s):
        code.append(s+';')
    ch=range(4)
    for h in ch:
        put(f'mov.f32 mean{h},0.0')
    for n in range(16):
        put(f'ld.global.u32 c,[a+{(n//4)*2048+(n%4)*4}]')
        for h in ch:
            r=n*4+h
            put(f'bfe.u32 raw{r},c,{8*h},8')
            put(f'cvt.rn.f32.s32 pixel{r},raw{r}')
            put(f'add.f32 mean{h},mean{h},pixel{r}')
    for h in ch:
        put(f'mul.f32 mean{h},mean{h},0.0625')
    # Masks with mixed 0 and 255 need an independent alpha index stream.
    put('setp.eq.f32 p,mean3,255.0')
    put('@p bra regular')
    put('setp.eq.f32 p,mean3,0.0')
    put('@p bra regular')
    for n in range(16):
        put(f'setp.ne.s32 p,raw{4*n+3},0')
        put(f'setp.ne.s32 q,raw{4*n+3},255')
        put('and.pred p,p,q')
        put('@p bra regular')
    put('bra edge')
    code.append('regular:')
    # Approximate the longest chord by two farthest-point sweeps.
    for ref,output in [('mean','L'),('L','H')]:
        put('mov.f32 maxd,-1.0')
        for n in range(16):
            put('mov.f32 dist,0.0')
            for h in ch:
                put(f'sub.f32 tmp,pixel{n*4+h},{ref}{h}')
                put('fma.rn.f32 dist,tmp,tmp,dist')
            put('setp.gt.f32 p,dist,maxd')
            put('@p mov.f32 maxd,dist')
            for h in ch:put(f'@p mov.f32 {output}{h},pixel{n*4+h}')
    put('mov.s32 best,2147483647')
    put('mov.s32 iter,0')
    put('shl.b32 count,1,quality')
    code.append('fit:')
    # Mode 6 endpoints have one shared parity bit per RGBA endpoint.
    # Preserve exact alpha 0/255 for blocks with constant binary alpha.
    for j,(src,dest,floats) in enumerate([('L','lo','low'),('H','hi','high')]):
        put(f'cvt.rni.s32.f32 par{j},{src}3')
        put(f'and.b32 par{j},par{j},1')
        put('setp.eq.f32 p,mean3,255.0')
        put(f'@p mov.s32 par{j},1')
        put('setp.eq.f32 p,mean3,0.0')
        put(f'@p mov.s32 par{j},0')
        for h in ch:
            put(f'cvt.rn.f32.s32 tmp,par{j}')
            put(f'sub.f32 f,{src}{h},tmp')
            put('mul.f32 f,f,0.5')
            put('cvt.rni.s32.f32 t,f')
            put('max.s32 t,t,0')
            put('min.s32 t,t,127')
            put(f'mad.lo.s32 {dest}{h},t,2,par{j}')
            put(f'cvt.rn.f32.s32 {floats}{h},{dest}{h}')
    put('mov.f32 norm,0.0')
    for h in ch:
        put(f'sub.f32 D{h},high{h},low{h}')
        put(f'fma.rn.f32 norm,D{h},D{h},norm')
        put(f'mov.f32 B{h},0.0')
    put('max.f32 norm,norm,1.0')
    put('div.approx.f32 scale,15.0,norm')
    put('mov.u64 idx,0')
    put('mov.s32 error,0')
    put('mov.f32 ab,0.0')
    put('mov.f32 bb,0.0')
    for n in range(16):
        put('mov.f32 dot,0.0')
        for h in ch:
            put(f'sub.f32 tmp,pixel{4*n+h},low{h}')
            put(f'fma.rn.f32 dot,tmp,D{h},dot')
        put('mul.f32 dot,dot,scale')
        put('cvt.rni.s32.f32 i,dot')
        put('max.s32 i,i,0')
        put('min.s32 i,i,15')
        # The fix-up index at texel 0 omits its MSB. Invert the index if swapping endpoints.
        if not n:put('setp.ge.s32 flip,i,8')
        put('sub.s32 j,15,i')
        put('selp.s32 j,j,i,flip')
        put('cvt.u64.u32 word,j')
        put(f'shl.b64 word,word,{1 if not n else 4*n}')
        put('or.b64 idx,idx,word')
        # BC7 4-bit interpolation weights = round(64*i/15).
        put('mad.lo.s32 w,i,64,7')
        put('div.u32 w,w,15')
        put('cvt.rn.f32.s32 weight,w')
        put('mul.f32 weight,weight,0.015625')
        put('add.f32 ab,ab,weight')
        put('fma.rn.f32 bb,weight,weight,bb')
        for h in ch:
            put(f'fma.rn.f32 B{h},weight,pixel{4*n+h},B{h}')
            put(f'sub.s32 t,hi{h},lo{h}')
            put('mad.lo.s32 t,t,w,32')
            put('shr.s32 t,t,6')
            put(f'add.s32 t,t,lo{h}')
            put(f'sub.s32 t,t,raw{4*n+h}')
            put('mad.lo.s32 error,t,t,error')
    put('setp.lt.s32 better,error,best')
    put('@!better bra refine')
    put('mov.s32 best,error')
    put('mov.b64 bits,64')
    for h in ch:
        for j,(a,b) in enumerate([('hi','lo'),('lo','hi')]):
            put(f'selp.s32 t,{a}{h},{b}{h},flip')
            put('shr.u32 t,t,1')
            put('cvt.u64.u32 word,t')
            put(f'shl.b64 word,word,{7+14*h+j*7}')
            put('or.b64 bits,bits,word')
    put('selp.s32 t,par1,par0,flip')
    put('cvt.u64.u32 word,t')
    put('shl.b64 word,word,63')
    put('or.b64 bestbits,bits,word')
    put('selp.s32 t,par0,par1,flip')
    put('cvt.u64.u32 word,t')
    put('or.b64 bestidx,idx,word')
    code.append('refine:')
    put('add.s32 iter,iter,1')
    put('setp.ge.s32 p,iter,count')
    put('@p bra done')
    # Least-squares endpoints given the current indices. ab=sum(w), bb=sum(w*w).
    put('mul.f32 f,ab,0.0625')
    put('mul.f32 g,f,ab')
    put('sub.f32 den,bb,g')
    put('setp.lt.f32 p,den,0.00001')
    put('@p bra done')
    put('rcp.approx.f32 den,den')
    for h in ch:
        put(f'mul.f32 tmp,ab,mean{h}')
        put(f'sub.f32 tmp,B{h},tmp')
        put('mul.f32 tmp,tmp,den')
        put('neg.f32 g,f')
        put(f'fma.rn.f32 L{h},g,tmp,mean{h}')
        put(f'add.f32 H{h},L{h},tmp')
    put('bra fit')
    code.append('done:')
    put('st.global.v2.u64 [b],{bestbits,bestidx}')
    put('setp.ne.f32 p,mean3,255.0')
    put('@p mov.s32 best,0')
    put('st.global.u32 [scratch],best')
    put('ret')
    code.append('edge:')
    # BC7 mode 5, rotation zero. Fit RGB using visible texels only.
    put('mov.s32 t,1024')
    put('mov.s32 u,-1')
    for n in range(16):
        put(f'add.s32 v,raw{4*n},raw{4*n+2}')
        put(f'mad.lo.s32 v,raw{4*n+1},2,v')
        put(f'setp.eq.s32 p,raw{4*n+3},0')
        put(f'@p bra next{n}')
        put('setp.lt.s32 p,v,t')
        put('setp.gt.s32 q,v,u')
        for h in range(3):
            put(f'@p mov.s32 lo{h},raw{4*n+h}')
            put(f'@q mov.s32 hi{h},raw{4*n+h}')
        put('min.s32 t,t,v')
        put('max.s32 u,u,v')
        code.append(f'next{n}:')
    put('mov.f32 norm,0.0')
    for h in range(3):
        for ep in ('hi','lo'):
            put(f'and.b32 t,{ep}{h},254')
            put(f'shr.u32 u,{ep}{h},7')
            put(f'or.b32 {ep}{h},t,u')
        put(f'sub.s32 t,hi{h},lo{h}')
        put(f'cvt.rn.f32.s32 D{h},t')
        put(f'cvt.rn.f32.s32 low{h},lo{h}')
        put(f'fma.rn.f32 norm,D{h},D{h},norm')
    put('max.f32 norm,norm,1.0')
    put('div.approx.f32 scale,3.0,norm')
    put('mov.u64 idx,0')
    put('setp.eq.s32 q,raw3,255')
    for n in range(16):
        put('mov.f32 dot,0.0')
        for h in range(3):
            put(f'sub.f32 tmp,pixel{4*n+h},low{h}')
            put(f'fma.rn.f32 dot,tmp,D{h},dot')
        put('mul.f32 dot,dot,scale')
        put('cvt.rni.s32.f32 i,dot')
        put('max.s32 i,i,0')
        put('min.s32 i,i,3')
        if not n:put('setp.ge.s32 flip,i,2')
        put('sub.s32 j,3,i')
        put('selp.s32 j,j,i,flip')
        put('cvt.u64.u32 word,j')
        put(f'shl.b64 word,word,{2 if not n else 2*n+1}')
        put('or.b64 idx,idx,word')
        if n:
            put(f'setp.ne.s32 p,raw{4*n+3},raw3')
            put('selp.u64 word,3,0,p')
            put(f'shl.b64 word,word,{32+2*n}')
            put('or.b64 idx,idx,word')
    put('mov.u64 bits,32')
    for h in range(3):
        for j,(a,b) in enumerate([('hi','lo'),('lo','hi')]):
            put(f'selp.s32 t,{a}{h},{b}{h},flip')
            put('shr.u32 t,t,1')
            put('cvt.u64.u32 word,t')
            put(f'shl.b64 word,word,{8+14*h+j*7}')
            put('or.b64 bits,bits,word')
    put('selp.u64 word,255,65280,q')
    put('shl.b64 word,word,50')
    put('or.b64 bits,bits,word')
    put('@!q or.b64 idx,idx,3')
    put('st.global.v2.u64 [b],{bits,idx}')
    put('mov.s32 t,0')
    put('st.global.u32 [scratch],t')
    put('ret')
    from .subsets import partitions
    return '\n'.join(code)+'\n}\n'+partitions()
