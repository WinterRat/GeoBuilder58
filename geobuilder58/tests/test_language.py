# SPDX-FileCopyrightText: 2026 TaeYeong Kim
# SPDX-License-Identifier: GPL-2.0-or-later
"""English is the default. Every translation must match a source string and keep its placeholders."""
import ast,json,re
from collections import Counter
from pathlib import Path
from geobuilder58 import i18n

ROOT=Path(i18n.__file__).resolve().parents[1]

def sources():
    found=set()
    for path in ROOT.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='tr':
                assert isinstance(node.args[0],ast.Constant),(path.name,node.lineno)
                text=node.args[0].value
                assert text.isascii() or not re.search('[\uac00-\ud7a3]',text),(path.name,text)
                fields=set(map(int,re.findall(r'\{(\d+)',text)))
                assert fields==set(range(len(node.args)-1)),(path.name,node.lineno,text)
                found.add(text)
    return found

def test():
    assert i18n.language()=='en' and i18n.tr('{0} tiles/s','5')=='5 tiles/s'
    found=sources()
    for code in i18n.LANGUAGES:
        if code==i18n.DEFAULT:continue
        table=json.loads((ROOT/'i18n'/(code+'.json')).read_text(encoding='utf-8'))
        assert set(table)==found,(code,'missing',sorted(found-set(table)),'unused',sorted(set(table)-found))
        for a,b in table.items():
            for pattern in (r'\{[^}]*\}','%d'):
                assert Counter(re.findall(pattern,a))==Counter(re.findall(pattern,b)),(a,b)
        i18n.set_language(code)
        assert i18n.tr('Create DB')!='Create DB' and i18n.tr('not in the table')=='not in the table'
    i18n.set_language('unknown')
    assert i18n.language()=='en'
    print('PASS language tables',len(found),'strings')

if __name__=='__main__':test()
