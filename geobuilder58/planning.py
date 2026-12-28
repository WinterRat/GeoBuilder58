# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Geo58/2 layer planning. Counts are computed by row intervals, not by enumerating pixels."""
from .i18n import tr
from .engine import check,intersection,tile_count,span,rows
import math
from . import codec

def suggest(info):
    w,s,e,n=info['bounds']
    out={}
    for key,side,limit in [('dem',256,18),('image',512,17)]:
        chosen=[v for v,b in zip(info[key+'Steps'],info[key+'Boxes'])
                if any(intersection(b,c) for c in info['boxes'])]
        step=min(chosen)
        hi=max(0,min(limit,round(math.log2(180/(side*step)))))
        lo=min(hi,max(0,math.floor(math.log2(180/max(e-w,n-s)))))
        out[key]=(lo,hi,step)
    return out

def plan(c,boxes):
    dl,dh=c['lo'],c['hi']
    il,ih=c['ilo'],c['ihi']
    check(0<=dl<=dh<=18,tr('Set DEM levels within Z0–18, minimum ≤ maximum.'))
    check(0<=il<=ih<=17,tr('Regular imagery covers Z0–17. Define a separate detail area for Z18.'))
    check(c.get('filter','bilinear') in ('bilinear','cubic','lanczos'),tr('Invalid image filter.'))
    focus=[]
    if c.get('detail'):
        check(ih==17,tr('Z18 detail areas need the highest image level set to Z17.'))
        focus=[area for b in boxes for zone in c['detail'] if (area:=intersection(b,zone))]
        check(focus,tr('The detail areas do not overlap the output extent.'))
    dt=tile_count(boxes,dict(lo=dl,hi=dh))
    it=tile_count(boxes,dict(lo=il,hi=ih))
    ft=tile_count(focus,dict(lo=18,hi=18)) if focus else 0
    di=257*257*5+16384
    counts=codec.estimate(c,boxes,focus)
    check(sum(counts.values())==it+ft,tr('Compression estimate does not match the tile count'))
    gpu=sum((codec.BYTES[k]+4096)*n for k,n in counts.items() if k!='None')
    png=0 if c.get('ddsOnly') else (it+ft)*(512*512*4+24576)
    dds=sum((codec.BYTES[k]+(148 if k=='BC7' else 128))*n for k,n in counts.items() if k!='None')
    return dict(ddsBytes=dds,terrainCount=dt,imageCount=it+ft,detailCount=ft,tiles=dt+it+ft,focus=focus,
                formatCounts=counts,gpuMemory=codec.memory(counts),reserve=dt*di+png+gpu)

def jobs(c,boxes,p,kind=None):
    """All jobs in level and row order, or only levels with terrain or without it."""
    for z in range(min(c['lo'],c['ilo']),19):
        terrain=c['lo']<=z<=c['hi']
        imagery=c['ilo']<=z<=c['ihi'] or (z==18 and p['focus'])
        if not terrain and not imagery: continue
        if kind and (kind=='terrain')!=terrain: continue
        for y,xs in rows(boxes if terrain or z<18 else p['focus'],z):
            for x in xs:
                # Z18 is tile-aligned. A terrain Z18 export can extend beyond the image ROI.
                photo=bool(imagery)
                if z==18 and terrain and photo:
                    photo=any(l<=x<=r and t<=y<=bt for l,t,r,bt in (span(b,18) for b in p['focus']))
                yield z,x,y,terrain,photo

def write_bc3(path,im):
    from PIL import Image
    import numpy as np
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        Image.fromarray(np.ascontiguousarray(im.transpose(1,2,0))).save(
            path,format='DDS',pixel_format='DXT5')
        validate_bc3(path)
    except Exception as exc:
        raise ValueError(tr('BC3 DDS creation failed. Check that Pillow can write DXT5, or turn BC3 off. ')+str(exc)) from exc

def validate_bc3(path):
    import struct
    with path.open('rb') as stream:
        h=stream.read(128)
    check(path.stat().st_size==262272 and h[:4]==b'DDS ' and h[84:88]==b'DXT5'
          and struct.unpack_from('<II',h,12)==(512,512),tr('Invalid BC3 DDS · ')+path.name)
