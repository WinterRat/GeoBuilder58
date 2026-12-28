# SPDX-License-Identifier: GPL-2.0-or-later
"""Simulate device inventories and calibration timing, without requiring an A6000."""
from unittest.mock import patch
from geobuilder58 import hardware as hw,performance as perf,tuning
from geobuilder58.checkpoint import settings

def test():
    cards=[(0,'NVIDIA GeForce RTX 4070',8,9),(1,'NVIDIA RTX A6000',8,6)]
    assert hw.preferred(cards)==cards[1] and hw.preferred(cards,0)==cards[0]
    assert hw.preferred(cards,9)==cards[1] and hw.preferred([]) is None
    for name in ('NVIDIA RTX 6000 Ada Generation','Quadro RTX 6000','GeForce RTX 4060'):
        assert not hw.is_a6000(name)
    gpu=dict(gpu=cards[1][1],ordinal=1,freeVRAMMiB=44000,totalVRAMMiB=49152,compute='8.6',multiprocessors=84)
    cpu=dict(cpu='workstation',physicalCores=32,logicalThreads=64,ramMiB=131072,availableMiB=110000)
    c=dict(cacheMiB=0,vramMiB=-1,threads=8,cores=4,processes=0,maxPerf=True,ddsOnly=True,
           cudaDevice=1,rasterBackend='auto',bc7Backend='auto',filter='lanczos')
    with patch.object(hw,'inventory',return_value=dict(cpu,**gpu)):
        d=perf.apply(c)
    assert d['threads']==48 and d['cacheMiB']==22000 and d['vramMiB']==-2
    assert d['_hardware']['profile']=='RTX A6000'
    assert settings(d)==settings(c)
    assert perf.processes(d,300,ram=(1,110000))==1
    assert perf.processes(d,5000,ram=(131072,110000))==6
    assert sum(p['threads'] for p in perf.share(d,6))==48
    with patch.object(hw,'inventory',return_value=dict(cpu,**gpu,)) as inventory:
        manual=dict(c,maxPerf=False)
        assert perf.apply(manual) is manual
        assert not inventory.called
    low={**cpu,**gpu,'freeVRAMMiB':900,'availableMiB':1600}
    with patch.object(hw,'inventory',return_value=low):
        x=perf.apply(c)
    assert x['_lanes']==x['_encoders']==x['tileBatch']==1 and x['threads']==4
    assert perf.processes(x,20000)==1
    assert hw.plan(c,dict(cpu,logicalThreads=1))['tile']==1
    callback=lambda *_:None
    tuning._trials.clear()
    def rate(c,bc,raster,b,n,pixels):
        return 400 if (b,n)==(16,4) else 200
    with patch.object(tuning,'measure',side_effect=rate) as m,patch.object(tuning,'physical',return_value=(131072,110000)):
        assert not tuning.select(dict(d,_workload=200),True,callback)[1]['enabled']
        chosen,report=tuning.select(dict(d,_workload=5000),True,callback)
        assert m.call_count==4 and chosen['_lanes']==chosen['_encoders']==4
        assert chosen['tileBatch']==16 and not report['cached']
        again,report=tuning.select(dict(d,_workload=6000),True,callback)
        assert m.call_count==4 and report['cached'] and again['_pools']==chosen['_pools']
        assert all(p['_lanes']<=2 for p in perf.share(again,2))
    with patch.object(tuning,'measure',side_effect=RuntimeError('test device offline')):
        x,r=tuning.select(dict(d,_workload=5000,quality='Fast'),True,callback)
        assert 'fallback' in r and x['tileBatch']==d['tileBatch']
    with patch.object(hw,'gpu_info',side_effect=OSError('driver unavailable')):
        assert 'probeError' in hw.inventory(c)
    print('PASS A6000 detection, selection, CPU/RAM limits, automatic sizing, calibration reuse and fallback')

if __name__=='__main__':test()
