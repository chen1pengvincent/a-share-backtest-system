"""Compare saved economic decisions and books; retain the ignored metadata policy."""
import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.m3_compare_runs import digest

PATTERNS = ('daily-*.jsonl', 'closed-trades-*.jsonl', 'corporate-*.jsonl',
            'final-account-*.json', 'summary-*.json', 'open-positions-*.jsonl',
            'run_manifest.json', 'resolved-strategy-*.json', 'execution-config-*.json',
            'trades-*.jsonl', 'decisions-*.jsonl', 'execution-outcomes-*.jsonl')


def semantic_payload(value, pattern, *, relocated_installation=False):
    value = deepcopy(value)
    if pattern == 'run_manifest.json':
        if relocated_installation:
            value.get('parameters', {}).pop('loaded_lqw_source', None)
        # Their actual content is compared via the manifest hashes and resolved strategy.
        for key in ('strategy', 'preflight_report', 'codes_file', 'data', 'resume', 'checkpoint_every'):
            value.get('parameters', {}).pop(key, None)
    if pattern == 'decisions-*.jsonl':
        for row in value:
            plan = row.get('plan') or {}
            plan.pop('calculation_completed_at', None)
            proof = plan.get('commit_proof') or {}
            proof.pop('proof_recorded_at', None)
            # This hash includes calculation_completed_at; the remaining plan is compared in full.
            proof.pop('plan_sha256', None)
            for invocation in (row.get('evaluation') or {}).get('python_runs', []):
                provenance = invocation.get('provenance') or {}
                for key in ('input_preparation_seconds', 'working_directory', 'peak_rss_sampled_bytes'):
                    provenance.pop(key, None)
                if relocated_installation:
                    # These contain the interpreter/Seatbelt installation path.
                    # Source, context, output and state hashes remain compared.
                    for key in ('executable', 'request_bytes', 'profile_sha256'):
                        provenance.pop(key, None)
    return value


def compare_runs(left, right, *, relocated_installation=False):
    roots = [Path(left), Path(right)]
    report = {'schema': 'verified-run-economic-determinism-v1', 'ok': True, 'files': {},
              'meaning': '经济决策与账本一致；不声称包含实际写入时间的文件字节相同',
              'normalization': ['沿用 M3 非经济运行标识、耗时、工作目录及写入时间规则',
                                '输入位置以冻结内容摘要比较',
                                'Python 子进程临时目录、准备耗时与内存采样不属于经济结果；输入、输出和状态仍完整比较',
                                '计划实际计算/证明时间及含该时间的原件摘要不比较；其余计划内容逐项比较'],
              'artifact_integrity': []}
    if relocated_installation:
        report['normalization'].append('跨安装目录比较仅另行忽略源码/解释器路径、含该路径的请求字节数及Seatbelt配置摘要；源码、输入、输出和状态摘要仍逐项比较')
    for root in roots:
        manifest = json.loads((root / 'run_manifest.json').read_text())
        intact = all(hashlib.sha256((root / entry['path']).read_bytes()).hexdigest() == entry['sha256']
                     for entry in manifest['files'].values())
        report['artifact_integrity'].append(intact)
        report['ok'] &= intact
    for pattern in PATTERNS:
        payloads = []
        for root in roots:
            path = next(root.glob(pattern), None)
            if path is None:
                payloads.append(None)
            elif path.suffix == '.jsonl':
                payloads.append([json.loads(line) for line in path.read_text().splitlines() if line.strip()])
            else:
                payloads.append(json.loads(path.read_text()))
        hashes = [digest(semantic_payload(p, pattern, relocated_installation=relocated_installation)) if p is not None else None for p in payloads]
        same = hashes[0] is not None and hashes[0] == hashes[1]
        report['files'][pattern] = {'same': same, 'sha256': hashes}
        report['ok'] &= same
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('left', type=Path)
    parser.add_argument('right', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--relocated-installation', action='store_true')
    args = parser.parse_args()
    result = compare_runs(args.left, args.right, relocated_installation=args.relocated_installation)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'ok': result['ok'], 'files': len(result['files']), 'artifact_integrity': result['artifact_integrity']}))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
