# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Geo58 geographic raster tiles and building mesh writer. Offline processing."""
from .i18n import tr
from pathlib import Path
import math, os, re
import numpy as np
from osgeo import gdal, ogr, osr
if os.environ.get('GEO58_WORKER'):
    QgsGeometry=QgsRectangle=Qgis=None      # worker processes never touch buildings
else:from qgis.core import QgsGeometry, QgsRectangle, Qgis

class Cancelled(Exception): pass

# Use a per-job event. Never call Qt or cancel another build from a GDAL worker.
from threading import local
_stop=local()
def set_stop(event):
    _stop.event=event

def stop_event():
    return getattr(_stop,'event',None)

def check_stop():
    event=stop_event()
    if event is not None and event.is_set():raise Cancelled()

def abortable():
    event=stop_event()
    if event is None:return {}
    return dict(callback=lambda *_:int(not event.is_set()))


def check(cond, msg):
    if not cond: raise ValueError(msg)

def rect(z,x,y):
    d=180.0/(1<<z)
    return (-180+x*d,90-(y+1)*d,-180+(x+1)*d,90-y*d)

def span(b,z):
    w,s,e,n=b
    d=180.0/(1<<z)
    return (math.floor((w+180)/d),math.floor((90-n)/d),
            math.ceil((e+180)/d)-1,math.ceil((90-s)/d)-1)

def read_raster(path, dem):
    a=gdal.Open(str(path),gdal.GA_ReadOnly)
    check(a is not None, tr('Cannot open raster. {0}',path))
    check(a.GetProjection() and a.GetGeoTransform(can_return_null=True),tr('The raster needs a CRS and a geotransform.'))
    check(a.RasterCount>=1,tr('The raster is empty.'))
    band=a.GetRasterBand(1)
    if dem:
        check(band.GetUnitType().lower() not in ('ft','foot','feet','us_survey_foot','us survey foot'),tr('Convert the DEM to metres.'))
        check(not gdal.DataTypeIsComplex(band.DataType),tr('Complex DEMs are not supported.'))
    else:
        check(a.RasterCount in (1,3,4) and band.DataType==gdal.GDT_Byte and not band.GetColorTable(),
              tr('Imagery must be 8-bit RGB, RGBA or greyscale. Convert multispectral or palette images to RGB first.'))
        if a.RasterCount==4:
            check(a.GetRasterBand(4).GetColorInterpretation()==gdal.GCI_AlphaBand,tr('Four-band imagery is supported only when band 4 is alpha.'))
    gt=a.GetGeoTransform()
    ref=a.GetSpatialRef().Clone()
    dst=osr.SpatialReference()
    dst.ImportFromEPSG(4326)
    for crs in (ref,dst):
        crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    conv=osr.CoordinateTransformation(ref,dst)
    # Trace all four edges, including rotated footprints and curved projected edges.
    corners=[(0,0),(a.RasterXSize,0),(a.RasterXSize,a.RasterYSize),(0,a.RasterYSize)]
    edge=[gdal.ApplyGeoTransform(gt, x+(u-x)*j/64, y+(v-y)*j/64)
          for k,(x,y) in enumerate(corners) for u,v in [corners[k-1]] for j in range(64)]
    coords=conv.TransformPoints(edge)
    xs,ys=zip(*[(p[0],p[1]) for p in coords])
    check(all(map(math.isfinite, xs+ys)), tr('Conversion to WGS84 bounds failed'))
    return a,(min(xs),min(ys),max(xs),max(ys))


def intersection(a,b):
    w,s,e,n=max(a[0],b[0]),max(a[1],b[1]),min(a[2],b[2]),min(a[3],b[3])
    if w<e and s<n:
        return w,s,e,n


def coverage(dems,images,roi=None):
    limit=(-180.,-90.,180.,90.)
    if roi:
        check(len(roi)==4 and all(math.isfinite(v) for v in roi),tr('Enter four bounds values.'))
        limit=intersection(limit,roi)
    boxes=[]
    used=[set(),set()]
    for j,a in enumerate(dems):
        area=intersection(a,limit) if limit else None
        if not area: continue
        for k,i in enumerate(images):
            common=intersection(area,i)
            if common:
                boxes.append(common)
                used[0].add(j)
                used[1].add(k)
    check(boxes,tr('DEM and imagery do not overlap in the selected area. Check the CRS and extents.'))
    bounds=tuple(f(col) for f,col in zip((min,min,max,max),zip(*boxes)))
    return dict(bounds=bounds,boxes=list(dict.fromkeys(boxes)),used=list(map(len,used)))


