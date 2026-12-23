# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Geo58 GPU sidecars. DDS is authoritative for Geo58/3."""
from .i18n import tr
from collections import Counter
from functools import lru_cache
from pathlib import Path
import ctypes as ct
import os
import struct
import io
import numpy as np
from .engine import check, span, strips

FORMATS=('None','BC1','BC3','BC7')
QUALITY=('Fast','Normal','High','Ultra')
BYTES={'None':1048576,'BC1':131072,'BC3':262144,'BC7':262144}
DIRS={'BC1':'gpu_bc1','BC3':'gpu','BC7':'gpu_bc7'}
NAMES={v:k for k,v in DIRS.items()}

def policy(c):
    mode=c.get('compression','BC3' if c.get('bc3') else 'None')
    q=c.get('quality','Normal')
    cut=c.get('farZoom',14)
    rules=c.get('rules',[]) if mode=='Hybrid' else []
    check(mode in FORMATS+('Hybrid',) and q in QUALITY,tr('Unsupported compression format or quality.'))
    check(0<=cut<=17,tr('Set the distant-level limit between Z0 and Z17.'))
    for r in rules:
        w,s,e,n=r['bounds']
        check(-180<=w<e<=180 and -90<=s<n<=90 and 0<=r['lo']<=r['hi']<=18
              and r['format'] in FORMATS,tr('Check the bounds and levels of the compression regions.'))
    only=c.get('ddsOnly',False)
    check(isinstance(only,bool),tr('DDS storage setting error'))
    if only:
        check(mode!='None',tr('Lossless imagery requires PNG.'))
        check(all(r['format']!='None' for r in rules),
              tr('A lossless region is defined. Turn off DDS only, or change that region to BC7 or another format.'))
    return dict(compression=mode,quality=q,farZoom=cut,rules=rules,ddsOnly=only)

def base_format(p,z):
    if p['compression']!='Hybrid':return p['compression']
    if z==18:return 'BC7' if p.get('ddsOnly') else 'None'
    return 'BC1' if z<=p['farZoom'] else 'BC7'

def at(p,z,x,y):
    for rule in reversed(p['rules']):
        if rule['lo']<=z<=rule['hi']:
            l,t,r,b=span(rule['bounds'],z)
            if l<=x<=r and t<=y<=b:return rule['format']
    return base_format(p,z)

def estimate(c,boxes,focus):
    # Split only at rule boundaries, not at individual tiles. Last drawn region wins.
    p=policy(c)
    counts=Counter()
    for z in list(range(c['ilo'],c['ihi']+1))+([18] if focus else []):
        rects=[span(r['bounds'],z) for r in p['rules'] if r['lo']<=z<=r['hi']]
        for y0,y1,runs in strips(focus if z==18 else boxes,z):
            ys=sorted({y0,y1}|{v for l,t,r,b in rects for v in (t,b+1) if y0<v<y1})
            for a,b in zip(ys,ys[1:]):
                for x,r in runs:
                    xs=sorted({x,r+1}|{v for l,t,h,k in rects if t<=a<=k for v in (l,h+1) if x<v<=r})
                    for i,j in zip(xs,xs[1:]):
                        counts[at(p,z,i,a)]+=(b-a)*(j-i)
    return dict(counts)

def memory(counts):
    before=sum(counts.values())*BYTES['None']
    after=sum(BYTES[k]*n for k,n in counts.items())
    return dict(before=before,after=after,saving=round(100*(1-after/before),2) if before else 0.)

def human(value):
    return ('%.2f GiB'%(value/2**30)) if value>=2**30 else ('%.2f MiB'%(value/2**20))

class Surface(ct.Structure):
    _fields_=[('ptr',ct.c_void_p),('w',ct.c_int32),('h',ct.c_int32),('stride',ct.c_int32)]

class Settings(ct.Structure):
    _fields_=[('modes',ct.c_bool*4),('iterations',ct.c_int32*8),('skip2',ct.c_bool),
              ('thresholds',ct.c_int32*3),('channel0',ct.c_int32),('refine',ct.c_int32),
              ('channels',ct.c_int32)]

def dll_path(root=''):
    base=root or os.environ.get('UE58_ROOT',r'C:\Program Files\Epic Games\UE_5.8')
    return Path(base)/'Engine/Binaries/ThirdParty/Intel/ISPCTexComp/Win64-Release/ispc_texcomp.dll'

