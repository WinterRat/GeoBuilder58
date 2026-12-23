# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise distinct tiles, two concurrent streams, odd tails and CPU recovery."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import numpy as np
from geobuilder58 import cuda_bc7 as cu,codec


def test():
    with patch('geobuilder58.memory.physical',return_value=(16384,8192)):
        assert [cu.batch_size(dict(threads=n)) for n in (1,4,16)]==[1,2,4]
    with patch('geobuilder58.memory.physical',return_value=(16384,1024)):
        assert cu.batch_size(dict(threads=16))==1
    for size in (-1,17):
        try:cu.batch_size(dict(tileBatch=size))
        except ValueError:pass
        else:raise AssertionError('batch limit')
    try:available=cu.devices()
    except (OSError,AttributeError,RuntimeError):available=[]
    if not available:
        print('SKIP BC7 stream hardware tests')
        return
    c=dict(bc7Backend='cuda',threads=8,tileBatch=16,cudaDevice=available[0][0])
    images=np.random.default_rng(42).integers(0,256,(16,512,512,4),dtype=np.uint8)
    images[::2,:,:,3]=255
    with cu.Backend(c,True) as b,ThreadPoolExecutor(2) as pool:
        for q in codec.QUALITY:
            single=[b.compress(image,q) for image in images]
            x=pool.submit(b.compress_batch,images,q)
            y=pool.submit(b.compress_batch,images[::3],q)
            assert x.result()==single and y.result()==single[::3]
        assert b.stats()['maxBatch']==16 and b.stats()['streams']==2
    with cu.Backend(dict(c,bc7Backend='auto'),True) as b:
        with patch.object(b.gpu,'run_batch',side_effect=RuntimeError('batch failure')),patch.object(codec,'library'),patch.object(codec,'bc7',return_value=b'cpu'):
            assert b.compress_batch(images[:3],'Normal')==[b'cpu']*3
            assert b.stats()['cpuTiles']==3 and b.stats()['fallback']=='batch failure'
    print('PASS CUDA streams, modes, batches 1/6/16, fallback and bounds')


if __name__=='__main__':test()
