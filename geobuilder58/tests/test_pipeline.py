# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
import tempfile
from pathlib import Path
from geobuilder58.engine import inspect,Cancelled, np
from geobuilder58.builder import build,verify,HEADER,RECORD
from geobuilder58.sample import example

def test():
    with tempfile.TemporaryDirectory() as folder:
        c=example(Path(folder)/'경로 테스트')  # non-ASCII path on purpose
        inf=inspect(c)
        print(inf)
        out,m=build(c)
        print(out,m['stats'],m['tileCount'])
        assert m['stats']['field']==m['stats']['levels']==m['stats']['fallback']==12
        assert m['buildingParts']==36 and m['tileCount']==inf['tiles']
        ids=set()
        for p in out.glob('buildings/*/*/*.bin'):
            with p.open('rb') as f:
                count=HEADER.unpack(f.read(HEADER.size))[3]
                for j in range(count):
                    fid,part,source,h,hi,lo,nv,nt,*bbox=RECORD.unpack(f.read(RECORD.size))
                    assert (fid,part) not in ids
                    ids.add((fid,part))
                    vs=np.frombuffer(f.read(nv*24),'<f8').reshape((-1,3))
                    idx=np.frombuffer(f.read(nt*12),'<u4').reshape((-1,3))
                    assert hi>lo and np.allclose(vs[:,2].max(),hi+h)
                    if fid==0:
                        assert nv==16 and nt==24
                        # Roof leaves the inner courtyard open.
                        roof=vs[idx[:8],:2];u=roof[:,1]-roof[:,0];v=roof[:,2]-roof[:,0]
                        area=(u[:,0]*v[:,1]-u[:,1]*v[:,0]).sum()/2
                        assert abs(area/((bbox[2]-bbox[0])*(bbox[3]-bbox[1]))-(1-41*48/(77*92)))<1e-7
        assert len(ids)==36
        assert len(list(out.glob('terrain/14/*/*.f32')))==4
        def cancel(q,label):
            if q>.01: raise Cancelled()
        try: build(c,cancel)
        except Cancelled: pass
        else: raise AssertionError('cancel')
        assert list(out.parent.iterdir())==[out]
        next(out.glob('imagery/*/*/*.png')).write_bytes(b'bad')
        try: verify(out)
        except ValueError: pass
        else: raise AssertionError('corruption')
        print('PASS: mesh, holes, seams, no duplicates, cancellation, corruption')

if __name__=='__main__':test()
