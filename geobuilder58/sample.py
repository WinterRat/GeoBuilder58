# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Synthetic data for local pipeline and UI tests. No downloaded imagery."""
from .engine import Path, gdal, ogr, osr, rect, span, np
from PIL import Image, ImageDraw
import json

def example(parent):
    p=Path(parent);p.mkdir(exist_ok=False,parents=True)
    z=14
    x,y,_,_=span((127.382,36.35,127.383,36.351),z)
    w,_,_,n=rect(z,x,y)
    d=180/(1<<z)
    ref=osr.SpatialReference();ref.ImportFromEPSG(4326)
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    N=1024
    def tif(path,arr,kind):
        ds=gdal.GetDriverByName('GTiff').Create(str(p/path),N,N,len(arr),kind,options=['TILED=YES','COMPRESS=DEFLATE'])
        ds.SetProjection(ref.ExportToWkt())
        ds.SetGeoTransform((w,2*d/N,0,n,0,-2*d/N))
        for j,data in enumerate(arr):
            band=ds.GetRasterBand(j+1);band.WriteArray(data)
            if len(arr)==1: band.SetNoDataValue(-9999);band.SetUnitType('m')
            else: band.SetColorInterpretation(gdal.GCI_RedBand+j)
        ds.FlushCache();ds=None
    yy,xx=np.mgrid[0:N,0:N]
    h=(62+xx*.018+yy*.005+np.sin(xx/90)*3).astype('f4')
    h[15:72,18:80]=-9999
    tif('terrain.tif',[h],gdal.GDT_Float32)
    rnd=np.random.default_rng(15)
    noise=rnd.normal(0,3,(N,N,1))
    im=Image.fromarray((np.array([72,112,91])+noise).astype('uint8'))
    dr=ImageDraw.Draw(im)
    for u in range(60,N,150):
        dr.line((u,0,u,N),fill='#c4c2b2',width=18)
        dr.line((0,u,N,u),fill='#c4c2b2',width=18)
    ds=ogr.GetDriverByName('ESRI Shapefile').CreateDataSource(str(p/'buildings.shp'))
    lyr=ds.CreateLayer('buildings',ref,ogr.wkbPolygon,options=['ENCODING=UTF-8'])
    for key in ('height','levels'): lyr.CreateField(ogr.FieldDefn(key,ogr.OFTReal))
    for k in range(36):
        a=84+(k%6)*150; b=84+(k//6)*150
        width=93 if k%3 else 77
        if k==14: width=144
        def ring(l,t,r,bt):
            o=ogr.Geometry(ogr.wkbLinearRing)
            for u,v in [(l,t),(r,t),(r,bt),(l,bt),(l,t)]:o.AddPoint_2D(w+2*d*u/N,n-2*d*v/N)
            return o
        poly=ogr.Geometry(ogr.wkbPolygon);poly.AddGeometry(ring(a,b,a+width,b+92))
        dr.rectangle((a,b,a+width,b+92),fill='#b49e86' if k%2 else '#879598')
        if k%5==0:
            poly.AddGeometry(ring(a+18,b+20,a+59,b+68))
            dr.rectangle((a+18,b+20,a+59,b+68),fill='#597353')
        f=ogr.Feature(lyr.GetLayerDefn());f.SetGeometry(poly)
        if k%3==0:f.SetField('height',18+k)
        if k%3==1:f.SetField('levels',5)
        lyr.CreateFeature(f);f=None
    lyr=None;ds=None
    tif('image.tif',np.moveaxis(np.asarray(im),-1,0),gdal.GDT_Byte)
    return dict(dem=str(p/'terrain.tif'),image=str(p/'image.tif'),shape=str(p/'buildings.shp'),
        out=str(p/'Output'),lo=13,hi=14,datum='unknown',height='',levels='',floor=3.,fallback=9.,roi=None)