def strips(boxes,z):
    # Sweep y events and merge overlapping x runs. Never allocate the enclosing grid.
    events={}
    for k,box in enumerate(boxes):
        x,y,r,t=span(box,z)
        events.setdefault(y,[]).append((k,(x,r)))
        events.setdefault(t+1,[]).append((k,None))
    active={}
    prev=None
    for y in sorted(events):
        if active:
            runs=[]
            for x,r in sorted(active.values()):
                if runs and x<=runs[-1][1]+1:
                    runs[-1]=(runs[-1][0],max(r,runs[-1][1]))
                else: runs.append((x,r))
            yield prev,y,runs
        for k,item in events[y]:
            if item is None: active.pop(k,None)
            else: active[k]=item
        prev=y


def rows(boxes,z):
    for top,end,runs in strips(boxes,z):
        for y in range(top,end):
            yield y,(x for left,right in runs for x in range(left,right+1))


def native(ds):
    """Block size and width of the file that holds the pixels, looking through a VRT."""
    width=ds.RasterXSize
    block=ds.GetRasterBand(1).GetBlockSize()
    if ds.GetDriver().ShortName=='VRT':
        for name in ds.GetFileList() or []:
            if name.lower().endswith(('.vrt','.ovr','.xml')):continue
            try:src=gdal.Open(name)
            except RuntimeError:continue
            if src:return src.GetRasterBand(1).GetBlockSize(),src.RasterXSize
    return block,width


class Mosaic:
    def __init__(self,files,dem):
        self.dem=dem
        self.paths=[]
        self.boxes=[]
        self.steps=[]
        self.sizes=[]
        self.opened={}
        self.tips=set()
        self.proxy={}       # path -> VRT that adds overviews, see overviews.py
        self.pyramids=[]    # step, size, coarsest reduction, bands and box of each file
        if isinstance(files,(str,Path)): files=[files]
        label='DEM' if dem else tr('Orthoimage')
        check(files, label+tr(' input is required.'))
        for file in files:
            check_stop()
            path=Path(file).resolve()
            if path in self.paths: continue
            check(path.is_file(),tr('Check the input file. {0}',file))
            try:
                ds,b=read_raster(path,dem)
            except Exception as exc:
                raise ValueError(f'{label} · {path.name} · {exc}') from exc
            # Native geotransform at raster centre, expressed as angular spacing.
            gt=ds.GetGeoTransform()
            srs=ds.GetSpatialRef().Clone()
            dst=osr.SpatialReference()
            dst.ImportFromEPSG(4326)
            for crs in (srs,dst): crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            tx=osr.CoordinateTransformation(srs,dst)
            pts=tx.TransformPoints([gdal.ApplyGeoTransform(gt,ds.RasterXSize/2+x,ds.RasterYSize/2+y)
                                    for x,y in [(0,0),(1,0),(0,1)]])
            step=min(math.dist(pts[0][:2],p[:2]) for p in pts[1:])
            check(math.isfinite(step) and step>0,tr('Pixel size calculation failed · ')+path.name)
            self.steps.append(step)
            self.paths.append(path)
            self.boxes.append(b)
            self.sizes.append([ds.RasterXSize,ds.RasterYSize])
            band=ds.GetRasterBand(1)
            views=[band.GetOverview(k).XSize for k in range(band.GetOverviewCount())]
            self.pyramids.append((step,(ds.RasterXSize,ds.RasterYSize),ds.RasterXSize/min(views,default=ds.RasterXSize),ds.RasterCount,b))
            if not dem and max(self.sizes[-1])>4096 and not views:self.tips.add('overview')
            band=None
            ds=None
        self.index=np.array(self.boxes)

    def state(self):
        """What a worker process needs. Inspecting every file again would delay it."""
        return dict(dem=self.dem,paths=list(map(str,self.paths)),boxes=self.boxes,proxy={str(k):str(v) for k,v in self.proxy.items()})

    @classmethod
    def restore(cls,state):
        new=cls.__new__(cls)
        new.dem,new.boxes,new.opened=state['dem'],state['boxes'],{}
        new.paths=list(map(Path,state['paths']))
        new.proxy={Path(k):Path(v) for k,v in state['proxy'].items()}
        new.index=np.array(new.boxes)
        return new

    def hits(self,bb):
        """Paths intersecting a box, in overlay order."""
        b=self.index
        keep=(b[:,0]<bb[2])&(b[:,2]>bb[0])&(b[:,1]<bb[3])&(b[:,3]>bb[1])
        return [self.paths[k] for k in np.flatnonzero(keep)]

    def dataset(self,path):
        ds=self.opened.pop(path,None)
        if ds is None:
            if len(self.opened)>=48:
                del self.opened[next(iter(self.opened))]
            ds=gdal.Open(str(self.proxy.get(path,path)),gdal.GA_ReadOnly)
            check(ds is not None,tr('Cannot open file · {0}',path))
        self.opened[path]=ds
        return ds

    def render(self,bb,method='bilinear'):
        # A one-pixel image halo lets both sides of a DEM seam see the same alpha.
        pad=(bb[2]-bb[0])/512
        query=(bb[0]-pad,bb[1]-pad,bb[2]+pad,bb[3]+pad)
        out=np.full((257,257),np.nan,'<f4') if self.dem else np.zeros((4,514,514),'u1')
        for path in self.hits(query):
            check_stop()
            try:
                ds=self.dataset(path)
                if self.dem:
                    arr=warp(ds,bb,257,True)
                    np.copyto(out,arr,where=np.isfinite(arr))
                else:
                    arr=warp(ds,query,514,method=method)
                    np.copyto(out,arr,where=arr[3]>0)
            except Exception as exc:
                raise ValueError(f'{path.name} · {exc}') from exc
        return out


