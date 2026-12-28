# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Size the pipeline for this machine. One switch replaces every manual thread and CUDA setting."""
from .i18n import tr
import os
from .cpu import detect
from .memory import physical


def profile(c,logical=None,ram=None):
    """Return pool sizes. Threads that mostly wait for the GPU or the disk are extra to the CPU count."""
    logical=logical or os.cpu_count() or 4
    ram=ram or physical()
    gpu=c.get('rasterBackend','cpu')!='cpu' or c.get('bc7Backend','cpu')!='cpu'
    # Beyond 32 workers Python's interpreter lock costs more than extra decoding gains.
    tile=min(logical,32 if gpu else 60)
    if ram:tile=min(tile,max(2,ram[1]//256))
    return pools(c,max(2,tile))


def pools(c,tile):
    lanes=min(8,max(2,tile//3))
    return dict(tile=tile,lanes=lanes,encoders=min(4,max(1,tile//4)),readers=min(8,max(2,tile//3)),
                writers=min(12,max(2,tile//2)),png=0 if c.get('ddsOnly') else max(2,tile*3//4),
                batch=16 if tile>=12 else 8 if tile>=6 else 4)


def apply(c):
    """Resolve the automatic mode into the private keys read by the pipeline."""
    if not c.get('maxPerf'):return c
    from .hardware import inventory,plan,is_a6000
    h=inventory(c)
    p=plan(c,h)
    h['profile']='RTX A6000' if is_a6000(h.get('gpu','')) else 'adaptive'
    c=dict(c,_hardware=h,threads=p['tile'],cores=h.get('physicalCores') or 0,pngThreads=p['png'],tileBatch=p['batch'],cudaStreams=0,
           autoTune=False,directGPU=True)
    if c.get('vramMiB')!=0:c['vramMiB']=-2
    if c.get('cacheMiB')==0 and h.get('availableMiB') and h['profile']=='RTX A6000':
        c['cacheMiB']=max(256,min(24576,h['availableMiB']//5))
    return attach(c,p)


def attach(c,p):
    c['_pools']=p
    c['_lanes'],c['_encoders'],c['_readers']=p['lanes'],p['encoders'],p['readers']
    c['_depth']=max(4*p['batch'],3*p['tile'])
    return c


def processes(c,tiles,logical=None,ram=None):
    """How many processes should prepare the current raster stage. 1 keeps them in this process."""
    asked=int(c.get('processes',1))
    if asked==1 or c.get('worldB'):return 1
    if asked>1:return min(asked,8) if tiles>=16*asked else 1
    hw=c.get('_hardware',{})
    if hw:
        logical=c['threads']
        if hw.get('freeVRAMMiB',8192)<4096:return 1
    if tiles<3000:return 1      # shorter than the time the processes need to start
    logical=logical or os.cpu_count() or 4
    ram=ram or physical()
    n=min(6,(min(logical,64) if c.get('maxPerf') else int(c.get('threads',1)))//8)
    if ram:n=min(n,ram[1]//3072)
    return max(1,n)


def share(c,n,cpus=(),cache=0,logical=None):
    """Settings for each of n processes. Together they use the threads of a single build."""
    total=min(logical or os.cpu_count() or 4,64) if c.get('maxPerf') else int(c.get('threads',1))
    if c.get('_hardware'):total=c['threads']
    out=[]
    for k in range(n):
        p=pools(c,max(1,total//n+int(k<total%n)))
        if c.get('_hardware'):
            for key in ('lanes','encoders','readers'):
                p[key]=min(p[key],max(1,(c['_pools'][key]+n-1)//n))
        streams=int(c.get('cudaStreams',0))
        if streams:p['lanes']=p['encoders']=max(1,-(-streams//n))
        if c.get('pngThreads') and p['png'] and not c.get('maxPerf'):p['png']=max(1,int(c['pngThreads'])//n)
        d={key:v for key,v in c.items() if not key.startswith('_')}
        d.update(threads=p['tile'],tileBatch=int(c.get('tileBatch',0)) or p['batch'],autoTune=False,
                 cacheMiB=max(256,int(cache//n)) if cache else -1,_share=n,_first=k*(total//n)+min(k,total%n),_cpus=list(cpus))
        if not cpus:
            cpus=tuple(i for group in detect() for i in group)
        if len(cpus)>=n:
            # Stripe P and E cores across workers, instead of giving every process one mask.
            d['_cpus']=list(cpus[k::n])
        out.append(attach(d,p))
    return out


def label(c):
    h=c.get('_estimate')
    if h:
        from .hardware import plan
        p=plan(c,h)
        c=dict(c,threads=p['tile'],_hardware=h)
    else:p=profile(c)
    many=processes(dict(c,maxPerf=True),1<<30) if c.get('processes')!=1 else 1
    text=tr('Tile threads {0} · writer threads {1}',p['tile'],p['writers'])
    if p['png']:text+=f" · PNG {p['png']}"
    if many>1:text+=tr('\nLarge builds: up to {0} raster processes',many)
    if c.get('rasterBackend','cpu')!='cpu':text+=tr('\nGPU: {0} compositing · {1} compression streams · batch of {2}',p['lanes'],p['encoders'],p['batch'])
    return text
