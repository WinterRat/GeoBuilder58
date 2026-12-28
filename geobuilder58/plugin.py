# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""QGIS dock, selection overlay and cancellable Geo58 export."""
from .i18n import tr,LANGUAGES,DEFAULT,set_language,language
from pathlib import Path
import time
import traceback
from . import codec, memory
from .cpu import detect,capacity
from .timing import Estimate,duration

from qgis.PyQt.QtCore import Qt, QUrl, QTimer, pyqtSignal, QStandardPaths, QSettings
from qgis.PyQt.QtGui import QColor, QIcon, QDesktopServices, QCursor
try:
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.PyQt.QtWidgets import (
    QWidget, QDockWidget, QScrollArea, QLabel, QPushButton, QHBoxLayout, QVBoxLayout,
    QButtonGroup, QRadioButton, QComboBox, QSpinBox, QDoubleSpinBox, QCheckBox, QProgressBar, QLineEdit,
    QListWidget, QListWidgetItem, QAbstractItemView, QMessageBox, QFileDialog, QSizePolicy, QFormLayout,
)
from qgis.core import (
    QgsTask, QgsApplication, QgsProject, Qgis, QgsGeometry, QgsRectangle,
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsPointXY,
    QgsRasterLayer, QgsVectorLayer, QgsProviderRegistry, QgsMessageLog,
)
from qgis.gui import QgsRubberBand, QgsMapLayerComboBox, QgsMapTool

NAME = 'GeoBuilder 58'
ICON = str(Path(__file__).with_name('icon.svg'))
RIGHT = Qt.DockWidgetArea.RightDockWidgetArea


class ExportTask(QgsTask):
    status = pyqtSignal(str)
    completed = pyqtSignal(object, str)

    def __init__(self, config, verify_path=None):
        super().__init__(tr('GeoBuilder · Verify DB') if verify_path else tr('GeoBuilder · Create DB'),
                         QgsTask.Flag.CanCancel)
        self.config = config
        self.verify_path = verify_path
        self.result = None
        self.error = ''
        self.last = 0
        from threading import Event
        self.stopping=Event()

    def cancel(self):
        self.stopping.set()
        super().cancel()

    def step(self, fraction, message):
        from .engine import Cancelled
        if self.stopping.is_set() or self.isCanceled():
            raise Cancelled()
        if fraction>=1 or time.monotonic() - self.last > .12:
            self.last = time.monotonic()
            self.setProgress(fraction * 100)
            self.status.emit(message)

    def run(self):
        from .engine import set_stop
        set_stop(self.stopping)
        try:return self._run()
        finally:set_stop(None)

    def _run(self):
        try:
            from .builder import build, verify, Cancelled
            from osgeo import gdal, ogr, osr
            with gdal.ExceptionMgr(), ogr.ExceptionMgr(), osr.ExceptionMgr():
                if self.verify_path:
                    self.result = (self.verify_path, verify(self.verify_path, self.step))
                else:
                    if self.config.get('worldSource') and not self.config.get('resumePath'):
                        from .world import generate
                        self.result=generate(self.config,self.step)
                    else:self.result = build(self.config, self.step)
            return True
        except Exception as exc:
            if self.stopping.is_set() or self.isCanceled():
                self.error = tr('The task was cancelled.')
            else:
                self.error = str(exc) or type(exc).__name__
                QgsMessageLog.logMessage(traceback.format_exc(), NAME, Qgis.MessageLevel.Critical)
            return False

    def finished(self, ok):
        self.completed.emit(self.result, self.error or ('' if ok else tr('The task was interrupted.')))


class BoxTool(QgsMapTool):
    chosen = pyqtSignal(object)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))
        self.start = None
        self.band = QgsRubberBand(canvas, Qgis.GeometryType.Polygon)
        self.band.setStrokeColor(QColor('#ffad26'))
        self.band.setFillColor(QColor(255, 174, 29, 35))
        self.band.setWidth(2)

    def canvasPressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.start = event.mapPoint()
        else:
            self.chosen.emit(None)

    def canvasMoveEvent(self, event):
        if self.start is not None:
            rect = QgsRectangle(self.start, event.mapPoint())
            self.band.setToGeometry(QgsGeometry.fromRect(rect), None)

    def canvasReleaseEvent(self, event):
        if self.start is not None:
            rect = QgsRectangle(self.start, event.mapPoint())
            self.chosen.emit(None if rect.isEmpty() else rect)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.chosen.emit(None)

    def deactivate(self):
        self.start = None
        self.band.reset(Qgis.GeometryType.Polygon)
        super().deactivate()


def row(*widgets):
    layout = QHBoxLayout()
    layout.setSpacing(6)
    for w in widgets:
        if isinstance(w, tuple):
            layout.addWidget(*w)
        elif w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return layout


def button(text, callback):
    w = QPushButton(text)
    w.clicked.connect(lambda checked=False: callback())
    w.setMinimumHeight(28)
    return w


def note(text):
    w = QLabel(text)
    w.setWordWrap(True)
    w.setTextFormat(Qt.TextFormat.PlainText)
    return w


def section(text):
    w = note(text)
    w.setStyleSheet('color:#147c72;background:#def2ec;border-radius:4px;padding:6px;font-weight:bold;')
    return w


def source_path(layer):
    uri=QgsProviderRegistry.instance().decodeUri(layer.providerType(),layer.source())
    return str(Path(uri.get('path') or layer.source().split('|')[0]))


class RasterList(QWidget):
    changed=pyqtSignal()

    def __init__(self,title,pick):
        super().__init__()
        self.title=title
        self.combo=QgsMapLayerComboBox()
        self.combo.setFilters(Qgis.LayerFilter.RasterLayer)
        self.combo.setAllowEmptyLayer(True,tr('Choose an open raster'))
        self.combo.setLayer(None)
        self.combo.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.count=QLabel()
        self.items=QListWidget()
        self.items.setMinimumHeight(58)
        self.items.setMaximumHeight(90)
        self.items.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.items.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        layout=QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        layout.setSpacing(3)
        layout.addLayout(row(self.count,None,button(tr('Add files…'),pick)))
        layout.addLayout(row((self.combo,1),button(tr('Add layer'),self.add_current)))
        layout.addWidget(self.items)
        self.up=button('↑',lambda:self.move_item(-1))
        self.down=button('↓',lambda:self.move_item(1))
        self.up.setToolTip(tr('Move up · lower priority'))
        self.down.setToolTip(tr('Move down · higher priority'))
        self.remove=button(tr('Remove selected'),self.remove_selected)
        self.empty=button(tr('Clear'),self.clear)
        for arrow in [self.up,self.down]: arrow.setFixedWidth(34)
        layout.addLayout(row(self.up,self.down,None,self.remove,self.empty))
        self.items.itemSelectionChanged.connect(self.update_controls)
        self.items.currentRowChanged.connect(self.update_controls)
        self.changed.connect(self.update_controls)
        self.update_controls()

    def update_controls(self):
        n=self.items.count()
        self.count.setText(tr('{0}  ·  {1} files',self.title,n))
        idx=self.items.currentRow()
        sel=len(self.items.selectedItems())
        self.up.setEnabled(sel==1 and idx>0)
        self.down.setEnabled(sel==1 and 0<=idx<n-1)
        self.remove.setEnabled(sel>0)
        self.empty.setEnabled(n>0)

    def paths(self):
        return [self.items.item(j).toolTip() for j in range(self.items.count())]

    def add_current(self):
        layer=self.combo.currentLayer()
        if layer: self.add(layer)

    def add(self,layer):
        path=source_path(layer)
        if Path(path) in map(Path,self.paths()): return
        item=QListWidgetItem(Path(path).name)
        item.setToolTip(path)
        self.items.addItem(item)
        self.items.clearSelection()
        self.items.setCurrentItem(item)
        item.setSelected(True)
        self.changed.emit()

    def move_item(self,delta):
        pos=self.items.currentRow()
        if pos<0 or not 0<=pos+delta<self.items.count(): return
        item=self.items.takeItem(pos)
        self.items.insertItem(pos+delta,item)
        self.items.clearSelection()
        self.items.setCurrentItem(item)
        item.setSelected(True)
        self.changed.emit()

    def remove_selected(self):
        for item in self.items.selectedItems():
            self.items.takeItem(self.items.row(item))
        self.changed.emit()

    def clear(self):
        self.items.clear()
        self.combo.setLayer(None)
        self.changed.emit()


