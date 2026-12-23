def classFactory(iface):
    from .plugin import GeoBuilder
    return GeoBuilder(iface)
