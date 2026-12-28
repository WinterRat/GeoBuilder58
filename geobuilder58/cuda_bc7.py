# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""CUDA Driver API. A private context is pushed on the calling worker only during encoding."""
from .i18n import tr
import ctypes as ct
import os
from functools import lru_cache
from threading import Lock
from queue import LifoQueue
from contextlib import contextmanager
from types import SimpleNamespace
import numpy as np
from . import codec

P=ct.c_void_p
U=ct.c_uint
I=ct.c_int
D=ct.c_uint64
Z=ct.c_size_t
ptr=ct.byref


@lru_cache(maxsize=1)
def driver():
    if ct.sizeof(P)!=8:raise RuntimeError(tr('64-bit QGIS is required.'))
    lib=ct.WinDLL('nvcuda.dll',winmode=0x800) if os.name=='nt' else ct.CDLL('libcuda.so.1')
    def bind(name,*types):
        fn=getattr(lib,'cu'+name)
        fn.argtypes=types
        fn.restype=I
        def call(*args):
            code=fn(*args)
            if code:
                msg=ct.c_char_p()
                lib.cuGetErrorString(code,ptr(msg))
                raise RuntimeError(f'cu{name} [{code}] '+(msg.value or b'CUDA error').decode(errors='replace'))
        setattr(lib,name,call)
    bind('Init',U)
    bind('DeviceGetCount',P)
    bind('DeviceGet',P,I)
    bind('DeviceGetName',P,I,I)
    bind('DeviceGetAttribute',P,I,I)
    bind('CtxCreate_v2',P,U,I)
    bind('CtxDestroy_v2',P)
    bind('CtxPushCurrent_v2',P)
    bind('CtxPopCurrent_v2',P)
    bind('ModuleLoadData',P,P)
    bind('ModuleGetFunction',P,P,ct.c_char_p)
    bind('MemsetD8_v2',D,ct.c_ubyte,Z)
    bind('MemAlloc_v2',P,Z)
    bind('MemGetInfo_v2',P,P)
    bind('MemFree_v2',D)
    bind('MemcpyDtoDAsync_v2',D,D,Z,P)
    bind('MemcpyHtoD_v2',D,P,Z)
    bind('MemcpyDtoH_v2',P,D,Z)
    bind('LaunchKernel',P,U,U,U,U,U,U,U,P,P,P)
    bind('StreamCreate',P,U)
    bind('StreamSynchronize',P)
    bind('MemHostAlloc',P,Z,U)
    bind('MemFreeHost',P)
    bind('MemcpyHtoDAsync_v2',D,P,Z,P)
    bind('MemcpyDtoHAsync_v2',P,D,Z,P)
    bind('MemsetD8Async',D,ct.c_ubyte,Z,P)
    lib.Init(0)
    return lib


def devices():
    lib=driver()
    count=I()
    lib.DeviceGetCount(ptr(count))
    out=[]
    for n in range(count.value):
        d,major,minor=I(),I(),I()
        name=ct.create_string_buffer(256)
        lib.DeviceGet(ptr(d),n)
        lib.DeviceGetName(name,len(name),d)
        lib.DeviceGetAttribute(ptr(major),75,d)
        lib.DeviceGetAttribute(ptr(minor),76,d)
        if major.value>=7:
            out.append((n,name.value.decode(errors='replace'),major.value,minor.value))
    return out


def batch_size(c):
    n=int(c.get('tileBatch',0))
    if not 0<=n<=16:raise ValueError(tr('Tile batch size must be automatic or 1 to 16.'))
    if n:return n
    from .memory import physical
    ram=physical()
    if ram and ram[1]<2048:return 1
    threads=int(c.get('threads',1))
    return 4 if threads>=8 else 2 if threads>=3 else 1


