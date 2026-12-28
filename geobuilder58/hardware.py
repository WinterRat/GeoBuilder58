# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Local workstation inventory. Only the build worker opens a temporary CUDA context."""
import os,platform
from functools import lru_cache
from .cpu import detect,classes
from .memory import physical
from .i18n import tr

@lru_cache(maxsize=1)
def cpu_name():
    if os.name=='nt':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r'HARDWARE\DESCRIPTION\System\CentralProcessor\0') as k:
                return winreg.QueryValueEx(k,'ProcessorNameString')[0].strip()
        except OSError:pass
    return platform.processor() or platform.machine()

def cpu_info():
    groups=detect()
    logical=sum(map(len,groups)) or os.cpu_count() or 1
    cores=len(groups)
    if not groups and os.name=='nt':
        # Multiple Windows processor groups. No single-group affinity masks.
        try:
            import ctypes as ct,struct
            k=ct.WinDLL('kernel32')
            n=ct.c_uint32()
            k.GetLogicalProcessorInformationEx(0,None,ct.byref(n))
            buf=ct.create_string_buffer(n.value)
            if k.GetLogicalProcessorInformationEx(0,buf,ct.byref(n)):
                pos=count=0
                while pos<n.value:
                    size=struct.unpack_from('<I',buf,pos+4)[0]
                    if size<8:break
                    count+=1
                    pos+=size
                if pos==n.value:
                    logical=k.GetActiveProcessorCount(0xffff) or logical
                    cores=min(count,logical)
        except (OSError,ValueError,AttributeError,struct.error):pass
    p,e=classes()
    ram=physical() or (None,None)
    return dict(cpu=cpu_name(),physicalCores=cores or None,logicalThreads=logical,
        pThreads=len(p),eThreads=len(e),ramMiB=ram[0],availableMiB=ram[1])

def is_a6000(name):
    return 'RTX A6000' in name.upper().split(' LAPTOP')[0]

def preferred(devs,chosen=None):
    if chosen is not None:
        for d in devs:
            if d[0]==chosen:return d
    return next((d for d in devs if is_a6000(d[1])),devs[0] if devs else None)

def gpu_info(ordinal):
    from .cuda_bc7 import driver,devices,P,I,Z,ptr
    selected=next((d for d in devices() if d[0]==ordinal),None)
    if selected is None:raise RuntimeError('CUDA device unavailable')
    api=driver()
    d,sm=I(),I()
    api.DeviceGet(ptr(d),ordinal)
    api.DeviceGetAttribute(ptr(sm),16,d)
    ctx=P()
    free,total=Z(),Z()
    api.CtxCreate_v2(ptr(ctx),4,d)
    try:api.MemGetInfo_v2(ptr(free),ptr(total))
    finally:api.CtxDestroy_v2(ctx)
    return dict(ordinal=ordinal,gpu=selected[1],compute=f'{selected[2]}.{selected[3]}',multiprocessors=sm.value,
                totalVRAMMiB=total.value>>20,freeVRAMMiB=free.value>>20)

def inventory(c):
    h=cpu_info()
    if any(c.get(k,'cpu')!='cpu' for k in ('rasterBackend','bc7Backend')):
        try:h.update(gpu_info(int(c.get('cudaDevice',0))))
        except (RuntimeError,OSError,AttributeError,ValueError) as exc:h['probeError']=str(exc)[:180]
    return h

def plan(c,h):
    from .performance import pools
    cpu=h['logicalThreads']
    free=h.get('availableMiB')
    card=h.get('gpu','')
    a6000=is_a6000(card)
    v=h.get('freeVRAMMiB',0)
    fast=bool(card and v>=8192 and h.get('multiprocessors',0)>=64)
    ceiling=48 if a6000 and (fast or h.get('estimate')) else 32 if card else 60
    threads=max(1,min(cpu,ceiling,(free//384 if free is not None else cpu)))
    p=pools(c,threads)
    if card and not h.get('estimate'):
        # Under pressure shrink pinned buffers and stream count before reserving pages.
        cap=1 if v<2048 else 2 if v<4096 else 4 if v<8192 else 8
        if free is not None and free<4096:cap=min(2,cap)
        p['lanes']=min(cap,threads,p['lanes'])
        p['encoders']=min(cap,p['encoders'])
        p['readers']=min(cap,threads,p['readers'])
        p['batch']=min(p['batch'],{1:1,2:4,4:8,8:16}[cap])
    p['writers']=min(threads,p['writers'])
    if p['png']:p['png']=min(threads,p['png'])
    return p

def summary(h):
    msg=h['cpu']+' · '+tr('{0} cores / {1} threads',h['physicalCores'] or '?',h['logicalThreads'])
    if h.get('gpu'):
        msg+=f"\n{h['gpu']} · SM {h['compute']} · "+tr('VRAM {0:.1f}/{1:.1f} GiB free',h['freeVRAMMiB']/1024,h['totalVRAMMiB']/1024)
    return msg

