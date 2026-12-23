# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Overview VRTs reference the exported data, never the input rasters."""
from .i18n import tr
from .engine import span,rect,tile_path

def write_preview(root,m,progress):
    for dem,z,name in [(True,m['maxLevel'],'terrain.vrt'),(False,m.get('imageMax',m['maxLevel']),'imagery.vrt')]:
        if not dem and m.get('imageStorage')=='dds-only':return
        layer(root,m,progress,dem,z,name)
    if m.get('detailCount'):layer(root,m,progress,False,18,'detail.vrt')

def layer(root,m,progress,dem,z,name):
    kind='terrain' if dem else 'imagery'
    l,t,r,bt=span(m['bounds'],z)
    d=180/(1<<z)
    west,_,_,north=rect(z,l,t)
    width=r-l+1
    height=bt-t+1
    tiles=[]
    for path in m['checksums']:
        if path.startswith(f'{kind}/{z}/') and path.endswith('.f32' if dem else '.png'):
            x,y=path.split('/')[2:]
            tiles.append((int(x),int(y[:-4])))
    selected=set(tiles)
    def header(w,h,left,top,step):
        return (f'<VRTDataset rasterXSize="{w}" rasterYSize="{h}"><SRS dataAxisToSRSAxisMapping="2,1">EPSG:4326</SRS>'
                f'<GeoTransform>{left}, {step}, 0, {top}, 0, {-step}</GeoTransform>\n')
    side=256 if dem else 512
    step=d/side
    half=step/2 if dem else 0
    num=1 if dem else 4
    with (root/name).open('w',encoding='utf-8') as out:
        out.write(header(width*side+int(dem),height*side+int(dem),west-half,north+half,step))
        for channel in range(1,num+1):
            if dem: out.write('<VRTRasterBand dataType="Float32" band="1"><NoDataValue>nan</NoDataValue>\n')
            else:
                color=['Red','Green','Blue','Alpha'][channel-1]
                out.write(f'<VRTRasterBand dataType="Byte" band="{channel}"><ColorInterp>{color}</ColorInterp>\n')
            for j,(x,y) in enumerate(tiles):
                if j%100==0:progress(.87,tr('Creating QGIS result layers'))
                if dem:
                    part=tile_path(root,'terrain',z,x,y,'vrt')
                    part.write_text(header(257,257,west+(x-l)*d-half,north-(y-t)*d+half,step)+
                        '<VRTRasterBand dataType="Float32" band="1" subClass="VRTRawRasterBand"><NoDataValue>nan</NoDataValue>'
                        f'<SourceFilename relativeToVRT="1">{y}.f32</SourceFilename><ImageOffset>0</ImageOffset>'
                        '<PixelOffset>4</PixelOffset><LineOffset>1028</LineOffset><ByteOrder>LSB</ByteOrder></VRTRasterBand></VRTDataset>',encoding='utf-8')
                else: part=tile_path(root,'imagery',z,x,y,'png')
                w=side+int(dem and (x+1,y) not in selected);h=side+int(dem and (x,y+1) not in selected)
                out.write(f'<SimpleSource><SourceFilename relativeToVRT="1">{part.relative_to(root).as_posix()}</SourceFilename>'
                          f'<SourceBand>{channel}</SourceBand><SrcRect xOff="0" yOff="0" xSize="{w}" ySize="{h}"/>'
                          f'<DstRect xOff="{(x-l)*side}" yOff="{(y-t)*side}" xSize="{w}" ySize="{h}"/></SimpleSource>\n')
            out.write('</VRTRasterBand>\n')
        out.write('</VRTDataset>\n')
