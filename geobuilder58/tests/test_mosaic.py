# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run from the plugin parent with QGIS Python. Synthetic files only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from geobuilder58.engine import gdal,osr,rect,inspect,np
from geobuilder58.builder import build,verify

def test():
    with TemporaryDirectory() as tmp:
        p=Path(tmp)
        z=14
        w,_,_,n=rect(z,27950,4900)
        d=180/2**z
        ref=osr.SpatialReference()
        ref.ImportFromEPSG(4326)
        def src(name,left,right,value,dem=False,hole=False,top=0,bottom=1,scale=256):
            path=p/(name+'.tif')
            width=round((right-left)*scale)
            height=round((bottom-top)*scale)
            out=gdal.GetDriverByName('GTiff').Create(str(path),width,height,1 if dem else 4,
                gdal.GDT_Int16 if dem else gdal.GDT_Byte)
            out.SetGeoTransform((w+left*d,d/scale,0,n-top*d,0,-d/scale))
            out.SetProjection(ref.ExportToWkt())
            for k in range(1,out.RasterCount+1):
                band=out.GetRasterBand(k)
                if dem:band.SetNoDataValue(-9999)
                else:band.SetColorInterpretation(gdal.GCI_RedBand+k-1)
                band.Fill(value if k!=4 else 255)
                if hole and (dem or k==4):
                    band.WriteArray(np.full((height//2,width//2),-9999 if dem else 0,
                                           'i2' if dem else 'u1'),width//4,height//4)
            out=None
            return str(path)
        def export(dems,images,**opts):
            c=dict(dem=dems,image=images,out=tmp,lo=z,hi=z,datum='unknown',**opts)
            f,m=build(c)
            assert verify(f)['tileCount']==m['tileCount']
            return (gdal.Open(str(f/'terrain.vrt')).ReadAsArray(),
                    gdal.Open(str(f/'imagery.vrt')).ReadAsArray(),m)
        base=src('base DEM',0,3,10,True)
        d1=src('west',0,1,11,True)
        d2=src('east',1,3,12,True,scale=512)
        i1=src('west image',0,1,90)
        i2=src('east image',1,3,150,scale=512)
        all_img=src('full',0,3,100)
        a,i,m=export([base],[i1,i2])
        assert i[0,50,50]==90 and i[0,50,800]==150 and m['tileCount']==3
        a,i,m=export([d1,d2],[all_img])
        assert a[40,40]==11 and a[40,400]==12 and np.isfinite(a[40,255:258]).all()
        a,i,m=export([d1,d2],[i1,i2])
        assert a[40,40]==11 and a[40,400]==12 and i[0,20,50]==90 and i[0,20,800]==150
        overlay=src('overlay',.5,1.5,55,True,True)
        photo=src('overlay image',.5,1.5,77,False,True)
        a,i,m=export([base,overlay],[all_img,photo])
        assert a[128,256]==10 and a[50,256]==55 and i[0,256,512]==100 and i[0,100,512]==77
        a,i,m=export([overlay,base],[photo,all_img])
        assert a[50,256]==10 and i[0,100,512]==100
        a,i,m=export([base],[photo])
        assert np.isnan(a[128,256]) and i[3,256,512]==0
        far=src('far image',2,3,200)
        a,i,m=export([base],[i1,far])
        assert m['tileCount']==2 and np.isnan(a[80,370]) and i[3,225,750]==0 and i[0,100,1300]==200
        a,i,m=export([d1,d2],[src('top',.25,2.25,100,bottom=.5),far],
                     roi=[w+d*.5,n-.95*d,w+d*2.5,n-.25*d])
        assert np.isnan(a[170,350]) and np.isfinite(a[100,350]) and np.isfinite(a[170,600])
        west=src('left',0,.25,100,True)
        east=src('right',.75,1,110,True)
        a,i,m=export([west,east],[i1])
        assert np.isnan(a[100,128]) and i[3,200,256]==0
        assert a[100,32]==100 and a[100,220]==110
        try:inspect(dict(dem=[d1],image=[far],lo=z,hi=z))
        except ValueError:pass
        else: raise AssertionError('disjoint')
        print('PASS: 1:N N:1 N:M, edges, variable resolution, priority, alpha, NoData, sparse VRT, ROI')
if __name__=='__main__':test()
