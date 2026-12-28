"""Verify the offline deliverables. No launch of deployed services or dispatch."""
from pathlib import Path
import hashlib, sys, re, os, json
from xml.etree import ElementTree as XML
from zipfile import ZipFile
from common import R, read, save

def links(file):
    text=file.read_text()
    found=re.findall(r'\]\(([^)]+)\)',text)
    broken=[p for p in found if not p.startswith(('http://','https://')) and not (file.parent/p.split('#')[0]).exists()]
    assert not broken,(file,broken)
    return len(found)

def paired_review():
    text=(R/'review.html').read_text()
    data=json.JSONDecoder().raw_decode(text.split('const db=',1)[1])[0]
    assert len(data['cases'])==180 and len(data['paths'])==9 and not data['partial']
    review=read(R/'full_scene/answer_review.json')
    audit={}
    for p,cases in data['records'].items():
        assert len(cases)==180
        groups=[v for case in cases.values() for v in case]
        assert len(groups)==214
        assert sum(len(v['turns'])for v in groups)==258
        assert all((R/v['file']).is_file()for v in groups)
        n=sum(v['passed']for v in groups if v['trial']==1)
        assert review['summary'][p]['strict']==n
        traces=[path for v in groups for t in v['turns']for path in t['trace']]
        assert all((R/t).is_file()for t in traces)
        audit[p]={'traces':len(traces),'reviewed_correct':n}
    return audit

def workbook():
    x=R/'results.xlsx'
    src=R/'outputs'/R.name/x.name
    assert x.samefile(src)
    total={};formulas=0;panes=0
    with ZipFile(x) as z:
        assert z.testzip() is None
        names=[s.get('name')for s in XML.fromstring(z.read('xl/workbook.xml')).findall('.//{*}sheet')]
        assert len(names)==26 and '浏览器回归'not in names
        for i,name in enumerate(names,1):
            doc=XML.fromstring(z.read(f'xl/worksheets/sheet{i}.xml'))
            total[name]=len(doc.findall('.//{*}row'))-1
            assert total[name]>0,(name,total[name])
            if doc.find('.//{*}pane')is not None:panes+=1
            assert not doc.findall(".//{*}c[@t='e']"),name
            if i==1:assert doc.find(".//{*}c[@r='B7']/{*}v").text==read(R/'report.json')['conclusion']
            cells=[n for n in doc.findall('.//{*}c')if n.find('{*}f') is not None]
            formulas+=len(cells)
            assert all(c.find('{*}v')is not None for c in cells)
        tables=sum(t.startswith('xl/tables/table') for t in z.namelist())
        assert tables==len(names)-1 and panes==len(names)
        assert formulas>=80
        for k,n in [('模块首测',3640),('历史盲测',700),('Web盲测',700),('三模式',180),('视觉选点',60),
                    ('场景逐轮',2322),('OLS预设',180),('查询核对',108),('描述字段对照',24),('描述场景复验',60)]:
            assert total[k]==n,(k,total[k])
    return dict(rows=total,formulas=formulas,freeze_panes=panes,tables=tables)

def check():
    summary=read(R/'report.json')
    assert summary['storage']['retained']==[]
    assert len(summary['storage']['removed'])==3
    assert not any((R/'downloads').glob('*.gguf'))
    assert not (R/'regression/browser').exists()
    rejected = read(R/'visual_placement/rejected.json')
    sheet = (R/'visual_placement/rejected.html').read_text()
    assert sheet.count("<article id=")==len(rejected["entries"])
    assert sheet.count("<circle ")==sum(len(r["points"]) for r in rejected["entries"])
    for item in re.findall(r'href="([^"]+)"',sheet):
        assert (R/'visual_placement'/item).is_file(), item
    for r in read(R/'regression/modes/pair_details.json')["rows"]:
        if r["full_planner"]:
            assert (R/'regression/modes'/r["full_planner"]["trace"]).is_file()
    assert XML.parse(R/'architecture.svg').getroot().tag.endswith('svg')
    names=['report.md','report.json','modules.md','hardware.md','results.xlsx','review.html','architecture.svg','architecture.png',
          'progress.md','storage_audit.json','weights.json','semantic_slots/description/report.md',
          'semantic_slots/description/modes.md','full_scene/service.md','full_scene/comparison.json','full_scene/paired.json',
          'regression/validation.json','visual_placement/contact.png','visual_placement/scores.json',
          'model_comparison/modes_selection.json','model_comparison/shortlist.json','gpu_performance/matched.json',
          'gpu_performance/supplemental_monitoring.json','regression/modes/review.md','regression/modes/pair_details.json',
          'semantic_slots/quote_audit.md','semantic_slots/quote_audit.json',
          'visual_placement/review.md','visual_placement/case_index.json',
          'visual_placement/rejected.html','visual_placement/rejected.md','visual_placement/rejected.json']
    paths=[R/name for name in names]
    verified={str(p.relative_to(R)):links(p)for p in paths if p.suffix=='.md'}
    result=dict(links=verified,workbook=workbook(),per_path=paired_review(),
                sources_unchanged=summary['regression']['unmodified'],remaining_weights=False)
    target=R/'regression/delivery.json'
    save(target,result)
    code=sorted(p for p in Path(__file__).parent.glob('*') if p.is_file() and not p.name.startswith('pick_table'))
    lines=[]
    for file in paths+[target]+code:
        assert file.stat().st_size>0
        lines.append(hashlib.sha256(file.read_bytes()).hexdigest()+'  '+os.path.relpath(file,R))
    (R/'checksums.sha256').write_text('\n'.join(lines)+'\n')
    print('Integrity:',len(paths),'artifacts,',sum(verified.values()),'links,',len(code),'module files,',result['workbook']['formulas'],'formulas')
if __name__=='__main__':
    check()

