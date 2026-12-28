# SPDX-License-Identifier: GPL-2.0-or-later
"""Best-effort system load. No external Python packages or shell commands."""
import ctypes as ct
import time,sys,struct,os
from collections import Counter,deque
from .i18n import tr

P=ct.c_void_p
U=ct.c_uint32

class Sensors:
    def __init__(self,ordinal,paths):
        self.previous=None
        self.drives={}
        self.disk_prev={}
        self.drives_wanted={os.path.splitdrive(os.path.abspath(str(p)))[0] for p in paths}
        self.device=P()
        self.nv=None

        if sys.platform!='win32':return
        try:
            lib=ct.WinDLL('nvml.dll',winmode=0x800)
            if not lib.nvmlInit_v2():
                self.nv=lib
                lib.nvmlDeviceGetHandleByIndex_v2(ordinal,ct.byref(self.device))
        except (AttributeError,OSError):pass
        k=ct.WinDLL('kernel32')
        k.CreateFileW.restype=P
        self.kernel=k
        for drive in self.drives_wanted:
            if len(drive)!=2 or k.GetDriveTypeW(drive+'\\')!=3:continue
            # Query performance only, no read/write access to volume contents.
            h=k.CreateFileW('\\\\.\\'+drive,0,3,None,3,0,None)
            if h and h!=P(-1).value:self.drives[drive]=P(h)

    def disks(self,row):
        data=ct.create_string_buffer(256)
        n=U()
        for drive,h in self.drives.items():
            if not self.kernel.DeviceIoControl(h,0x70020,None,0,data,256,ct.byref(n),None) or n.value<64:continue
            read,write,_,_,idle,_,_,_,_,ts=struct.unpack_from('<5Q4IQ',data)
            prev=self.disk_prev.get(drive)
            self.disk_prev[drive]=(ts,idle,read+write)
            if prev and ts>prev[0]:
                dt=ts-prev[0]
                busy=round(100*(1-(idle-prev[1])/dt),1)
                row['disk']=max(row.get('disk',0),min(100,busy))
                row['io']=round(row.get('io',0)+max(0,read+write-prev[2])*1e7/dt/1048576,1)

    def sample(self):
        row={}
        if sys.platform!='win32':return row
        try:
            idle,kernel,user=[ct.c_uint64() for _ in range(3)]
            if ct.windll.kernel32.GetSystemTimes(ct.byref(idle),ct.byref(kernel),ct.byref(user)):
                total=kernel.value+user.value
                if self.previous and total>self.previous[0]:
                    row['cpu']=round(100*(1-(idle.value-self.previous[1])/(total-self.previous[0])),1)
                self.previous=total,idle.value
            if self.device.value:
                util=(U*2)()
                if not self.nv.nvmlDeviceGetUtilizationRates(self.device,ct.byref(util)):
                    row['gpu']=int(util[0])
            self.disks(row)
        except (OSError,AttributeError,ValueError):pass
        return row

    def close(self):
        for h in self.drives.values():self.kernel.CloseHandle(h)
        if self.nv:self.nv.nvmlShutdown()

def hint(row):
    hot=[k.upper() for k in ('cpu','gpu','disk') if row.get(k,0)>=90]
    return '+'.join(hot) if hot else '—'

class Monitor:
    def __init__(self,c):
        paths=[c['out']]
        for k in ('dem','image'):
            v=c.get(k,[])
            paths.extend(v if isinstance(v,(list,tuple)) else [v])
        self.sensor=Sensors(int(c.get('cudaDevice',0)),paths)
        self.samples=deque(maxlen=120)
        self.counts=Counter()
        self.seconds=Counter()
        self.key=None
        self.stamp=self.last=time.monotonic()
        self.points=deque()
        self.hot=Counter()
        self.waits=Counter()
        self.bucket=Counter()
        self.wait_text=''
        self.row=self.sensor.sample()

    def stage(self,key):
        if key==self.key:return
        now=time.monotonic()
        if self.key:self.seconds[self.key]+=now-self.stamp
        self.key,self.stamp=key,now
        self.points.clear()
        self.points.append((now,self.counts[key]))

    def record(self,job,amount):
        self.stage('DEM+IMG' if job[3] and job[4] else 'DEM' if job[3] else 'IMG')
        self.counts[self.key]+=amount

    def blocked(self,key,seconds):
        self.waits[key]+=seconds
        self.bucket[key]+=seconds

    def text(self):
        now=time.monotonic()
        if now-self.last>=1:
            self.wait_text=''
            if self.bucket:
                k,seconds=self.bucket.most_common(1)[0]
                if seconds>.05:self.wait_text=tr(' · Wait {0} {1:.0f} ms',k,seconds*1000)
            self.last=now
            self.row=self.sensor.sample()
            self.hot.update(k for k in ('cpu','gpu','disk') if self.row.get(k,0)>=90)
            self.samples.append(dict(self.row,stage=self.key,pressure=hint(self.row),waitMs={k:round(v*1000) for k,v in self.bucket.items()},
                                     tilesPerSecond=round((self.counts[self.key]-self.points[0][1])/max(.01,now-self.points[0][0]),2) if self.points else 0))
            self.bucket.clear()
        if not self.key:return ''
        if now-self.points[-1][0]>.2:self.points.append((now,self.counts[self.key]))
        while len(self.points)>1 and now-self.points[1][0]>3:self.points.popleft()
        t,count=self.points[0]
        speed=(self.counts[self.key]-count)/max(.01,now-t)
        def show(k):return str(self.row[k])+'%' if k in self.row else '—'
        return (f'\n{self.key} {speed:.1f} tiles/s · CPU {show("cpu")} · GPU {show("gpu")}'
                +f'\nDisk {show("disk")} · {self.row.get("io","—")} MiB/s · '+tr('High load (system) {0}',hint(self.row))+self.wait_text)

    def finish(self):
        self.stage(None)
        return dict(stages={k:dict(tiles=self.counts[k],seconds=round(t,4),
                    tilesPerSecond=round(self.counts[k]/max(.001,t),2)) for k,t in self.seconds.items()},
                    coordinatorWaitSeconds={k:round(v,4) for k,v in self.waits.items()},highLoadSamples=dict(self.hot),recentSystemSamples=list(self.samples))

    def close(self):self.sensor.close()

