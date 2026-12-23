# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Small offline fixture for the same cube-free WGS84 world path."""
from geobuilder58.world import *
from geobuilder58.builder import build,verify
from tempfile import TemporaryDirectory

def run(path):
    folder=Path(path).resolve()
    folder.mkdir(exist_ok=True)
    def tif(url,data,x,y,size):
        h,w=data.shape[-2:]
        ds=gdal.GetDriverByName('GTiff').Create(str(folder/name(url)),w,h,len(data),
            gdal.GDT_Byte if len(data)==3 else gdal.GDT_Float32)
        ds.SetGeoTransform((x,size/w,0,y,0,-size/w))
        ds.SetProjection('EPSG:4326')
        for j,a in enumerate(data):ds.GetRasterBand(j+1).WriteArray(a)
        ds=None
    land=np.full((1,512,1024),-50,'f4')
    land[:,100:120,10:30]=-3200
    tif(DEM,land,-180,90,360)
    tif(GEOID,np.full((1,512,1024),20,'f4'),-180,90,360)
    from zipfile import ZipFile
    from osgeo import osr
    d=ogr.GetDriverByName('ESRI Shapefile').CreateDataSource(str(folder/'ne_10m_ocean.shp'))
    s=osr.SpatialReference();s.ImportFromEPSG(4326)
    layer=d.CreateLayer('ne_10m_ocean',s,ogr.wkbPolygon)
    f=ogr.Feature(layer.GetLayerDefn())
    f.SetGeometry(ogr.CreateGeometryFromWkt('POLYGON((-72 -45,72 -45,72 45,-72 45,-72 -45))'))
    layer.CreateFeature(f)
    f=layer=d=None
    with ZipFile(folder/name(OCEAN),'w') as z:
        for p in folder.glob('ne_10m_ocean.*'):
            if p.suffix!='.zip':z.write(p,p.name)
    noop=lambda *a:None
    dem=prepare_dem(folder,folder,noop,1024)
    arr=gdal.Open(dem).ReadAsArray()
    assert arr[220,40]==20
    assert arr[512,1024]==20 and arr[512,30]==-30
    assert np.array_equal(arr[:,0],arr[:,-1])
    assert np.ptp(arr[0])==np.ptp(arr[-1])==0
    images=[]
    for k,url in enumerate(IMAGES):
        tif(url,np.full((3,512,512),30+k*28,'u1'),-180+90*(k%4),90-90*(k//4),90)
        images.append(prepare_image(folder,folder,k,noop,1024))
    c=preset(folder,dem,images,z=2)
    c.update(threads=4,cores=4)
    final,m=build(c)
    assert verify(final)['terrainCount']==m['imageCount']==42
    assert m['worldPreset']=='B' and m['elevationRange']==[-30.,20.]
    assert gdal.Open(str(overview(final))).RasterXSize==4096
    from PIL import Image
    for x in range(2):
        im=Image.open(final/'gpu_bc1'/'0'/str(x)/'0.dds').convert('RGB')
        for j in range(2):
            for i in range(2):assert abs(im.getpixel((128+256*i,128+256*j))[0]-(30+28*(x*2+i+j*4)))<10
    print('PASS world B mock poles, ocean, dateline, geoid, 42+42, N/S order',final)
    return final
if __name__=='__main__':
    with TemporaryDirectory() as path:run(path)
