# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Time display independent of Qt. All elapsed intervals use a monotonic clock."""
from .i18n import tr
from collections import deque
from datetime import datetime,timedelta
import math
import time


def duration(seconds):
    minutes,sec=divmod(max(0,int(seconds)),60)
    hours,minutes=divmod(minutes,60)
    return f'{hours:02}:{minutes:02}:{sec:02}'


class Estimate:
    def __init__(self,now=None,verify_only=False):
        self.start=time.monotonic() if now is None else now
        self.samples=deque([(self.start,0.)])
        self.verifying=verify_only
        self.deadline=None

    def update(self,value,now=None):
        tick=time.monotonic() if now is None else now
        q=min(1.,max(0.,float(value)))
        last,prev=self.samples[-1]
        if q<=prev:return
        if q>=1:
            self.deadline=tick
            self.samples.append((tick,1.))
            return
        # Once hash verification starts, use its measured rate alone.
        if not self.verifying and q>.87:
            self.verifying=True
            self.samples=deque([(tick,q)])
            self.deadline=None
            return
        self.samples.append((tick,q))
        while len(self.samples)>2 and self.samples[1][0]<tick-45:
            self.samples.popleft()
        t0,q0=self.samples[0]
        if tick-t0<1 or q<=q0:return
        speed=(q-q0)/(tick-t0)
        if not self.verifying:
            speed=.65*speed+.35*q/(tick-self.start)
        remaining=(1-q)/speed
        # Damp bursts of completions from the worker pool.
        if self.deadline is not None and self.deadline>tick:
            weight=1-math.exp(-(tick-last)/3)
            remaining=weight*remaining+(1-weight)*(self.deadline-tick)
        self.deadline=tick+remaining

    def text(self,now=None,wall=None):
        tick=time.monotonic() if now is None else now
        elapsed=tr('Elapsed ')+duration(tick-self.start)
        last,q=self.samples[-1]
        if q>=1:return elapsed+tr('  ·  finishing')
        if self.deadline is None:return elapsed+tr('  ·  estimating time left…')
        if tick>=self.deadline or tick-last>45:
            return elapsed+tr('  ·  recalculating time left…')
        seconds=math.ceil(self.deadline-tick)
        date=wall or datetime.now()
        if seconds>315360000:return elapsed+tr('  ·  more than 10 years expected')
        finish=date+timedelta(seconds=seconds)
        fmt='%H:%M:%S' if date.date()==finish.date() else '%m/%d %H:%M:%S'
        return (elapsed+tr('  ·  about ')+duration(seconds)+tr(' left\nFinishes at ')+finish.strftime(fmt))
