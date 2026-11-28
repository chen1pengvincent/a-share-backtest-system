"""同一组可独立执行的分档反例供 pytest 与正式签发复用。"""
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

v = Path(__file__).resolve().parent
sys.path.insert(0, str(v.parent))
import 核对历史归因继承 as audit
from 复读双口径最终成绩 import grade

CASES = (
    'A_B边界及绝对期末差', '批次顺序可变及无旧决策文件',
    '印花税反例', '数量反例', '成交金额反例', '不同拆单反例', '不同证券反例', '其他委托标识反例',
    '伪造开盘母单ID', 'cash反例', 'equity反例', 'holdings_value反例', '篡改摘要拒绝',
    '单项改善', '新增未明事件', '透支', '双项恶化',
)


def put(path, value):
    path.write_text(json.dumps(value))


def lines(path, rows):
    path.write_text(''.join(json.dumps(row)+'\n' for row in rows))


def sign(directory, manifest):
    for artifact in manifest['files'].values():
        artifact['sha256'] = audit.sha(directory/artifact['path'])
    put(directory/'run_manifest.json', manifest)


def inheritance(case, left, right):
    previous = dict(case='test', after='C', after_daily='1', after_terminal='.7', after_manifest='id')
    result = dict(numeric_grade='D', metrics=dict(max_daily_rel_pct='.8', terminal_pp='1.1'),
                  min_cash='0', manifest='run', native_sha256='raw')
    put(left/'summary-run.json', {'run_complete': True})
    summary = {'run_complete': True}
    if case == '新增未明事件':
        summary['unknown_execution_days'] = 1
    if case == '透支':
        result['min_cash'] = '-.01'
    if case == '双项恶化':
        result['metrics'] = dict(max_daily_rel_pct='1.2', terminal_pp='-.8')
    put(right/'summary-run.json', summary)
    with (patch.object(audit, 'verified_prior_proofs', return_value=[{'sha256':'signed'}]),
          patch.object(audit, 'find_previous', return_value=left),
          patch.object(audit, 'economic_equivalence', return_value={'equivalent':False})):
        verdict = audit.business_grade(previous,right,result)
    if case == '单项改善':
        assert verdict['rule'] == 'C-2' and verdict['grade'] == 'C'
    else:
        assert verdict['grade'] == 'D'


def run_case(case, folder):
    if case not in CASES:
        raise ValueError(case)
    if case == 'A_B边界及绝对期末差':
        for d,t,want in [('.05','-.05','A'),('.05000001','0','B'),('.20','-.30','B'),
                         ('.20000001','0','D'),('0','-.300001','D')]:
            assert grade(D(d),D(t)) == want
        return
    left, right = folder/'before', folder/'after'
    left.mkdir()
    right.mkdir()
    if case in ('单项改善','新增未明事件','透支','双项恶化'):
        inheritance(case,left,right)
        return
    meta_file = v/'修复前/底座/发布窗5562/meta.json'
    if not meta_file.is_file():
        meta_file = v/'calendar_3582.json'
    calendar = audit.read(meta_file)['calendar']
    dates = [d for d in calendar if '2012-01-04' <= d <= '2026-10-08']
    assert len(dates) == 3582
    rows = [dict(date=d, equity='100', cash='40', holdings_value='60') for d in dates]

    def order_id(account,security='sample'):
        key = json.dumps([account,dates[0],security,'buy'], separators=(',',':')).encode()
        return 'open-target-'+hashlib.sha256(key).hexdigest()

    trade = dict(date=dates[0], security_id='sample', side='buy', quantity=100, notional='12',
                 fees=dict(commission='1', transfer_fee='0.1', stamp_tax='0'))
    after = dict(trade, lot_id='b', order_id=order_id('after'))
    edits = {
        '印花税反例': dict(fees=dict(trade['fees'],stamp_tax='.01')),
        '数量反例': dict(quantity=99), '成交金额反例': dict(notional='11.99'),
        '不同拆单反例': dict(order_id=after['order_id']+':1'),
        '不同证券反例': dict(security_id='other',order_id=order_id('after','other')),
        '其他委托标识反例': dict(order_id='unrelated'),
        '伪造开盘母单ID': dict(order_id='open-target-'+'2'*64),
    }
    after.update(edits.get(case,{}))
    manifest = dict(calendar=dates, initial_cash='100', strategy_sha256='id',
                    files={name:{'path':path} for name,path in
                           [('daily','daily'),('trades','trades'),('summary','summary-run.json')]})
    for directory,entry in ((left,dict(trade,lot_id='a',order_id=order_id('before'))),(right,after)):
        put(directory/'summary-run.json',{'account_id':directory.name})
        lines(directory/'trades',[entry])
        lines(directory/'daily',rows)
        sign(directory,manifest)
    field = case.removesuffix('反例')
    if field in ('cash','equity','holdings_value'):
        rows[111][field] = str(D(rows[111][field])+D('0.000000002'))
        lines(right/'daily',rows)
        sign(right,manifest)
    if case == '篡改摘要拒绝':
        with (right/'daily').open('ab') as stream:
            stream.write(b' ')
    if case in ('篡改摘要拒绝','伪造开盘母单ID'):
        try:
            audit.economic_equivalence(left,right)
        except ValueError as exc:
            expected = '摘要不符' if case == '篡改摘要拒绝' else '开盘母单 ID'
            assert expected in str(exc)
            return
        raise AssertionError(case)
    verdict = audit.economic_equivalence(left,right)
    assert verdict['equivalent'] == (case == '批次顺序可变及无旧决策文件'),case


def main():
    proof = {}
    for case in CASES:
        with tempfile.TemporaryDirectory() as folder:
            run_case(case,Path(folder))
        proof[case] = True
    target = v/'分档反例核验.json'
    with tempfile.NamedTemporaryFile(mode='w', dir=v, delete=False) as stream:
        json.dump(proof,stream)
        pending = Path(stream.name)
    pending.replace(target)
    print(len(proof),'项通过')


if __name__ == '__main__':
    main()
