"""用当前数据脚本离线重建签发批次，在临时目录核对三个输出。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

v = Path(__file__).resolve().parent
p = v.parent
src = p.parents[1]/'股票系统交接包-v3.1.1/source'
base = p.parent/'Tushare接续实测/沪深至1126-停牌复核'


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--closeout', action='store_true', help='写工程收官回执，保留原签发审计')
    args = parser.parse_args()
    scripts = src/'scripts'
    source = {name:sha(scripts/name) for name in ('build_precision_runtime.py','precision_equity.py')}
    with tempfile.TemporaryDirectory() as scratch:
        stage = Path(scratch)
        subprocess.run([sys.executable,str(scripts/'build_precision_runtime.py'),'balances',
                        '--base',str(base),'--index',scratch,'--archive',str(p/'balance'),
                        '--bps-archive',str(v/'每股净资产原件')],check=True)
        files = {name:sha(stage/name) for name in ('balance_index.json','balances.json.gz','权益负控.json')}
    for name,digest in files.items():
        assert sha(v/'索引'/name) == digest,name
    assert all(sha(scripts/name)==digest for name,digest in source.items()),'运行中脚本版本变更'
    if args.closeout:
        target = v/'工程收官基准索引重建.json'
        record = dict(non_incremental_script_sha256=source,baseline_manifest=sha(base/'manifest.json'),exact_files=files)
    else:
        target = v/'权益索引独立重建.json'
        record = dict(identical_files=files, rule_sha256=source['precision_equity.py'],
                      timeline_code_sha256=sha(src/'lqw/financial_valuation.py'),
                      builder_sha256=source['build_precision_runtime.py'])
    with tempfile.NamedTemporaryFile(mode='w', dir=v, delete=False) as stream:
        json.dump(record,stream,ensure_ascii=False,indent=2)
        pending = Path(stream.name)
    pending.replace(target)
    print('全索引逐字节相同',target.name)


if __name__=='__main__':
    main()