class Panel(QDockWidget):
    def __init__(self, iface):
        super().__init__(NAME, iface.mainWindow())
        self.setObjectName('GeoBuilder58Dock')
        self.setMinimumWidth(348)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.project = QgsProject.instance()
        self.wgs = QgsCoordinateReferenceSystem('EPSG:4326')
        self.fixed = None
        self.detail=[]
        self.rules=[]
        self.rule_bands=[]
        for color in ('#237be4','#163682'):
            band=QgsRubberBand(self.canvas,Qgis.GeometryType.Polygon)
            band.setStrokeColor(QColor(color))
            band.setFillColor(QColor(35,123,228,25))
            band.setWidth(2 if not self.rule_bands else 4)
            self.rule_bands.append(band)
        self.drawing_detail=False
        self.focusBand=QgsRubberBand(self.canvas,Qgis.GeometryType.Polygon)
        self.focusBand.setStrokeColor(QColor('#e64681'))
        self.focusBand.setFillColor(QColor(230,70,129,45))
        self.focusBand.setWidth(2)
        self.job = None
        self.saved_stop=None
        self.latest = None
        self.previous = None
        self.tool = BoxTool(self.canvas)
        self.tool.chosen.connect(self.finish_draw)
        self.outline = QgsRubberBand(self.canvas, Qgis.GeometryType.Polygon)
        self.outline.setStrokeColor(QColor('#ffae22'))
        self.outline.setFillColor(QColor(255, 175, 20, 15))
        self.outline.setWidth(3)
        self.lines = QgsRubberBand(self.canvas, Qgis.GeometryType.Line)
        self.lines.setColor(QColor(0, 207, 192, 210))
        self.lines.setWidth(1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)
        self.cached=None
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        shell=QWidget()
        self.setWidget(shell)
        dock=QVBoxLayout(shell)
        dock.setContentsMargins(0,0,0,0)
        dock.addWidget(scroll,1)
        body = QWidget()
        scroll.setWidget(body)
        outer = QVBoxLayout(body)
        outer.setContentsMargins(10, 9, 10, 10)
        self.form = QWidget()
        outer.addWidget(self.form)
        v = QVBoxLayout(self.form)
        v.setContentsMargins(0,0,0,0)
        v.setSpacing(7)
        self.language=QComboBox()
        for code,title in LANGUAGES.items():self.language.addItem(title,code)
        self.language.setCurrentIndex(self.language.findData(language()))
        self.language.currentIndexChanged.connect(self.change_language)
        v.addLayout(row(QLabel(tr('Language')),(self.language,1)))
        self.language_note=note(tr('Applies the next time QGIS starts.'))
        self.language_note.hide()
        v.addWidget(self.language_note)
        from .world_panel import setup
        v.addWidget(button(tr('Global DB · preset B / link regional DBs…'),lambda:setup(self)))
        v.addWidget(section(tr('01    Map layers')))
        v.addWidget(note(tr('Files lower in the list have priority. Empty pixels are filled from the files above.')))
        self.rasters={}
        for k,title in [('dem','DEM / DTED'),('image',tr('Satellite · orthoimagery'))]:
            group=RasterList(title,lambda key=k:self.pick(key))
            self.rasters[k]=group
            group.changed.connect(self.schedule)
            v.addWidget(group)
        shape=QgsMapLayerComboBox()
        shape.setFilters(Qgis.LayerFilter.PolygonLayer)
        shape.setAllowEmptyLayer(True,tr('None (optional)'))
        shape.setLayer(None)
        shape.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.layers={'shape':shape}
        v.addLayout(row(QLabel(tr('Building SHP')),(shape,1),button(tr('Open'),lambda:self.pick('shape'))))
        self.details = QCheckBox(tr('Building height settings'))
        self.details.setEnabled(False)
        v.addWidget(self.details)
        self.opts = QWidget()
        opts = QFormLayout(self.opts)
        opts.setContentsMargins(0,0,0,0)
        self.height, self.levels = QComboBox(), QComboBox()
        self.floor, self.fallback = QDoubleSpinBox(), QDoubleSpinBox()
        for spin, init in [(self.floor,3.),(self.fallback,9.)]:
            spin.setRange(.1,1500)
            spin.setValue(init)
            spin.setSuffix(' m')
        opts.addRow(tr('Height field'),self.height)
        opts.addRow(tr('Floor count field'),self.levels)
        opts.addRow(tr('Per floor / default'),row(self.floor,self.fallback))
        self.opts.hide()
        self.details.toggled.connect(self.opts.setVisible)
        v.addWidget(self.opts)
        self.layers['shape'].layerChanged.connect(self.fields)
        self.fields(None)
        v.addWidget(section(tr('02    Output area')))
        self.mode = QComboBox()
        self.mode.addItems([tr('Current map view'),tr('Full common extent'),tr('Drawn rectangle')])
        self.mode.setCurrentIndex(1)
        v.addLayout(row((self.mode,1),button(tr('Draw rectangle'),self.draw)))
        self.lo, self.hi = QSpinBox(), QSpinBox()
        self.ilo,self.ihi=QSpinBox(),QSpinBox()
        for w in [self.lo,self.hi,self.ilo,self.ihi]:
            w.setRange(0,17 if w in (self.ilo,self.ihi) else 18)
            w.setPrefix('Z ')
            w.setValue(14)
            w.valueChanged.connect(self.schedule)
        self.lo.setValue(12)
        self.ilo.setValue(12)
        self.ihi.setValue(17)
        v.addLayout(row(QLabel('DEM   '),(self.lo,1),QLabel('~'),(self.hi,1)))
        v.addLayout(row(QLabel(tr('Imagery   ')),(self.ilo,1),QLabel('~'),(self.ihi,1)))
        self.advice=note(tr('Add data to get recommended levels.'))
        v.addWidget(self.advice)
        v.addWidget(button(tr('Apply recommended levels'),self.apply_levels))
        self.filter=QComboBox()
        for label,method in [(tr('Lanczos · sharp'),'lanczos'),(tr('Cubic · smooth'),'cubic'),(tr('Bilinear · fast'),'bilinear')]:
            self.filter.addItem(label,method)
        v.addLayout(row(QLabel(tr('Image filter')),(self.filter,1)))
        v.addLayout(row(button(tr('Add Z18 detail area'),lambda:self.draw(True)),button(tr('Undo last'),self.undo_zone),button(tr('Reset'),self.reset_zones)))
        self.zones=note(tr('No detail areas'))
        v.addWidget(self.zones)
        self.show_grid = QCheckBox(tr('Show the output extent and the grid of the highest regular image level'))
        self.show_grid.setChecked(True)
        v.addWidget(self.show_grid)
        self.summary = note(tr('Select a DEM and an orthoimage.'))
        self.summary.setStyleSheet('padding:6px;border:1px solid #96b6b1;border-radius:4px;')
        v.addWidget(self.summary)
        v.addWidget(section(tr('03    GPU texture compression')))
        self.formats={}
        self.choice=QButtonGroup(self)
        for name,label in [('None',tr('None   ·   lossless PNG → RGBA8')),('BC1',tr('BC1   ·   smallest / opaque RGB')),('BC3',tr('BC3   ·   general purpose / alpha')),('BC7',tr('BC7   ·   high quality / recommended')),('Hybrid',tr('Hybrid   ·   per region and level'))]:
            opt=QRadioButton(label)
            self.formats[name]=opt
            self.choice.addButton(opt)
            v.addWidget(opt)
        self.formats['BC7'].setChecked(True)
        self.quality=QComboBox()
        self.quality.addItems(list(codec.QUALITY))
        self.quality.setCurrentText('Normal')
        v.addLayout(row(QLabel(tr('Compression quality')),(self.quality,1)))
        self.cuda_box=QWidget()
        cv=QVBoxLayout(self.cuda_box)
        cv.setContentsMargins(0,0,0,0)
        self.backend=QComboBox()
        self.backend.addItem(tr('Automatic · CUDA first, CPU on failure'),'auto')
        self.backend.addItem(tr('CUDA only · stop on failure'),'cuda')
        self.backend.addItem(tr('CPU · Intel ISPC'),'cpu')
        pref=QSettings().value('GeoBuilder58/bc7Backend','auto',type=str)
        self.backend.setCurrentIndex(max(0,self.backend.findData(pref)))
        self.raster_mode=QComboBox()
        self.raster_mode.addItem(tr('Automatic · CUDA first, GDAL fallback'),'auto')
        self.raster_mode.addItem(tr('CUDA required · Lanczos and compositing'),'cuda')
        self.raster_mode.addItem('CPU · GDAL','cpu')
        pref=QSettings().value('GeoBuilder58/rasterBackend','auto',type=str)
        self.raster_mode.setCurrentIndex(max(0,self.raster_mode.findData(pref)))
        cv.addLayout(row(QLabel(tr('Image processing')),(self.raster_mode,1)))
        self.raster_note=note('')
        cv.addWidget(self.raster_note)
        self.encoder_label=QLabel(tr('BC7 encoder'))
        cv.addLayout(row(self.encoder_label,(self.backend,1)))
        self.cuda_device=QComboBox()
        self.cuda_device.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.cuda_device.setMinimumContentsLength(10)
        self.cuda_info=note('')
        self.probe_cuda()
        cv.addLayout(row(QLabel(tr('Graphics card')),(self.cuda_device,1),button(tr('Rescan'),self.probe_cuda)))
        cv.addWidget(self.cuda_info)
        self.bc_note=note(tr('UE 5.8 is needed only when BC7 falls back to the CPU. Image resampling and BC7 compression are set independently.'))
        cv.addWidget(self.bc_note)
        v.addWidget(self.cuda_box)
        self.engine_line=QWidget()
        engine_layout=QHBoxLayout(self.engine_line)
        engine_layout.setContentsMargins(0,0,0,0)
        self.engine_path=QLineEdit()
        self.engine_path.setReadOnly(True)
        self.engine_path.setText(QSettings().value('GeoBuilder58/ueRoot','',type=str))
        self.engine_path.setPlaceholderText(tr('Search the default UE 5.8 location'))
        engine_layout.addWidget(self.engine_path,1)
        engine_layout.addWidget(button(tr('UE folder'),self.select_engine))
        engine_layout.addWidget(button(tr('Default'),self.reset_engine))
        v.addWidget(self.engine_line)
        self.hybrid_ui=QWidget()
        hv=QVBoxLayout(self.hybrid_ui)
        hv.setContentsMargins(0,0,0,0)
        self.far=QSpinBox()
        self.far.setRange(0,17)
        self.far.setValue(14)
        self.far.setPrefix('Z ')
        self.far.valueChanged.connect(self.schedule)
        hv.addLayout(row(QLabel(tr('BC1 distant limit')),(self.far,1)))
        self.hybrid_hint=note('')
        hv.addWidget(self.hybrid_hint)
        self.override=QComboBox()
        self.override.addItems(list(codec.FORMATS))
        self.from_z,self.to_z=QSpinBox(),QSpinBox()
        for zspin,value in [(self.from_z,15),(self.to_z,18)]:
            zspin.setRange(0,18)
            zspin.setPrefix('Z ')
            zspin.setValue(value)
        hv.addLayout(row((self.override,1),self.from_z,QLabel('~'),self.to_z))
        hv.addLayout(row(button(tr('Draw compression region'),self.new_rule),button(tr('Delete selected'),self.delete_rule),button(tr('Clear all'),self.clear_rules)))
        self.rule_list=QListWidget()
        self.rule_list.setMaximumHeight(94)
        self.rule_list.setMinimumHeight(54)
        self.rule_list.currentRowChanged.connect(self.schedule)
        hv.addWidget(self.rule_list)
        hv.addWidget(note(tr('Blue marks manual regions. To create Z18 tiles, define a detail area above.')))
        v.addWidget(self.hybrid_ui)
        self.gpu_label=note(tr('Estimated GPU memory · select inputs.'))
        self.gpu_label.setStyleSheet('background:#e7f2ff;color:#184263;border-radius:4px;padding:8px;')
        v.addWidget(self.gpu_label)
        self.raster_mode.currentIndexChanged.connect(self.format_ui)
        self.filter.currentIndexChanged.connect(self.format_ui)
        self.backend.currentIndexChanged.connect(self.format_ui)
        self.cuda_device.currentIndexChanged.connect(self.schedule)
        self.cuda_device.currentIndexChanged.connect(lambda *_:self.show_profile() if hasattr(self,'dds_only') else None)
        for opt in self.formats.values():opt.toggled.connect(self.format_ui)
        self.format_ui()
        v.addWidget(section(tr('04    CPU and memory')))
        self.groups=detect()
        self.max_perf=QCheckBox(tr('Maximum performance · match this PC\'s CPU and GPU'))
        self.max_perf.setStyleSheet('font-weight:600;')
        self.max_perf.setChecked(QSettings().value('GeoBuilder58/maxPerf',True,type=bool))
        self.max_perf.setToolTip(tr('Uses all logical cores and free VRAM. Turn off to set the values below yourself.\nTo keep the PC responsive for other work, turn this off and use fewer threads.'))
        v.addWidget(self.max_perf)
        self.match_pc=button(tr('Detect hardware and apply automatic settings'),self.configure_pc)
        v.addWidget(self.match_pc)
        self.perf_info=note('')
        self.perf_info.setStyleSheet('background:#e7f2ff;color:#184263;border-radius:4px;padding:8px;')
        v.addWidget(self.perf_info)
        self.processes=QSpinBox()
        self.processes.setRange(0,8)
        self.processes.setSpecialValueText(tr('Automatic'))
        self.processes.setValue(QSettings().value('GeoBuilder58/processes',0,type=int))
        self.processes.setToolTip(tr('Pyramid mode uses processes for DEM and threads for imagery. Automatic multiprocessing starts at 3,000 tiles per stage. Set 1 to disable.'))
        self.processes.valueChanged.connect(self.format_ui)
        v.addLayout(row(QLabel(tr('Worker processes')),(self.processes,1)))
        self.auto_overviews=QCheckBox(tr('Build missing overviews automatically'))
        self.auto_overviews.setChecked(QSettings().value('GeoBuilder58/autoOverviews',True,type=bool))
        self.auto_overviews.setToolTip(tr('Large images without overviews make low levels very slow. Reduced copies are created first in the Geo58_overviews folder of the output folder and reused by later builds.\nSource files are not changed. You can delete the folder when you no longer need it.'))
        self.auto_overviews.toggled.connect(self.schedule)
        self.bottom_up=QCheckBox(tr('GPU Bottom-Up Pyramid · raw tile handoff'))
        self.bottom_up.setChecked(QSettings().value('GeoBuilder58/bottomUp',True,type=bool))
        self.bottom_up.setToolTip(tr('Build terrain and imagery concurrently. Shared levels use the matching DEM mask. CUDA merges four raw tiles using GPU pointers. Auto mode allows CPU fallback.'))
        self.bottom_up.toggled.connect(self.schedule)
        self.bottom_up.toggled.connect(self.perf_ui)
        v.addWidget(self.bottom_up)
        v.addWidget(self.auto_overviews)
        self.cores,self.threads=QSpinBox(),QSpinBox()
        self.cores.setRange(1,max(1,len(self.groups)))
        self.cores.setValue(QSettings().value('GeoBuilder58/cores',min(4,len(self.groups)),type=int))
        self.cores.setEnabled(bool(self.groups))
        self.core_info=note('')
        self.core_info.setToolTip(tr('Applies to tile processing only. QGIS, buildings and verification run separately.'))
        self.cores.setToolTip(tr('Upper limit of physical cores used for tiles.'))
        self.threads.setToolTip(tr('Threads that read and resample tiles. GPU, file and PNG threads are added to this number. More threads use more memory and disk bandwidth.'))
        self.cores.valueChanged.connect(self.update_cpu)
        self.threads.valueChanged.connect(self.show_cpu)
        self.update_cpu()
        self.threads.setValue(QSettings().value('GeoBuilder58/threads',4,type=int))
        v.addLayout(row(QLabel(tr('Physical cores')),(self.cores,1),QLabel(tr('Worker threads')),(self.threads,1)))
        v.addWidget(self.core_info)
        self.match=button(tr('Use one thread per physical core'),self.match_threads)
        if self.groups:v.addWidget(self.match)
        self.cache_mode=QComboBox()
        self.cache_mode.addItem(tr('Automatic'),0)
        self.cache_mode.addItem(tr('Manual'),1)
        self.cache_mode.addItem(tr('Keep QGIS setting'),-1)
        self.cache_size=QDoubleSpinBox()
        self.cache_size.setDecimals(2)
        self.cache_size.setSingleStep(.25)
        self.cache_size.setSuffix(' GiB')
        ram=memory.physical()
        self.cache_size.setRange(.25,min(1024,ram[0]/1024) if ram else 1024)
        saved=QSettings().value('GeoBuilder58/cacheMiB',0,type=int)
        self.cache_size.setValue(saved/1024 if saved>0 else 4.)
        self.cache_mode.setCurrentIndex(1 if saved>0 else 2 if saved==-1 else 0)
        v.addLayout(row(QLabel(tr('GDAL cache')),(self.cache_mode,1),(self.cache_size,1)))
        self.ram_info=note('')
        self.ram_info.setStyleSheet('background:#e7f2ff;color:#184263;border-radius:4px;padding:8px;')
        v.addWidget(self.ram_info)
        self.cache_mode.currentIndexChanged.connect(self.show_ram)
        self.cache_size.valueChanged.connect(self.show_ram)
        self.show_ram()
        v.addWidget(note(tr('This raster cache is shared by all of QGIS. It fills as needed and the previous limit is restored afterwards.')))
        v.addWidget(section(tr('CUDA    GPU memory and performance')))
        self.vram=QSpinBox()
        self.vram.setRange(-1,131072)
        self.vram.setSuffix(' MiB')
        self.vram.setSingleStep(256)
        self.vram.setSpecialValueText(tr('Automatic'))
        self.vram.setValue(QSettings().value('GeoBuilder58/vramMiB',-1,type=int))
        self.vram.setToolTip(tr('Upper limit of the source image cache on the GPU, in MiB. Working buffers and the CUDA context are separate.'))
        self.vram_mode=QComboBox()
        for label,value in [(tr('Automatic'),-1),(tr('Off'),0),(tr('Manual'),1)]:self.vram_mode.addItem(label,value)
        self.vram_mode.setCurrentIndex(0 if self.vram.value()<0 else 1 if not self.vram.value() else 2)
        if self.vram.value()<=0:self.vram.setValue(4096)
        self.vram.setMinimum(1)
        self.vram.setSpecialValueText('')
        self.vram.setEnabled(self.vram_mode.currentData()==1)
        self.vram_mode.currentIndexChanged.connect(self.perf_ui)
        v.addLayout(row(QLabel(tr('VRAM source cache')),(self.vram_mode,1),(self.vram,1)))
        v.addWidget(note(tr('Filled only as needed. Maximum performance uses up to 75% of free VRAM. Automatic in manual mode uses 25%, at most 4096 MiB. Working buffers are separate.')))
        self.direct_gpu=QCheckBox(tr('Direct GPU handoff · compositing → BC7'))
        self.auto_tune=QCheckBox(tr('Benchmark CPU and GPU first to choose automatic values'))
        for widget,key in [(self.direct_gpu,'directGPU'),(self.auto_tune,'autoTune')]:
            widget.setChecked(QSettings().value('GeoBuilder58/'+key,True,type=bool))
            v.addWidget(widget)
        self.cuda_streams=QSpinBox()
        self.cuda_streams.setRange(0,8)
        self.cuda_streams.setSpecialValueText(tr('Automatic'))
        self.cuda_streams.setValue(QSettings().value('GeoBuilder58/cudaStreams',0,type=int))
        v.addLayout(row(QLabel(tr('CUDA streams per stage')),(self.cuda_streams,1)))
        self.batch_size=QSpinBox()
        self.batch_size.setRange(0,16)
        self.batch_size.setSpecialValueText(tr('Automatic'))
        self.batch_size.setValue(QSettings().value('GeoBuilder58/tileBatch',0,type=int))
        self.batch_size.setToolTip(tr('Number of tiles per CUDA BC7 batch. Automatic uses the benchmark or RAM and threads. The last batch holds the remainder.'))
        v.addLayout(row(QLabel(tr('CUDA BC7 batch size')),(self.batch_size,1)))
        v.addWidget(note(tr('Batch and stream values you enter override the benchmark. When PNG is also saved, its pixels are copied to the CPU.')))
        self.dds_only=QCheckBox(tr('Save DDS only · skip PNG'))
        self.dds_only.setChecked(QSettings().value('GeoBuilder58/ddsOnly',True,type=bool))
        v.addWidget(section(tr('05    Image files and DB storage')))
        v.addWidget(self.dds_only)
        self.storage_info=note('')
        v.addWidget(self.storage_info)
        self.png_threads=QSpinBox()
        self.png_threads.setSpecialValueText(tr('Automatic'))
        self.png_threads.setRange(0,max(0,self.threads.value()-1))
        self.png_threads.setValue(QSettings().value('GeoBuilder58/pngThreads',0,type=int))
        self.png_threads.setToolTip(tr('Extra threads for writing PNG. Automatic adds half the worker thread count. With a single worker thread, everything runs in sequence.'))
        v.addLayout(row(QLabel(tr('PNG writer threads')),(self.png_threads,1)))
        self.fast_png=QCheckBox(tr('Fast PNG · lossless'))
        self.fast_png.setChecked(QSettings().value('GeoBuilder58/fastPNG',True,type=bool))
        v.addWidget(self.fast_png)
        v.addWidget(note(tr('Saves time but PNG files can be larger. GPU compression quality is unchanged.')))
        self.resume_enabled=QCheckBox(tr('Keep progress when interrupted'))
        self.resume_enabled.setChecked(QSettings().value('GeoBuilder58/resumeEnabled',True,type=bool))
        v.addWidget(self.resume_enabled)
        v.addWidget(note(tr('After an interruption, open resume.json in the Geo58_resume folder. Sources and tiles are checked before continuing.')))
        self.dds_only.toggled.connect(self.storage_ui)
        self.threads.valueChanged.connect(self.storage_ui)
        self.max_perf.toggled.connect(self.perf_ui)
        self.storage_ui()
        self.perf_ui()
        self.datum = QComboBox()
        self.datum.addItems([tr('Unknown vertical datum'),tr('WGS84 ellipsoidal height'),tr('Orthometric height')])
        self.datum.setToolTip(tr('Heights are in metres. Source values are kept and no geoid conversion is applied.'))
        v.addLayout(row(QLabel(tr('Source height')), (self.datum,1)))
        self.out = QLineEdit()
        default = str(Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation))/'GeoBuilder'/'Output')
        self.out.setText(QSettings().value('GeoBuilder58/lastOutput', default, type=str))
        v.addLayout(row((self.out,1),button(tr('Output folder'),self.pick_out)))
        self.add_result = QCheckBox(tr('Add the result to the map when finished'))
        self.add_result.setChecked(True)
        v.addWidget(self.add_result)
        self.preview_ids={}
        self.close_preview=button(tr('Close result previews'),self.unload_results)
        self.close_preview.setToolTip(tr('Removes only result layers opened by this panel. Files stay on disk.'))
        self.close_preview.hide()
        v.addWidget(self.close_preview)
        self.go = button(tr('Create DB'), self.start)
        self.go.setStyleSheet('QPushButton{background:#08796b;color:white;border:0;border-radius:5px;padding:6px;font-weight:bold;} QPushButton:disabled{background:#779791;}')
        v.addLayout(row((self.go,1),button(tr('Verify existing DB'),self.verify)))
        v.addWidget(button(tr('Resume an interrupted DB…'),self.resume_build))
        self.status = note(tr('A building SHP is optional.'))
        self.bar = QProgressBar()
        self.bar.setRange(0,100)
        self.bar.setValue(0)
        footer=QWidget()
        dock.addWidget(footer)
        foot=QVBoxLayout(footer)
        foot.setContentsMargins(10,3,10,7)
        self.eta=note('')
        self.eta.setStyleSheet('font-weight:600;')
        self.eta.hide()
        self.clock=QTimer(self)
        self.clock.setInterval(500)
        self.clock.timeout.connect(self.update_clock)
        foot.addWidget(self.status)
        foot.addWidget(self.bar)
        foot.addWidget(self.eta)
        self.saved_actions=QWidget()
        saved_row=QHBoxLayout(self.saved_actions)
        saved_row.setContentsMargins(0,0,0,0)
        saved_row.addWidget(button(tr('Resume saved build'),self.resume_saved))
        saved_row.addWidget(button(tr('Clear status'),self.reset_status))
        self.saved_actions.hide()
        foot.addWidget(self.saved_actions)
        self.stop = button(tr('Cancel'),self.cancel)
        self.stop.setEnabled(False)
        self.open = button(tr('Result folder'),self.open_dir)
        self.open.setEnabled(False)
        self.sample = button(tr('Open sample'),self.load_sample)
        self.sample.setToolTip(tr('Creates synthetic data in the output folder and opens only the DEM and the imagery.'))
        foot.addLayout(row(self.sample,None,self.open,self.stop))
        outer.addStretch()
        for combo in self.layers.values():
            combo.layerChanged.connect(self.schedule)
        self.mode.currentIndexChanged.connect(self.schedule)
        self.canvas.extentsChanged.connect(self.schedule)
        self.canvas.destinationCrsChanged.connect(self.schedule)
        self.show_grid.toggled.connect(self.schedule)
        self.visibilityChanged.connect(self.visibility)

    def change_language(self,*_):
        # Rebuilding the panel would discard loaded inputs, so the choice waits for a restart.
        code=self.language.currentData()
        QSettings().setValue('GeoBuilder58/language',code)
        self.language_note.setVisible(code!=language())

    def perf_ui(self,*_):
        """Automatic mode owns thread, stream, batch and VRAM settings. Keep the manual values."""
        auto=self.max_perf.isChecked()
        self.cores.setEnabled(not auto and bool(self.groups))
        for widget in (self.threads,self.match,self.core_info,self.auto_tune,self.direct_gpu,self.cuda_streams,self.vram_mode):
            widget.setEnabled(not auto)
        self.vram.setEnabled(not auto and self.vram_mode.currentData()==1)
        if self.bottom_up.isChecked():
            self.direct_gpu.setChecked(True)
            self.direct_gpu.setEnabled(False)
        self.perf_info.setVisible(auto)
        self.format_ui()

    def show_profile(self):
        from .performance import label
        only=self.dds_only.isChecked() and not self.formats['None'].isChecked()
        bc7=self.formats['BC7'].isChecked() or self.formats['Hybrid'].isChecked()
        from .hardware import cpu_info,summary,is_a6000
        card=self.cuda_device.currentText()
        detected=cpu_info()
        info=summary(detected)+'\n'+card+'\n'
        if card and (self.raster_mode.currentData()!='cpu' or (bc7 and self.backend.currentData()!='cpu')):
            detected.update(gpu=card,estimate=True)
        if is_a6000(card):info+=tr('RTX A6000 · Check free VRAM at build time and benchmark large imagery jobs.')+'\n'
        self.perf_info.setText(info+tr('Initial estimate\n')+label(dict(_estimate=detected,processes=self.processes.value() if hasattr(self,'processes') else 0,rasterBackend=self.raster_mode.currentData(),ddsOnly=only,
            bc7Backend=self.backend.currentData() if bc7 else 'cpu')))

    def gpu_options(self):
        mode=self.vram_mode.currentData()
        return dict(vramMiB=self.vram.value() if mode==1 else mode,cudaStreams=self.cuda_streams.value(),
                    autoTune=self.auto_tune.isChecked(),directGPU=self.direct_gpu.isChecked(),maxPerf=self.max_perf.isChecked(),
                    processes=self.processes.value())

    def configure_pc(self):
        self.probe_cuda(prefer_card=True)
        self.processes.setValue(0)
        self.cache_mode.setCurrentIndex(0)
        self.vram_mode.setCurrentIndex(0)
        self.direct_gpu.setChecked(True)
        self.raster_mode.setCurrentIndex(0)
        self.backend.setCurrentIndex(0)
        self.max_perf.setChecked(True)
        self.perf_ui()
        self.show_profile()

    def probe_cuda(self,*args,prefer_card=False):
        from .cuda_bc7 import devices
        self.cuda_device.clear()
        try:
            from .hardware import preferred
            cards=devices()
            for n,name,major,minor in cards:
                self.cuda_device.addItem(f'{n} · {name} (SM {major}.{minor})',n)
            if not self.cuda_device.count():raise ValueError(tr('No supported GPU (SM 7.0 or later)'))
            saved=None if prefer_card else QSettings().value('GeoBuilder58/cudaDevice',-1,type=int)
            idx=self.cuda_device.findData(preferred(cards,saved)[0])
            self.cuda_device.setCurrentIndex(max(0,idx))
            self.cuda_info.setText(tr('CUDA device found · kernels are tested when a DB is created'))
        except Exception as exc:
            self.cuda_info.setText(tr('CUDA unavailable · ')+str(exc)[:140])
        self.schedule()

    def format_ui(self,*args):
        hybrid=self.formats['Hybrid'].isChecked()
        self.hybrid_ui.setVisible(hybrid)
        bc7=hybrid or self.formats['BC7'].isChecked()
        for widget in (self.encoder_label,self.backend,self.bc_note):widget.setVisible(bc7)
        gpu_raster=self.raster_mode.currentData()!='cpu'
        self.cuda_device.setEnabled(gpu_raster or (bc7 and self.backend.currentData()!='cpu'))
        self.raster_note.setVisible(gpu_raster)
        if self.filter.currentData()=='lanczos':
            self.raster_note.setText(tr('North-up WGS84 and EPSG:3857 images are resampled with CUDA Lanczos and composited in list order. In automatic mode, other projections and rotated images use GDAL.'))
        else:
            self.raster_note.setText(tr('In automatic mode, Cubic and Bilinear are resampled by GDAL and composited with CUDA. CUDA required mode needs Lanczos.'))
        self.engine_line.setVisible(bc7 and self.backend.currentData()!='cuda')
        self.quality.setEnabled(not self.formats['None'].isChecked())
        if hasattr(self,'batch_size'):self.batch_size.setEnabled(bc7 and self.backend.currentData()!='cpu' and not self.max_perf.isChecked())
        if hasattr(self,'png_threads'):self.storage_ui()
        self.schedule()

    def storage_ui(self,*_):
        compressed=not self.formats['None'].isChecked()
        self.dds_only.setEnabled(compressed)
        only=compressed and self.dds_only.isChecked()
        self.png_threads.setMaximum(max(0,self.threads.value()-1))
        self.png_threads.setEnabled(not only and self.threads.value()>1 and not self.max_perf.isChecked())
        self.show_profile()
        self.fast_png.setEnabled(not only)
        self.hybrid_hint.setText(tr('Then BC7 up to Z17, and Z18 is ')+(tr('BC7.') if only else tr('lossless.'))+
                                 tr(' Where manual regions overlap, the last rule applies.'))
        self.storage_info.setText(tr('Geo58/3 · needs UE viewer 1.9 or later. Imagery is stored with lossy compression and only the DEM is added to QGIS. Hybrid uses BC7 at Z18 by default.')
                                  if only else tr('Keeps lossless PNG and also saves the selected compressed tiles.') if compressed
                                  else tr('None saves lossless PNG only.'))
        self.schedule()

    def select_engine(self):
        root=QFileDialog.getExistingDirectory(self,tr('Select the UE_5.8 installation folder'),self.engine_path.text())
        if root:
            if not codec.dll_path(root).is_file():
                self.error(tr('The Intel BC7 encoder was not found in this folder. Select the UE_5.8 folder.'))
                return
            self.engine_path.setText(root)
            QSettings().setValue('GeoBuilder58/ueRoot',root)
            self.schedule()

    def reset_engine(self):
        self.engine_path.clear()
        QSettings().remove('GeoBuilder58/ueRoot')
        self.schedule()

    def new_rule(self):
        if self.from_z.value()>self.to_z.value():
            self.error(tr('The start level is higher than the end level.'))
            return
        self.draw('format')
        self.status.setText(tr('Draw a rectangle on the map for this compression format.'))

    def add_rule(self,bounds):
        k=self.override.currentText()
        a,b=self.from_z.value(),self.to_z.value()
        if a>b:raise ValueError(tr('The start level is higher than the end level.'))
        self.rules.append(dict(bounds=bounds,lo=a,hi=b,format=k))
        item=QListWidgetItem(f'{k}  ·  Z{a}~{b}  ·  {bounds[0]:.4f}, {bounds[1]:.4f}')
        item.setToolTip(', '.join(f'{v:.7f}' for v in bounds))
        self.rule_list.addItem(item)
        self.rule_list.setCurrentItem(item)
        self.schedule()

    def delete_rule(self):
        j=self.rule_list.currentRow()
        if j>=0:
            self.rules.pop(j)
            self.rule_list.takeItem(j)
            self.schedule()

    def clear_rules(self):
        self.rules.clear()
        self.rule_list.clear()
        self.schedule()

    def match_threads(self,*args):
        self.threads.setValue(self.cores.value())

    def cache_request(self):
        mode=self.cache_mode.currentData()
        return round(self.cache_size.value()*1024) if mode==1 else mode

    def show_ram(self,*args):
        ram=memory.physical()
        self.cache_size.setEnabled(self.cache_mode.currentData()==1 and bool(ram))
        self.cache_mode.setEnabled(bool(ram))
        req=self.cache_request()
        limit=memory.budget(req,ram,memory.gdal.GetCacheMax())
        text=(tr('RAM {0:.1f} GiB · {1:.1f} GiB available',ram[0]/1024,ram[1]/1024)
              if ram else tr('RAM unknown · keeping the current GDAL setting'))
        text+=tr('\nExpected cache limit {0}',codec.human(limit))
        if ram and req>0 and limit<req*memory.MIB:
            text+=tr('\nReduced automatically to leave free RAM.')
        self.ram_info.setText(text)

    def update_cpu(self,*args):
        self.threads.setRange(1,capacity(self.groups,self.cores.value()))
        self.show_cpu()

    def show_cpu(self,*args):
        if self.groups:
            label=tr('Available: {0} cores / {1} threads',len(self.groups),capacity(self.groups,len(self.groups)))
            label+=tr('  ·  up to {0} threads for this selection',self.threads.maximum())
            if self.threads.value()<self.cores.value():
                label+=tr('\nNo more cores than worker threads are used.')
        else:
            label=tr('The physical core layout is unknown. Only the thread count applies.')
        if self.threads.value()>8:
            label+=tr('\nMemory and disk use may increase.')
        self.core_info.setText(label)

    def update_clock(self):
        if self.job is not None:
            if self.stop.isEnabled(): self.eta.setText(self.estimate.text())
            else:self.eta.setText(tr('Elapsed ')+duration(time.monotonic()-self.estimate.start)+tr('  ·  cleaning up'))

    def update_status(self,text):
        if self.job is not None and self.stop.isEnabled():self.status.setText(text)

    def fields(self, layer):
        self.details.setEnabled(layer is not None)
        if layer is None:
            self.details.setChecked(False)
        for w in [self.height,self.levels]:
            w.clear()
            w.addItem(tr('Automatic'),'')
            if layer:
                for f in layer.fields():
                    w.addItem(f.name(),f.name())

    def error(self, exc):
        self.status.setText(str(exc))
        self.iface.messageBar().pushWarning(NAME, str(exc))

    def pick(self,key):
        if key=='shape':
            file,_=QFileDialog.getOpenFileName(self,tr('Open building layer'),'',tr('Buildings (*.shp)'))
            files=[file] if file else []
        else:
            files,_=QFileDialog.getOpenFileNames(self,self.rasters[key].title+tr(': add files'),'',
                tr('Rasters (*.tif *.tiff *.vrt *.dt0 *.dt1 *.dt2 *.dt3 *.dt4 *.dted *.img *.jp2);;All files (*)'))
        if not files:return
        failed=[]
        frozen=self.canvas.isFrozen()
        self.canvas.freeze(True)
        try:
            for file in files:
                try:self.add_input(key,file)
                except Exception as exc:failed.append(str(exc))
        finally:
            self.canvas.freeze(frozen)
            self.canvas.refresh()
        if failed:self.error(tr('{0} files could not be added · ',len(failed))+failed[0])
        else:self.status.setText(tr('Inputs added. Files lower in the list have priority.'))

    def add_input(self,key,file):
        name=Path(file).stem
        if key!='shape':
            for layer in self.project.mapLayers().values():
                if isinstance(layer,QgsRasterLayer) and layer.providerType()=='gdal' and Path(source_path(layer))==Path(file):
                    self.rasters[key].add(layer)
                    return layer
        layer=QgsVectorLayer(file,name,'ogr') if key=='shape' else QgsRasterLayer(file,name,'gdal')
        if not layer.isValid() or (key=='shape' and layer.geometryType()!=Qgis.GeometryType.Polygon):
            raise ValueError(tr('Unsupported layer · ')+str(file))
        self.project.addMapLayer(layer)
        if key=='shape':self.layers[key].setLayer(layer)
        else:self.rasters[key].add(layer)
        return layer

    def load_sample(self):
        try:
            from .sample import example
            parent = Path(self.out.text().strip())
            if not self.out.text().strip(): raise ValueError(tr('Select an output folder.'))
            folder = parent/('Sample_'+str(time.time_ns()))
            c = example(folder)
            for k in ('dem','image'):
                self.rasters[k].clear()
                layer=self.add_input(k,c[k])
            self.layers['shape'].setLayer(None)
            self.lo.setValue(13); self.hi.setValue(14)
            self.ilo.setValue(13); self.ihi.setValue(14)
            self.reset_zones()
            self.clear_rules()
            self.mode.setCurrentIndex(1)
            self.datum.setCurrentIndex(0)
            self.canvas.setExtent(self.canvas.mapSettings().layerExtentToOutputExtent(layer,layer.extent()))
            self.canvas.refresh()
            self.status.setText(tr('Sample opened. To add buildings, select buildings.shp in the sample folder.'))
            self.status.setToolTip(str(folder))
        except Exception as exc:
            self.error(exc)

    def pick_out(self):
        folder=QFileDialog.getExistingDirectory(self,tr('Parent folder for the DB'),self.out.text())
        if folder:self.out.setText(folder)

    def apply_levels(self):
        try:
            from .engine import inspect
            from .planning import suggest
            c=self.config()
            info=inspect(dict(c,lo=0,hi=0))
            rec=suggest(info)
            for k,lo,hi in [('dem',self.lo,self.hi),('image',self.ilo,self.ihi)]:
                lo.setValue(rec[k][0])
                hi.setValue(17 if self.detail and k=='image' else rec[k][1])
            self.schedule()
        except Exception as exc:self.error(exc)

    def undo_zone(self):
        if self.detail:self.detail.pop()
        self.schedule()

    def reset_zones(self):
        self.detail.clear()
        self.schedule()

    def draw(self,detail=False):
        self.drawing_detail=detail
        if self.canvas.mapTool()!=self.tool:
            self.previous=self.canvas.mapTool()
            self.canvas.setMapTool(self.tool)
        self.status.setText(tr('Drag with the left button. Press Esc to cancel.'))

    def restore(self):
        if self.canvas.mapTool()==self.tool:
            self.canvas.unsetMapTool(self.tool)
            if self.previous:
                try:self.canvas.setMapTool(self.previous)
                except RuntimeError:pass
        self.previous=None

    def to_wgs(self, rect):
        crs = self.canvas.mapSettings().destinationCrs()
        if not crs.isValid(): raise ValueError(tr('Set a CRS for the map.'))
        xform=QgsCoordinateTransform(crs,self.wgs,self.project)
        box=xform.transformBoundingBox(rect)
        return [box.xMinimum(),box.yMinimum(),box.xMaximum(),box.yMaximum()]

    def finish_draw(self,rect):
        self.restore()
        if rect is None:
            self.status.setText(tr('Rectangle selection was cancelled.'));return
        try:
            if self.drawing_detail=='format':
                self.add_rule(self.to_wgs(rect))
                self.status.setText(tr('Compression region added.'))
                return
            if self.drawing_detail:
                self.detail.append(self.to_wgs(rect))
                self.ihi.setValue(17)
                self.status.setText(tr('Z18 area added · every tile it touches will be created.'))
                self.schedule()
                return
            self.fixed=self.to_wgs(rect)
            self.mode.setCurrentIndex(2)
            self.status.setText(tr('The rectangle is now fixed.'))
            self.schedule()
        except Exception as exc:self.error(exc)

    def config(self):
        c={k:w.paths() for k,w in self.rasters.items()}
        if not c['dem'] or not c['image']:raise ValueError(tr('Add at least one DEM and one satellite image.'))
        for k,combo in self.layers.items():
            layer=combo.currentLayer()
            if layer is None:
                if k=='shape': c[k]=''; continue
                raise ValueError(tr('Select a DEM and an orthoimage.'))
            if k=='shape' and (layer.isEditable() or layer.subsetString()):
                raise ValueError(tr('Save your edits and clear the filter, or export the selection to a new SHP.'))
            uri=QgsProviderRegistry.instance().decodeUri(layer.providerType(),layer.source())
            c[k]=uri.get('path') or layer.source().split('|')[0]
        roi=None
        if self.mode.currentIndex()==0:
            roi=self.to_wgs(self.canvas.extent())
        elif self.mode.currentIndex()==2:
            if not self.fixed: raise ValueError(tr('Draw a rectangle on the map.'))
            roi=self.fixed
        c.update(cores=self.cores.value() if self.groups else 0,threads=self.threads.value(),
                 cacheMiB=self.cache_request(),fastPNG=self.fast_png.isChecked(),
                 **self.gpu_options(),tileBatch=self.batch_size.value(),pngThreads=self.png_threads.value(),resumeEnabled=self.resume_enabled.isChecked(),
                 ddsOnly=self.dds_only.isChecked() and not self.formats['None'].isChecked())
        if self.bottom_up.isChecked():c['bottomUp']=True
        c.update(autoOverviews=self.auto_overviews.isChecked(),ilo=self.ilo.value(),ihi=self.ihi.value(),detail=list(self.detail),compression=next(k for k,radio in self.formats.items() if radio.isChecked()),
            rasterBackend=self.raster_mode.currentData(),bc7Backend=self.backend.currentData(),cudaDevice=self.cuda_device.currentData() or 0,
            quality=self.quality.currentText(),ueRoot=self.engine_path.text(),farZoom=self.far.value(),rules=list(self.rules),filter=self.filter.currentData())
        c.update(out=self.out.text().strip(),lo=self.lo.value(),hi=self.hi.value(),roi=roi,
            height=self.height.currentData(),levels=self.levels.currentData(),
            floor=self.floor.value(),fallback=self.fallback.value(),
            datum=['unknown','ellipsoidal_WGS84','orthometric'][self.datum.currentIndex()])
        return c

    def clear(self):
        for band in self.rule_bands:band.reset(Qgis.GeometryType.Polygon)
        self.focusBand.reset(Qgis.GeometryType.Polygon)
        self.outline.reset(Qgis.GeometryType.Polygon)
        self.lines.reset(Qgis.GeometryType.Line)

    def visibility(self,visible):
        if visible:self.schedule()
        else:
            self.timer.stop()
            self.restore()
            self.clear()

    def schedule(self,*args):
        if self.isVisible() and not self.job:self.timer.start(350)

    def preview(self,c):
        from .engine import inspect,span,rect,coverage,tile_count,rows
        key=(tuple(c['dem']),tuple(c['image']),c.get('shape'),c['lo'],c['hi'],c['height'],c['levels'])
        if self.cached is None or self.cached[0]!=key:
            self.cached=(key,inspect(dict(c,roi=None)))
        inf=self.cached[1].copy()
        if c.get('roi'):
            inf.update(coverage(inf['demBoxes'],inf['imageBoxes'],c['roi']))
            inf['tiles']=tile_count(inf['boxes'],c)
        b=inf['bounds']
        from .planning import plan,suggest
        rec=suggest(inf)
        self.advice.setText(tr('Recommended from sources  ·  DEM Z%d–%d  /  imagery Z%d–%d')%(*rec['dem'][:2],*rec['image'][:2]))
        self.zones.setText(tr('{0} detail areas · pink / whole tiles',len(self.detail)))
        if self.detail and self.isVisible():
            self.focusBand.setToGeometry(QgsGeometry.unaryUnion([QgsGeometry.fromRect(QgsRectangle(*zone)) for zone in self.detail]),self.wgs)
        if self.isVisible() and c['compression']=='Hybrid' and self.rules:
            shapes=[QgsGeometry.fromRect(QgsRectangle(*r['bounds'])) for r in self.rules]
            self.rule_bands[0].setToGeometry(QgsGeometry.unaryUnion(shapes),self.wgs)
            j=self.rule_list.currentRow()
            if 0<=j<len(shapes):self.rule_bands[1].setToGeometry(shapes[j],self.wgs)
        inf.update(plan(c,inf['boxes']))
        mem=inf['gpuMemory']
        counts=inf['formatCounts']
        sizes=' · '.join(f"{k} {counts[k]:,}" for k in codec.FORMATS if counts.get(k))
        self.gpu_label.setText(tr('Estimated GPU memory · all imagery\n')
            +tr('{0} → {1}  ·  {2:.1f}% saved\n',codec.human(mem['before']),codec.human(mem['after']),mem['saving'])
            +sizes+tr('\nHow much is loaded at once depends on UE.'))
        if c['rasterBackend']=='cuda':
            if c['filter']!='lanczos':raise ValueError(tr('CUDA required mode needs the Lanczos image filter.'))
            if not self.cuda_device.count():raise ValueError(tr('Rescan CUDA devices or set image processing to CPU.'))
        if counts.get('BC7') and c['bc7Backend']=='cuda' and not self.cuda_device.count():
            raise ValueError(tr('Rescan CUDA devices or choose the CPU encoder.'))
        need_cpu=c['bc7Backend']=='cpu' or not self.cuda_device.count()
        if counts.get('BC7') and need_cpu and not codec.dll_path(c['ueRoot']).is_file():
            raise ValueError(tr('The BC7 encoder was not found. Select UE_5.8 with the UE folder button.'))
        z=c['ihi']
        dense=tile_count(inf['boxes'],dict(lo=z,hi=z))>400
        if self.show_grid.isChecked() and self.isVisible():
            region=QgsGeometry.unaryUnion([QgsGeometry.fromRect(QgsRectangle(*box)) for box in inf['boxes']])
            self.outline.setToGeometry(region,self.wgs)
            if not dense:
                pts=[]
                for y,xs in rows(inf['boxes'],z):
                    for x in xs:
                        left,bot,right,top=rect(z,x,y)
                        pts.append([QgsPointXY(u,v) for u,v in [(left,bot),(right,bot),(right,top),(left,top),(left,bot)]])
                if pts:
                    lines=QgsGeometry.fromMultiPolylineXY(pts).intersection(region)
                    if not lines.isEmpty() and lines.type()==Qgis.GeometryType.Line:
                        self.lines.setToGeometry(lines,self.wgs)
        mode=tr('With buildings') if c['shape'] else tr('Terrain + imagery')
        d,i=inf['used']
        msg=tr('In range: DEM {0}/{1}  ·  imagery {2}/{3}\n{4}   ·   up to {5:,} tiles\nW {6:.5f}   S {7:.5f}\nE {8:.5f}   N {9:.5f}',d,len(c['dem']),i,len(c['image']),mode,inf['tiles'],b[0],b[1],b[2],b[3])
        msg+=tr('\nDEM {0:,} · imagery {1:,} (Z18 {2:,})',inf['terrainCount'],inf['imageCount'],inf['detailCount'])
        if c['ddsOnly']:msg+=tr('\nEstimated DDS imagery {0} · no PNG',codec.human(inf['ddsBytes']))
        msg+=tr('\nEstimated space to reserve {0:,.2f} GiB · without buildings',inf['reserve']/2**30)
        if dense:msg+=tr('\nMore than 400 tiles at the highest level · inner grid hidden')
        from .overviews import estimate
        missing,size=estimate(inf['imagePyramids'],c['ihi'] if c.get('bottomUp') else c['ilo'],b)
        if missing and c['autoOverviews']:
            msg+=tr('\nOverviews are built first · {0} image(s), up to {1} in the output folder, reused by later builds',missing,codec.human(size))
        elif missing:
            msg+=tr('\n⚠ {0} image(s) without suitable overviews · low levels run on the CPU and are very slow. Turn on automatic overviews.',missing)
        self.summary.setText(msg)
        return inf

    def refresh(self):
        if self.job:return
        self.show_ram()
        self.clear()
        self.gpu_label.setText(tr('Estimated GPU memory · checking inputs'))
        try:
            self.preview(self.config())
            self.go.setEnabled(True)
        except Exception as exc:
            self.summary.setText(str(exc))
            self.go.setEnabled(False)

    def start(self):
        if self.job:return
        try:
            self.restore()
            self.clear()
            c=self.config()
            self.cached=None
            inf=self.preview(c)
            if not c['out']:raise ValueError(tr('Select an output folder.'))
            if inf['tiles']>500 and QMessageBox.question(self,NAME,
                tr('Create up to {0:,} tiles? Check the area and the free disk space.',inf['tiles']))!=QMessageBox.StandardButton.Yes:return
            QSettings().setValue('GeoBuilder58/lastOutput',c['out'])
            if self.groups:QSettings().setValue('GeoBuilder58/cores',c['cores'])
            QSettings().setValue('GeoBuilder58/threads',c['threads'])
            QSettings().setValue('GeoBuilder58/cacheMiB',c['cacheMiB'])
            QSettings().setValue('GeoBuilder58/rasterBackend',c['rasterBackend'])
            QSettings().setValue('GeoBuilder58/bc7Backend',c['bc7Backend'])
            QSettings().setValue('GeoBuilder58/cudaDevice',c['cudaDevice'])
            QSettings().setValue('GeoBuilder58/ddsOnly',self.dds_only.isChecked())
            QSettings().setValue('GeoBuilder58/tileBatch',c['tileBatch'])
            for k,value in self.gpu_options().items():QSettings().setValue('GeoBuilder58/'+k,value)
            QSettings().setValue('GeoBuilder58/pngThreads',c['pngThreads'])
            QSettings().setValue('GeoBuilder58/resumeEnabled',c['resumeEnabled'])
            QSettings().setValue('GeoBuilder58/fastPNG',c['fastPNG'])
            QSettings().setValue('GeoBuilder58/bottomUp',bool(c.get('bottomUp')))
            QSettings().setValue('GeoBuilder58/autoOverviews',c['autoOverviews'])
            self.show_ram()
            self.submit(ExportTask(c))
        except Exception as exc:self.error(exc)

    def reset_status(self):
        if self.job is not None:return
        self.saved_actions.hide()
        self.status.setToolTip('')
        self.status.setText(tr('Ready. Saved files are unchanged.'))
        self.eta.hide()
        self.bar.setValue(0)
        self.open.setEnabled(False)
        self.schedule()

    def resume_saved(self):
        if not self.job and self.saved_stop:self.start_saved(self.saved_stop)

    def resume_build(self):
        if self.job:return
        p,_=QFileDialog.getOpenFileName(self,tr('Select resume.json of the interrupted build'),self.out.text(),'Geo58 (resume.json)')
        if p:self.start_saved(p)

    def start_saved(self,p):
        if self.job:return
        try:
            from .checkpoint import load_config
            c=load_config(p)
            c.update(cores=self.cores.value() if self.groups else 0,threads=self.threads.value(),
                     **self.gpu_options(),tileBatch=self.batch_size.value(),pngThreads=self.png_threads.value(),cacheMiB=self.cache_request(),ueRoot=self.engine_path.text())
            self.restore()
            self.clear()
            self.submit(ExportTask(c))
        except Exception as exc:self.error(exc)

    def verify(self):
        p,_=QFileDialog.getOpenFileName(self,tr('Select the manifest.json to verify'),self.out.text(),'DB (manifest.json)')
        if p:self.submit(ExportTask({},Path(p).parent))

    def submit(self,task):
        self.saved_actions.hide()
        self.status.setToolTip('')
        self.job=task
        self.stop.setText(tr('Save and stop') if task.config.get('resumeEnabled') else tr('Cancel'))
        self.timer.stop()
        self.form.setEnabled(False); self.sample.setEnabled(False)
        self.stop.setEnabled(True);self.open.setEnabled(False)
        self.bar.setValue(0);self.status.setText(tr('Preparing…'))
        self.estimate=Estimate(verify_only=task.verify_path is not None)
        self.eta.show()
        self.update_clock()
        self.clock.start()
        task.status.connect(self.update_status)
        task.progressChanged.connect(self.set_progress)
        task.completed.connect(self.finish)
        QgsApplication.taskManager().addTask(task)

    def set_progress(self,value):
        if self.job is None or not self.stop.isEnabled():return
        self.estimate.update(value/100.)
        self.bar.setValue(min(99,int(value)))
        self.update_clock()

    def finish(self,result,error):
        self.clock.stop()
        spent=duration(time.monotonic()-self.estimate.start)
        end=time.strftime('%H:%M:%S')
        label=(tr('Stopped') if error else tr('Finished'))+' '+end
        self.eta.setText(tr('Total time {0}  ·  {1}',spent,label))
        journal=self.job.config.get('_journal')
        verify_only=self.job.verify_path is not None
        cancelled=self.job.isCanceled()
        self.job=None
        self.form.setEnabled(True);self.sample.setEnabled(True)
        self.show_ram()
        self.stop.setEnabled(False)
        self.stop.setText(tr('Cancel'))
        if not cancelled:self.schedule()
        if cancelled and error:
            self.bar.setValue(0)
            if journal and Path(journal).is_file():
                self.saved_stop=journal
                self.latest=Path(journal).parent
                self.open.setEnabled(True)
                self.status.setToolTip(journal)
                self.status.setText(tr('Stopped. Progress saved. You can resume or start another build.')+'\n'+self.latest.name)
                self.saved_actions.show()
            else:
                self.status.setText(tr('Stopped. No new checkpoint was created.'))
            return
        if error:
            if journal and Path(journal).is_file():
                self.latest=Path(journal).parent
                self.open.setEnabled(True)
                self.status.setToolTip(journal)
                self.status.setText(error+tr(' · progress kept\n')+self.latest.name+' / resume.json')
                if not cancelled:self.iface.messageBar().pushWarning(NAME,error)
            else:self.error(error)
            return
        self.latest,m=result
        self.bar.setValue(100);self.open.setEnabled(True)
        buildings=m.get('buildingsEnabled',bool(m['sources'].get('shape')))
        text=tr('Verified · {0:,} tiles',m['tileCount'])
        if m.get("imageCount"):text+=tr(' · DEM {0:,} / imagery {1:,}',m['terrainCount'],m['imageCount'])
        if buildings:
            text+=tr(' · {0:,} buildings',m['buildingParts'])
            if not m['buildingParts']:text+=tr(' (check the area and missing data)')
        else:text+=tr(' · no buildings')
        skipped=m.get('stats',{}).get('skippedEmptyTiles',0)
        if skipped:text+=tr(' · {0:,} empty tiles skipped',skipped)
        if 'gpuMemory' in m:
            gpu=m['gpuMemory']
            text+=tr('\nImagery total {0} · {1:.1f}% saved',codec.human(gpu['after']),gpu['saving'])
        tip=str(self.latest)
        if not verify_only and 'performance' in m:
            perf=m['performance']
            text+=tr('\nRaster {0:.1f} tiles/s · peak cache {1:,.0f} MiB',perf['tilesPerSecond'],perf['cacheSampleMaxMiB'])
            if perf.get('hardware'):
                from .hardware import summary
                tip+='\n'+summary(perf['hardware'])
                if perf['hardware']['profile']=='RTX A6000':
                    text+='\nRTX A6000 · '+tr('batch {0}, streams {1}',perf['hardware']['pools']['batch'],perf['hardware']['pools']['lanes'])
            if perf.get('pyramid'):
                py=perf['pyramid']
                text+=tr('\nPyramid parents · CUDA {0:,} / CPU {1:,}',py['cudaParents'],py['cpuParents'])
                if py.get('fallback'):tip+='\n'+py['fallback']
            land=perf.get('terrainProcesses',{})
            if land.get('requested'):
                text+=tr('\nDEM workers {0}/{1} · replayed {2}',land['used'],land['requested'],land['replayed'])
                if land.get('reason'):tip+='\n'+land['reason']
            text+='\n'+' · '.join(f"{k} {v['tilesPerSecond']:.1f} tiles/s" for k,v in perf.get('stages',{}).items())
            ras=perf.get('imagery',{})
            devcache=ras.get('deviceCache',{})
            if devcache:
                text+=tr('\nVRAM cache {0:,.1f} / {1:,} MiB · {2:,} hits · {3:,} evictions',devcache['residentMiB'],devcache['limitMiB'],devcache.get('hits',0),devcache.get('evictions',0))
            tune=perf.get('tuning',{})
            if tune.get('enabled'):
                text+=tr('\nBenchmarked {0} combinations · CPU preparation {1:,.0f} tiles/s',len(tune['trials']),tune['cpuTilesPerSec'])
                if tune.get('fallback'):text+=' · '+tune['fallback']
                elif 'streams' in tune:text+=tr(' · {0} streams',tune['streams'])
            if perf.get('bc7',{}).get('directTiles'):
                text+=tr('\nDirect GPU handoff {0:,} tiles · batch limit {1}',perf['bc7']['directTiles'],perf['bc7']['batchLimit']) 
            pipe=perf.get('pipeline',{})
            views=perf.get('overviews') or {}
            if views.get('built') or views.get('reused'):
                text+=tr('\nOverviews · {0} built / {1} reused · {2} · {3:,.1f} s',views['built'],views['reused'],codec.human(views['bytes']),views['seconds'])
            mode_name=tr('Maximum performance') if perf.get('mode')=='maximum' else tr('Manual settings')
            text+=tr('\n{0} · {1} tile threads · {2} writer threads',mode_name,pipe.get('tileThreads',0),pipe.get('writeThreads',0))
            if devcache.get('readSeconds'):tip+=tr('\nSource reading and decoding, total {0:,.1f} s',devcache['readSeconds'])
            many=perf.get('processes') or {}
            if many.get('used',1)>1:text+=tr('\nWorker processes · {0}',many['used'])
            if many.get('reason'):text+=tr('\n{0} of {1} worker processes failed · {2}',many['lost'] or many['started'],many['started'],many['reason'])
            if ras.get('requested','cpu')!='cpu':
                text+=tr('\nCUDA composited {0:,} tiles · {1:,} with several sources',ras['cudaTiles'],ras['mosaicTiles'])
                text+=tr('\nResampled windows · CUDA {0:,} / GDAL {1:,}',ras['lanczosSources'],ras['gdalSources'])
                tip+='\n'+ras['device']
                for why,n in ras['gdalReasons'].items():tip+=tr('\nGDAL {0} windows · {1}',n,why)
                if ras['fallback']:
                    text+=tr(' · {0:,} tiles on CPU',ras['cpuTiles'])
                    tip+='\n'+ras['fallback']
            if perf.get('reusedTiles'):
                text+=tr('\nReused {0:,} tiles · {1:,} jobs repaired',perf['reusedTiles'],perf['repairedJobs'])
            bc=perf.get('bc7',{})
            if bc.get('requested','off')!='off':
                text+=tr('\nBC7 · CUDA {0:,} tiles / CPU {1:,} tiles',bc['cudaTiles'],bc['cpuTiles'])
                if bc.get('batches'):
                    text+=tr('\nBC7 submissions {0:,} · largest batch {1} · {2} compression streams',bc['batches'],bc['maxBatch'],bc['streams'])
                if bc['device']:tip+='\n'+bc['device']
                if bc['fallback']:
                    text+=tr(' · CPU fallback')
                    tip+='\n'+bc['fallback']
            names={'terrain':tr('Terrain writing'),'write':tr('Parallel DDS writing'),'prepare':tr('Reading, resampling and compositing'),'png':tr('PNG writing'),'dds':tr('DDS compression and writing'),'hash':tr('Image hashing')}
            timings=perf['workerSeconds']
            text+=tr('\nMost accumulated work time · ')+names[max(timings,key=timings.get)]
            tip+=tr('\nTime summed over all threads\n')+'\n'.join(
                tr('{0}  {1:.2f} s',names[k],v) for k,v in timings.items())
        if m.get('imageStorage')=='dds-only':
            text+=tr('\nDDS only · {0} · QGIS shows the DEM only',codec.human(m['ddsBytes']))
        self.status.setText(text)
        self.status.setToolTip(tip)
        if m.get('worldPreset'):
            self.status.setText(text+tr('\nGlobal preset B · open WorldConfig.json in UE'))
            if not verify_only and self.add_result.isChecked():
                try:
                    from .world import overview
                    from osgeo import gdal
                    with gdal.ExceptionMgr():preview=overview(self.latest)
                    layer=QgsRasterLayer(str(preview),tr('Global preset B · DDS Z2'),'gdal')
                    if not layer.isValid():raise ValueError(str(preview))
                    self.project.addMapLayer(layer)
                    self.preview_ids[layer.id()]=layer.source()
                    self.close_preview.show()
                except Exception as exc:self.error(tr('The global DB was saved. Preview error · {0}',exc))
        if not verify_only and self.add_result.isChecked() and not m.get('worldPreset'):
            try:self.load_results()
            except Exception as exc:self.error(tr('The DB was saved. The result could not be displayed · {0}',exc))

    def load_results(self):
        result=[]
        layers=[('terrain',tr('Result DEM'))]
        if (self.latest/'imagery.vrt').is_file():layers.insert(0,('imagery',tr('Result orthoimagery')))
        if (self.latest/'detail.vrt').exists():layers.insert(0,('detail',tr('Result Z18 detail imagery')))
        for key,title in layers:
            layer=QgsRasterLayer(str(self.latest/(key+'.vrt')),title,'gdal')
            if not layer.isValid():raise ValueError(title)
            result.append(layer)
        group=self.project.layerTreeRoot().insertGroup(0,self.latest.name)
        for layer in result:
            self.project.addMapLayer(layer,False)
            group.addLayer(layer)
            self.preview_ids[layer.id()]=layer.source()
        self.close_preview.show()
        self.canvas.refresh()

    def unload_results(self):
        if self.job is not None:return
        ids=[]
        tree=self.project.layerTreeRoot()
        groups=[]
        for key,source in self.preview_ids.items():
            layer=self.project.mapLayer(key)
            if layer is None or layer.source()!=source:continue
            node=tree.findLayer(key)
            parent=node.parent() if node else None
            if parent is not None and parent!=tree and parent.name()==Path(source).parent.name and parent not in groups:
                groups.append(parent)
            ids.append(key)
        self.canvas.stopRendering()
        if ids:self.project.removeMapLayers(ids)
        for group in groups:
            if not group.children() and group.parent():group.parent().removeChildNode(group)
        self.preview_ids.clear()
        self.close_preview.hide()
        self.canvas.refresh()
        self.status.setText(tr('Closed {0} result layers. Files are unchanged.',len(ids)))

    def open_dir(self):
        if self.latest:QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.latest)))

    def cancel(self):
        if self.job and self.stop.isEnabled():
            self.stop.setEnabled(False)
            self.status.setText(tr('Stopping workers and releasing files…'))
            self.job.cancel()

    def dispose(self):
        self.cancel()
        self.clock.stop()
        self.hide()
        self.timer.stop()
        self.restore()
        for band in (self.outline,self.lines,self.tool.band,self.focusBand,*self.rule_bands):
            self.canvas.scene().removeItem(band)
        self.tool.deleteLater()
        self.deleteLater()


class GeoBuilder:
    def __init__(self,iface):
        self.iface=iface
        self.panel=None
        set_language(QSettings().value('GeoBuilder58/language',DEFAULT,type=str))

    def initGui(self):
        self.action=QAction(QIcon(ICON),NAME,self.iface.mainWindow())
        self.action.triggered.connect(self.open)
        self.iface.addPluginToMenu(NAME,self.action)
        self.iface.addToolBarIcon(self.action)

    def open(self):
        if self.panel is None:
            self.panel=Panel(self.iface)
            self.iface.addDockWidget(RIGHT,self.panel)
        self.panel.show()
        self.panel.raise_()
        self.panel.schedule()

    def unload(self):
        self.iface.removePluginMenu(NAME,self.action)
        self.iface.removeToolBarIcon(self.action)
        self.action.deleteLater()
        if self.panel is not None:
            self.iface.removeDockWidget(self.panel)
            self.panel.dispose()
            self.panel=None
