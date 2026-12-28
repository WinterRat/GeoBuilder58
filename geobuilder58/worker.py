# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Worker process for terrain and image tiles. Started as a plain Python script by shards.py.

Talks in JSON lines over stdin and stdout. It never imports QGIS or the plugin panel.
"""
import sys
sys.path.pop(0)     # the plugin folder itself must not shadow other modules
import json,os,threading
from collections import deque


class Jobs:
    """Queued jobs as a resumable iterator. Exhausted means nothing is queued right now."""
    def __init__(self,stream):
        self.items=deque()
        self.ended=False
        self.ready=threading.Condition()
        threading.Thread(target=self.listen,args=(stream,),daemon=True).start()

    def listen(self,stream):
        for line in stream:
            message=json.loads(line)
            with self.ready:
                self.items.extend(map(tuple,message.get('jobs',())))
                self.ended=self.ended or 'end' in message
                self.ready.notify()
            if self.ended:return
        os._exit(3)     # QGIS closed or crashed

    def wait(self):
        with self.ready:
            while not self.items and not self.ended:self.ready.wait()
            return bool(self.items)

    def __iter__(self):return self
    def __next__(self):
        with self.ready:
            if self.items:return self.items.popleft()
        raise StopIteration


def main():
    # Keep the protocol channel private. Anything a library prints goes to stderr.
    channel=os.fdopen(os.dup(1),'wb')
    os.dup2(2,1)
    source=sys.stdin.buffer
    def send(raw=None,**message):
        if raw is not None:message['length']=len(raw)
        channel.write(json.dumps(message).encode()+b'\n')
        if raw is not None:channel.write(raw)
        channel.flush()
    boot=json.loads(source.readline())
    if sys.platform=='win32':
        # Python on Windows ignores PATH when it loads the libraries of an extension module.
        keep=[os.add_dll_directory(p) for p in dict.fromkeys(os.environ.get('PATH','').split(os.pathsep)) if os.path.isabs(p) and os.path.isdir(p)]
    sys.path.extend(p for p in boot['path'] if p not in sys.path)
    import importlib
    def module(name):return importlib.import_module(boot['package']+'.'+name)
    module('i18n').set_language(boot['language'])
    from osgeo import gdal,ogr,osr
    if boot['exceptions']:
        for lib in (gdal,ogr,osr):lib.UseExceptions()
    engine,workers,raster,bc7,memory,coverage=map(module,('engine','workers','cuda_raster','cuda_bc7','memory','coverage'))
    send(ready=gdal.VersionInfo())
    line=source.readline()
    if not line:return
    spec=json.loads(line)
    try:
        if spec.get('terrainPool'):
            return terrain(send,Jobs(source),spec,engine,workers,memory)
        run(send,Jobs(source),spec,engine,workers,raster,bc7,memory,coverage)
    except BaseException as exc:
        import traceback
        traceback.print_exc()
        send(error=str(exc) or type(exc).__name__)
        os._exit(1)


def terrain(send,jobs,spec,engine,workers,memory):
    c=spec['config']
    dem,images=(engine.Mosaic.restore(v) for v in spec['mosaics'])
    from contextlib import ExitStack
    with ExitStack() as stack,memory.Cache(c).apply(),workers.Pipeline(c,dem,images,tuple(spec['bounds']),None,None) as pipe:
        ring=spec.get('ring')
        if ring:
            import mmap
            tag,stride,depth=ring
            shared=stack.enter_context(mmap.mmap(-1,stride*depth,tagname=tag))
        def source():
            while jobs.wait():
                for slot,z,x,y,land,photo in jobs:
                    yield slot,(z,x,y,land,photo and not spec['separateImage'])
        def prepare(slot,job):
            dem,im,covered=pipe._timed('prepare',pipe._prepare,job)
            raw=None
            if ring:
                offset=slot%depth*stride
                shared[offset:offset+dem.nbytes]=memoryview(dem).cast('B')
                if im is not None:
                    offset+=dem.nbytes
                    shared[offset:offset+im.nbytes]=im.tobytes()
            else:
                raw=dem.tobytes()
                if im is not None:raw+=im.tobytes()
            with lock:send(raw,slot=slot,covered=bool(covered),image=im is not None)
        lock=threading.Lock()
        # Parent bounds all outstanding tasks. Propagate errors before it waits for a missing slot.
        def checked(slot,job):
            try:prepare(slot,job)
            except BaseException as exc:
                with lock:send(error=str(exc) or type(exc).__name__)
        for slot,job in source():pipe.pool.submit(checked,slot,job)
        pipe.pool.shutdown(wait=True)
        send(terrainStats=pipe.metrics(),seconds=pipe.seconds['prepare'])

def run(send,jobs,spec,engine,workers,raster,bc7,memory,coverage):
    import hashlib
    from pathlib import Path
    c,bounds,root=spec['config'],tuple(spec['bounds']),Path(spec['root'])
    dem,images=(engine.Mosaic.restore(v) for v in spec['mosaics'])
    limited=len(dem.paths)>1 or 'ilo' in c
    def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
    backend=bc7.Backend(c,spec['bc7'])
    pictures=raster.Raster(c,backend)
    cache=memory.Cache(c)
    empty={}
    quiet=lambda *a:None
    with backend,pictures,cache.apply(),workers.Pipeline(c,dem,images,bounds,root,digest,backend,pictures) as pipe:
        def report(results):
            done=[(job,hashes,empty.pop(job)) for job,hashes in results]
            if done:send(done=done)
        while jobs.wait():
            for job,(ground,im,_) in pipe.batches(jobs,quiet):
                good=engine.np.isfinite(ground)
                im=coverage.settle(im,bounds,job,good,limited and not good.all())
                empty[job]=im is None
                pipe.enqueue(job,im,{})
                report(pipe.collect(quiet))
            report(pipe.collect(quiet,flush=True))
        cache.sample()
        send(stats=dict(bc7=backend.stats(),imagery=pictures.stats(),pipeline=pipe.metrics(),workerSeconds=pipe.seconds,cachePeak=cache.peak))


if __name__=='__main__':main()
