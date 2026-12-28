# SPDX-License-Identifier: GPL-2.0-or-later
# Run in an independent QGIS Python process with python -m geobuilder58.tests.stop_smoke
if __name__=='__main__':
    import os
    os.environ['QT_QPA_PLATFORM']='offscreen'
    from qgis.core import QgsApplication
    from qgis.gui import QgsMapCanvas
    from qgis.PyQt.QtWidgets import QMainWindow
    from qgis.PyQt.QtCore import QSettings
    app=QgsApplication([],False,os.path.abspath('work/profile'))
    app.setOrganizationName('Geo58Smoke')
    app.setApplicationName('Geo58Smoke')
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat,QSettings.Scope.UserScope,os.path.abspath('work/profile'))
    app.initQgis()
    from geobuilder58.plugin import Panel
    from geobuilder58 import i18n
    class Mock:
        main=QMainWindow()
        canvas=QgsMapCanvas(main)
        def mainWindow(self):return self.main
        def mapCanvas(self):return self.canvas
    m=Mock()
    
    import time,sqlite3,json
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from geobuilder58.plugin import ExportTask
    from geobuilder58.tests.test_performance import raster
    from geobuilder58.builder import build,verify
    from geobuilder58.engine import rect,np
    from qgis.PyQt.QtWidgets import QPushButton
    from qgis.gui import QgsMessageBar
    m.bar=QgsMessageBar()
    m.messageBar=lambda:m.bar
    i18n.set_language('ko')
    panel=Panel(m)
    panel.max_perf.setChecked(False)
    panel.cores.setValue(8)
    panel.threads.setValue(8)
    def until(predicate):
        start=time.perf_counter()
        while not predicate():
            app.processEvents()
            time.sleep(.004)
            assert time.perf_counter()-start<80,panel.status.text()
    with TemporaryDirectory() as t:
        p=Path(t)
        w,s,e,n=rect(14,27950,4900)
        d=e-w
        rng=np.random.default_rng(777)
        a=raster(p/'dem.tif',rng.integers(10,700,(1,1000,1000),dtype='i2'),(w,d/100,0,n,0,-d/100))
        i=raster(p/'img.tif',rng.integers(1,255,(3,2000,2000),dtype='u1'),(w,d/200,0,n,0,-d/200),options=['TILED=YES'])
        for proc,gpu,ihi in [(1,False,14),(3,True,14),(3,True,15)]:
            panel.processes.setValue(proc)
            cfg=dict(dem=[a],image=[i],lo=13,hi=14,ilo=14,ihi=ihi,detail=[],datum='unknown',
                compression='BC7' if gpu else 'None',quality='Normal',filter='lanczos' if gpu else 'bilinear',
                rasterBackend='cuda' if gpu else 'cpu',bc7Backend='cuda',directGPU=True,vramMiB=512,ddsOnly=gpu,
                fastPNG=True,resumeEnabled=True,threads=8,cores=8,processes=proc,out=str(p/'out'))
            panel.submit(ExportTask(cfg))
            until(lambda:panel.job is None or panel.bar.value()> (45 if ihi>14 else 10))
            assert panel.job is not None,panel.status.text()
            tic=time.perf_counter()
            panel.stop.click()
            until(lambda:panel.job is None)
            print('STOP',proc,gpu,ihi,round(time.perf_counter()-tic,3),panel.status.text(),flush=True)
            assert panel.form.isEnabled() and not panel.saved_actions.isHidden()
            path=Path(panel.saved_stop)
            db=sqlite3.connect(path.parent/'progress.sqlite',timeout=0)
            db.execute('BEGIN EXCLUSIVE')
            count=db.execute('select count(*) from done').fetchone()[0]
            db.close()
            assert count>0
            moved=path.parent.with_name('move_check')
            path.parent.rename(moved)
            moved.rename(path.parent)
            if ihi>14:
                panel.saved_actions.findChildren(QPushButton)[1].click()
                assert panel.saved_actions.isHidden() and path.is_file()
                continue
            panel.saved_actions.findChildren(QPushButton)[0].click()
            until(lambda:panel.job is None)
            assert not path.exists(),panel.status.text()
            data=verify(panel.latest)
            assert data['performance']['reusedTiles']>=count
            ref=build(dict(cfg,processes=1,resumeEnabled=False))[1]
            assert data['checksums']==ref['checksums']
            print('RESUME MATCH',count,flush=True)
        assert len(panel.preview_ids)==3,panel.preview_ids
        panel.close_preview.click()
        app.processEvents()
        assert not panel.project.mapLayers()
        print('PREVIEW CLOSED',panel.status.text(),flush=True)
    print('PASS UI',flush=True)
    
