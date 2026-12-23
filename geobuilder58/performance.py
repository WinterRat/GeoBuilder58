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
    tile=max(2,tile)
    lanes=min(8,max(2,tile//3))
    return dict(tile=tile,lanes=lanes,encoders=min(4,max(1,tile//4)),readers=min(8,max(2,tile//3)),
                writers=min(12,max(2,tile//2)),png=0 if c.get('ddsOnly') else max(2,tile*3//4),
                batch=16 if tile>=12 else 8 if tile>=6 else 4)


def apply(c):
    """Resolve the automatic mode into the private keys read by the pipeline."""
    if not c.get('maxPerf'):return c
    p=profile(c)
    c=dict(c,threads=p['tile'],cores=len(detect()),pngThreads=p['png'],tileBatch=p['batch'],cudaStreams=0,
           autoTune=False,directGPU=True)
    if c.get('vramMiB')!=0:c['vramMiB']=-2
    c['_pools']=p
    c['_lanes'],c['_encoders'],c['_readers']=p['lanes'],p['encoders'],p['readers']
    c['_depth']=max(4*p['batch'],3*p['tile'])
    return c


def label(c):
    p=profile(c)
    text=tr('Tile threads {0} · writer threads {1}',p['tile'],p['writers'])
    if p['png']:text+=f" · PNG {p['png']}"
    if c.get('rasterBackend','cpu')!='cpu':text+=tr('\nGPU: {0} compositing · {1} compression streams · batch of {2}',p['lanes'],p['encoders'],p['batch'])
    return text
