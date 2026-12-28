# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Restartable Geo58 raster jobs. The journal lives outside the published DB."""
from .i18n import tr
import json,os,hashlib,sqlite3,re,time
from pathlib import Path
from .engine import gdal,check,check_stop
from . import codec

VERSION='Geo58-resume/1.9'
EXCLUDE={'out','ueRoot','resumePath','resumeEnabled','cores','threads','pngThreads','tileBatch','cacheMiB','vramMiB','cudaStreams','autoTune','directGPU','_journal','maxPerf','processes'}
SIZES={'.f32':257*257*4,'.u8':257*257}


def settings(c):
    return json.loads(json.dumps({k:v for k,v in c.items() if k not in EXCLUDE and not k.startswith('_')},default=str,allow_nan=False))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,allow_nan=False).encode()).hexdigest()


def sources(a,i,c):
    files=set()
    for path in a.paths+i.paths:
        check_stop()
        ds=gdal.Open(str(path),gdal.GA_ReadOnly)
        for f in (ds.GetFileList() or [path]):
            files.add(Path(f).resolve())
        ds=None
    if c.get('shape'):
        path=Path(c['shape'])
        for ext in ('.shp','.shx','.dbf','.prj','.cpg'):
            p=path.with_suffix(ext)
            if p.exists():files.add(p.resolve())
    result=[]
    for p in sorted(files):
        s=p.stat()
        result.append([str(p),s.st_size,s.st_mtime_ns])
    return fingerprint(result)


def load_config(path):
    path=Path(path).resolve()
    check(path.name=='resume.json' and re.fullmatch(r'Geo58_resume_\d{8}_\d{6}_[0-9a-f]{6}',path.parent.name),
          tr('Select resume.json inside a Geo58_resume folder.'))
    spec=json.loads(path.read_text(encoding='utf8'))
    check(spec['version']==VERSION and spec['id']==path.parent.name[13:] and
          fingerprint(spec['settings'])==spec['hash'],tr('Checkpoint information does not match.'))
    c={k:v for k,v in spec['settings'].items() if k not in EXCLUDE}
    c.update(out=str(path.parent.parent),resumeEnabled=True,resumePath=str(path))
    return c


class Journal:
    def __init__(self):
        self.db=None
        self.new=0
        self.reused=0
        self.bad=0
        self.last=time.monotonic()
        self.recording=False

    def key(self,job):
        # Pyramid builds commit terrain and imagery separately, even at the same XYZ.
        return (job[0]+(32 if self.bottom and job[4] else 0),job[1],job[2])

    def open(self,c,a,i,ident,reserve):
        self.bottom=bool(c.get('bottomUp'))
        self.out=Path(c['out']).resolve()
        self.pol=codec.policy(c)
        resuming=bool(c.get('resumePath'))
        if resuming:
            path=Path(c['resumePath']).resolve()
            saved=load_config(path)
            check(self.out==path.parent.parent and settings(saved)==settings(c),
                  tr('Inputs or settings differ from the interrupted build. Create a new DB.'))
            ident=path.parent.name[13:]
        self.folder=self.out/('Geo58_resume_'+ident)
        self.root=self.folder/'tiles'
        self.path=self.folder/'resume.json'
        self.final=self.out/('Geo58_'+ident)
        check(not self.final.exists(),tr('This DB is already complete.'))
        stamp=sources(a,i,c)
        data=settings(c)
        self.signature=fingerprint(data)
        if not resuming:
            self.folder.mkdir()
            self.root.mkdir()
        else:
            check(self.root.is_dir() and not self.root.is_symlink() and self.root.resolve().parent==self.folder,
                  tr('Check the working folder.'))
        self.db=sqlite3.connect(self.folder/'progress.sqlite',timeout=0)
        db=self.db
        db.execute('PRAGMA locking_mode=EXCLUSIVE')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA trusted_schema=OFF')
        try:db.execute('BEGIN EXCLUSIVE')
        except sqlite3.OperationalError as exc:raise ValueError(tr('Another task is using this checkpoint.')) from exc
        if not resuming:
            db.execute('CREATE TABLE config(sig TEXT, stamp TEXT)')
            db.execute('INSERT INTO config VALUES (?,?)',(self.signature,stamp))
            db.execute('CREATE TABLE done(z INTEGER,x INTEGER,y INTEGER,data TEXT,bytes INTEGER,PRIMARY KEY(z,x,y)) WITHOUT ROWID')
            db.commit()
            tmp=self.path.with_suffix('.tmp')
            with tmp.open('w',encoding='utf8') as f:
                json.dump(dict(version=VERSION,id=ident,settings=data,hash=self.signature),f,ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(self.path)
        else:
            check(db.execute('SELECT sig,stamp FROM config').fetchone()==(self.signature,stamp),
                  tr('Source paths, sizes, timestamps or settings changed. The interrupted work is kept. Create a new DB.'))
            db.commit()
        c['_journal']=str(self.path)
        self.recording=True
        self.resume=resuming
        self.stamp=stamp
        saved_bytes=db.execute('SELECT COALESCE(sum(bytes),0) FROM done').fetchone()[0]
        return ident,self.root,self.final,max(0,reserve-saved_bytes)

    def read(self,job,digest):
        check_stop()
        if not self.resume:return None
        z,x,y,terrain,photo=job
        row=self.db.execute('SELECT data FROM done WHERE z=? AND x=? AND y=?',self.key(job)).fetchone()
        if not row:return None
        try:
            hashes,meta=json.loads(row[0])
            keys=set()
            if meta['dem'] and terrain:keys.update([f'terrain/{z}/{x}/{y}.f32',f'valid/{z}/{x}/{y}.u8'])
            if meta['image'] and photo:
                fmt=codec.at(self.pol,z,x,y)
                if not self.pol['ddsOnly']:keys.add(f'imagery/{z}/{x}/{y}.png')
                if fmt!='None':keys.add(f'{codec.DIRS[fmt]}/{z}/{x}/{y}.dds')
            if set(hashes)==keys and all(digest(self.root/k)==hashes[k] for k in keys):
                self.reused+=1
                return hashes,meta
        except (OSError,ValueError,KeyError,TypeError):pass
        self.bad+=1
        return None

    def add(self,job,hashes,meta):
        # Sizes of fixed formats are known. A stat per file is slow behind Windows Defender.
        size=0
        for key in hashes:
            ext=key[key.rfind('.'):]
            if ext=='.dds':
                fmt=codec.NAMES[key.split('/',1)[0]]
                size+=codec.BYTES[fmt]+(148 if fmt=='BC7' else 128)
            else:size+=SIZES.get(ext) or (self.root/key).stat().st_size
        self.db.execute('INSERT OR REPLACE INTO done VALUES (?,?,?,?,?)',
                        (*self.key(job),json.dumps([hashes,meta],allow_nan=False),size))
        self.new+=1
        if self.new%2048==0 or time.monotonic()-self.last>=2:
            self.db.commit()
            self.last=time.monotonic()

    def close(self,success):
        if self.db:
            try:
                if self.recording:self.db.commit()
            finally:self.db.close()
        if success:
            try:
                self.path.unlink()
                (self.folder/'progress.sqlite').unlink()
                self.folder.rmdir()
            except OSError:pass
