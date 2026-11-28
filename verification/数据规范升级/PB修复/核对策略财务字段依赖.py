"""核对每条已签发策略真实调用的数据字段，验证沿用 36 个原输出的条件。"""
from pathlib import Path
import hashlib,json,sys
v=Path(__file__).resolve().parent;p=v.parent;frozen=p/'冻结实测源码/source'
sys.path.insert(0,str(frozen))
from lqw.data_integrity import infer_requirement, infer_python_fields
from lqw.registered_inputs import INDICATOR_SOURCE_SHA256
def rd(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
previous=rd(v/'修复前/完整对比结果.json')
coverage=rd(v/'七套底座分母及输入差异.json');out={}
for group in ('full','sample300','indicators','histories'):
    for row in previous[group]:
        k=row.get('key','指标39-'+row['case'])
        saved=v/'修复前/实测'/k
        run=(saved if saved.exists() else p/'实测'/k)/'run'
        m=rd(run/'run_manifest.json');assert sha(run/'run_manifest.json')==row['local_manifest_sha256']
        f=run/m['files']['strategy']['path'];assert sha(f)==m['files']['strategy']['sha256']
        spec=rd(f)
        extra=set()
        if hashlib.sha256(spec['source'].encode()).hexdigest()==INDICATOR_SOURCE_SHA256:
            expression="any(row.get(k) is not False for k in ('st','delisting','suspended'))"
            assert spec['source'].count(expression)==1
            explicit='('+' or '.join("row.get("+repr(k)+") is not False" for k in ('st','delisting','suspended'))+')'
            spec=dict(spec,source=spec['source'].replace(expression,explicit))
            extra={'history.'+s for s in ('date','adj_factor','suspended','open','high','low','close','volume','amount')}
            fields=infer_python_fields(spec['source'])|extra|{'current.open','current.volume','execution_rules','corporate_actions','account.cash','account.lots'}
        else:
            fields=set(infer_requirement(spec,m['start'],m['end']).required_fields)
        ds=Path(m['parameters']['data']).name
        columns=set(coverage[ds]['changed_columns'])
        depends=sorted({x.split('.')[-1] for x in fields}&columns)
        true_pb=row['case'] in ('R4_04_VALUE_BLEND','F01_BP')
        assert bool(depends)==true_pb,(k,depends)
        out[k]=dict(previous_manifest=row['local_manifest_sha256'],resolved_strategy_sha256=sha(f),strategy_sha256=m['strategy_sha256'],
                    basis=ds,required_fields=sorted(fields),read_changed_columns=depends,
                    preserved=not (true_pb or row['case']=='S05_VALUE'))
assert len(out)==43 and sum(r['preserved'] for r in out.values())==36
(v/'43组实际字段依赖.json').write_text(json.dumps(dict(cases=out,inference_source_sha256=sha(frozen/'lqw/data_integrity.py'),registered_source_sha256=sha(frozen/'lqw/registered_inputs.py'),technical_source_sha256=sha(frozen/'audit/rebuild/indicators.py')),ensure_ascii=False,indent=2))
print('43 组静态调用链已验证，36 组沿用输入；S05 额外复跑季度 PE。')