@lru_cache(maxsize=4)
def library(root=''):
    file=dll_path(root)
    check(os.name=='nt' and file.is_absolute() and file.is_file(),
          tr('Set the UE_5.8 installation folder to use BC7. ')+str(file))
    try:
        dll=ct.CDLL(str(file))
        dll.CompressBlocksBC7.argtypes=(ct.POINTER(Surface),ct.c_void_p,ct.POINTER(Settings))
        dll.CompressBlocksBC7.restype=None
        for alpha in ('','alpha_'):
            for profile in ('veryfast','fast','basic','slow'):
                fn=getattr(dll,'GetProfile_'+alpha+profile)
                fn.argtypes=(ct.POINTER(Settings),)
                fn.restype=None
        return dll
    except (OSError,AttributeError) as exc:
        raise ValueError(tr('The UE Intel BC7 encoder could not be loaded. ')+str(exc)) from exc

def bc7(rgba,quality,root):
    dll=library(root)
    profile=('veryfast','fast','basic','slow')[QUALITY.index(quality)]
    alpha='alpha_' if rgba[:,:,3].min()<255 else ''
    settings=Settings()
    getattr(dll,'GetProfile_'+alpha+profile)(ct.byref(settings))
    surface=Surface(rgba.ctypes.data,512,512,2048)
    dst=np.empty(262144,dtype='u1')
    dll.CompressBlocksBC7(ct.byref(surface),dst.ctypes.data,ct.byref(settings))
    return wrap_bc7(dst.tobytes())


def wrap_bc7(dst):
    # DDS_HEADER and DDS_HEADER_DXT10. BC7_UNORM_SRGB, 2D, one slice, one mip.
    fields=[124,0x81007,512,512,len(dst),0,1]+[0]*11+[32,4,0x30315844]+[0]*5+[0x1000]+[0]*4
    return b'DDS '+struct.pack('<31I',*fields)+struct.pack('<5I',99,3,0,1,0)+dst

def legacy_blocks(rgba,fmt,quality):
    from PIL import Image
    bc1=fmt=='BC1'
    code='DXT1' if bc1 else 'DXT5'
    block=8 if bc1 else 16
    def pack(a):
        out=io.BytesIO()
        im=Image.fromarray(a)
        if bc1:im=im.convert('RGB')
        im.save(out,format='DDS',pixel_format=code)
        return out.getvalue()
    raw=pack(rgba)
    if quality=='Fast':return raw
    # Try alternate endpoint spans, retaining the lowest RGB error per 4x4 block.
    # Alpha is unchanged in all BC3 trials. BC1 is reserved for opaque colour.
    original=rgba[:,:,:3].astype('f4')
    mean=original.reshape(128,4,128,4,3).mean(axis=(1,3)).repeat(4,0).repeat(4,1)
    diff=original-mean
    def cost(data):
        decoded=Image.frombytes('RGBA',(512,512),data[128:],'bcn',1 if bc1 else 3)
        err=original-np.asarray(decoded)[:,:,:3]
        return (err*err).reshape(128,4,128,4,3).sum(axis=(1,3,4)).ravel()
    best=np.frombuffer(raw,dtype='u1',offset=128).reshape(-1,block).copy()
    loss=cost(raw)
    trial=rgba.copy()
    for scale in (.88,1.10,.76,.94,1.04,.68)[:{'Normal':1,'High':3,'Ultra':6}[quality]]:
        trial[:,:,:3]=np.clip(mean+scale*diff+.5,0,255)
        other=pack(trial)
        score=cost(other)
        select=score<loss
        best[select]=np.frombuffer(other,dtype='u1',offset=128).reshape(-1,block)[select]
        loss[select]=score[select]
    return raw[:128]+best.tobytes()

def validate(path,fmt):
    with path.open('rb') as f:h=f.read(148)
    validate_header(h,path.stat().st_size,fmt,path.name)

def validate_header(h,size,fmt,name):
    offset=148 if fmt=='BC7' else 128
    check(size==offset+BYTES[fmt] and h[:4]==b'DDS ' and len(h)==148
          and struct.unpack_from('<II',h,12)==(512,512)
          and h[84:88]=={'BC1':b'DXT1','BC3':b'DXT5','BC7':b'DX10'}[fmt]
          and (fmt!='BC7' or struct.unpack_from('<5I',h,128)==(99,3,0,1,0)),
          tr('Invalid {0} DDS · {1}',fmt,name))

def encode(path,channels,fmt,quality,root='',backend=None):
    arr=np.ascontiguousarray(channels.transpose(1,2,0))
    check(arr.shape==(512,512,4) and arr.dtype==np.uint8,tr('A 512×512 RGBA8 input is required.'))
    if fmt=='BC7':
        data=backend.compress(arr,quality) if backend else bc7(arr,quality,root)
    else:data=legacy_blocks(arr,fmt,quality)
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(data)
    validate(path,fmt)
