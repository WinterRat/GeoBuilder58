# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from .i18n import tr
from .engine import (Path, np, QgsGeometry, QgsRectangle, write_png, validate_png, tile_path, tile_count, rect, span, rows, render_pair, clip,
                    inputs, check, height, geom, mesh, Cancelled)
from .planning import plan,jobs,validate_bc3
from .workers import Pipeline
from .checkpoint import Journal,sources
from .cuda_bc7 import Backend
from .cuda_raster import Raster
from .memory import Cache,MIB
from . import codec
import math, hashlib, json, struct, time, uuid, shutil, functools, sqlite3
from collections import Counter

HEADER=struct.Struct('<4sHHI')
RECORD=struct.Struct('<qIB3xdddII4d')
def digest(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()

def validate_bin(p):
    with p.open('rb') as f:
        sig,v,_,n=HEADER.unpack(f.read(HEADER.size))
        check(sig==b'GB58' and v==1,tr('Building file version error'))
        for _ in range(n):
            meta=RECORD.unpack(f.read(RECORD.size))
            nv,nt=meta[6:8]
            check(nv>=6 and nt>=1 and (nv*24+nt*12)<=p.stat().st_size,tr('Building file length error'))
            vs=np.frombuffer(f.read(nv*24),dtype='<f8')
            ix=np.frombuffer(f.read(nt*12),dtype='<u4')
            check(vs.size==nv*3 and ix.size==nt*3 and np.isfinite(vs).all() and ix.max()<nv,tr('Mesh index error'))
        check(not f.read(1),tr('Trailing bytes in building file'))
    return n

def verify(root,progress=lambda *a:None,threads=1,cpus=()):
    from concurrent.futures import ThreadPoolExecutor
    from .cpu import bind
    root=Path(root).resolve()
    m=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
    check(m['schemaVersion'] in ('Geo58/1','Geo58/2','Geo58/3') and m['checksums'],tr('This is not a valid Geo58 DB.'))
    only=m['schemaVersion']=='Geo58/3'
    split=only or m['schemaVersion']=='Geo58/2'
    if only:
        check(m.get('imageStorage')=='dds-only' and 'texturePolicy' in m,tr('DDS-only image information is missing'))
    conf=codec.policy(m.get('texturePolicy',dict(bc3=m.get('bc3',False))))
    check(only==conf['ddsOnly'],tr('DB version does not match the DDS storage setting'))
    counts=Counter()
    n=0;dems=0; images=0; compressed=0; detail=0
    folders={}
    keys=m['checksums']
    def locate(key):
        # Resolve each folder once. Path.resolve() per file dominates large audits on Windows.
        head,_,tail=key.rpartition('/')
        base=folders.get(head)
        if base is None:base=folders[head]=(root/head).resolve()
        p=base/tail
        if p.is_symlink() or tail in ('','.','..') or '\\' in key or ':' in key:p=(root/key).resolve()
        check(p.is_relative_to(root),tr('Missing file or invalid path {0}',key))
        return p

    def heights(p,data,key):
        a=np.frombuffer(data,'<f4').reshape((257,257))
        z,x,y=int(p.parent.parent.name),int(p.parent.name),int(p.stem)
        mask=f'valid/{z}/{x}/{y}.u8'
        check(mask in keys and (split or f'imagery/{z}/{x}/{y}.png' in keys),tr('A layer file is missing'))
        check(np.array_equal(np.isfinite(a).astype('u1').ravel(),np.fromfile(root/mask,'u1')),tr('Validity mask error'))
        for dx,dy in [(-1,0),(0,-1)]:
            other=tile_path(root,'terrain',z,x+dx,y+dy,'f32')
            try:b=np.fromfile(other,'<f4').reshape((257,257))
            except FileNotFoundError:continue
            aa,bb=(a[:,0],b[:,-1]) if dx else (a[0,:],b[-1,:])
            check(np.array_equal(aa,bb,equal_nan=True),tr('Tile edge mismatch {0}',key))

    def audit(item):
        """Read each file once, then hash and inspect the same bytes on this worker."""
        key,expected=item
        p=locate(key)
        try:data=p.read_bytes()
        except OSError as exc:raise ValueError(tr('Missing file or invalid path {0}',key)) from exc
        check(hashlib.sha256(data).hexdigest()==expected,tr('Checksum mismatch {0}',key))
        extra=0
        if p.suffix=='.png':validate_png(p)
        elif p.suffix=='.dds':
            fmt=codec.NAMES.get(key.split('/')[0])
            check(fmt is not None,tr('DDS folder error'))
            codec.validate_header(data[:148],len(data),fmt,p.name)
        elif p.suffix=='.f32':heights(p,data,key)
        elif p.suffix=='.bin':extra=validate_bin(p)
        return key,p,extra

    limit=min(32,max(1,threads))
    def ordered(pool):
        # A sliding window keeps every worker busy, unlike waiting for whole chunks.
        from collections import deque
        waiting=deque()
        for item in keys.items():
            waiting.append(pool.submit(audit,item))
            if len(waiting)>=limit*4:yield waiting.popleft().result()
        while waiting:yield waiting.popleft().result()

    with ThreadPoolExecutor(limit,initializer=bind,initargs=(cpus,)) as pool:
        try:
            for j,(key,p,extra) in enumerate(ordered(pool)):
                n+=extra
                if p.suffix=='.dds':
                    fmt=codec.NAMES[key.split('/')[0]]
                    compressed+=1
                    if only:
                        z,x,y=int(p.parent.parent.name),int(p.parent.name),int(p.stem)
                        check((m['imageMin']<=z<=m['imageMax'] or (z==18 and m.get('detailRegions')))
                              and 0<=z<=18 and 0<=x<(2<<z) and 0<=y<(1<<z),tr('DDS coordinate error ')+key)
                        check(key==f'{codec.DIRS[fmt]}/{z}/{x}/{y}.dds' and codec.at(conf,z,x,y)==fmt,
                              tr('DDS path or compression rule mismatch ')+key)
                        counts[fmt]+=1
                        images+=1
                        if z==18:detail+=1
                if p.suffix=='.png':
                    check(not only,tr('A PNG is registered in a DDS-only DB.'))
                    if split:
                        level=int(p.parent.parent.name)
                        if level==18:detail+=1
                        check(m['imageMin']<=level<=m['imageMax'] or level==18,tr('Image level error'))
                        fmt=codec.at(conf,level,int(p.parent.name),int(p.stem))
                        counts[fmt]+=1
                        if fmt!='None':
                            check(codec.DIRS[fmt]+'/'+key[8:-4]+'.dds' in keys,fmt+tr(' missing ')+key)
                    images+=1
                if p.suffix=='.f32':dems+=1
                progress((j+1)/len(keys),tr('Verifying checksums and tile edges'))
        except BaseException:
            pool.shutdown(wait=True,cancel_futures=True)
            raise
    if split:
        if 'texturePolicy' in m:
            check(dict(counts)==m['formatCounts'] and codec.memory(counts)==m['gpuMemory'],tr('GPU format totals do not match'))
        check(dems==m['terrainCount'] and images==m['imageCount'] and detail==m['detailCount']
              and compressed==images-counts['None'] and dems+images==m['tileCount'],tr('Per-layer tile counts do not match'))
    else:check(dems==images==m['tileCount'],tr('File count error'))
    check(n==m['buildingParts'],tr('Building count error'))
    if m.get('buildingsEnabled') is False:
        check(not n and not any(k.startswith('buildings/') for k in m['checksums']),tr('A DB without buildings contains building files.'))
    return m

class Seams:
    """Shared DEM edges of the previous tile and row. Tiles arrive in row order, so files
    already queued for writing never have to be read back."""
    def __init__(self,root):
        self.root=root
        self.level=None
        self.rows={}
        self.last=None

    def _file(self,z,x,y):
        return np.fromfile(tile_path(self.root,'terrain',z,x,y,'f32'),'<f4').reshape((257,257))

    def keep(self,z,x,y,dem=None):
        if self.level!=z:
            self.level=z
            self.rows.clear()
        self.last=(z,x,y),None if dem is None else dem[:,-1].copy()
        self.rows[x]=y,None if dem is None else dem[-1,:].copy()

    def apply(self,z,x,y,dem):
        if self.last and self.last[0]==(z,x-1,y):
            edge=self.last[1]
            dem[:,0]=self._file(z,x-1,y)[:,-1] if edge is None else edge
        row=self.rows.get(x) if self.level==z else None
        if row and row[0]==y-1:
            dem[0,:]=self._file(z,x,y-1)[-1,:] if row[1] is None else row[1]


def build(c, progress=lambda *a:None):
    from .performance import apply as resolve
    origin,c=c,resolve(c)
    a,i,b,src,layer,conv,fields=inputs(c)
    has_shapes=layer is not None
    boxes=a.plan['boxes']
    split='ilo' in c
    if c.get('ddsOnly'):
        check(split and 'compression' in c,tr('DDS-only output needs separate image levels and a compression setting.'))
    cfg=c if split else dict(c,ilo=c['lo'],ihi=c['hi'])
    pinfo=plan(cfg,boxes) if split else None
    from .resident import Ticket
    from .coverage import apply
    from .tuning import select
    needed=bool(split and pinfo['formatCounts'].get('BC7'))
    runtime,profile=select(c,needed,progress)
    backend=Backend(runtime,needed)
    raster=Raster(runtime,backend)
    total=pinfo['tiles'] if split else tile_count(boxes,c)
    check(c.get('out','').strip(),tr('Select an output folder.'))
    out=Path(c['out']);out.mkdir(parents=True,exist_ok=True)
    reserve=pinfo['reserve'] if split else total*(257*257*5+512*512*4+8192)
    ident=time.strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6]
    journal=Journal() if c.get('resumeEnabled') or c.get('resumePath') else None
    if journal:check(split and 'compression' in c,tr('Resumable builds need separate image levels and a compression setting.'))
    root=out/('.partial_'+ident)
    final=out/('Geo58_'+ident)
    db=None
    success=False
    try:
        if journal:
            ident,root,final,reserve=journal.open(c,a,i,ident,reserve)
            origin['_journal']=c['_journal']
        check(shutil.disk_usage(out).free>reserve,tr('Not enough free space for the estimated output. Reduce the area or the levels.'))
        if not journal:root.mkdir()
        seen=0; paired=0;stats=Counter(); checksums={};ranges=[]
        dc=ic=fc=base_count=0
        raster_end=.60 if has_shapes else .87
        label=tr('Preparing raster work')
        cache=Cache(c)
        started=time.monotonic()
        shown=0.
        def poll(force=False):
            # Formatting and signalling every tile would compete with the workers for the interpreter.
            nonlocal shown
            now=time.monotonic()
            if not force and now-shown<.05:return
            shown=now
            cache.sample()
            elapsed=now-started
            speed=tr('{0:.1f} tiles/s',seen/elapsed) if elapsed>.2 and seen else tr('measuring speed')
            progress(raster_end*seen/total,label+
                     f'\n{speed} · GDAL {cache.current/MIB:,.0f} / {cache.limit/MIB:,.0f} MiB'+backend.status()+raster.status())
        markers={}
        reused=0
        def commit(completed):
            nonlocal seen,label,reused
            for (z,x,y,terrain,photo),hashes in completed:
                if journal:
                    job=(z,x,y,terrain,photo)
                    saved,meta=markers.pop(job)
                    if saved:reused+=int(terrain)+int(photo)
                    else:journal.add(job,hashes,meta)
                checksums.update(hashes)
                seen+=int(terrain)+int(photo) if split else 1
                label=tr('Terrain and imagery  {0:,} / {1:,}   ·   Z{2}',seen,total,z)
                if reused:label+=tr(' · {0:,} reused',reused)
                poll()
        with backend, raster, cache.apply(), Pipeline(c,a,i,b,root,digest,backend,raster) as workers:
            label=tr('Tile work 0 / {0:,} · {1} threads',total,workers.threads)
            poll(True)
            seams=Seams(root)
            stream=jobs(cfg,boxes,pinfo or {'focus':[]})
            lookup=(lambda job:journal.read(job,digest)) if journal and journal.resume else None
            for job,result in workers.batches(stream,poll,lookup):
                z,x,y,terrain,photo=job
                if isinstance(result,dict):
                    hashes,meta=result['cached']
                    if meta['dem']:
                        dc+=1
                        seams.keep(z,x,y)
                        ranges.append(meta['range'])
                        paired+=meta['paired']
                    if meta['image']:
                        ic+=1
                        if z==18:fc+=1
                        if z==cfg['ihi']:base_count+=1
                    stats.update(meta['stats'])
                    markers[job]=(True,meta)
                    workers.enqueue(job,None,hashes)
                    commit(workers.collect(poll))
                    continue
                dem,im,has_image=result
                if journal:
                    prev_dc,prev_ic,prev_paired=dc,ic,paired
                    prev_stats=stats.copy()
                hashes={}
                if terrain:
                    # Only committed neighbours, left then top, in the same order as 1.3.
                    seams.apply(z,x,y,dem)
                good=np.isfinite(dem)
                full=bool(good.all())
                ground=None
                if terrain:
                    if not good.any() or not has_image:
                        stats['skippedEmptyTiles']+=1
                        if not split:im=None
                    else:
                        if not full:stats['partialOrEmptyDemTiles']+=1
                        ranges.append((float(dem.min()),float(dem.max())) if full else (float(np.nanmin(dem)),float(np.nanmax(dem))))
                        if z==c['hi']:
                            shared=good[1:,:-1]&good[:-1,1:]
                            if (shared&(good[:-1,:-1]|good[1:,1:])).any():paired+=1
                        seams.keep(z,x,y,dem)
                        ground=dem,good
                        dc+=1
                if isinstance(im,Ticket):
                    if not apply(im,b,job,good,not full and (split or len(a.paths)>1)):
                        im.release()
                        im=None
                        stats['skippedEmptyTiles']+=1
                    else:
                        ic+=1
                        if z==18:fc+=1
                        if z==cfg['ihi']:base_count+=1
                elif im is not None:
                    if not full and (split or len(a.paths)>1):
                        adjacent=good[:-1,:-1]|good[1:,:-1]|good[:-1,1:]|good[1:,1:]
                        im[3,~adjacent.repeat(2,0).repeat(2,1)]=0
                    if not im[3].any():
                        stats['skippedEmptyTiles']+=1
                        im=None
                    else:
                        ic+=1
                        if z==18:fc+=1
                        if z==cfg['ihi']:base_count+=1
                if journal:
                    markers[job]=(False,dict(dem=dc>prev_dc,image=ic>prev_ic,paired=paired-prev_paired,
                        range=ranges[-1] if dc>prev_dc else None,stats=dict(stats-prev_stats)))
                workers.enqueue(job,im,hashes,ground)
                commit(workers.collect(poll))
            commit(workers.collect(poll,flush=True))
            poll(True)
        if journal:journal.db.commit()
        elapsed=max(.001,time.monotonic()-started)
        performance=dict(mode='maximum' if c.get('maxPerf') else 'manual',sourceTips=sorted(i.tips),tuning=profile,pipeline=workers.metrics(),bc7=backend.stats(),imagery=raster.stats(),rasterSeconds=round(elapsed,3),tilesPerSecond=round((seen-reused)/elapsed,2),reusedTiles=reused,repairedJobs=journal.bad if journal else 0,
                         workerSeconds={k:round(v,3) for k,v in workers.seconds.items()},
                         **cache.stats())
        check(seen==total,tr('The number of processed tiles differs from the plan.'))
        if split:
            check(base_count,tr('The highest regular image level has no valid pixels.'))
            if pinfo['focus']:check(fc,tr('The detail areas contain no valid imagery.'))
        l,t,r,bottom=span(b,c['hi'])
        a.opened.clear()
        i.opened.clear()
        check(paired,tr('The highest level has no valid DEM and imagery. Check the area and levels.'))
        z=c['hi']; groups=[]; count=0
        if has_shapes:
            z=c['hi']; d=180.0/(1<<z)
            @functools.lru_cache(maxsize=48)
            def data(x,y):
                p=tile_path(root,'terrain',z,x,y,'f32')
                return np.fromfile(p,'<f4').reshape((257,257)) if p.exists() else None
            def sample(lon,lat):
                fx=(lon+180)/d;fy=(90-lat)/d
                x=min(r,max(l,math.floor(fx))); y=min(bottom,max(t,math.floor(fy)))
                u=(fx-x)*256;v=(fy-y)*256
                if not (0<=u<=256 and 0<=v<=256): return math.nan
                col=min(255,int(u)); row=min(255,int(v))
                p,q=u-col,v-row
                grid=data(x,y)
                if grid is None:return math.nan
                weights=[(0,0,1-p-q),(1,0,p),(0,1,q)] if p+q<=1 else [(1,1,p+q-1),(0,1,1-p),(1,0,1-q)]
                return sum(float(grid[row+dy,col+dx])*w for dx,dy,w in weights if w>1e-10)
            # Spool one mesh record per polygon to disk. No city-wide in-memory mesh list.
            tmp=root/'records.sqlite'
            db=sqlite3.connect(tmp)
            if journal and journal.resume:db.execute('DROP TABLE IF EXISTS records')
            db.execute('CREATE TABLE records(x INTEGER,y INTEGER,payload BLOB)')
            count=layer.GetFeatureCount(); zone=QgsRectangle(*b)
            for j,f in enumerate(layer):
                if j%25==0: progress(.60+.21*j/max(1,count),tr('Building meshes  {0:,} / {1:,}',j,count))
                ps=geom(f,conv)
                if not ps: stats['invalidOrEmpty']+=1
                for part,p in enumerate(ps):
                    if not zone.contains(p.boundingBox()):
                        stats['crossingExtent' if p.intersects(QgsGeometry.fromRect(zone)) else 'outside']+=1; continue
                    h,source=height(f,fields,c)
                    result=mesh(p,sample,h)
                    if not result: stats['missingGround']+=1; continue
                    hi,low,vs,idx=result
                    center=p.pointOnSurface().asPoint()
                    x=int((center.x()+180)/d);y=int((90-center.y())/d)
                    if not math.isfinite(sample(center.x(),center.y())):
                        stats['missingGround']+=1; continue
                    box=p.boundingBox()
                    rec=RECORD.pack(f.GetFID(),part,source,h,hi,low,len(vs),len(idx),box.xMinimum(),box.yMinimum(),box.xMaximum(),box.yMaximum())
                    db.execute('INSERT INTO records VALUES(?,?,?)',(x,y,rec+vs.tobytes()+idx.tobytes()))
                    stats[['','field','levels','fallback'][source]]+=1
            db.commit();db.execute('CREATE INDEX xy ON records(x,y)')
            groups=db.execute('SELECT x,y,count(*) FROM records GROUP BY x,y').fetchall()
            for k,(x,y,n) in enumerate(groups):
                progress(.81+.06*k/max(1,len(groups)),tr('Writing building tiles  {0} / {1}',k+1,len(groups)))
                p=tile_path(root,'buildings',z,x,y,'bin')
                p.parent.mkdir(parents=True,exist_ok=True)
                with p.open('wb') as f:
                    f.write(HEADER.pack(b'GB58',1,0,n))
                    for (payload,) in db.execute('SELECT payload FROM records WHERE x=? AND y=?',(x,y)): f.write(payload)
                checksums[p.relative_to(root).as_posix()]=digest(p)
            db.close();db=None;tmp.unlink()
        m=dict(schemaVersion='Geo58/1',datasetVersion=ident,bounds=b,crs='EPSG:4326',verticalDatum=c['datum'],
            verticalConversion=False,units='m',grid='geographic-2x1-NW',minLevel=c['lo'],maxLevel=z,
            buildingsEnabled=has_shapes,buildingLevel=z,tileCount=(total-stats.get('skippedEmptyTiles',0)),buildingParts=sum(row[2] for row in groups),
            buildSettings=dict(cores=workers.cores if workers.cpus else None,threads=workers.threads,
                               tileBatch=workers.batch,pngLevel=workers.png_level,pngThreads=workers.png_threads,cacheMiB=cache.request),
            performance=performance,
            sourceFeatures=count,stats=dict(stats),elevationRange=[min(v[0] for v in ranges),max(v[1] for v in ranges)],
            terrain='257x257 Float32 LE, NW, NaN, diagonal NE-SW',valid='257x257 UInt8 0/1',
            imagery='512x512 RGBA PNG',buildings='GB58 v1',checksums=checksums,
            sources=dict(dem=a.paths[0].name,image=i.paths[0].name,
                         **({'shape':Path(c['shape']).name} if has_shapes else {})),
            sourceFiles=dict(dem=[p.name for p in a.paths],image=[p.name for p in i.paths]),
            mosaicPriority='last-valid',candidateTiles=total,
            heightOptions={k:c.get(k) for k in ('height','levels','floor','fallback')})
        if split:
            m.update(schemaVersion='Geo58/2',terrainMin=c['lo'],terrainMax=c['hi'],
                     imageMin=c['ilo'],imageMax=c['ihi'],terrainCount=dc,imageCount=ic,
                     tileCount=dc+ic,detailCount=fc,detailRegions=c.get('detail',[]),
                     bc3=bool(c.get('bc3')),resampling=c.get('filter','bilinear'))
        if split and 'compression' in c:
            counts=Counter()
            for key in checksums:
                if key.endswith('.dds'):counts[codec.NAMES[key.split('/')[0]]]+=1
            plain=ic-sum(counts.values())
            if plain:counts['None']=plain
            m.update(texturePolicy=codec.policy(c),formatCounts=dict(counts),
                     gpuMemory=codec.memory(counts),bc3=counts['BC3']==ic)
        if c.get('ddsOnly'):
            check(ic>0 and not plain,tr('DDS tiles are missing'))
            m.update(schemaVersion='Geo58/3',imageStorage='dds-only',
                     imagery='512x512 DDS sRGB single mip',ddsBytes=sum(
                        (codec.BYTES[k]+(148 if k=='BC7' else 128))*n for k,n in counts.items()))
        if c.get('worldB'):
            from .world import configure
            check(ic==dc==2*(4**(z+1)-1)//3 and b==(-180.,-90.,180.,90.),tr('Global tile count or extent error'))
            m.update(verticalConversion=True,worldPreset='B',resampling='average',oceanMask='Natural Earth 1:10m Ocean',
                     sourceDatum='EGM2008',geoid='ETOPO 2022 30s geoid',imageCredit='Blue Marble Next Generation, NASA Earth Observatory, August 2004',
                     terrainCredit='NOAA NCEI ETOPO 2022 30 arc-second Ice Surface',heightRule='H + N, ocean or residual H below -500m set to 0')
            configure(root,c.get('region',''),c.get('regionOffset',0),c.get('regions'),c.get('blendMeters',100))
        from .preview import write_preview
        write_preview(root,m,progress)
        (root/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
        verify(root,lambda value,label:progress(.87+.13*value,label),workers.threads,workers.cpus)
        if journal:check(sources(a,i,c)==journal.stamp,tr('Source data changed during the build. Create a new DB.'))
        progress(1.,tr('Verification complete'))
        root.rename(final)
        success=True
        return final,m
    finally:
        if db is not None: db.close()
        if journal:journal.close(success)
        elif root.exists() and root.resolve().parent==out.resolve() and root.name=='.partial_'+ident:
            shutil.rmtree(root,ignore_errors=True)
