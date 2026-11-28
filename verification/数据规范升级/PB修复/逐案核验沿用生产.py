from pathlib import Path
import sys,json
v=Path(__file__).resolve().parent;p=v.parent;sys.path.insert(0,str(p))
import 复读双口径最终成绩 as audit
import 生成普通股PB双口径报告 as scores
prev=audit.read(v/'修复前/完整对比结果.json')
reg=audit.read(p.parent/'34组及新增实测.json')
out={}
for group,registry in [('full','full_market'),('sample300','sample300'),('histories','historical'),('indicators',None)]:
    for i,old in enumerate(prev[group]):
        k=old.get('key','指标39-'+old['case'])
        if scores.financial(k):continue
        pr=reg[registry][i] if registry else None
        r=scores.source_row(pr,old) if registry else scores.indicator(old)
        src,days,ref=audit.native(r,pr)
        a=audit.audit_run((p/r['results_path']).parent,audit.bound(r['signed_input']).parent,r['local_manifest_sha256'],days,ref)
        assert all(audit.eq(a[k],r[k]) for k in ('native','local','daily','terminal','min_cash'))
        assert a['numeric']==r['numeric_grade']
        out[k]=dict(a,grade=r['grade'],rule=r['attribution']['rule'],native_sha256=audit.sha(src))
assert len(out)==36
(v/'36组沿用生产独立复核.json').write_text(json.dumps(dict(cases=out,previous_release_sha256=audit.sha(v/'修复前/完整对比结果.json')),ensure_ascii=False,indent=2))
print('36 组生产流水逐日独立复算完成。')
