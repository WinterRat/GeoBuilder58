# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""Interface language. English is the source text; other languages are JSON tables beside this file.

A table maps the English source text to its translation. Missing entries stay in English.
Placeholders such as {0:,} may be reordered but must all be kept.
"""
import json
from pathlib import Path

LANGUAGES={'en':'English','ko':'한국어'}
DEFAULT='en'
_code=DEFAULT
_table={}


def set_language(code):
    global _code,_table
    code=code if code in LANGUAGES else DEFAULT
    table={}
    if code!=DEFAULT:
        table=json.loads(Path(__file__).with_name(code+'.json').read_text(encoding='utf-8'))
    _code,_table=code,table


def language():
    return _code


def tr(text,*args):
    text=_table.get(text,text)
    return text.format(*args) if args else text