class Streams:
    """Private buffers stay leased until their nonblocking stream finishes."""
    def __init__(self,api,ctx):
        self.api,self.ctx=api,ctx
        self.host=[]
        self.available=LifoQueue()

    def pinned(self,size):
        p=P()
        self.api.MemHostAlloc(ptr(p),size,0)
        self.host.append(p)
        return p

    def alloc(self,size):
        d=D()
        self.api.MemAlloc_v2(ptr(d),size)
        return d

    def add(self,src,dst,table=0):
        stream=P()
        self.api.StreamCreate(ptr(stream),1)
        slot=SimpleNamespace(stream=stream,src=self.alloc(src),dst=self.alloc(dst),
            upload=self.pinned(src),download=self.pinned(dst),
            table=self.alloc(table) if table else None)
        self.available.put(slot)

    def add_upload(self,size):
        """Pinned transfer buffer only. Used by source readers, never by kernels."""
        stream=P()
        self.api.StreamCreate(ptr(stream),1)
        self.available.put(SimpleNamespace(stream=stream,upload=self.pinned(size)))

    @contextmanager
    def lease(self):
        from queue import Empty
        from .engine import check_stop
        while True:
            check_stop()
            try:
                slot=self.available.get(timeout=.05)
                break
            except Empty:pass
        try:
            self.api.CtxPushCurrent_v2(self.ctx)
            try:
                yield slot
            except BaseException:
                self.api.StreamSynchronize(slot.stream)
                raise
            finally:self.api.CtxPopCurrent_v2(ptr(P()))
        finally:self.available.put(slot)

    def close(self):
        # Owning context is destroyed only after both worker pools have joined.
        if not self.host:return
        self.api.CtxPushCurrent_v2(self.ctx)
        try:
            while self.host:self.api.MemFreeHost(self.host.pop())
        finally:self.api.CtxPopCurrent_v2(ptr(P()))


class Encoder:
    def __init__(self,ordinal,batch=1,streams=1):
        from .kernel import source
        self.api=api=driver()
        self.context=P()
        self.module=P()
        self.fn=P()
        self.split=P()
        self.batch=batch
        self.lanes=Streams(api,self.context)
        selected=next((item for item in devices() if item[0]==ordinal),None)
        if not selected:raise RuntimeError(tr('No supported CUDA GPU was found (SM 7.0 or later).'))
        self.name=selected[1]
        d=I()
        api.DeviceGet(ptr(d),ordinal)
        api.CtxCreate_v2(ptr(self.context),4,d)
        try:
            try:
                api.ModuleLoadData(ptr(self.module),source().encode('ascii'))
                api.ModuleGetFunction(ptr(self.fn),self.module,b'encode')
                api.ModuleGetFunction(ptr(self.split),self.module,b'split')
                for _ in range(streams):self.lanes.add(1048576*batch,327680*batch)
            finally:
                api.CtxPopCurrent_v2(ptr(P()))
            # Exercise compilation, transfers and the kernel before starting a DB.
            probe=np.full((512,512,4),255,dtype='u1')
            block=self.run(probe,'Fast')
            if block[:8]!=b'\xc0'+b'\xff'*7 or block[-16:]!=block[:16]:
                raise RuntimeError(tr('CUDA BC7 self-test failed'))
        except BaseException:
            self.close()
            raise

    def run(self,rgba,quality):
        return self.run_batch([rgba],quality)[0]

    def run_batch(self,images,quality):
        n=len(images)
        if not 1<=n<=self.batch:raise ValueError(tr('Invalid BC7 batch size'))
        level=I(codec.QUALITY.index(quality))
        api=self.api
        with self.lanes.lease() as b:
            packed=np.ctypeslib.as_array((ct.c_ubyte*(1048576*n)).from_address(b.upload.value)).reshape(n,512,512,4)
            indirect=I(int(all(hasattr(a,'addr') for a in images)))
            addresses=(ct.c_uint64*n).from_address(b.upload.value)
            for k,rgba in enumerate(images):
                if indirect.value:
                    addresses[k]=rgba.addr.value
                    continue
                if hasattr(rgba,'addr'):
                    api.MemcpyDtoDAsync_v2(D(b.src.value+k*1048576),rgba.addr,1048576,b.stream)
                    continue
                if rgba.dtype!=np.uint8 or rgba.shape!=(512,512,4):
                    raise ValueError('CUDA requires RGBA8 512x512')
                if rgba.flags.c_contiguous:packed[k]=rgba
                else:
                    for channel in range(4):packed[k,:,:,channel]=rgba[:,:,channel]
            args=(P*4)(ct.addressof(b.src),ct.addressof(b.dst),ct.addressof(level),ct.addressof(indirect))
            if indirect.value:api.MemcpyHtoDAsync_v2(b.src,b.upload,8*n,b.stream)
            elif not any(hasattr(a,'addr') for a in images):
                api.MemcpyHtoDAsync_v2(b.src,b.upload,n*1048576,b.stream)
            else:
                for k,a in enumerate(images):
                    if not hasattr(a,'addr'):
                        api.MemcpyHtoDAsync_v2(D(b.src.value+k*1048576),P(b.upload.value+k*1048576),1048576,b.stream)
            api.LaunchKernel(self.fn,128,n,1,128,1,1,0,b.stream,args,None)
            if level.value:
                api.LaunchKernel(self.split,16384,n,1,64,1,1,0,b.stream,args,None)
            api.MemcpyDtoHAsync_v2(b.download,b.dst,n*262144,b.stream)
            api.StreamSynchronize(b.stream)
            return [ct.string_at(b.download.value+k*262144,262144) for k in range(n)]

    def close(self):
        if self.context.value:
            try:self.lanes.close()
            finally:
                ctx,self.context=self.context,P()
                self.api.CtxDestroy_v2(ctx)


