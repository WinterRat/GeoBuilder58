# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""CUDA imagery regression. No input data or CUDA compiler required."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import numpy as np
from geobuilder58.engine import gdal,osr,Mosaic,rect,Cancelled
from geobuilder58.cuda_raster import Raster,devices,Device
from geobuilder58.builder import build,verify


def test():
    with patch('geobuilder58.cuda_raster.Device',side_effect=RuntimeError('offline')):
        with Raster(dict(rasterBackend='auto')) as offline:
            assert offline.fail=='offline'
        try:
            with Raster(dict(rasterBackend='cuda',filter='lanczos')):pass
        except RuntimeError:pass
        else:raise AssertionError('required mode ignored failure')
    try:available=devices()
    except (RuntimeError,OSError,AttributeError):available=[]
    if not available:
        print('SKIP CUDA device tests')
        return
    cfg=dict(cudaDevice=available[0][0],rasterBackend='cuda',filter='lanczos')
    with TemporaryDirectory() as td:
        z,x,y=15,55900,9800
        box=rect(z,x,y)
        w,s,e,n=box
        size=e-w
        ref=osr.SpatialReference()
        ref.ImportFromEPSG(4326)
        def create(name,arr,step=512,left=0,nodata=None):
            path=str(Path(td)/(name+'.tif'))
            bands,h,width=arr.shape
            ds=gdal.GetDriverByName('GTiff').Create(path,width,h,bands,gdal.GDT_Byte)
            ds.SetProjection(ref.ExportToWkt())
            ds.SetGeoTransform((w+left*size,size/step,0,n,0,-size/step))
            for k in range(bands):
                band=ds.GetRasterBand(k+1)
                band.WriteArray(arr[k])
                if nodata is not None:band.SetNoDataValue(nodata)
                if bands>1:band.SetColorInterpretation(gdal.GCI_RedBand+k)
            band=ds=None
            return path
        base=create('base',np.full((3,512,1024),80,'u1'))
        dem=create('dem',np.full((1,512,1024),10,'u1'))
        overlay=np.full((4,256,256),150,'u1')
        overlay[3]=255
        overlay[3,64:192,64:192]=0
        overlay[:3,64:192,64:192]=255
        over=create('overlay',overlay,256,.5)
        grey=np.full((1,512,512),98,'u1')
        grey[:,64:256,64:256]=0
        hole=create('hole',grey,nodata=0)
        raw=np.random.default_rng(18).integers(15,240,(3,768,1536),dtype='u1')
        textured=create('scene',raw,768)
        a=Mosaic([base,over],False)
        with Raster(cfg) as gpu:
            im=gpu.render(a,box,'lanczos')
            assert tuple(im[:,80,300])==(150,150,150,255)
            assert tuple(im[:,200,480])==(80,80,80,255)
            assert np.all(im[:3,20:100,:256]==80)
            assert gpu.render(Mosaic([over,base],False),box,'lanczos')[0,80,300]==80
            assert gpu.render(Mosaic([base,hole],False),box,'lanczos')[2,128,80]==80
            assert gpu.render(Mosaic([hole],False),box,'lanczos')[3,120,100]==0
            assert not gpu.render(Mosaic([hole],False),rect(z,x+1,y),'lanczos').any()
            for dx in (0,1):
                bb=rect(z,x+dx,y)
                scene=Mosaic([textured],False)
                out=gpu.render(scene,bb,'lanczos')
                refim=scene.render(bb,'lanczos')[:,1:-1,1:-1]
                assert np.array_equal(out[3],refim[3])
                err=abs(out[:3].astype(int)-refim[:3])
                print('synthetic error',dx,err.mean(),err.max())
                assert err.mean()<.1 and err.max()<=2
        web=str(Path(td)/'projected.tif')
        gdal.Warp(web,over,dstSRS='EPSG:5186').FlushCache()
        mix=Mosaic([base,web],False)
        with Raster(dict(cfg,rasterBackend='auto')) as gpu:
            im=gpu.render(mix,box,'lanczos')
            assert np.array_equal(im,mix.render(box,'lanczos')[:,1:-1,1:-1])
            assert gpu.counts['gdalSources']==gpu.counts['lanczosSources']==1
            for method in ['cubic','bilinear']:
                assert np.array_equal(gpu.render(mix,box,method),mix.render(box,method)[:,1:-1,1:-1])
            with patch.object(Device,'add',side_effect=RuntimeError('transfer')):
                assert np.array_equal(gpu.render(a,box,'lanczos'),a.render(box,'lanczos')[:,1:-1,1:-1])
                assert gpu.fail and gpu.counts['cpuTiles']==1
        with Raster(cfg) as gpu:
            try:gpu.render(mix,box,'lanczos')
            except RuntimeError:pass
            else:raise AssertionError('strict mode accepted projected source')
        cfg.update(out=td,dem=[dem],image=[base,over],lo=z,hi=z,ilo=z,ihi=z,datum='unknown',
                   compression='BC7',bc7Backend='cuda',threads=1,cores=1,fastPNG=True)
        folder,m=build(cfg)
        assert verify(folder)['performance']['imagery']['mosaicTiles']==2
        assert m['performance']['bc7']['cudaTiles']==2
        def stop(f,label):
            if f>0:raise Cancelled()
        try:build(cfg,stop)
        except Cancelled:pass
        else:raise AssertionError('cancel')
        assert not list(Path(td).glob('.partial_*'))
        a.opened.clear()
        mix.opened.clear()
        scene.opened.clear()
        import gc
        gc.collect()
        print('PASS CUDA Lanczos, masks, borders, mixed CRS, overlap order, fallback, BC7, cancel')
if __name__=='__main__':test()