def render_pair(dems,images,b,bb):
    dem=dems.render(bb)
    rgba=images.render(bb)
    # Geo58 UE uses an opaque material. Hide unsupported terrain via the valid mask.
    alpha=rgba[3]>0
    covered=alpha.reshape(257,2,257,2).any(axis=(1,3))
    dem[~covered]=np.nan
    im=rgba[:,1:-1,1:-1]
    clip(dem,b,bb,True)
    clip(im,b,bb)
    return dem,im


def inputs(c):
    a=Mosaic(c['dem'],True)
    i=Mosaic(c['image'],False)
    check(not set(a.paths).intersection(i.paths),tr('Use different files for the DEM and the imagery.'))
    plan=coverage(a.boxes,i.boxes,c.get('roi'))
    b=plan['bounds']
    a.plan=plan
    if not c.get('shape'):
        return a,i,b,None,None,None,[]
    shape=Path(c['shape'])
    check(shape.suffix.lower()=='.shp',tr('Select a building .shp file.'))
    for ext in ('.shx','.dbf','.prj'):
        check(shape.with_suffix(ext).is_file(),tr('The building file needs a matching {0} file.',ext))
    src=ogr.Open(c['shape'],0)
    check(src is not None,tr('Cannot open the building SHP.'))
    layer=src.GetLayer(0)
    ref=layer.GetSpatialRef()
    check(ref is not None,tr('The SHP has no CRS. Check the matching .prj file.'))
    check(ogr.GT_Flatten(layer.GetGeomType()) in (ogr.wkbPolygon,ogr.wkbMultiPolygon),tr('A polygon SHP is required for buildings.'))
    ref=ref.Clone()
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    dst=osr.SpatialReference(); dst.ImportFromEPSG(4326)
    dst.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    conv=osr.CoordinateTransformation(ref,dst)
    fields=[f.GetName() for f in layer.schema]
    for k in ['height','levels']:
        if c.get(k): check(c[k] in fields, tr('Field not found. {0}',c[k]))
    return a,i,b,src,layer,conv,fields

def tile_count(boxes,c):
    check(0<=c['lo']<=c['hi']<=24,tr('Check the minimum and maximum levels.'))
    return sum((end-start)*sum(r-x+1 for x,r in runs)
               for z in range(c['lo'],c['hi']+1)
               for start,end,runs in strips(boxes,z))

def warp(ds,b,size,dem=False,method='bilinear'):
    if dem:
        w,s,e,n=b
        dx=(e-w)/(size-1)*0.5; dy=(n-s)/(size-1)*0.5
        b=(w-dx,s-dy,e+dx,n+dy)
    check_stop()
    tmp=gdal.Warp('',ds,**abortable(),format='MEM',dstSRS='EPSG:4326',outputBounds=b,width=size,height=size,
          srcBands=[1] if dem else ([1] if ds.RasterCount==1 else [1,2,3]),
          outputType=gdal.GDT_Float32 if dem else gdal.GDT_Byte,
          dstAlpha=True,resampleAlg=method,errorThreshold=0.0,
          warpOptions=['NUM_THREADS='+ (gdal.GetThreadLocalConfigOption('GDAL_NUM_THREADS') or '1')],
          options=['-novshift'],overviewLevel='NONE' if dem else 'AUTO')
    check(tmp is not None,tr('GDAL reprojection failed.'))
    arr=tmp.ReadAsArray()
    if dem:
        band=ds.GetRasterBand(1)
        scale=band.GetScale()
        v=arr[0]*(1. if scale is None else scale)+(band.GetOffset() or 0.)
        return np.where((arr[-1]>0)&np.isfinite(v),v,np.nan).astype('<f4')
    rgb=arr[:3] if arr.shape[0]==4 else np.repeat(arr[:1],3,axis=0)
    return np.concatenate((rgb,arr[-1:]))

def clip(im,b,bb,dem=False):
    a,bottom,right,top=bb; d=right-a
    scale=(256 if dem else 512)/d
    x=(np.arange(257 if dem else 512)+(0 if dem else .5))/scale+a
    y=top-(np.arange(257 if dem else 512)+(0 if dem else .5))/scale
    mask=(x>=b[0])&(x<=b[2])&((y>=b[1])&(y<=b[3]))[:,None]
    if dem: im[~mask]=np.nan
    else: im[3,~mask]=0

