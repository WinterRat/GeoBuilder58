# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""CUDA hardware tests plus CPU fallback and strict-mode simulation."""
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path
from io import BytesIO
from PIL import Image
import numpy as np
from geobuilder58 import cuda_bc7 as cu,codec
from geobuilder58.builder import build,verify
from geobuilder58.sample import example
from geobuilder58.engine import Cancelled

def main():
    with patch.object(cu,'Encoder',side_effect=RuntimeError('test unavailable')):
        with patch.object(codec,'library'),patch.object(codec,'bc7',return_value=b'cpu'):
            with cu.Backend(dict(bc7Backend='auto'),True) as b:
                assert b.compress(None,'Normal')==b'cpu'
                assert b.reason and b.cpu_count==1 and not b.gpu_count
        try:
            with cu.Backend(dict(bc7Backend='cuda'),True):raise AssertionError()
        except RuntimeError as exc:assert 'test unavailable' in str(exc)
        with cu.Backend(dict(bc7Backend='cuda'),False) as idle:assert not idle.gpu
    try:devices=cu.devices()
    except (OSError,AttributeError,RuntimeError):devices=[]
    if not devices:
        print('SKIP: no compatible CUDA device')
        return
    c=dict(bc7Backend='cuda',cudaDevice=devices[0][0],ueRoot='missing')
    a=np.random.default_rng(42).integers(0,256,(512,512,4),dtype=np.uint8)
    a[:,:,3]=np.where(a[:,:,3]>127,255,0)
    a[0:128,:,3]=255
    a[128:192,:,3]=0
    a[192:256,:,:]=255
    a[256:320,:,:]=0
    with cu.Backend(c,True) as enc:
        prev=1e12
        for q in codec.QUALITY:
            d=enc.compress(a,q)
            assert d==enc.compress(a,q)
            assert len(d)==262292
            decoded=np.asarray(Image.open(BytesIO(d)).convert('RGBA'))
            assert np.array_equal(decoded[:,:,3],a[:,:,3]),q
            assert (decoded[192:256]==255).all() and not decoded[256:320].any()
            err=np.mean((a.astype('f4')[:128]-decoded[:128])**2)
            assert err<=prev
            prev=err
            modes=np.frombuffer(d[148:],dtype='u1')[::16]
            assert ((modes & 63)==32).any() and ((modes & 127)==64).any()
            if q!='Fast':assert ((modes & 3)==2).any()
        grad=np.zeros_like(a)
        grad[:,:,3]=np.arange(512,dtype='u1')
        out=np.asarray(Image.open(BytesIO(enc.compress(grad,'Normal'))))
        assert abs(out[:,:,3].astype(int)-grad[:,:,3]).max()<=2
    with TemporaryDirectory() as td:
        c.update(example(Path(td)/'s'))
        c.update(ilo=13,ihi=14,shape='',compression='Hybrid',farZoom=13,fastPNG=True,
                 rules=[],cores=1,threads=1)
        p,m=build(c)
        assert verify(p)['formatCounts']=={'BC1':2,'BC7':4}
        stats=m['performance']['bc7']
        assert stats['cudaTiles']==4 and not stats['cpuTiles']
        def stop(frac,msg):
            if frac>.03:raise Cancelled()
        try:build(c,stop)
        except Cancelled:pass
        else:raise AssertionError('cancel')
        assert not list(p.parent.glob('.partial_*'))
        if codec.dll_path().is_file():
            c.update(ueRoot='',bc7Backend='auto')
            with patch.object(cu.Encoder,'run_batch',side_effect=[[b'\xc0'+b'\xff'*7+b'\0'*8],RuntimeError('device error')]):
                f,v=build(c)
                assert verify(f)['performance']['bc7']['cpuTiles']==4
                assert v['performance']['bc7']['fallback']=='device error'
    print('PASS CUDA',devices,'modes 1/5/6, alpha, levels, hybrid, cancel, fallback')
if __name__=='__main__':main()
