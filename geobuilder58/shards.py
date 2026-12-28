# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Spread image-only tiles over several Python processes.

Python runs the bytecode of one thread at a time, which limits one process to roughly a thousand
tiles per second however many cores and GPUs it has. Terrain workers reuse this transport via terrain_pool.py. Image-only tiles are independent, and they are nearly
all tiles of a high-resolution database.

If a worker cannot start or stops unexpectedly, its tiles are handed out again, and in the end
the QGIS process builds whatever is left. Output does not depend on the number of processes.
"""
from .i18n import tr,language
from collections import deque
from pathlib import Path
import json,os,queue,subprocess,sys,tempfile,threading,time
from .engine import gdal,check_stop

WAIT=90         # seconds for a worker to import GDAL, generous for a cold disk and virus scanner
AHEAD=3         # chunks queued per worker, so a pipeline never runs dry


def interpreter():
    """python.exe that belongs to this Python. sys.executable is QGIS itself inside QGIS."""
    exe=Path(sys.executable or '')
    if exe.stem.lower().startswith('python'):return exe
    names=['python.exe','python3.exe'] if sys.platform=='win32' else [f'python{sys.version_info[0]}.{sys.version_info[1]}','python3']
    home=Path(os.__file__).resolve().parents[1]
    folders=[Path(sys.exec_prefix),Path(sys.base_exec_prefix),home,exe.parent]
    if sys.platform!='win32':folders=[p/'bin' for p in folders]+[Path(p) for p in os.environ.get('PATH','').split(os.pathsep) if p]
    return next((p/n for p in folders for n in names if (p/n).is_file()),None)


def chunks(jobs,wide,large):
    """Group row-ordered jobs into compact blocks. Neighbouring tiles share source pages, and
    each process has its own page cache."""
    high,across=(8,32) if large else (8,8)
    band,key={},None
    def flush():
        for col in sorted(band):yield band[col]
    for job in jobs:
        check_stop()
        z,x,y=job[:3]
        if key!=(z,y//high):
            yield from flush()
            band,key={},(z,y//high)
        # Rows of a stripped image are decoded whole, so one process takes the whole band.
        band.setdefault(0 if wide else x//across,[]).append(job)
    yield from flush()


class Worker:
    def __init__(self,python,inbox):
        self.ready=self.sent=self.finished=False
        self.why=''
        self.jobs={}            # chunk number -> jobs not reported yet
        self.log=tempfile.TemporaryFile()
        env=dict(os.environ,GEO58_WORKER='1',PYTHONIOENCODING='utf-8',USE_PATH_FOR_GDAL_PYTHON='YES')
        self.process=subprocess.Popen([str(python),str(Path(__file__).with_name('worker.py'))],stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE,stderr=self.log,env=env,
                                      creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.alive=True
        self.send(path=[p for p in sys.path if p]+[str(Path(__file__).resolve().parents[1])],package=__package__,
                  language=language(),exceptions=bool(gdal.GetUseExceptions()))
        threading.Thread(target=self.listen,args=(inbox,),daemon=True).start()

    def listen(self,inbox):
        try:
            for line in self.process.stdout:
                msg=json.loads(line)
                if 'slot' in msg and 'length' in msg:
                    size=msg['length']
                    if size not in (264196,1312772):break
                    msg['raw']=self.process.stdout.read(size)
                    if len(msg['raw'])!=size:break
                inbox.put((self,msg))
        except (OSError,ValueError):pass
        inbox.put((self,None))

    def send(self,**message):
        try:
            self.process.stdin.write(json.dumps(message,default=str).encode()+b'\n')
            self.process.stdin.flush()
        except OSError:pass     # its end of file is reported by listen()

    def tail(self):
        try:
            self.log.seek(0)
            lines=self.log.read().decode('utf-8','replace').strip().splitlines()
            return lines[-1][:200] if lines else ''
        except (OSError,ValueError):return ''

    def close(self,patience=0):
        try:self.process.wait(patience)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(20)
        for stream in (self.process.stdin,self.process.stdout,self.log):
            try:stream.close()
            except OSError:pass


class Shards:
    def __init__(self,count):
        """Start a dedicated group for the current stage."""
        self.workers=[]
        self.inbox=queue.Queue()
        self.reason=''
        self.lost=0
        self.stats=[]
        self.began=time.monotonic()
        python=interpreter()
        try:
            if python is None:raise OSError('python')
            for _ in range(count):self.workers.append(Worker(python,self.inbox))
        except OSError as exc:self.reason=f'{type(exc).__name__}: {exc}'

    def active(self):return [w for w in self.workers if w.alive]

    def run(self,configs,spec,source,done,poll):
        """Build all chunks. Returns the jobs that no worker could finish."""
        source=iter(source)
        again=deque()
        number=0
        def feed(w):
            nonlocal number
            while w.alive and w.ready and not w.sent and len(w.jobs)<AHEAD:
                jobs=again.popleft() if again else next(source,None)
                if jobs is None:
                    # A lost worker may still return its chunks, so keep the others available.
                    if not any(v.jobs for v in self.active()):
                        for v in self.active():
                            if not v.ready:
                                v.finished=True     # everything was done before it had started
                                v.process.kill()
                            elif not v.sent:
                                v.sent=True
                                v.send(end=1)
                    return
                if not jobs:continue
                number+=1
                w.jobs[number]=dict.fromkeys(jobs)
                w.send(jobs=jobs)
        while self.active():
            check_stop()
            try:w,message=self.inbox.get(timeout=.05)
            except queue.Empty:
                poll()
                if time.monotonic()-self.began>WAIT:
                    for w in self.active():
                        if not w.ready:w.process.kill()
                continue
            if message is None:
                w.alive=False
                if not w.finished:
                    self.lost+=1
                    self.reason=w.why or w.tail() or f'exit {w.process.poll()}'
                    again.extend(list(v) for v in w.jobs.values() if v)
                    w.jobs.clear()
                    for v in self.active():feed(v)
            elif 'ready' in message:
                if message['ready']!=gdal.VersionInfo():
                    w.why='GDAL '+message['ready']
                    w.process.kill()
                    continue
                w.ready=True
                w.send(**spec,config=configs[self.workers.index(w)])
                feed(w)
            elif 'done' in message:
                rows=[(tuple(job),hashes,blank) for job,hashes,blank in message['done']]
                for job,_,_ in rows:
                    for n,left in list(w.jobs.items()):
                        if job in left:
                            del left[job]
                            if not left:del w.jobs[n]
                            break
                done(rows)
                feed(w)
            elif 'stats' in message:
                w.finished=True
                self.stats.append(message['stats'])
            elif 'error' in message:raise ValueError(message['error'])
        rest=[job for jobs in again for job in jobs]
        return (job for part in (rest,(job for jobs in source for job in jobs)) for job in part)

    def close(self,success=False):
        if not success:
            # Kill only this job's owned subprocesses before waiting on any of them.
            for w in self.workers:
                if w.process.poll() is None:
                    try:w.process.kill()
                    except OSError:pass
        for w in self.workers:w.close(20 if success else 0)
        self.workers=[]


LEVEL={'gdalMax','performanceCPUs','efficientCPUs','batchLimit','maxBatch','queueLimit','peakQueued','ordinal'}      # the same setting in every process
SIZE={'streams','tileThreads','writeThreads','encoderThreads','pngThreads','limitMiB','residentMiB','handoffPoolMiB'}


def merge(a,b,together):
    """Combine figures of two stages. Sizes add up only when both ran at the same time."""
    out=dict(a)
    for k,v in b.items():
        old=out.get(k)
        if isinstance(v,dict):out[k]=merge(old or {},v,together)
        elif isinstance(v,bool) or not isinstance(v,(int,float)) or not isinstance(old,(int,float)):out[k]=old or v
        elif k in LEVEL or (k in SIZE and not together):out[k]=max(old,v)
        else:out[k]=round(old+v,3)
    return out
