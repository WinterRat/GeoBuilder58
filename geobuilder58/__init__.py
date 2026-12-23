# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
def classFactory(iface):
    from .plugin import GeoBuilder
    return GeoBuilder(iface)
