# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Physical RAM snapshots and a scoped, process-wide GDAL block cache limit."""
from .i18n import tr
import sys
import ctypes as ct
import threading
from contextlib import contextmanager
from osgeo import gdal

MIB=1<<20
_LOCK=threading.Lock()


def physical():
    """Return total and available physical RAM in MiB, or None on unknown hosts."""
    try:
        if sys.platform=='win32':
            class Status(ct.Structure):
                _fields_=[('length',ct.c_uint32),('load',ct.c_uint32),
                          ('total',ct.c_uint64),('available',ct.c_uint64),
                          ('rest',ct.c_uint64*5)]
            info=Status()
            info.length=ct.sizeof(info)
            if ct.windll.kernel32.GlobalMemoryStatusEx(ct.byref(info)):
                return info.total//MIB,info.available//MIB
        if sys.platform.startswith('linux'):
            from pathlib import Path
            fields={k:int(v.split()[0])//1024 for k,v in (s.split(':',1) for s in
                    Path('/proc/meminfo').read_text().splitlines()) if k in ('MemTotal','MemAvailable')}
            return fields['MemTotal'],fields['MemAvailable']
    except (AttributeError,KeyError,ValueError,OSError):
        pass
    return None


def budget(request,ram,current):
    """-1 leaves the current GDAL policy alone, 0 is automatic, positive is MiB."""
    if request==-1 or not ram:
        return current
    if request!=0 and not 256<=request<=1048576:
        raise ValueError(tr('Set a cache of 256 MiB or more.'))
    total,available=ram
    # Avoid allocating the full free-memory figure, which varies during long builds.
    safe=min(available//2,available-max(2048,total//8))
    if safe<256:
        return min(current,256*MIB)
    auto=min(8192,max(256,available//5))
    return min(request or auto,safe)*MIB


class Cache:
    def __init__(self,config):
        self.request=int(config.get('cacheMiB',-1))
        self.cap=config.get("_cacheCap")
        self.peak=0
        self.current=0

    def sample(self):
        self.current=gdal.GetCacheUsed()
        self.peak=max(self.current,self.peak)

    @contextmanager
    def apply(self,divisor=1):
        if not _LOCK.acquire(blocking=False):
            raise RuntimeError(tr('Another GeoBuilder raster task is running. Start again when it finishes.'))
        try:
            before=gdal.GetCacheMax()
            self.ram=physical()
            self.limit=budget(self.request,self.ram,before)//divisor
            if self.cap:self.limit=min(self.limit,self.cap)
            changed=before!=self.limit
            try:
                if changed:
                    gdal.SetCacheMax(self.limit)
                self.sample()
                yield self
            finally:
                # Preserve a later override made by a different QGIS component.
                if changed and gdal.GetCacheMax()==self.limit:
                    gdal.SetCacheMax(before)
        finally:
            _LOCK.release()

    def stats(self):
        return dict(cacheRequestedMiB=self.request,cacheLimitMiB=round(self.limit/MIB,2),
                    cacheSampleMaxMiB=round(self.peak/MIB,2),
                    availableAtStartMiB=self.ram[1] if self.ram else None)
