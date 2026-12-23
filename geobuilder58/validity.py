# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Cheap proof that a tile is fully covered, so a CPU warp whose pixels are discarded can be skipped.

Every answer is conservative. True means the warp would return only valid samples.
False means unknown and the caller runs the original path.
"""
import math
from threading import local
from .engine import np,gdal,osr,intersection

BLOCK=64
FLAT=np.zeros((257,257),'<f4')   # stand-in when only DEM validity matters
FLAT.flags.writeable=False


def _lonlat():
    ref=osr.SpatialReference()
    ref.ImportFromEPSG(4326)
    ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return ref


class Source:
    """Per-thread geometry. OSR transformations are not shared between workers."""
    def __init__(self,ds):
        self.size=ds.RasterXSize,ds.RasterYSize
        self.inverse=gdal.InvGeoTransform(ds.GetGeoTransform())
        crs=ds.GetSpatialRef().Clone()
        crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        ref=_lonlat()
        self.tx=None if crs.IsSame(ref) else osr.CoordinateTransformation(ref,crs)
        bands=[ds.GetRasterBand(k+1) for k in range(ds.RasterCount)]
        self.solid=all(b.GetMaskFlags()==gdal.GMF_ALL_VALID and b.GetNoDataValue() is None for b in bands)
        self.real=bands[0].DataType in (gdal.GDT_Float32,gdal.GDT_Float64)

    def window(self,bb,size):
        """Source pixels that can influence the warp, or None when the box leaves the raster."""
        if self.inverse is None:return None
        w,s,e,n=bb
        steps=1 if self.tx is None else 8
        pts=[p for j in range(steps+1) for t in [j/steps] for p in
             ((w+t*(e-w),s),(w+t*(e-w),n),(w,s+t*(n-s)),(e,s+t*(n-s)))]
        if self.tx is not None:pts=[p[:2] for p in self.tx.TransformPoints(pts)]
        if not all(math.isfinite(v) for p in pts for v in p):return None
        px=[gdal.ApplyGeoTransform(self.inverse,*p) for p in pts]
        x0,x1=min(p[0] for p in px),max(p[0] for p in px)
        y0,y1=min(p[1] for p in px),max(p[1] for p in px)
        # Bilinear support grows with the reduction. Two extra texels absorb edge curvature.
        rx=2*max(1.,(x1-x0)/size)+2
        ry=2*max(1.,(y1-y0)/size)+2
        x0,y0,x1,y1=x0-rx,y0-ry,x1+rx,y1+ry
        if x0<0 or y0<0 or x1>self.size[0] or y1>self.size[1]:return None
        return math.floor(x0),math.floor(y0),math.ceil(x1),math.ceil(y1)


class Coverage:
    def __init__(self):
        self.local=local()
        self.blocks={}          # shared across workers; a duplicate computation is harmless
        self.skipped={'dem':0,'image':0}

    def source(self,mosaic,path):
        if not hasattr(self.local,'sources'):self.local.sources={}
        key=mosaic.dem,path
        item=self.local.sources.get(key)
        if item is None:item=self.local.sources[key]=Source(mosaic.dataset(path))
        return item

    def block(self,ds,path,src,bx,by):
        key=path,bx,by
        good=self.blocks.get(key)
        if good is None:
            x,y=bx*BLOCK,by*BLOCK
            box=(x,y,min(BLOCK,src.size[0]-x),min(BLOCK,src.size[1]-y))
            band=ds.GetRasterBand(1)
            good=band.GetMaskFlags()==gdal.GMF_ALL_VALID or bool(band.GetMaskBand().ReadAsArray(*box).all())
            if good and src.real:good=bool(np.isfinite(band.ReadAsArray(*box)).all())
            self.blocks[key]=good
        return good

    def heights(self,mosaic,bb):
        """Would a 257x257 DEM warp be finite everywhere?"""
        for path in mosaic.hits(bb):
            src=self.source(mosaic,path)
            area=src.window(bb,256)
            if area is None:continue
            x0,y0,x1,y1=area
            cols=range(x0//BLOCK,(x1-1)//BLOCK+1)
            rows=range(y0//BLOCK,(y1-1)//BLOCK+1)
            if len(cols)*len(rows)>400:continue
            ds=mosaic.dataset(path)
            if all(self.block(ds,path,src,i,j) for j in rows for i in cols):
                self.skipped['dem']+=1
                return True
        return False

    def opaque(self,mosaic,bb):
        """Would the padded 514x514 bilinear image have alpha everywhere?"""
        pad=(bb[2]-bb[0])/512
        query=(bb[0]-pad,bb[1]-pad,bb[2]+pad,bb[3]+pad)
        for path in mosaic.hits(query):
            src=self.source(mosaic,path)
            if src.solid and src.window(query,514) is not None:
                self.skipped['image']+=1
                return True
        return False
