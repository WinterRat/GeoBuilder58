# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
from .i18n import tr
from pathlib import Path
from qgis.PyQt.QtWidgets import (QDialog,QVBoxLayout,QHBoxLayout,QLabel,QLineEdit,QPushButton,
                                QFileDialog,QCheckBox,QDoubleSpinBox,QMessageBox,QListWidget)
from .world import check_region,configure,load_links,normalize

def setup(panel):
    if panel.job:return
    win=QDialog(panel)
    win.setWindowTitle('GeoBuilder  ·  Global Earth B')
    win.resize(760,660)
    box=QVBoxLayout(win)
    def label(s):
        l=QLabel(s)
        l.setWordWrap(True)
        box.addWidget(l)
        return l
    label(tr('Global base DB   /   Z0–6   ·   BC1 DDS   ·   about 4.7 GiB'))
    label(tr('Uses eight NASA Blue Marble 500 m images (August), NOAA ETOPO 30 arc-second terrain and geoid, and Natural Earth ocean boundaries. Keep at least 25 GiB free for output and cache.'))
    def path(title,default='',db=False):
        label(title)
        h=QHBoxLayout()
        line=QLineEdit(default)
        btn=QPushButton(tr('Browse…'))
        def pick():
            p=QFileDialog.getExistingDirectory(win,title,line.text() or panel.out.text())
            if p:line.setText(p)
        btn.clicked.connect(pick)
        h.addWidget(line,1)
        h.addWidget(btn)
        box.addLayout(h)
        return line
    out=path(tr('Folder for the new global DB'),panel.out.text())
    src=path(tr('Folder with the official source data'),str(Path(out.text())/'GlobalSources'))
    online=QCheckBox(tr('Download missing official data · resumes interrupted files'))
    online.setChecked(True)
    box.addWidget(online)
    label(tr('Regional DB priority · applied from the top. The view starts in the first region. An empty list shows only the globe.'))
    items=QListWidget()
    items.setMinimumHeight(90)
    box.addWidget(items)
    rows=[]
    tools=QHBoxLayout()
    box.addLayout(tools)
    fields=QHBoxLayout()
    box.addLayout(fields)
    def number(title,lo,hi,v):
        fields.addWidget(QLabel(title))
        x=QDoubleSpinBox()
        x.setRange(lo,hi)
        x.setSuffix(' m')
        x.setValue(v)
        fields.addWidget(x)
        return x
    offset=number(tr('Height offset for the selected region'),-500,500,0)
    width=number(tr('Total border blend width · 0 turns it off'),0,5000,100)
    def select(i):
        offset.blockSignals(True)
        offset.setEnabled(i>=0)
        offset.setValue(rows[i].get('offsetMeters',0) if i>=0 else 0)
        offset.blockSignals(False)
    def title(i):
        r=rows[i]
        return f"{i+1}   {r.get('offsetMeters',0):+.2f} m   {r.get('datum','unknown')}   {r['path']}"
    def refresh(i):
        items.clear()
        for j in range(len(rows)):items.addItem(title(j))
        items.setCurrentRow(min(i,len(rows)-1))
        select(items.currentRow())
    def adjust(v):
        i=items.currentRow()
        if i>=0:
            rows[i]['offsetMeters']=v
            items.item(i).setText(title(i))
    offset.valueChanged.connect(adjust)
    items.currentRowChanged.connect(select)
    select(-1)
    def move(d):
        i=items.currentRow()
        if i<0:return
        if d==0:rows.pop(i)
        elif 0<=i+d<len(rows):rows.insert(i+d,rows.pop(i))
        else:return
        refresh(i+d)
    def add(batch=False):
        p=QFileDialog.getExistingDirectory(win,tr('Select a regional DB or its parent folder'),out.text())
        if not p:return
        try:
            folders=sorted(f.parent for f in Path(p).glob('*/manifest.json')) if batch else [Path(p)]
            if not folders:raise ValueError(tr('No regional DB was found directly below this folder.'))
            new=normalize(rows+[dict(path=str(f)) for f in folders],width.value())
            rows[:]=new
            refresh(len(rows)-1)
        except Exception as e:QMessageBox.warning(win,tr('Add region'),str(e))
    target=label(tr('To edit existing links, choose Load settings first.'))
    active=['']
    def load():
        p=QFileDialog.getExistingDirectory(win,tr('Select a global DB folder'),out.text())
        if not p:return
        try:
            data,w=load_links(p)
            rows[:]=data
            width.setValue(w)
            refresh(0)
            active[0]=p
            target.setText(tr('Saving to · ')+p)
        except Exception as e:QMessageBox.warning(win,tr('Read links'),str(e))
    for name,fn in [(tr('Load settings'),load),(tr('Add region'),add),(tr('Add all subfolders'),lambda:add(True)),('↑',lambda:move(-1)),('↓',lambda:move(1)),(tr('Remove'),lambda:move(0))]:
        b=QPushButton(name)
        b.clicked.connect(lambda checked=False,f=fn:f())
        tools.addWidget(b)
    label(tr('The globe uses WGS84 ellipsoidal heights. Regional DBs with orthometric or unknown heights can show a step at the border. A constant offset does not replace a geoid conversion.'))
    label(tr('Regional layers, map extent and regional compression settings are not used. Current core, thread and cache settings apply.'))
    actions=QHBoxLayout()
    link=QPushButton(tr('Save links to an existing global DB…'))
    go=QPushButton(tr('Create global DB'))
    actions.addWidget(link)
    actions.addWidget(go)
    box.addLayout(actions)
    def submit():
        try:
            from .plugin import ExportTask
            if not out.text().strip() or not src.text().strip():raise ValueError(tr('Set the output folder and the source folder.'))
            data=normalize(rows,width.value())
            c=dict(out=out.text().strip(),worldSource=src.text().strip(),download=online.isChecked(),
                   regions=data,blendMeters=width.value(),threads=panel.threads.value(),
                   cores=panel.cores.value() if panel.groups else 0,cacheMiB=panel.cache_request(),maxPerf=panel.max_perf.isChecked(),resumeEnabled=True)
            panel.out.setText(c['out'])
            win.accept()
            panel.submit(ExportTask(c))
        except Exception as e:QMessageBox.warning(win,tr('Global DB'),str(e))
    def attach():
        import json
        try:
            p=active[0] or QFileDialog.getExistingDirectory(win,tr('Select an existing global DB'),out.text())
            if not p:return
            root=Path(p)
            m=json.loads((root/'manifest.json').read_text(encoding='utf8'))
            if m.get('worldPreset')!='B':raise ValueError(tr('A preset B global DB is required.'))
            cfg=root/'WorldConfig.json'
            if cfg.exists() and QMessageBox.question(win,tr('Change link settings'),tr('{0} · replace with {1} regions?',cfg,len(rows)))!=QMessageBox.StandardButton.Yes:return
            configure(root,regions=rows,width=width.value())
            panel.latest=root
            panel.open.setEnabled(True)
            panel.status.setText(tr('Link settings saved · ')+str(cfg))
            win.accept()
        except Exception as e:QMessageBox.warning(win,tr('Global DB'),str(e))
    link.clicked.connect(attach)
    go.clicked.connect(submit)
    win.exec()
