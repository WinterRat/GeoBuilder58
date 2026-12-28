# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Per-build worker CPU sets. Never change the QGIS process affinity."""
from .i18n import tr
import os
import sys
from pathlib import Path


def _windows():
    import ctypes as ct
    from ctypes import wintypes as w
    dll=ct.WinDLL('kernel32',use_last_error=True)
    def fn(name,ret,*args):
        f=getattr(dll,name)
        f.argtypes=args
        f.restype=ret
        return f
    size=ct.c_size_t
    class Core(ct.Structure):
        _fields_=[('mask',size),('kind',w.DWORD),('payload',ct.c_ulonglong*2)]
    if fn('GetActiveProcessorGroupCount',w.WORD)()!=1:
        raise OSError('Multiple processor groups')
    query=fn('GetLogicalProcessorInformation',w.BOOL,ct.POINTER(Core),ct.POINTER(w.DWORD))
    length=w.DWORD()
    query(None,ct.byref(length))
    if not length.value:raise ct.WinError(ct.get_last_error())
    data=(Core*(length.value//ct.sizeof(Core)))()
    if not query(data,ct.byref(length)):raise ct.WinError(ct.get_last_error())
    allowed,system=size(),size()
    proc=fn('GetCurrentProcess',w.HANDLE)()
    if not fn('GetProcessAffinityMask',w.BOOL,w.HANDLE,ct.POINTER(size),ct.POINTER(size))(
            proc,ct.byref(allowed),ct.byref(system)):
        raise ct.WinError(ct.get_last_error())
    return [tuple(i for i in range(ct.sizeof(size)*8) if (item.mask & allowed.value) & (1<<i))
            for item in data if item.kind==0 and item.mask & allowed.value]


def detect():
    try:
        if sys.platform=='win32':
            groups=_windows()
        elif sys.platform.startswith('linux'):
            groups={}
            for i in sorted(os.sched_getaffinity(0)):
                folder=Path('/sys/devices/system/cpu')/f'cpu{i}'/'topology'
                pair=tuple((folder/key).read_text().strip() for key in ('physical_package_id','core_id'))
                groups.setdefault(pair,[]).append(i)
            groups=list(groups.values())
        else:return ()
        # Prefer cores with SMT. Fill physical cores before adding siblings.
        return tuple(sorted((tuple(g) for g in groups),key=lambda g:(-len(g),g[0])))
    except (OSError,AttributeError,ValueError):
        return ()


def capacity(groups,cores):
    return sum(map(len,groups[:cores])) if groups else max(1,os.cpu_count() or 1)


def selection(groups,cores,threads):
    if groups and not 1<=cores<=len(groups):
        raise ValueError(tr('Check the number of available physical cores.'))
    if not 1<=threads<=capacity(groups,cores):
        raise ValueError(tr('Check the number of worker threads available on the selected cores.'))
    if not groups:return ()
    chosen=groups[:cores]
    return tuple(g[k] for k in range(max(map(len,chosen))) for g in chosen if k<len(g))[:threads]


def spread(n):
    """Place worker n on a processor group. Hosts above 64 logical CPUs (Xeon, Threadripper)
    otherwise keep every thread of a process inside one group on Windows 10."""
    if sys.platform!='win32':return
    try:
        import ctypes as ct
        dll=ct.WinDLL('kernel32',use_last_error=True)
        dll.GetActiveProcessorGroupCount.restype=ct.c_ushort
        groups=dll.GetActiveProcessorGroupCount()
        if groups<2:return
        class Affinity(ct.Structure):
            _fields_=[('mask',ct.c_size_t),('group',ct.c_ushort),('reserved',ct.c_ushort*3)]
        dll.GetActiveProcessorCount.argtypes=[ct.c_ushort]
        dll.GetActiveProcessorCount.restype=ct.c_uint32
        dll.GetCurrentThread.restype=ct.c_void_p
        dll.SetThreadGroupAffinity.argtypes=[ct.c_void_p,ct.POINTER(Affinity),ct.c_void_p]
        k=n%groups
        a=Affinity(mask=(1<<dll.GetActiveProcessorCount(k))-1,group=k)
        dll.SetThreadGroupAffinity(dll.GetCurrentThread(),ct.byref(a),None)
    except (OSError,AttributeError,ValueError):pass   # placement is an optimisation only


def bind(cpus):
    if not cpus:return
    if sys.platform=='win32':
        import ctypes as ct
        dll=ct.WinDLL('kernel32',use_last_error=True)
        current=dll.GetCurrentThread
        current.restype=ct.c_void_p
        set_mask=dll.SetThreadAffinityMask
        set_mask.argtypes=[ct.c_void_p,ct.c_size_t]
        set_mask.restype=ct.c_size_t
        if not set_mask(current(),sum(1<<i for i in cpus)):
            raise ct.WinError(ct.get_last_error())
    elif sys.platform.startswith('linux'):
        os.sched_setaffinity(0,cpus)

def classes(cpus=()):
    """Windows heterogeneous efficiency classes, limited to the current affinity mask."""
    if sys.platform!='win32':return (),()
    import ctypes as ct
    import struct
    try:
        fn=ct.WinDLL('kernel32').GetLogicalProcessorInformationEx
        fn.argtypes=[ct.c_int,ct.c_void_p,ct.POINTER(ct.c_uint32)]
        size=ct.c_uint32()
        fn(0,None,ct.byref(size))
        data=ct.create_string_buffer(size.value)
        if not fn(0,data,ct.byref(size)):return (),()
        allowed=set(cpus) or {i for group in detect() for i in group}
        pos=0
        levels={}
        while pos<size.value:
            rel,length=struct.unpack_from('<II',data,pos)
            if length<40 or pos+length>size.value:return (),()
            efficiency=data.raw[pos+9]
            mask,group=struct.unpack_from('@PH',data,pos+32)
            if group!=0:return (),()
            for i in allowed:
                if mask & (1<<i):levels[i]=efficiency
            pos+=length
        if len(set(levels.values()))<2:return (),()
        top=max(levels.values())
        return tuple(i for i in levels if levels[i]==top),tuple(i for i in levels if levels[i]!=top)
    except (OSError,ValueError,AttributeError,struct.error):return (),()