class Backend:
    """Share the context with raster workers and drain before teardown."""
    def __init__(self,c,needed):
        self.mode=c.get('bc7Backend','cpu') if needed else 'off'
        self.ordinal=int(c.get('cudaDevice',0))
        self.root=c.get('ueRoot','')
        self.gpu=None
        self.name=''
        self.reason=''
        self.gpu_count=self.cpu_count=self.direct_count=0
        self.lock=Lock()
        self.batch=batch_size(c)
        self.streams=c.get('_encoders') or c.get('_lanes') or (2 if int(c.get('threads',1))>=4 else 1)
        self.owner=None
        self.batches=self.largest=0

    def __enter__(self):
        if self.mode=='off':return self
        if self.mode not in ('cpu','cuda','auto'):raise ValueError(tr('BC7 encoder setting error'))
        if self.mode!='cpu':
            try:
                self.owner=self.gpu=Encoder(self.ordinal,self.batch,self.streams)
                self.name=self.gpu.name
            except Exception as exc:
                self.fallback(exc)
        else:codec.library(self.root)
        return self

    def fallback(self,exc):
        self.reason=str(exc)[:240]
        if self.mode=='cuda':
            raise RuntimeError(tr('CUDA-only mode failed · ')+self.reason) from exc
        try:codec.library(self.root)
        except Exception as cause:
            raise RuntimeError(tr('CUDA failed · ')+self.reason+tr(' / CPU fallback unavailable · ')+str(cause)) from exc

    def __exit__(self,*_):
        if self.owner:
            self.owner.close()
            self.owner=self.gpu=None

    def compress(self,arr,q):
        return self.compress_batch([arr],q)[0]

    def compress_batch(self,images,q):
        gpu=self.gpu
        if gpu:
            try:
                payload=gpu.run_batch(images,q)
            except Exception as exc:
                from .engine import check_stop
                check_stop()
                with self.lock:
                    self.gpu=None
                    self.fallback(exc)
            else:
                with self.lock:
                    self.batches+=1
                    self.gpu_count+=len(images)
                    self.direct_count+=sum(hasattr(a,'addr') for a in images)
                    self.largest=max(self.largest,len(images))
                return [codec.wrap_bc7(p) for p in payload]
        if self.mode=='cuda':raise RuntimeError(tr('CUDA-only mode failed · ')+self.reason)
        with self.lock:self.cpu_count+=len(images)
        return [codec.bc7(im.host() if hasattr(im,'host') else np.ascontiguousarray(im),q,self.root) for im in images]

    def status(self):
        if self.mode=='off':return ''
        label='CUDA' if self.gpu else (tr('CPU fallback') if self.reason else 'CPU')
        return tr(' · BC7 {0} {1:,} tiles',label,self.gpu_count+self.cpu_count)

    def stats(self):
        return dict(requested=self.mode,device=self.name,ordinal=self.ordinal if self.name else None,
                    batchLimit=self.batch,batches=self.batches,maxBatch=self.largest,streams=self.streams if self.name else 0,
                    cudaTiles=self.gpu_count,directTiles=self.direct_count,cpuTiles=self.cpu_count,fallback=self.reason)