def parts(g):
    if g.isEmpty(): return
    if g.isMultipart():
        for part in g.asGeometryCollection(): yield from parts(part)
    elif g.type()==Qgis.GeometryType.Polygon and g.area()>1e-17:
        yield g.forcePolygonCounterClockwise()

def geom(f,conv):
    geo=f.GetGeometryRef()
    if not geo: return []
    geo=geo.Clone(); geo.FlattenTo2D()
    check(geo.Transform(conv)==0,tr('Building coordinate transformation failed.'))
    g=QgsGeometry()
    g.fromWkb(bytes(geo.ExportToWkb()))
    if not g.isGeosValid(): g=g.makeValid()
    return list(parts(g))

def inspect(c):
    a,i,b,src,layer,conv,fields=inputs(c)
    return dict(**a.plan,fields=fields,tiles=tile_count(a.plan['boxes'],c),
                features=layer.GetFeatureCount() if layer is not None else 0,
                demBoxes=a.boxes,imageBoxes=i.boxes,demSteps=a.steps,imageSteps=i.steps,
                demSize=a.sizes[0],imageSize=i.sizes[0],tips=sorted(i.tips),imagePyramids=i.pyramids)

def number(value):
    m=re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*(m|meter|meters|ft|feet)?\s*',str(value),re.I)
    if not m: return None
    v=float(m[1].replace(',','.'))*(0.3048 if (m[2] or '').lower() in ('ft','feet') else 1)
    return v if 0<v<=1500 else None

def height(f,fields,c):
    values={k.lower():k for k in fields}
    def pick(key,keys):
        for k in ([c[key]] if c.get(key) else [values[t] for t in keys if t in values]):
            n=number(f.GetField(k))
            if n: return n
    h=pick('height',['height','height_m','bld_height','bldg_h','건물높이'])
    if h: return h,1
    levels=pick('levels',['building:levels','building:l','building_l','levels','floors','층수','지상층수'])
    if levels and levels<=250: return levels*c['floor'],2
    return c['fallback'],3

def tile_path(root,kind,z,x,y,ext):
    return root/kind/str(z)/str(x)/(str(y)+'.'+ext)

def mesh(poly,sample,h):
    rings=[[(q.x(),q.y()) for q in r[:-1]] for r in poly.asPolygon()]
    samples=[]
    for ring in rings:
        for j,a in enumerate(ring):
            u=ring[j-1]
            samples.extend((sample(*a),sample((u[0]+a[0])/2,(u[1]+a[1])/2)))
    if not all(math.isfinite(v) for v in samples): return None
    hi=max(samples); lo=min(samples)-0.5
    points=[]; ids={}
    for ring in rings:
        for p in ring:
            if p not in ids: ids[p]=len(points);points.append(p)
    N=len(points)
    triangles=[]
    for tri in parts(poly.constrainedDelaunayTriangulation()):
        coords=tri.asPolygon()[0][:-1]
        triangles.append([ids[(q.x(),q.y())]+N for q in coords])
    check(bool(triangles),tr('Roof triangulation failed. Check geometry validity and that GEOS is 3.11 or later.'))
    for ring in rings:
        for j,a in enumerate(ring):
            m=ids[ring[j-1]]; n=ids[a]
            triangles.extend(((m,n,n+N),(m,n+N,m+N)))
    vertices=np.array([(x,y,z) for z in [lo,hi+h] for x,y in points],dtype='<f8')
    idx=np.array(triangles,dtype='<u4')
    return hi,lo,vertices,idx


def write_png(p, channels,level=6):
    ds=gdal.GetDriverByName('MEM').Create('',512,512,4,gdal.GDT_Byte)
    for j,values in enumerate(channels):
        band=ds.GetRasterBand(j+1)
        band.SetColorInterpretation(gdal.GCI_RedBand+j)
        band.WriteArray(values)
    result=gdal.GetDriverByName('PNG').CreateCopy(str(p),ds,options=[f'ZLEVEL={level}'])
    check(result is not None,tr('PNG write failed.'))
    result.FlushCache()
    result=None

def validate_png(p):
    with p.open('rb') as stream:
        check(stream.read(8)==bytes.fromhex('89504e470d0a1a0a'),tr('PNG signature error'))
    dataset=gdal.OpenEx(str(p),gdal.OF_RASTER,allowed_drivers=['PNG'])
    check(dataset is not None and dataset.RasterXSize==512 and dataset.RasterYSize==512 and
          dataset.RasterCount==4 and dataset.GetRasterBand(4).GetColorInterpretation()==gdal.GCI_AlphaBand,
          tr('Image format error'))
