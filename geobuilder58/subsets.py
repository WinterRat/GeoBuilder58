# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Additional BC7 encodings. The first 16 standard two-subset patterns
have fix-up texels 0 and 15. Each CTA compares 16 partitions x 4 parity pairs.
"""
def partitions():
    masks=(0xcccc,0x8888,0xeeee,0xecc8,0xc880,0xfeec,0xfec8,0xec80,
           0xc800,0xffec,0xfe80,0xe800,0xffe8,0xff00,0xfff0,0xf000)
    parts=['.const .align 4 .u32 masks[16]={'+','.join(map(str,masks))+'};',"""
.visible .entry split(.param .u64 src2, .param .u64 dst2, .param .u32 level2, .param .u32 indirect){
.reg .pred p,q,side,flip;
.reg .s32 c,score,old,tid,lane,n,t,u,v,h,mask,bit,part,offset,par,anchor,lo,hi,idx,w,lum,mode,start,step;
.reg .s32 low<3>,high<3>,raw<3>,delta<3>;
.reg .f32 f,g,len,dot;
.reg .u64 a,b,o,L,H,word,indices;
.shared .align 4 .u32 winner;
ld.param.u64 a,[src2];
ld.param.u64 b,[dst2];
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
mov.u32 tid,%ctaid.x;
mov.u32 lane,%tid.x;
shr.u32 t,tid,7;
and.b32 u,tid,127;
mul.lo.s32 t,t,8192;
mad.lo.s32 t,u,16,t;
cvt.u64.u32 o,t;
add.u64 a,a,o;
mul.wide.u32 tileOffset,tid,4;
add.u64 scratch,scratch,tileOffset;
mul.wide.u32 o,tid,16;
add.u64 b,b,o;
ld.global.u32 old,[scratch];
setp.eq.s32 p,old,0;
@p ret;
setp.eq.s32 p,lane,0;
shl.b32 t,old,6;
@p st.shared.u32 [winner],t;
bar.sync 0;
and.b32 part,lane,15;
mul.wide.u32 o,part,4;
mov.u64 word,masks;
add.u64 word,word,o;
ld.const.u32 mask,[word];
shl.b32 t,part,2;
or.b32 t,t,2;
cvt.u64.u32 L,t;
mov.u64 H,0;
mov.s32 score,0;
mov.s32 bit,0;
subset:
mov.s32 lo,1024;
mov.s32 hi,-1;
mov.s32 n,0;
mov.s32 anchor,0;
"""]
    def emit(s):parts.append(s+';')
    def load():
        for line in ['shr.u32 t,n,2','and.b32 u,n,3','mad.lo.s32 t,t,512,u',
                     'mul.wide.u32 o,t,4','add.u64 o,a,o','ld.global.u32 c,[o]']:
            emit(line)
        for h in range(3):emit(f'bfe.u32 raw{h},c,{8*h},8')
    def pixel_loop(name):
        parts.append(name+':')
        emit('bfe.u32 t,mask,n,1')
        emit('setp.ne.s32 p,t,bit')
        emit('@p bra skip'+name)
        load()
    def finish(name):
        parts.append('skip'+name+':')
        emit('add.s32 n,n,1')
        emit('setp.lt.s32 p,n,16')
        emit('@p bra '+name)
    pixel_loop('range')
    emit('add.s32 lum,raw0,raw2')
    emit('mad.lo.s32 lum,raw1,2,lum')
    emit('setp.lt.s32 p,lum,lo')
    emit('setp.gt.s32 q,lum,hi')
    for h in range(3):
        emit(f'@p mov.s32 low{h},raw{h}')
        emit(f'@q mov.s32 high{h},raw{h}')
    emit('min.s32 lo,lo,lum')
    emit('max.s32 hi,hi,lum')
    finish('range')
    emit('add.s32 t,bit,4')
    emit('bfe.u32 par,lane,t,1')
    emit('mov.s32 lum,0')
    for h in range(3):
        for a in ('low','high'):
            r=a+str(h)
            emit(f'shr.u32 t,{r},7')
            emit(f'sub.s32 {r},{r},t')
            emit(f'mad.lo.s32 {r},par,-2,{r}')
            emit(f'add.s32 {r},{r},2')
            emit(f'shr.u32 {r},{r},2')
            emit(f'min.s32 {r},{r},63')
            emit(f'shr.u32 t,{r},5')
            emit('mad.lo.s32 t,par,2,t')
            emit(f'mad.lo.s32 {r},{r},4,t')
        emit(f'sub.s32 delta{h},high{h},low{h}')
        emit(f'mad.lo.s32 lum,delta{h},delta{h},lum')
    emit('max.s32 lum,lum,1')
    emit('cvt.rn.f32.s32 len,lum')
    emit('div.approx.f32 len,7.0,len')
    emit('mov.s32 n,0')
    emit('mov.u64 indices,0')
    emit('mov.u64 word,0')
    pixel_loop('assign')
    emit('mov.s32 lum,0')
    for h in range(3):
        emit(f'sub.s32 t,raw{h},low{h}')
        emit(f'mad.lo.s32 lum,t,delta{h},lum')
    emit('cvt.rn.f32.s32 dot,lum')
    emit('mul.f32 dot,dot,len')
    emit('cvt.rni.s32.f32 idx,dot')
    emit('max.s32 idx,idx,0')
    emit('min.s32 idx,idx,7')
    emit('mad.lo.s32 w,idx,64,3')
    emit('div.u32 w,w,7')
    for h in range(3):
        emit(f'mad.lo.s32 t,w,delta{h},32')
        emit('shr.s32 t,t,6')
        emit(f'add.s32 t,t,low{h}')
        emit(f'sub.s32 t,t,raw{h}')
        emit('mad.lo.s32 score,t,t,score')
    emit('mad.lo.s32 t,n,3,17')
    emit('max.s32 t,t,18')
    emit('cvt.u64.u32 o,idx')
    emit('shl.b64 o,o,t')
    emit('or.b64 indices,indices,o')
    emit('mov.u64 o,7')
    emit('shl.b64 o,o,t')
    emit('or.b64 word,word,o')
    emit('mul.lo.s32 t,bit,15')
    emit('setp.eq.s32 p,n,t')
    emit('@p mov.s32 anchor,idx')
    finish('assign')
    emit('setp.ge.s32 flip,anchor,4')
    emit('@flip xor.b64 indices,indices,word')
    emit('or.b64 H,H,indices')
    emit('cvt.u64.u32 word,par')
    emit('add.s32 t,bit,16')
    emit('shl.b64 word,word,t')
    emit('or.b64 H,H,word')
    # Place the endpoint fields independently for each subset to cover the word boundary.
    for sub in (0,1):
        emit(f'setp.eq.s32 p,bit,{sub}')
        for h in range(3):
            for j,(a,b) in enumerate([('high','low'),('low','high')]):
                off=8+24*h+12*sub+6*j
                emit(f'selp.s32 u,{a}{h},{b}{h},flip')
                emit('shr.u32 u,u,2')
                emit('cvt.u64.u32 word,u')
                if off<64:
                    emit(f'shl.b64 o,word,{off}')
                    emit('@p or.b64 L,L,o')
                if off>=64:
                    emit(f'shl.b64 o,word,{off-64}')
                    emit('@p or.b64 H,H,o')
                elif off>58:
                    emit(f'shr.u64 o,word,{64-off}')
                    emit('@p or.b64 H,H,o')
    parts.append("""
add.s32 bit,bit,1;
setp.lt.s32 p,bit,2;
@p bra subset;
mad.lo.s32 score,score,64,lane;
atom.shared.min.u32 t,[winner],score;
bar.sync 0;
ld.shared.u32 t,[winner];
setp.eq.s32 p,t,score;
@p st.global.v2.u64 [b],{L,H};
ret;
}
""")
    return '\n'.join(parts)
