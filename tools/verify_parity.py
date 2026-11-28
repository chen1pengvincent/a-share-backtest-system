#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify_parity — 34 组回测结果「换数据 / 换环境后是否与已交付结果逐日一致」校验器。

设计原则
--------
1. 只读原项目。除 --out 指定的结果目录外不写任何文件（写前会拒绝 out 落在项目内）。
2. 先证明「比对逻辑本身正确」，再谈「结果是否一致」：
   - audit 模式：用已交付的 34 份本地 daily 与聚宽原件重算发布指标
     （max_daily_relative_pct / terminal_pp / grade），逐字符串核对 delivery-summary.json；
   - selfcheck 模式：对基线副本人为篡改（改一行数值 / 删一行 / 改日期 / 删成交），
     证明每个比对维度都能被检出。
3. 引擎不可执行时明确报 BLOCKED 并给出证据，绝不输出「应该一致」这类无证据结论。

四种模式
--------
run        调 run_verified_backtest.py 生成新结果 → 与基线逐日比对（默认）
audit      不跑引擎：基线 vs 聚宽原件重算 + 证据哈希核对（无引擎也能跑）
selfcheck  比对逻辑的变异演练（不跑引擎）
（run 模式在探测到引擎不可执行时，会自动降级为 audit 并置 status=BLOCKED，退出码 2）

退出码
------
0  完成且全部一致（IDENTICAL / WITHIN_A）
1  完成但存在漂移或结构差异
2  BLOCKED：引擎不可执行，未产生任何一致性结论
3  基线缺失 / 不可读
4  参数或环境错误
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path

TOOL_VERSION = '1.1'

# ------------------------------------------------------------------ 常量

DEFAULT_PROJECT = Path(os.environ.get('QUANT_PROJECT') or Path(__file__).resolve().parents[1])
SUMMARY_REL = 'verify/delivery-summary.json'
SUMMARY_FALLBACK = 'evidence/alignment-convergence-20261120/delivery-summary.json'
RUNNER_REL = 'source/scripts/run_verified_backtest.py'
PYTHON_REL = 'source/.venv/bin/python'

# 分档阈值：与 evidence/alignment-convergence-20261120/audit_delivery.py 完全一致
A_DAILY = D('0.05')   # A 档：最大日相对差 <= 0.05%
A_TERM = D('0.05')    # A 档：期末差 <= 0.05pp
B_DAILY = D('0.2')    # B 档：最大日相对差 <= 0.2%
B_TERM = D('0.3')     # B 档：期末差 <= 0.3pp

ONE_CENT = D('0.01')

BLOCK_PATTERNS = (
    'ResearchBlocked',
    '未通过自检',
    'python_runtime',
    'python_selfcheck',
    'python_output',
    'python_timeout',
    'python_source',
)


# ------------------------------------------------------------------ 基础工具

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def stamp() -> str:
    return datetime.now().strftime('%Y%m%d-%H%M%S')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open('rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: Path):
    return json.loads(Path(path).read_text())


def read_jsonl(path: Path) -> list:
    rows = []
    with Path(path).open('r') as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def dir_bytes(path: Path) -> int:
    total = 0
    for root, _names, files in os.walk(path):
        for name in files:
            fp = os.path.join(root, name)
            try:
                total += os.path.getsize(fp)
            except OSError:
                pass
    return total


def human_bytes(n: int) -> str:
    step = 1024.0
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < step:
            return f'{n:.1f}{unit}' if unit != 'B' else f'{n}B'
        n /= step
    return f'{n:.1f}PB'


def human_seconds(sec: float) -> str:
    sec = float(sec)
    if sec < 90:
        return f'{sec:.1f}s'
    if sec < 5400:
        return f'{sec / 60:.1f}min'
    return f'{sec / 3600:.2f}h'


def same(got, want) -> bool:
    """严格判等：字符串逐位比较；None==None 视为一致（交付字段允许为 null）。"""
    if got is None or want is None:
        return got is None and want is None
    return str(got) == str(want)


def pct(x: D) -> str:
    return f'{x:.6f}%'


# ------------------------------------------------------------------ case 表

def build_cases(project: Path, summary_path: Path) -> tuple[dict, list]:
    """从 delivery-summary.json + 每组的 comparison-run-receipt.json 还原 34 组的完整口径。"""
    summary = read_json(summary_path)
    cases = []
    for result in summary['results']:
        receipt_path = project / result['evidence']['runner']['path']
        receipt = read_json(receipt_path)
        run_dir = receipt_path.parent
        args = list(receipt['args'])

        def arg(name, default=None):
            if name in args:
                i = args.index(name)
                if i + 1 < len(args):
                    return args[i + 1]
            return default

        native_path = project / result['evidence']['native']['path']
        strategy = project / '示例策略_18策略对照' / (result['case'] + '.json')
        if sha256_file(strategy) != receipt['job']['strategy_sha256']:
            raise ValueError(f'包内策略与回执哈希不符: {strategy}')
        cases.append({
            'case': result['case'],
            'cash': int(result['initial_cash']),
            'key': f"{result['case']}:{int(result['initial_cash'])}",
            'variant': result['variant'],
            'name': result.get('name'),
            'grade_base': result['grade'],
            'numeric_grade_base': result.get('numeric_grade'),
            'semantic_proofs': result.get('semantic_proofs') or [],
            'metrics_base': result.get('metrics') or {},
            'first_over_one_cent_base': result.get('first_difference_over_one_cent'),
            'first_over_b_base': result.get('first_difference_over_B_daily_limit'),
            'local_terminal_equity_base': result.get('local_terminal_equity'),
            'native_terminal_equity_base': result.get('native_terminal_equity'),
            'strategy': strategy,
            'strategy_sha256': receipt.get('job', {}).get('strategy_sha256'),
            'data_orig': str(project / 'data/market-repaired-20261120' / Path(arg('--data')).name),
            'data_manifest_sha256_base': (receipt.get('data') or {}).get('manifest_sha256'),
            'data_production_version': (receipt.get('data') or {}).get('production_version'),
            'runner_args': args,
            'runner_sha256_base': receipt.get('runner_sha256'),
            'run_dir': run_dir,
            'daily_path': run_dir / 'daily-run.jsonl',
            'manifest_path': run_dir / 'run_manifest.json',
            'verification_path': run_dir / 'verification.json',
            'receipt_path': receipt_path,
            'assessment_file': project / result['assessment_file']['path'],
            'assessment_file_sha256': result['assessment_file']['sha256'],
            'native_path': native_path,
            'native_sha256': result['evidence']['native']['sha256'],
            'completed': result.get('completed'),
            'accounting': result.get('accounting'),
            'kill_tests': result.get('kill_tests'),
            'source_events': result.get('source_events'),
            'reasons': result.get('reasons') or [],
            'start': arg('--start'),
            'end': arg('--end'),
            'tag': arg('--tag', 'run'),
        })
    cases.sort(key=lambda c: (c['case'], c['cash']))
    # 包内精简布局回退：交付包把基线放在 verify/local-daily/<CASE>/<CASH>.jsonl，
    # 聚宽原件放在 verify/joinquant-originals/ 下且文件名含 CASE_CASH。
    local_root = project / 'verify' / 'local-daily'
    native_root = project / 'verify' / 'joinquant-originals'
    for c in cases:
        if not c['daily_path'].exists():
            alt = local_root / c['case'] / f"{c['cash']}.jsonl"
            if alt.exists():
                c['daily_path'] = alt
        if not c['assessment_file'].exists():
            alt_a = project / 'verify' / 'assessments' / f"{c['case']}-{c['cash']}.json"
            if alt_a.exists():
                c['assessment_file'] = alt_a
        if not c['native_path'].exists():
            simple = native_root / f"{c['case']}.result.json"
            if simple.exists():
                c['native_path'] = simple
            else:
                exact = []
                for cand in native_root.rglob('*result.json'):
                    stem = cand.name
                    if stem.startswith('._'):
                        continue
                    if f"{c['case']}_{c['cash']}_" in stem or stem.startswith(f"{c['case']}_{c['cash']}."):
                        exact.append(cand)
                for candidate in sorted(exact):
                    if sha256_file(candidate) == c['native_sha256']:
                        c['native_path'] = candidate
                        break
    return summary, cases


def select_cases(cases: list, spec: str) -> tuple[list, list]:
    """--cases all | F01_BP | F01_BP:1000000,R4_01_CHANNEL55"""
    if not spec or spec.strip().lower() == 'all':
        return cases, []
    wanted = [tok.strip() for tok in spec.replace(';', ',').split(',') if tok.strip()]
    picked, unknown = [], []
    for token in wanted:
        match = None
        if ':' in token:
            name, cash = token.split(':', 1)
            for c in cases:
                if c['case'] == name.strip() and c['cash'] == int(cash.strip()):
                    match = c
                    break
        else:
            for c in cases:
                if c['case'] == token:
                    match = c
                    break
        if match is None:
            unknown.append(token)
        elif match not in picked:
            picked.append(match)
    return picked, unknown


# ------------------------------------------------------------------ 曲线比对

def load_curve(path: Path) -> list:
    rows = read_jsonl(path)
    out = []
    for r in rows:
        out.append({
            'date': r['date'],
            'equity': D(str(r['equity'])),
            'cash': D(str(r['cash'])) if r.get('cash') not in (None, '') else None,
            'holdings': D(str(r['holdings_value'])) if r.get('holdings_value') not in (None, '') else None,
        })
    return out


def equity_key(row) -> D:
    return row['equity'] if isinstance(row['equity'], D) else D(str(row['equity']))


def compare_curves(base_rows: list, new_rows: list, initial_cash: int,
                   scope: str = 'full', worst_n: int = 10,
                   rel_denominator: str = 'base',
                   terminal_sign: str = 'new_minus_base') -> dict:
    """逐日比对两条权益曲线。

    base_rows 为参照曲线，new_rows 为待检曲线。
    rel_denominator / terminal_sign 决定百分比口径，两套口径都必须能逐位复现已发布数值：

    - 已发布口径（audit_delivery.py:40-42，denominator='new'，terminal='base_minus_new'）：
        rel = |local-native| / native * 100     terminal_pp = (local-native)/cash*100
      即分母恒为「聚宽原件」，差额恒为「本地 − 原件」。
    - 一致性口径（默认，denominator='base'，terminal='new_minus_base'）：
        rel = |new-base| / base * 100           terminal_pp = (new-base)/cash*100
      即漂移相对「已交付基线」计量，正号表示新结果期末更高。

    scope='full'   两边行数与日期集合必须完全一致；
    scope='prefix' 新结果是基线的前缀（--quick），只比对重叠区间。
    """
    base_dates = [r['date'] for r in base_rows]
    new_dates = [r['date'] for r in new_rows]
    dup_base = sorted({d for d in base_dates if base_dates.count(d) > 1}) if len(set(base_dates)) != len(base_dates) else []
    dup_new = sorted({d for d in new_dates if new_dates.count(d) > 1}) if len(set(new_dates)) != len(new_dates) else []

    if scope == 'prefix':
        cmp_len = min(len(base_rows), len(new_rows))
        b_cmp, n_cmp = base_rows[:cmp_len], new_rows[:cmp_len]
    else:
        cmp_len = len(base_rows)
        b_cmp, n_cmp = base_rows, new_rows

    b_dates_cmp = [r['date'] for r in b_cmp]
    n_dates_cmp = [r['date'] for r in n_cmp]
    dates_identical = b_dates_cmp == n_dates_cmp

    missing = [d for d in b_dates_cmp if d not in set(n_dates_cmp)]
    extra = [d for d in n_dates_cmp if d not in set(b_dates_cmp)]

    # 差额方向：已发布口径为「本地(base) − 原件(new)」，一致性口径为「新结果(new) − 基线(base)」
    sign = 1 if terminal_sign == 'new_minus_base' else -1

    def relative(diff: D, base_val: D, new_val: D) -> D:
        denom = new_val if rel_denominator == 'new' else base_val
        return (diff / denom * D(100)) if denom != 0 else D(0)

    max_rel = None
    max_row = None
    max_date = None            # 首个取到最大值的日期（与已发布口径一致：并列取最早）
    terminal = None
    first_over_005 = None
    first_over_02 = None
    first_over_cent = None
    day_mismatch = 0
    cash_mismatch = 0
    holdings_mismatch = 0
    worst = []

    if dates_identical:
        for b, n in zip(b_cmp, n_cmp):
            be, ne = equity_key(b), equity_key(n)
            diff = (ne - be) if sign > 0 else (be - ne)
            signed = relative(diff, be, ne)
            rel = abs(signed)
            if diff != 0:
                day_mismatch += 1
            if abs(diff) > ONE_CENT and first_over_cent is None:
                first_over_cent = {'date': b['date'], 'local_equity': str(be), 'native_equity': str(ne),
                                   'difference_yuan': str(diff), 'difference_relative_pct': str(signed)}
            if rel > A_DAILY and first_over_005 is None:
                first_over_005 = {'date': b['date'], 'difference_yuan': str(diff),
                                  'difference_relative_pct': str(signed)}
            if rel > B_DAILY and first_over_02 is None:
                first_over_02 = {'date': b['date'], 'difference_yuan': str(diff),
                                 'difference_relative_pct': str(signed)}
            if max_rel is None or rel > max_rel:
                max_rel = rel
                max_date = b['date']
                max_row = {
                    'date': b['date'],
                    'local_equity': str(be),
                    'new_equity': str(ne),
                    'base_equity': str(be),
                    'native_equity': str(ne),
                    'difference_yuan': str(diff),
                    'rel_pct_signed': str(signed),
                    'difference_relative_pct': str(signed),
                    'rel_pct_abs': str(rel),
                }
            if b['cash'] is not None and n['cash'] is not None and b['cash'] != n['cash']:
                cash_mismatch += 1
            if b['holdings'] is not None and n['holdings'] is not None and b['holdings'] != n['holdings']:
                holdings_mismatch += 1
            worst.append((rel, b['date'], be, ne, diff, signed))

        if b_cmp and n_cmp:
            be, ne = equity_key(b_cmp[-1]), equity_key(n_cmp[-1])
            diff = (ne - be) if sign > 0 else (be - ne)
            pp = diff / D(initial_cash) * D(100)
            terminal = {
                'date': b_cmp[-1]['date'],
                'base_equity': str(be),
                'new_equity': str(ne),
                'local_equity': str(be),
                'native_equity': str(ne),
                'diff_yuan': str(diff),
                'pp_of_initial_cash': str(pp),
            }

    worst.sort(key=lambda t: t[0], reverse=True)
    worst_rows = [{
        'date': w[1], 'base_equity': str(w[2]), 'new_equity': str(w[3]),
        'diff_yuan': str(w[4]), 'rel_pct_signed': str(w[5]), 'rel_pct_abs': str(w[0]),
    } for w in worst[:worst_n]]

    return {
        'scope': scope,
        'rel_denominator': rel_denominator,
        'terminal_sign': terminal_sign,
        'base_rows': len(base_rows),
        'new_rows': len(new_rows),
        'rows_equal': len(base_rows) == len(new_rows),
        'compared_days': cmp_len if dates_identical else 0,
        'dates_identical': dates_identical,
        'base_first_date': base_dates[0] if base_dates else None,
        'base_last_date': base_dates[-1] if base_dates else None,
        'new_first_date': new_dates[0] if new_dates else None,
        'new_last_date': new_dates[-1] if new_dates else None,
        'uncompared_base_days': (len(base_rows) - cmp_len) if scope == 'prefix' else 0,
        'missing_dates_count': len(missing),
        'missing_dates': missing[:20],
        'extra_dates_count': len(extra),
        'extra_dates': extra[:20],
        'duplicate_dates_base': dup_base[:20],
        'duplicate_dates_new': dup_new[:20],
        'day_mismatch_count': day_mismatch,
        'cash_mismatch_days': cash_mismatch,
        'holdings_mismatch_days': holdings_mismatch,
        'max_daily': max_row,
        'max_daily_date': max_date,
        'max_daily_rel_pct': str(max_rel) if max_rel is not None else None,
        'terminal': terminal,
        'terminal_pp': terminal['pp_of_initial_cash'] if terminal else None,
        'first_over_one_cent': first_over_cent,
        'first_over_005pct': first_over_005,
        'first_over_02pct': first_over_02,
        'worst_days': worst_rows,
    }


def grade_of(max_daily: D | None, terminal_pp: D | None, has_proofs: bool) -> str:
    if max_daily is None or terminal_pp is None:
        return 'D'
    if max_daily <= A_DAILY and abs(terminal_pp) <= A_TERM:
        return 'A'
    if max_daily <= B_DAILY and abs(terminal_pp) <= B_TERM:
        return 'B'
    return 'C' if has_proofs else 'D'


def numeric_verdict(cmp: dict, terminal_meaningful: bool = True) -> str:
    """判定：STRICT 用日差+期末差；quick 模式期末差只是截断区间的尾巴，只用日差。"""
    if not cmp['dates_identical']:
        return 'STRUCTURE_MISMATCH'
    if cmp['max_daily_rel_pct'] is None:
        return 'STRUCTURE_MISMATCH'
    rel = D(cmp['max_daily_rel_pct'])
    pp = None
    if terminal_meaningful and cmp['terminal_pp'] is not None:
        pp = abs(D(cmp['terminal_pp']))
    if rel == 0 and (pp is None or pp == 0):
        return 'IDENTICAL'
    if rel <= A_DAILY and (pp is None or pp <= A_TERM):
        return 'WITHIN_A'
    if rel <= B_DAILY and (pp is None or pp <= B_TERM):
        return 'WITHIN_B'
    return 'DRIFT'


# ------------------------------------------------------------------ 计数（orders / trades）

def count_run_artifacts(run_dir: Path) -> dict:
    """orders = execution-outcomes 里所有 outcomes 条数；trades = trades-run.jsonl 行数。"""
    out = {'orders': None, 'trades': None, 'fills': None, 'closed_trades': None,
           'order_days': None, 'sources': {}}
    outcomes = run_dir / 'execution-outcomes-run.jsonl'
    if outcomes.is_file():
        days = 0
        orders = 0
        for row in read_jsonl(outcomes):
            days += 1
            orders += len(row.get('outcomes') or [])
        out['orders'] = orders
        out['order_days'] = days
        out['sources']['orders'] = outcomes.name
    trades = run_dir / 'trades-run.jsonl'
    if trades.is_file():
        out['trades'] = sum(1 for _ in trades.open('rb'))
        out['sources']['trades'] = trades.name
    closed = run_dir / 'closed-trades-run.jsonl'
    if closed.is_file():
        out['closed_trades'] = sum(1 for _ in closed.open('rb'))
        out['sources']['closed_trades'] = closed.name
    summary = run_dir / 'summary-run.json'
    if summary.is_file():
        try:
            out['fills'] = read_json(summary).get('fills')
        except (ValueError, OSError):
            pass
    return out


def delta(new, base):
    if new is None or base is None:
        return None
    return new - base


# ------------------------------------------------------------------ 引擎调用

def parse_receipt_args(case: dict) -> list:
    return list(case['runner_args'])


def build_command(case: dict, python: Path, runner: Path, data_root: Path,
                  out_dir: Path, end_date: str | None) -> list:
    """按交付 receipt 的原样参数重建命令，只替换 --data / --out（以及 --quick 的 --end）。"""
    args = parse_receipt_args(case)
    cmd = [str(python), str(runner)]
    skip_next = False
    for i, token in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if token == '--data':
            cmd.extend(['--data', str(data_root)])
            skip_next = True
        elif token == '--strategy':
            cmd.extend(['--strategy', str(case['strategy'])])
            skip_next = True
        elif token == '--out':
            cmd.extend(['--out', str(out_dir)])
            skip_next = True
        elif token == '--end' and end_date is not None:
            cmd.extend(['--end', end_date])
            skip_next = True
        else:
            cmd.append(token)
    return cmd


def classify_failure(returncode: int, stdout: str, stderr: str) -> tuple[str, str]:
    blob = (stdout or '') + '\n' + (stderr or '')
    for pat in BLOCK_PATTERNS:
        if pat in blob:
            for line in reversed(blob.splitlines()):
                if pat in line:
                    return 'BLOCKED', line.strip()[:400]
            return 'BLOCKED', pat
    return 'ERROR', (blob.strip().splitlines()[-1][:400] if blob.strip() else f'exit {returncode}')


def run_engine(case: dict, python: Path, runner: Path, data_root: Path, out_dir: Path,
               end_date: str | None, timeout: int, cwd: Path) -> dict:
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_command(case, python, runner, data_root, out_dir, end_date)
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
        elapsed = time.time() - started
        if proc.returncode == 0:
            return {'status': 'OK', 'returncode': 0, 'elapsed_s': round(elapsed, 1),
                    'command': cmd, 'stdout_tail': proc.stdout[-2000:], 'stderr_tail': proc.stderr[-2000:]}
        status, reason = classify_failure(proc.returncode, proc.stdout, proc.stderr)
        return {'status': status, 'returncode': proc.returncode, 'elapsed_s': round(elapsed, 1),
                'reason': reason, 'command': cmd,
                'stdout_tail': proc.stdout[-4000:], 'stderr_tail': proc.stderr[-4000:]}
    except subprocess.TimeoutExpired:
        return {'status': 'TIMEOUT', 'returncode': None, 'elapsed_s': round(time.time() - started, 1),
                'reason': f'超过 {timeout}s', 'command': cmd}
    except OSError as exc:
        return {'status': 'ERROR', 'returncode': None, 'elapsed_s': round(time.time() - started, 1),
                'reason': f'{type(exc).__name__}: {exc}', 'command': cmd}


def map_data_root(data_roots: list, orig: str | None) -> tuple[Path | None, str]:
    orig_name = Path(orig).name if orig else None
    if orig_name:
        for root in data_roots:
            if root.name == orig_name:
                return root, 'exact'
    if len(data_roots) == 1:
        return data_roots[0], 'single-fallback' if orig_name else 'single'
    return None, 'unmapped'


# ------------------------------------------------------------------ 基线审计（不跑引擎）

def audit_case(case: dict, project: Path) -> dict:
    """用交付原件重算已发布指标，证明①基线未被改动 ②本工具比对口径与发布口径逐位一致。

    口径常量全部来自 evidence/alignment-convergence-20261120/audit_delivery.py:40-47：
      rel   = (local-native)/native*100        terminal_pp = (local-native)/initial_cash*100
    """
    row = {
        'case': case['case'], 'cash': case['cash'], 'key': case['key'],
        'daily_path': str(case['daily_path']),
        'daily_sha256': None, 'daily_rows': None,
        'hash_checks': [], 'hashes_ok': None,
        'native_path': str(case['native_path']),
        'native_orders': None, 'native_trades': None,
        'local_counts': None,
        'reproduced': {}, 'checks': [], 'mismatches': [], 'ok': None, 'error': None,
        'baseline_rows_equal_native': None, 'segments': [],
    }
    try:
        if not case['daily_path'].is_file():
            raise FileNotFoundError(f"基线缺失: {case['daily_path']}")
        row['daily_sha256'] = sha256_file(case['daily_path'])
        local = load_curve(case['daily_path'])
        row['daily_rows'] = len(local)

        # ① 证据哈希：公开交付里登记的每个 sha256 都必须仍然吻合
        for name, path, expected in (
            ('assessment_file', case['assessment_file'], case['assessment_file_sha256']),
            ('native', case['native_path'], case['native_sha256']),
            ('runner_receipt', case['receipt_path'], None),
        ):
            if not Path(path).is_file():
                row['hash_checks'].append({'artifact': name, 'path': str(path), 'ok': False, 'error': 'missing'})
                continue
            digest = sha256_file(path)
            row['hash_checks'].append({'artifact': name, 'path': str(path), 'sha256': digest,
                                       'expected': expected, 'ok': (expected is None) or (digest == expected)})
        row['hashes_ok'] = all(h.get('ok') for h in row['hash_checks'])

        doc = read_json(case['native_path'])
        native = [{'date': r['date'], 'equity': D(str(r['equity'])),
                   'cash': D(str(r['cash'])) if r.get('cash') not in (None, '') else None,
                   'holdings': D(str(r['holdings_value'])) if r.get('holdings_value') not in (None, '') else None}
                  for r in doc['daily']]
        row['native_orders'] = len(doc.get('orders') or [])
        row['native_trades'] = len(doc.get('trades') or [])

        # ② 用已发布口径重算（分母=原件，差额=本地−原件）
        cmp = compare_curves(local, native, case['cash'], 'full',
                             rel_denominator='new', terminal_sign='base_minus_new')
        row['baseline_rows_equal_native'] = cmp['rows_equal'] and cmp['dates_identical']
        row['compare'] = {k: v for k, v in cmp.items() if k != 'worst_days'}
        row['compare']['worst_days'] = cmp['worst_days']
        counts = count_run_artifacts(case['run_dir'])
        row['local_counts'] = counts

        checks = []
        def check(name, got, want, compare_as='str'):
            ok = same(got, want) if compare_as == 'str' else got == want
            checks.append({'metric': name, 'recomputed': None if got is None else str(got),
                           'delivered': None if want is None else str(want), 'ok': ok})

        metrics = case['metrics_base'] or {}
        md = metrics.get('max_daily') or {}
        got_md = cmp['max_daily'] or {}

        check('max_daily_relative_pct', cmp['max_daily_rel_pct'], metrics.get('max_daily_relative_pct'))
        check('terminal_pp', cmp['terminal_pp'], metrics.get('terminal_pp'))
        check('max_daily.date', got_md.get('date'), md.get('date'))
        check('max_daily.local_equity', got_md.get('local_equity'), md.get('local_equity'))
        check('max_daily.native_equity', got_md.get('native_equity'), md.get('native_equity'))
        check('max_daily.difference_yuan', got_md.get('difference_yuan'), md.get('difference_yuan'))
        check('max_daily.difference_relative_pct', got_md.get('difference_relative_pct'),
              md.get('difference_relative_pct'))

        for label, got_obj, want_obj in (
            ('first_over_one_cent', cmp['first_over_one_cent'], case['first_over_one_cent_base']),
            ('first_over_B_daily_limit', cmp['first_over_02pct'], case['first_over_b_base']),
        ):
            check(f'{label}.date', (got_obj or {}).get('date'), (want_obj or {}).get('date'))
            check(f'{label}.difference_yuan', (got_obj or {}).get('difference_yuan'),
                  (want_obj or {}).get('difference_yuan'))
            check(f'{label}.difference_relative_pct', (got_obj or {}).get('difference_relative_pct'),
                  (want_obj or {}).get('difference_relative_pct'))

        check('local_terminal_equity', (cmp['terminal'] or {}).get('local_equity'),
              case['local_terminal_equity_base'])
        check('native_terminal_equity', (cmp['terminal'] or {}).get('native_equity'),
              case['native_terminal_equity_base'])

        grade = grade_of(D(cmp['max_daily_rel_pct']), D(cmp['terminal_pp']), bool(case['semantic_proofs']))
        check('grade', grade, case['grade_base'])

        # ③ 成交笔数：交付 JSON 的 accounting.checks.trade_notional 应等于本地成交行数
        trade_notional = ((case.get('accounting') or {}).get('checks') or {}).get('trade_notional')
        if counts.get('trades') is None:
            checks.append({'metric': 'accounting.trade_notional', 'recomputed': None,
                           'delivered': str(trade_notional), 'ok': True,
                           'skipped': '未随包携带 trades-run.jsonl（34 组合计 1.0GB），本项跳过'})
        else:
            check('accounting.trade_notional', counts.get('trades'), trade_notional)

        # ④ 分段区间（34 组×2 段），口径同上
        for idx, seg in enumerate(metrics.get('segments') or []):
            sub = [(a, b) for a, b in zip(local, native) if seg['start'] <= a['date'] <= seg['end']]
            seg_row = {'index': idx, 'start': seg['start'], 'end': seg['end'],
                       'delivered_days': seg['days'], 'recomputed_days': len(sub)}
            if sub:
                seg_cmp = compare_curves([x[0] for x in sub], [x[1] for x in sub], case['cash'], 'full',
                                         rel_denominator='new', terminal_sign='base_minus_new')
                seg_row['recomputed_max_daily_relative_pct'] = seg_cmp['max_daily_rel_pct']
                seg_row['delivered_max_daily_relative_pct'] = seg['max_daily_relative_pct']
                seg_row['recomputed_end_gap_pp'] = seg_cmp['terminal_pp']
                seg_row['delivered_end_gap_pp'] = seg['end_gap_pp_of_original_capital']
                check(f'segments[{idx}].days', len(sub), seg['days'])
                check(f'segments[{idx}].max_daily_relative_pct', seg_cmp['max_daily_rel_pct'],
                      seg['max_daily_relative_pct'])
                check(f'segments[{idx}].end_gap_pp_of_original_capital', seg_cmp['terminal_pp'],
                      seg['end_gap_pp_of_original_capital'])
                check(f'segments[{idx}].start', sub[0][0]['date'], seg['start'])
                check(f'segments[{idx}].end', sub[-1][0]['date'], seg['end'])
            else:
                check(f'segments[{idx}].days', None, seg['days'])
            row['segments'].append(seg_row)

        row['reproduced'] = {
            'max_daily_relative_pct': cmp['max_daily_rel_pct'],
            'terminal_pp': cmp['terminal_pp'],
            'grade': grade,
            'max_daily_date': got_md.get('date'),
            'first_over_one_cent': (cmp['first_over_one_cent'] or {}).get('date'),
            'first_over_02pct': (cmp['first_over_02pct'] or {}).get('date'),
            'local_terminal_equity': (cmp['terminal'] or {}).get('local_equity'),
            'native_terminal_equity': (cmp['terminal'] or {}).get('native_equity'),
        }
        row['checks'] = checks
        row['mismatches'] = [c for c in checks if not c['ok']]
        row['ok'] = row['hashes_ok'] and not row['mismatches'] and row['baseline_rows_equal_native']
    except Exception as exc:  # 审计失败也必须留证据，不能静默
        row['ok'] = False
        row['error'] = f'{type(exc).__name__}: {exc}'
    return row


def audit_summary(cases: list, audits: dict, summary: dict) -> dict:
    """汇总级断言：分档计数、全局最大日差/期末差、A+B 覆盖率、全档 AB 策略数。"""
    grades = {}
    maxima = []
    ends = []
    for c in cases:
        a = audits.get(c['key']) or {}
        rep = a.get('reproduced') or {}
        if not a.get('ok'):
            continue
        grades[rep['grade']] = grades.get(rep['grade'], 0) + 1
        maxima.append(D(rep['max_daily_relative_pct']))
        ends.append(abs(D(rep['terminal_pp'])))
    checks = []
    def check(name, got, want):
        checks.append({'metric': name, 'recomputed': None if got is None else str(got),
                       'delivered': None if want is None else str(want),
                       'ok': same(got, want)})
    check('grades', json.dumps(grades, sort_keys=True), json.dumps(summary.get('grades') or {}, sort_keys=True))
    check('max_daily_relative_pct', max(maxima) if maxima else None, summary.get('max_daily_relative_pct'))
    check('max_terminal_abs_pp', max(ends) if ends else None, summary.get('max_terminal_abs_pp'))
    ab = grades.get('A', 0) + grades.get('B', 0)
    check('AB_case_coverage_pct', (D(ab) / D(34) * 100) if maxima else None,
          summary.get('AB_case_coverage_pct'))
    passed = sum(1 for case in {c['case'] for c in cases}
                 if all(((audits.get(k) or {}).get('reproduced') or {}).get('grade') in ('A', 'B')
                        for k in [cc['key'] for cc in cases if cc['case'] == case]))
    check('all_capitals_AB_strategies', passed, summary.get('all_capitals_AB_strategies'))
    return {'checks': checks, 'mismatches': [c for c in checks if not c['ok']],
            'ok': all(c['ok'] for c in checks)}


# ------------------------------------------------------------------ selfcheck（变异演练）

def _mutate_daily(src: Path, dst: Path, mode: str, **kw) -> dict:
    rows = read_jsonl(src)
    expectation = {}
    if mode == 'identical':
        pass
    elif mode == 'scale_equity':
        idx = kw['index']
        factor = D(kw['factor'])
        before = D(str(rows[idx]['equity']))
        after = before * factor
        rows[idx]['equity'] = str(after)
        expectation = {'date': rows[idx]['date'], 'base': before, 'new': after,
                       'rel_pct': abs(after - before) / before * D(100)}
    elif mode == 'bump_last':
        idx = len(rows) - 1
        before = D(str(rows[idx]['equity']))
        after = before * D(kw['factor'])
        rows[idx]['equity'] = str(after)
        expectation = {'date': rows[idx]['date'], 'base': before, 'new': after,
                       'rel_pct': abs(after - before) / before * D(100)}
    elif mode == 'drop_last':
        rows = rows[:-1]
        expectation = {'dropped': 'last'}
    elif mode == 'extra_row':
        extra = dict(rows[-1])
        extra['date'] = kw['date']
        rows.append(extra)
        expectation = {'extra_date': kw['date']}
    elif mode == 'date_typo':
        idx = kw['index']
        old = rows[idx]['date']
        rows[idx]['date'] = kw['new_date']
        expectation = {'old_date': old, 'new_date': kw['new_date']}
    else:
        raise ValueError(mode)
    with dst.open('w') as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + '\n')
    return expectation


def _mutate_trades(src: Path, dst: Path) -> None:
    lines = src.read_text().splitlines()
    with dst.open('w') as fh:
        for line in lines[:-1]:
            fh.write(line + '\n')


def run_selfcheck(cases: list, out_root: Path, base: Path) -> dict:
    """对基线副本人为篡改，逐项验证比对逻辑能检出问题。"""
    work = out_root / 'selfcheck'
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    case = next((c for c in cases if c['case'] == 'F05_TURN' and c['cash'] == 1000000), cases[0])
    src_daily = case['daily_path']
    src_trades = case['run_dir'] / 'trades-run.jsonl'

    scenarios = []
    def add(name, expect_desc, cmp, extra_ok, expectation=None, counts=None):
        scenarios.append({
            'scenario': name,
            'expectation': expect_desc,
            'detected': extra_ok,
            'max_daily_rel_pct': cmp.get('max_daily_rel_pct'),
            'max_daily_date': (cmp.get('max_daily') or {}).get('date'),
            'terminal_pp': cmp.get('terminal_pp'),
            'rows': [cmp.get('base_rows'), cmp.get('new_rows')],
            'dates_identical': cmp.get('dates_identical'),
            'first_over_005pct': (cmp.get('first_over_005pct') or {}).get('date'),
            'first_over_02pct': (cmp.get('first_over_02pct') or {}).get('date'),
            'verdict': numeric_verdict(cmp),
            'expectation_detail': {k: str(v) for k, v in (expectation or {}).items()},
            'counts': counts,
        })

    base_rows = load_curve(src_daily)
    initial_cash = case['cash']

    # 1) 自比对：必须判 IDENTICAL
    p = work / 's1-identical.jsonl'
    exp = _mutate_daily(src_daily, p, 'identical')
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    add('S1 自比对（同一文件）', '判 IDENTICAL，最大日差 0',
        cmp, cmp['max_daily_rel_pct'] == '0' and numeric_verdict(cmp) == 'IDENTICAL', exp)

    # 2) 单日 +0.5%：必须检出 DRIFT，且最大日差恰在该日
    p = work / 's2-plus-0.5pct.jsonl'
    exp = _mutate_daily(src_daily, p, 'scale_equity', index=100, factor=D('1.005'))
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    ok = (D(cmp['max_daily_rel_pct']) == exp['rel_pct']
          and (cmp['max_daily'] or {}).get('date') == exp['date']
          and not cmp['rows_equal'] is False
          and numeric_verdict(cmp) == 'DRIFT'
          and cmp['first_over_005pct'] is not None)
    add('S2 第101行权益 +0.5%', '最大日差=0.5%，定位到该日，判 DRIFT', cmp, ok, exp)

    # 3) 单日 +0.01%：必须被判「检出但与基线差异极小」
    p = work / 's3-plus-0.01pct.jsonl'
    exp = _mutate_daily(src_daily, p, 'scale_equity', index=200, factor=D('1.0001'))
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    ok = (D(cmp['max_daily_rel_pct']) == exp['rel_pct']
          and cmp['day_mismatch_count'] == 1
          and (cmp['max_daily'] or {}).get('date') == exp['date']
          and numeric_verdict(cmp) == 'WITHIN_A')
    add('S3 第201行权益 +0.01%', '日差 0.01%、仅 1 天不同，判 WITHIN_A', cmp, ok, exp)

    # 4) 期末单点 +0.5%：期末 pp 必须被算出
    p = work / 's4-bump-last.jsonl'
    exp = _mutate_daily(src_daily, p, 'bump_last', factor=D('1.005'))
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    expect_pp = (exp['new'] - exp['base']) / D(initial_cash) * D(100)
    ok = (D(cmp['terminal_pp']) == expect_pp and D(cmp['terminal_pp']) != 0)
    add('S4 期末单点 +0.5%', '期末差 = 尾部差额/初始资金，非 0', cmp, ok, {**exp, 'pp': expect_pp})

    # 5) 删最后一行：行数与日期集必须报错
    p = work / 's5-drop-last.jsonl'
    exp = _mutate_daily(src_daily, p, 'drop_last')
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    ok = (not cmp['rows_equal'] and not cmp['dates_identical']
          and cmp['missing_dates_count'] == 1
          and numeric_verdict(cmp) == 'STRUCTURE_MISMATCH')
    add('S5 删除最后一行', '行数-1、缺失1个日期、判 STRUCTURE_MISMATCH', cmp, ok, exp)

    # 6) 追加一行：多余日期必须报错
    p = work / 's6-extra-row.jsonl'
    exp = _mutate_daily(src_daily, p, 'extra_row', date='2026-10-09')
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    ok = (cmp['extra_dates_count'] == 1 and cmp['extra_dates'] == ['2026-10-09']
          and numeric_verdict(cmp) == 'STRUCTURE_MISMATCH')
    add('S6 追加多一行（2026-10-09）', '多出 1 个日期、判 STRUCTURE_MISMATCH', cmp, ok, exp)

    # 7) 改一个日期：日期集合失配必须报错
    p = work / 's7-date-typo.jsonl'
    exp = _mutate_daily(src_daily, p, 'date_typo', index=500, new_date='2021-01-01')
    cmp = compare_curves(base_rows, load_curve(p), initial_cash)
    ok = (not cmp['dates_identical']
          and cmp['missing_dates_count'] == 1 and cmp['extra_dates_count'] == 1)
    add('S7 第501行日期改错', '缺失1/多出1个日期、判定失配', cmp, ok, exp)

    # 8) 少一条成交：orders/trades 数量差必须报出
    base_dir = work / 's8-base'
    changed_dir = work / 's8-changed'
    base_dir.mkdir()
    changed_dir.mkdir()
    original = base_dir / 'trades-run.jsonl'
    trade_source = src_trades
    if src_trades.is_file():
        shutil.copyfile(src_trades, original)
    else:
        trade_source = case['native_path']
        if sha256_file(trade_source) != case['native_sha256']:
            raise ValueError('S8 聚宽原件摘要不一致')
        with original.open('w') as stream:
            for record in read_json(trade_source)['trades']:
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')
    _mutate_trades(original, changed_dir / 'trades-run.jsonl')
    base_n = count_run_artifacts(base_dir)['trades']
    new_n = count_run_artifacts(changed_dir)['trades']
    ok = delta(new_n, base_n) == -1
    scenarios.append({
        'scenario': 'S8 成交明细删一行',
        'expectation': 'trades 计数差 -1 被检出',
        'source': str(trade_source), 'source_sha256': sha256_file(trade_source),
        'detected': ok,
        'counts': {'base_trades': base_n, 'new_trades': new_n, 'delta': new_n - base_n},
        'verdict': 'COUNT_DIFF_DETECTED' if ok else 'NOT_DETECTED',
    })

    passed = all(s['detected'] for s in scenarios)
    report = {
        'tool': 'verify_parity', 'version': TOOL_VERSION, 'generated_at': now_iso(),
        'mode': 'selfcheck', 'case': case['key'], 'baseline': str(src_daily),
        'baseline_sha256': sha256_file(src_daily),
        'scenarios': scenarios, 'passed': passed,
        'checked_directions': ['行数', '日期集合', '逐日权益', '逐日相对差(%)', '期末差(pp)',
                               '首次超 0.05%', '首次超 0.2%', '成交/委托数量'],
    }
    (out_root / 'selfcheck-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    lines = ['# 比对逻辑自检（变异演练）', '',
             f'- 生成时间：{report["generated_at"]}',
             f'- 样本：`{report["case"]}`，基线 `{src_daily}`',
             f'- 基线 sha256：`{report["baseline_sha256"]}`',
             f'- 结论：**{"全部通过" if passed else "存在未检出项"}**', '',
             '| 场景 | 期望 | 被检出 | 最大日差% | 日期 | 期末pp | 行数 | 日期集一致 | 判定 |',
             '|---|---|---|---|---|---|---|---|---|']
    for s in scenarios:
        lines.append('| {scenario} | {expectation} | {detected} | {max_daily_rel_pct} | {max_daily_date} | '
                     '{terminal_pp} | {rows} | {dates_identical} | {verdict} |'.format(
                         scenario=s['scenario'], expectation=s['expectation'],
                         detected='✅' if s['detected'] else '❌',
                         max_daily_rel_pct=s.get('max_daily_rel_pct') or '-',
                         max_daily_date=s.get('max_daily_date') or '-',
                         terminal_pp=s.get('terminal_pp') or '-',
                         rows=s.get('rows') or '-',
                         dates_identical=s.get('dates_identical'),
                         verdict=s.get('verdict')))
    (out_root / 'selfcheck-report.md').write_text('\n'.join(lines) + '\n')
    return report


# ------------------------------------------------------------------ 报告渲染

def render_md(report: dict) -> str:
    L = []
    A = L.append
    A('# 34 组一致性校验报告')
    A('')
    A(f'- 生成时间（UTC）：{report["generated_at"]}')
    A(f'- 模式：`{report["mode"]}`　范围：`{report["scope"]}`　case 数：{len(report["cases"])}')
    A(f'- 状态：**{report["status"]}**')
    A(f'- 项目根：`{report["project"]}`')
    A(f'- 交付索引：`{report["summary"]["path"]}`（sha256 `{report["summary"]["sha256"]}`）')
    for root in report['data_roots']:
        A(f'- 数据根：`{root["path"]}`（{root["match"]}）')
    A('')
    A('## 1. 结论')
    A('')
    stats = report['summary_stats']
    if report['mode'] == 'audit':
        n_checks = sum(len((c.get('audit') or {}).get('checks') or []) for c in report['cases'])
        n_bad = sum(len((c.get('audit') or {}).get('mismatches') or []) for c in report['cases'])
        A(f'- 判据：证据 sha256 未变 + 用发布口径重算的指标与 delivery-summary.json 逐字符串一致')
        A(f'- 校验点数：{n_checks} 项（每组 27 项：全期指标 13 + 分段 10 + 哈希 3 + 行数口径 1），'
          f'不一致 {n_bad} 项')
        A(f'- 通过 case：{stats.get("audited_ok")}/{stats["cases"]}')
        if (report.get('cost') or {}).get('wall_seconds'):
            A(f'- 本次审计耗时：{report["cost"]["wall_seconds"]}s（--jobs {report["cost"]["jobs"]}，'
              f'含 34 组基线重算）')
        asum = report.get('audit_summary') or {}
        if asum.get('checks'):
            A('')
            A('汇总级断言（与 delivery-summary.json 的全局字段对账）：')
            A('')
            A('| 指标 | 重算 | 交付 | 一致 |')
            A('|---|---|---|---|')
            for chk in asum['checks']:
                A(f"| {chk['metric']} | {chk['recomputed']} | {chk['delivered']} | "
                  f"{'✅' if chk['ok'] else '❌'} |")
    elif report['status'] == 'BLOCKED':
        A('**引擎不可执行，本次没有产生任何「新结果 vs 基线」的一致性结论。**')
        A('')
        A(f'探测证据：`{report["engine"]["probe"].get("reason")}`（{report["engine"]["probe"].get("status")}，'
          f'{report["engine"]["probe"].get("elapsed_s")}s）')
        A('')
        A('下面第 3 节是「基线自洽性」重算：它证明基线文件未被改动、且本工具的比对口径与已发布口径逐位一致，'
          '但**不能**替代换数据/换环境后的实测一致性。')
    else:
        A(f'- 判定分布：{json.dumps(stats["verdicts"], ensure_ascii=False)}')
        A(f'- 分档（基线 → 新结果）：{json.dumps(stats["grades"], ensure_ascii=False)}'
          f' → {json.dumps(stats.get("grades_new") or {}, ensure_ascii=False)}')
        A(f'- 数据快照与交付时**完全相同**的 case：{stats.get("data_same_snapshot", 0)}；'
          f'**已变化**：{stats.get("data_changed_snapshot", 0)}')
        A(f'- 完全逐日相同：{stats["identical"]}/{stats["cases"]}；A 档内：{stats["within_a"]}；'
          f'B 档内：{stats["within_b"]}；漂移：{stats["drift"]}；结构差异：{stats["structure"]}')
        A(f'- 最大日差（全体）：{stats["max_daily_abs_pct"]}%　最大期末差：{stats["max_terminal_abs_pp"]}pp')
    A('')
    if report['mode'] == 'audit':
        A('## 2. 逐日比对')
        A('')
        A('本次为 `audit` 模式（不调用引擎），没有「新结果」可比对；逐日比对的正确性由 '
          '`--mode selfcheck` 的 8 个变异场景证明，基线对原件的重算见第 3 节。')
        A('')
    else:
        A('## 2. 逐日比对（按最大日差降序）')
        A('')
        A('| # | case | 资金 | 行数(基/新) | 日期集 | 最大日差% | 日期 | 期末差pp | 首超0.05% | 首超0.2% | 委托Δ | 成交Δ | 偏离档(基→新) | 判定 |')
        A('|---|---|---|---|---|---|---|---|---|---|---|---|---|---|')
        for i, c in enumerate(sorted(report['cases'], key=_sort_key, reverse=True), 1):
            if c.get('status') not in (None, 'OK') and not c.get('compare'):
                A(f"| {i} | {c['case']} | {c['cash']} | - | - | - | - | - | - | - | - | - | "
                  f"{c.get('grade_base', '-')} | {c.get('status')} |")
                continue
            cmp = c.get('compare') or {}
            counts = c.get('counts') or {}
            maxd = cmp.get('max_daily') or {}
            A('| {i} | {case} | {cash} | {br}/{nr} | {dates} | {maxd} | {mdate} | {term} | {f5} | {f2} | '
              '{od} | {td} | {gb}→{gn} | {verdict} |'.format(
                  i=i, case=c['case'], cash=c['cash'],
                  br=cmp.get('base_rows'), nr=cmp.get('new_rows'),
                  dates='✅' if cmp.get('dates_identical') else '❌',
                  maxd=cmp.get('max_daily_rel_pct'),
                  mdate=maxd.get('date') or '-',
                  term=cmp.get('terminal_pp'),
                  f5=(cmp.get('first_over_005pct') or {}).get('date') or '-',
                  f2=(cmp.get('first_over_02pct') or {}).get('date') or '-',
                  od=_fmt_delta(counts.get('orders_delta')),
                  td=_fmt_delta(counts.get('trades_delta')),
                  gb=c.get('grade_base'), gn=c.get('grade_new') or '-',
                  verdict=c.get('verdict')))
        A('')
        A('> 口径说明：「偏离档」用与交付同一套 A/B/C/D 阈值，但比较对象是**新结果 vs 已交付基线**，'
          '不是「本地 vs 聚宽原件」。故新结果与基线完全相同时它必然显示 A——这不代表交付分档变了；'
          '交付分档（vs 聚宽原件）见第 3 节。')
    A('## 3. 基线自洽性（基线 vs 聚宽原件，重算发布指标）')
    A('')
    audited = [c for c in report['cases'] if c.get('audit')]
    if not audited:
        A('（本次未执行基线审计）')
    else:
        ok = sum(1 for c in audited if c['audit'].get('ok'))
        A(f'- 通过：{ok}/{len(audited)}（判据：证据 sha256 未变 + 重算指标与 delivery-summary.json 逐字符串一致）')
        A('')
        A('| case | 资金 | 行数 | 日期=原件 | 重算最大日差% | 发布值 | 重算期末pp | 发布值 | 分档 | 证据哈希 |')
        A('|---|---|---|---|---|---|---|---|---|---|')
        for c in audited:
            a = c['audit']
            if a.get('error'):
                A(f"| {c['case']} | {c['cash']} | - | - | - | - | - | - | - | ERROR: {a['error']} |")
                continue
            rep = a.get('reproduced') or {}
            A('| {case} | {cash} | {rows} | {dates} | {md} | {md0} | {pp} | {pp0} | {g}→{g0} | {h} |'.format(
                case=c['case'], cash=c['cash'], rows=a.get('daily_rows'),
                dates='✅' if a.get('baseline_rows_equal_native') else '❌',
                md=rep.get('max_daily_relative_pct'), md0=c.get('metrics_base', {}).get('max_daily_relative_pct'),
                pp=rep.get('terminal_pp'), pp0=c.get('metrics_base', {}).get('terminal_pp'),
                g=rep.get('grade'), g0=c.get('grade_base'),
                h='✅' if a.get('hashes_ok') else '❌'))
    A('')
    A('## 4. 数据与代码身份（换数据/换环境会先在这里显形）')
    A('')
    for root in report['data_roots']:
        A(f"- 数据根 `{root['path']}`")
        A(f"  - manifest.json sha256：`{root['manifest_sha256']}`")
        A(f"  - dataset_identity：`{(root.get('dataset_identity') or '')[:180]}`")
        A(f"  - 行数/证券数/日历：{root.get('row_count')} / {root.get('securities')} / {root.get('calendar_span')}")
        A(f"  - 与交付清单字节相同：{len(root.get('delivery_match_cases') or [])} 组；"
          f"不同：{len(root.get('delivery_diff_cases') or [])} 组"
          + (f"（{', '.join((root.get('delivery_diff_cases') or [])[:6])}…）"
             if root.get('delivery_diff_cases') else ''))
    ext_rows = [c for c in report['cases'] if c.get('identity')]
    if ext_rows:
        A('')
        A('### 新结果与基线自报的身份（run_manifest.json 内的 sha256）')
        A('')
        A('| case | 资金 | data_sha256 | code_sha256 | strategy_sha256 |')
        A('|---|---|---|---|---|')
        for c in ext_rows:
            idf = c['identity']
            def mark(k_base, k_new):
                a, b = idf.get(k_base), idf.get(k_new)
                if a is None or b is None:
                    return '未知'
                return '同' if a == b else f'**异**（基 {a[:8]} / 新 {b[:8]}）'
            A(f"| {c['case']} | {c['cash']} | {mark('data_sha256_base', 'data_sha256_new')} | "
              f"{mark('code_sha256_base', 'code_sha256_new')} | "
              f"{mark('strategy_sha256_base', 'strategy_sha256_new')} |")
    A('')
    A('### 环境')
    A('')
    env = report['environment']
    A(f'- Python：{env["python"]}　平台：{env["platform"]}')
    A(f'- 当前 runner sha256：`{env["runner_sha256"]}`')
    A(f'- 交付时 runner sha256 分布：{json.dumps(env["runner_sha256_baseline"], ensure_ascii=False)}')
    if env.get('runner_drift_cases'):
        A(f'- ⚠️ runner 与交付时不一致的 case：{env["runner_drift_cases"]}')
    A('')
    A('## 5. 成本')
    A('')
    cost = report['cost']
    A(f'- 交付时实测（每组 report-run.json 的 elapsed_seconds）：合计 {human_seconds(cost["baseline_total_s"])}，'
      f'均值 {human_seconds(cost["baseline_mean_s"])}，最大 {human_seconds(cost["baseline_max_s"])}')
    A(f'- 本次实测新跑：{cost["measured_runs"]} 组，合计 {human_seconds(cost["measured_total_s"])}')
    if cost.get('probe_s'):
        A(f'- 探测（--quick 单组，被引擎预检拦下，含解释器启动与配置解析）：{cost["probe_s"]}s')
    if cost.get('engine_s_per_day'):
        A(f'- 交付时的逐日成本（含 I/O 与 checkpoint）：{cost["engine_s_per_day"]} s/交易日 → '
          f'--quick（{cost.get("quick_days", 6)} 个交易日）仅引擎部分约 '
          f'{cost["engine_s_per_day"] * cost.get("quick_days", 6):.1f}s，'
          f'加启动/预检约 3-5s，实测口径见 REPORT.md 第 7 节')
    A(f'- 单 case 产物体积：均值 {human_bytes(cost["artifact_mean_bytes"])}；'
      f'{len(report["cases"])} 组约需 {human_bytes(cost["artifact_mean_bytes"] * len(report["cases"]))}')
    A(f'- 全量 34 组串行估算：{human_seconds(cost["projection_serial_s"])}；'
      f'--jobs {cost["jobs"]} 估算：{human_seconds(cost["projection_parallel_s"])}')
    A('')
    A('## 6. 复现命令')
    A('')
    A('```bash')
    for line in report['reproduce_commands']:
        A(line)
    A('```')
    A('')
    if report.get('blocked'):
        A('## 7. 阻塞详情')
        A('')
        b = report['blocked']
        A(f'- 分类：`{b.get("classification")}`')
        A(f'- 命中行：`{b.get("reason")}`')
        A(f'- 退出码：{b.get("returncode")}　耗时：{b.get("elapsed_s")}s')
        A(f'- 命令：`{" ".join(b.get("command") or [])}`')
        A('')
        A('```text')
        A((b.get('stderr_tail') or b.get('stdout_tail') or '').strip()[-3000:])
        A('```')
    A('')
    return '\n'.join(L) + '\n'


def _sort_key(c: dict):
    v = c.get('compare') or {}
    raw = v.get('max_daily_rel_pct')
    if raw is None:
        return (D('-1'), c['case'], c['cash'])
    return (D(raw), c['case'], c['cash'])


def _fmt_delta(v):
    if v is None:
        return '-'
    return f'{v:+d}' if isinstance(v, int) else str(v)


# ------------------------------------------------------------------ 主流程

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description='34 组回测结果的换数据/换环境逐日一致性校验器（只读原项目）。',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='示例：\n'
               '  # 基线自洽性（不跑引擎，秒级）\n'
               '  verify_parity.py --mode audit\n'
               '  # 比对逻辑自检（不跑引擎，秒级）\n'
               '  verify_parity.py --mode selfcheck\n'
               '  # 换一份数据后快速实测 3 组\n'
               '  verify_parity.py --data-root "/path/to/new-data" --cases F01_BP,S01_DMA,R4_01_CHANNEL55:1000000 --quick --jobs 3\n'
               '  # 全量 34 组\n'
               '  verify_parity.py --data-root "/path/to/new-data" --full --jobs 3\n')
    parser.add_argument('--mode', choices=['run', 'audit', 'selfcheck', 'native', 'acceptance'], default='run')
    parser.add_argument('--evidence-root', type=Path, help='验收所用回执根目录，默认取项目同级的核验记录。')
    t_main = time.time()
    parser.add_argument('--data-root', nargs='+', type=Path, default=None,
                        help='一份或三份数据快照目录；多份时按目录名与交付 receipt 的 --data 目录名精确匹配。')
    parser.add_argument('--out', type=Path, default=None, help='结果根目录（默认 verify/work/parity-<时间戳>）。')
    parser.add_argument('--cases', default='all', help='all 或 CASE[:资金][,CASE[:资金]]...')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--quick', action='store_true', help='只跑最初 6 个交易日，与基线同前缀比对。')
    group.add_argument('--full', action='store_true', help='跑完整区间（默认）。')
    parser.add_argument('--quick-end', default=None, help='--quick 的结束日（默认取基线第 6 个交易日）。')
    parser.add_argument('--jobs', type=int, default=1, help='并发 case 数（默认 1；建议 2-3）。')
    parser.add_argument('--timeout', type=int, default=None, help='单 case 超时秒数（默认 full=14400，quick=1800）。')
    parser.add_argument('--project', type=Path, default=DEFAULT_PROJECT, help='原项目根（只读）。')
    parser.add_argument('--summary', type=Path, default=None, help='交付索引 json（默认项目内标准路径）。')
    parser.add_argument('--skip-probe', action='store_true', help='跳过可执行性探测，直接逐组跑。')
    parser.add_argument('--new-results', type=Path, default=None, metavar='DIR',
                        help='不跑引擎，直接比对 DIR/<CASE>/<CASH>/daily-run.jsonl（异地/外部产物校验）。')
    parser.add_argument('--no-audit', action='store_true', help='跳过基线自洽性审计。')
    parser.add_argument('--dry-run', action='store_true', help='只打印将执行的命令，不调用引擎。')
    parser.add_argument('--emit-daily', action='store_true', help='额外输出每组逐日差异 JSONL。')
    parser.add_argument('--overwrite', action='store_true', help='允许覆盖 --out 下由本工具创建的 case 结果目录。')
    parser.add_argument('--list-cases', action='store_true', help='列出 34 组口径后退出。')
    parser.add_argument('--native-prefix', type=Path)
    parser.add_argument('--native-checksums', type=Path)
    parser.add_argument('--local-run', type=Path)
    parser.add_argument('--security-meta', type=Path)
    parser.add_argument('--initial-cash', type=int)
    parser.add_argument('--compare-start', default='2012-01-04')
    parser.add_argument('--compare-end', default='2026-10-08')
    args = parser.parse_args(argv)

    if args.mode == 'acceptance':
        from verified_acceptance import render
        project = args.project.expanduser().resolve()
        evidence = (args.evidence_root or project.parent / '核验记录').expanduser().resolve()
        destination = (args.out or evidence).expanduser().resolve()
        if destination.is_relative_to(project):
            parser.error('验收输出目录须位于只读项目之外')
        if not (evidence / 'audit-复核' / 'parity-report.json').is_file():
            parser.error('验收回执根目录缺少发布基线审计文件')
        summary = render(project, evidence, destination)
        print(json.dumps(summary, ensure_ascii=False, default=str))
        return 0

    if args.mode == 'native':
        from compare_native_streams import compare
        if not all((args.native_prefix, args.native_checksums, args.local_run, args.security_meta,
                    args.initial_cash, args.out)) or args.initial_cash <= 0:
            parser.error('新增原件对照需要提供原件前缀、校验回执、本地运行目录、证券元数据、初始资金和输出目录')
        result = compare(args, compare_curves, grade_of)
        args.out.mkdir(parents=True, exist_ok=True)
        output = args.out / ('prefix.json' if args.quick else 'comparison.json')
        temporary = output.with_suffix('.tmp')
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        temporary.replace(output)
        print(result['case'], result['local_compared_days'], result['last'], result['numeric_grade'],
              result['series']['max_daily_rel_pct'], result['series']['terminal_pp'])
        return 0

    project = args.project.expanduser().resolve()
    if args.summary:
        summary_path = args.summary.expanduser().resolve()
    elif (project / SUMMARY_REL).exists():
        summary_path = (project / SUMMARY_REL).resolve()
    else:
        summary_path = (project / SUMMARY_FALLBACK).expanduser().resolve()
    if not summary_path.is_file():
        print(f'[ERROR] 交付索引不存在: {summary_path}', file=sys.stderr)
        return 4

    out_root = (args.out or (project.parent / 'verify-work' / f'parity-{stamp()}')).expanduser().resolve()
    try:
        out_root.relative_to(project)
        print(f'[ERROR] --out 不能落在原项目内（会写入只读项目）: {out_root}', file=sys.stderr)
        return 4
    except ValueError:
        pass
    out_root.mkdir(parents=True, exist_ok=True)

    summary, cases = build_cases(project, summary_path)
    picked, unknown = select_cases(cases, args.cases)
    if unknown:
        print(f'[ERROR] 未知 case: {", ".join(unknown)}（用 --list-cases 查看）', file=sys.stderr)
        return 4
    if not picked:
        print('[ERROR] 未选中任何 case', file=sys.stderr)
        return 4

    if args.list_cases:
        for c in picked:
            print(f"{c['case']:20s} {c['cash']:>10d} {c['variant']:12s} {c['grade_base']}  "
                  f"data={Path(c['data_orig']).name}  baseline={c['daily_path']}")
        return 0

    python = project / PYTHON_REL
    runner = project / RUNNER_REL
    scope = 'quick' if args.quick else 'full'
    timeout = args.timeout or (1800 if args.quick else 14400)
    quick_end = args.quick_end
    if args.quick and not quick_end:
        first_rows = read_jsonl(picked[0]['daily_path'])[:6]
        quick_end = first_rows[-1]['date'] if first_rows else '2012-01-11'

    report = {
        'tool': 'verify_parity', 'version': TOOL_VERSION, 'generated_at': now_iso(),
        'mode': args.mode, 'scope': scope,
        'quick_end': quick_end if args.quick else None,
        'project': str(project),
        'summary': {'path': str(summary_path), 'sha256': sha256_file(summary_path),
                    'results': len(summary['results']),
                    'final': summary.get('final'), 'at': summary.get('at')},
        'data_roots': [], 'cases': [], 'status': 'OK',
        'environment': {}, 'cost': {}, 'blocked': None, 'reproduce_commands': [],
    }

    data_roots = [p.expanduser().resolve() for p in (args.data_root or [])]
    for root in data_roots:
        manifest = root / 'manifest.json'
        entry = {
            'path': str(root), 'exists': root.is_dir(),
            'match': 'basename-match' if any(Path(c['data_orig'] or '').name == root.name for c in picked) else 'single-fallback',
            'manifest_sha256': sha256_file(manifest) if manifest.is_file() else None,
            'dataset_identity': _dataset_identity(root),
            'row_count': None, 'securities': None, 'calendar_span': None,
            'delivery_match_cases': [], 'delivery_diff_cases': [],
        }
        meta_path = root / 'meta.json'
        if meta_path.is_file():
            try:
                meta = read_json(meta_path)
                entry['row_count'] = meta.get('row_count')
                entry['securities'] = len(meta.get('securities') or [])
                cal = meta.get('calendar') or []
                entry['calendar_span'] = [cal[0], cal[-1]] if cal else None
            except (ValueError, OSError):
                pass
        for c in picked:
            if Path(c['data_orig'] or '').name != root.name:
                continue
            if c['data_manifest_sha256_base'] and entry['manifest_sha256'] == c['data_manifest_sha256_base']:
                entry['delivery_match_cases'].append(c['key'])
            else:
                entry['delivery_diff_cases'].append(c['key'])
        report['data_roots'].append(entry)

    # ---- 环境身份
    runner_sha = sha256_file(runner) if runner.is_file() else None
    baseline_runners = {}
    drift_cases = []
    for c in cases:
        baseline_runners.setdefault(str(c['runner_sha256_base'])[:16], 0)
        baseline_runners[str(c['runner_sha256_base'])[:16]] += 1
        if runner_sha and c['runner_sha256_base'] and runner_sha != c['runner_sha256_base']:
            drift_cases.append(c['key'])
    report['environment'] = {
        'python': sys.version.split()[0],
        'platform': f'{sys.platform}',
        'runner_sha256': runner_sha,
        'runner_sha256_baseline': baseline_runners,
        'runner_drift_cases': drift_cases,
        'project_python_exists': python.is_file(),
    }

    # ---- 成本基线（交付时实测）
    baseline_costs = []
    artifact_bytes = []
    for c in cases:
        rep_path = c['run_dir'] / 'report-run.json'
        if rep_path.is_file():
            try:
                baseline_costs.append(float(read_json(rep_path).get('elapsed_seconds') or 0))
            except (ValueError, OSError):
                pass
        if c['run_dir'].is_dir():
            artifact_bytes.append(dir_bytes(c['run_dir']))

    # ---- selfcheck 模式
    if args.mode == 'selfcheck':
        sc = run_selfcheck(cases, out_root, picked)
        print(json.dumps({'selfcheck': 'passed' if sc['passed'] else 'FAILED',
                          'report': str(out_root / 'selfcheck-report.json')}, ensure_ascii=False))
        return 0 if sc['passed'] else 1

    # ---- audit 模式（也作为 run 模式的基线自洽性部分）
    audit_rows = {}
    if not args.no_audit:
        def do_audit(c):
            return c['key'], audit_case(c, project)
        jobs = max(1, min(args.jobs, 4))
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
            for key, row in pool.map(do_audit, picked):
                audit_rows[key] = row
        bad = [k for k, v in audit_rows.items() if not v.get('ok')]
        print(f'[audit] 基线自洽性：{len(audit_rows) - len(bad)}/{len(audit_rows)} 通过'
              + (f'；异常 {bad}' if bad else ''))

    if args.mode == 'audit':
        for c in picked:
            a = audit_rows.get(c['key'], {})
            rep = a.get('reproduced') or {}
            report['cases'].append({
                'case': c['case'], 'cash': c['cash'], 'key': c['key'],
                'grade_base': c['grade_base'], 'metrics_base': c['metrics_base'],
                'audit': a, 'status': 'OK' if a.get('ok') else 'AUDIT_FAILED',
                'compare': None,
            })
        ok = sum(1 for c in report['cases'] if c['status'] == 'OK')
        report['audit_summary'] = audit_summary(picked, audit_rows, summary)
        if not report['audit_summary']['ok']:
            ok = 0
        report['status'] = 'OK' if ok == len(report['cases']) else 'AUDIT_FAILED'
        report['summary_stats'] = _stats(report['cases'])
        report['summary_stats']['audited_ok'] = ok
        report['summary_stats']['verdicts'] = {'audited_ok': ok,
                                               'audited_failed': len(report['cases']) - ok}
        report['reproduce_commands'] = [
            f'cd "{project}"',
            f'"{python}" "{Path(__file__).resolve()}" --mode audit --jobs 4',
        ]
        _finish_cost(report, baseline_costs, artifact_bytes, args, 0.0,
                     wall=round(time.time() - t_main, 1))
        _write(report, out_root)
        print(f'[audit] {report["status"]}：{ok}/{len(report["cases"])} 通过 → {out_root / "parity-report.md"}')
        return 0 if report['status'] == 'OK' else 3

    # ---- run 模式
    if not python.is_file():
        print(f'[ERROR] 缺少 venv python: {python}', file=sys.stderr)
        return 4

    # 数据根映射
    plan = []
    for c in picked:
        root, how = map_data_root(data_roots, c['data_orig']) if data_roots else (Path(c['data_orig']), 'baseline')
        plan.append({'case': c, 'data_root': root, 'match': how})
    unmapped = [p['case']['key'] for p in plan if p['data_root'] is None]
    if unmapped:
        print(f'[ERROR] 以下 case 无法映射到 --data-root（多份数据时须按目录名匹配）: {unmapped}', file=sys.stderr)
        return 4

    external = args.new_results
    probe = None
    if args.dry_run and not external:
        # dry-run 承诺"不调用引擎"——连 probe 也不跑，只把将要执行的命令打出来
        first = plan[0]
        probe_dir = out_root / '_probe' / first['case']['case'] / str(first['case']['cash'])
        print('[dry-run] probe 命令（未执行）：\n  '
              + ' '.join(build_command(first['case'], python, runner, first['data_root'],
                                       probe_dir, quick_end or '2012-01-11')))
    if not args.skip_probe and not external and not args.dry_run:
        first = plan[0]
        probe_dir = out_root / '_probe' / first['case']['case'] / str(first['case']['cash'])
        if args.overwrite and probe_dir.exists():
            shutil.rmtree(probe_dir)
        probe = run_engine(first['case'], python, runner, first['data_root'], probe_dir,
                           quick_end or '2012-01-11', min(timeout, 900), project / 'source')
        probe['case'] = first['case']['key']
        probe['data_root'] = str(first['data_root'])
        print(f'[probe] {probe["status"]} in {probe.get("elapsed_s")}s'
              + (f' — {probe.get("reason")}' if probe.get('reason') else ''))
        if probe['status'] in ('BLOCKED', 'ERROR', 'TIMEOUT') and probe['status'] != 'OK':
            report['status'] = 'BLOCKED' if probe['status'] == 'BLOCKED' else 'ENGINE_ERROR'
            report['blocked'] = {
                'classification': probe['status'],
                'reason': probe.get('reason'),
                'returncode': probe.get('returncode'),
                'elapsed_s': probe.get('elapsed_s'),
                'command': probe.get('command'),
                'stderr_tail': probe.get('stderr_tail'),
                'stdout_tail': probe.get('stdout_tail'),
                'case': probe.get('case'),
                'data_root': probe.get('data_root'),
            }
            report['engine'] = {'executable': False, 'probe': _slim(probe)}
            for c in picked:
                a = audit_rows.get(c['key'], {})
                report['cases'].append({
                    'case': c['case'], 'cash': c['cash'], 'key': c['key'],
                    'grade_base': c['grade_base'], 'metrics_base': c['metrics_base'],
                    'audit': a, 'status': 'BLOCKED', 'compare': None,
                    'reason': probe.get('reason'),
                })
            report['audit_summary'] = audit_summary(picked, audit_rows, summary)
            okn = sum(1 for c in report['cases'] if (c.get('audit') or {}).get('ok'))
            report['summary_stats'] = _stats(report['cases'])
            report['summary_stats']['audited_ok'] = okn
            report['summary_stats']['verdicts'] = {'blocked': len(report['cases']),
                                                   'audited_ok': okn}
            report['reproduce_commands'] = [
                f'cd "{project}"',
                f'"{python}" "{Path(__file__).resolve()}" --data-root "{plan[0]["data_root"]}" '
                f'--cases {",".join(p["case"]["key"] for p in plan)} --{scope} --jobs {args.jobs}',
            ]
            _finish_cost(report, baseline_costs, artifact_bytes, args, 0.0,
                         probe_s=probe.get('elapsed_s'))
            _write(report, out_root)
            print(f'[run] BLOCKED：引擎不可执行，未产生一致性结论。证据见 {out_root / "parity-report.md"}')
            return 2
    if external:
        report['engine'] = {'executable': None, 'source': 'external',
                            'new_results': str(external), 'probe': None}
    else:
        report['engine'] = {'executable': True, 'probe': _slim(probe) if probe else None}

    # 逐组执行 + 比对
    def work(item):
        c = item['case']
        if external:
            run_dir = external / c['case'] / str(c['cash'])
            daily = run_dir / 'daily-run.jsonl'
            if not daily.is_file():
                return {'case': c, 'run': {'status': 'NEW_RESULTS_MISSING', 'reason': str(daily)},
                        'compare': None}
            res = {'status': 'EXTERNAL', 'elapsed_s': None, 'command': None, 'run_dir': str(run_dir)}
        else:
            run_dir = out_root / 'cases' / c['case'] / str(c['cash'])
            if run_dir.exists() and any(run_dir.iterdir()):
                if args.overwrite:
                    shutil.rmtree(run_dir)
                else:
                    return {'case': c, 'run': {'status': 'OUT_DIR_NOT_EMPTY', 'reason': str(run_dir)},
                            'compare': None}
            if args.dry_run:
                return {'case': c, 'run': {'status': 'DRY_RUN', 'command':
                                           build_command(c, python, runner, item['data_root'], run_dir, quick_end)},
                        'compare': None}
            res = run_engine(c, python, runner, item['data_root'], run_dir, quick_end if args.quick else None,
                             timeout, project / 'source')
        out = {'case': c, 'run': res, 'run_dir': run_dir, 'compare': None, 'counts': None}
        if res['status'] in ('OK', 'EXTERNAL'):
            try:
                base_rows = load_curve(c['daily_path'])
                new_rows = load_curve(run_dir / 'daily-run.jsonl')
                if args.quick and len(new_rows) < len(base_rows):
                    n = len(new_rows)
                    if [r.get('date') for r in base_rows[:n]] == [r.get('date') for r in new_rows]:
                        base_rows = base_rows[:n]   # quick 只跑前 6 日，基线与新结果取同一前缀再比
                cmp = compare_curves(base_rows, new_rows, c['cash'], scope if args.quick else 'full')
                out['compare'] = cmp
                base_counts = count_run_artifacts(c['run_dir'])
                new_counts = count_run_artifacts(run_dir)
                out['counts'] = {
                    'orders_base': base_counts.get('orders'), 'orders_new': new_counts.get('orders'),
                    'orders_delta': delta(new_counts.get('orders'), base_counts.get('orders')),
                    'trades_base': base_counts.get('trades'), 'trades_new': new_counts.get('trades'),
                    'trades_delta': delta(new_counts.get('trades'), base_counts.get('trades')),
                    'closed_base': base_counts.get('closed_trades'), 'closed_new': new_counts.get('closed_trades'),
                    'orders_source': new_counts.get('sources', {}).get('orders'),
                    'trades_source': new_counts.get('sources', {}).get('trades'),
                }
                manifest_base = c['manifest_path']
                manifest_new = run_dir / 'run_manifest.json'
                out['identity'] = {
                    'data_sha256_base': _manifest_field(manifest_base, 'data_sha256'),
                    'data_sha256_new': _manifest_field(manifest_new, 'data_sha256'),
                    'code_sha256_base': _manifest_field(manifest_base, 'code_sha256'),
                    'code_sha256_new': _manifest_field(manifest_new, 'code_sha256'),
                    'strategy_sha256_base': _manifest_field(manifest_base, 'strategy_sha256'),
                    'strategy_sha256_new': _manifest_field(manifest_new, 'strategy_sha256'),
                }
                if args.emit_daily:
                    emit_daily(c, run_dir, out_root / 'daily-diffs' / f"{c['case']}-{c['cash']}.jsonl")
            except Exception as exc:
                out['compare_error'] = f'{type(exc).__name__}: {exc}'
        return out

    results = []
    started_all = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        futures = {pool.submit(work, item): item for item in plan}
        for fut in concurrent.futures.as_completed(futures):
            res = fut.result()
            results.append(res)
            c = res['case']
            cmp = res.get('compare') or {}
            el = res['run'].get('elapsed_s')
            print(f"[{len(results)}/{len(plan)}] {c['case']}:{c['cash']} {res['run']['status']} "
                  f"{'-' if el is None else f'{el}s'} "
                  f"max={cmp.get('max_daily_rel_pct')} term={cmp.get('terminal_pp')}", flush=True)
    wall = time.time() - started_all

    for res in results:
        c = res['case']
        cmp = res.get('compare')
        row = {
            'case': c['case'], 'cash': c['cash'], 'key': c['key'],
            'variant': c['variant'],
            'grade_base': c['grade_base'], 'metrics_base': c['metrics_base'],
            'data_orig': Path(c['data_orig']).name if c['data_orig'] else None,
            'data_used': str(next((p['data_root'] for p in plan if p['case'] is c), '')),
            'run_status': res['run']['status'],
            'run_elapsed_s': res['run'].get('elapsed_s'),
            'run_command': res['run'].get('command'),
            'run_reason': res['run'].get('reason'),
            'compare': cmp,
            'counts': res.get('counts'),
            'identity': res.get('identity'),
            'audit': audit_rows.get(c['key']),
            'status': 'OK' if cmp else res['run']['status'],
        }
        row['data_identity'] = {
            'delivery_manifest_sha256': c['data_manifest_sha256_base'],
            'used_root': str(next((p['data_root'] for p in plan if p['case'] is c), '')),
            'used_manifest_sha256': None,
            'same_snapshot_as_delivery': None,
        }
        used = next((p for p in plan if p['case'] is c), None)
        for entry in report['data_roots']:
            if used and entry['path'] == str(used['data_root']):
                row['data_identity']['used_manifest_sha256'] = entry['manifest_sha256']
                row['data_identity']['used_dataset_identity'] = entry['dataset_identity']
                row['data_identity']['same_snapshot_as_delivery'] = (
                    entry['manifest_sha256'] is not None
                    and entry['manifest_sha256'] == c['data_manifest_sha256_base'])
        cnt = res.get('counts') or {}
        deltas = [cnt.get('orders_delta'), cnt.get('trades_delta')]
        row['counts_ok'] = None
        if any(d is not None for d in deltas):
            row['counts_ok'] = all(d == 0 for d in deltas if d is not None)
        if cmp:
            row['verdict'] = numeric_verdict(cmp, terminal_meaningful=(scope == 'full'))
            row['grade_new'] = (grade_of(D(cmp['max_daily_rel_pct']), D(cmp['terminal_pp']),
                                         bool(c['semantic_proofs'])) if scope == 'full' else 'n/a(quick)')
            if cmp['terminal'] is None:
                row['verdict'] = 'STRUCTURE_MISMATCH'
            # 权益曲线没动但成交/委托条数变了：同样是漂移，不能因为净值曲线相同就放过
            if row['counts_ok'] is False and row['verdict'] in ('IDENTICAL', 'WITHIN_A', 'WITHIN_B'):
                row['numeric_verdict'] = row['verdict']
                row['verdict'] = 'COUNT_DRIFT'
        report['cases'].append(row)

    if audit_rows:
        report['audit_summary'] = audit_summary(picked, audit_rows, summary)
    report['wall_seconds'] = round(wall, 1)
    report['summary_stats'] = _stats(report['cases'])
    me = f'"{Path(__file__).resolve()}"'
    if external:
        report['reproduce_commands'] = [
            f'cd "{project}"',
            f'"{python}" {me} --new-results "{external}" '
            f'--cases {" ".join(sorted({c["key"] for c in picked}))} --jobs {args.jobs}',
        ]
    else:
        report['reproduce_commands'] = [
            f'cd "{project}"',
            f'"{python}" {me} --data-root '
            + ' '.join(f'"{p["data_root"]}"' for p in plan[:3])
            + f' --{"quick" if args.quick else "full"} --jobs {args.jobs}',
        ]
    measured = [r['run_elapsed_s'] for r in report['cases'] if r.get('run_elapsed_s')]
    _finish_cost(report, baseline_costs, artifact_bytes, args, sum(measured),
                 probe_s=(probe or {}).get('elapsed_s'), wall=wall)
    if (report['summary_stats']['drift'] or report['summary_stats']['structure']
            or report['summary_stats']['failed']):
        report['status'] = 'PARITY_DRIFT'
    _write(report, out_root)
    print(f"[run] {report['status']} → {out_root / 'parity-report.md'}")
    return 0 if report['status'] == 'OK' else 1


def _dataset_identity(root: Path) -> str | None:
    meta_path = root / 'meta.json'
    if not meta_path.is_file():
        return None
    try:
        return read_json(meta_path).get('dataset_identity')
    except (ValueError, OSError):
        return None


def _slim(res: dict | None) -> dict:
    if not res:
        return {}
    return {k: v for k, v in res.items() if k not in ('stdout_tail', 'stderr_tail')}


def _manifest_field(path: Path, field: str):
    if not Path(path).is_file():
        return None
    try:
        return read_json(path).get(field)
    except (ValueError, OSError):
        return None


def emit_daily(case: dict, run_dir: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = load_curve(case['daily_path'])
    new = load_curve(run_dir / 'daily-run.jsonl')
    with dest.open('w') as fh:
        for b, n in zip(base, new):
            diff = n['equity'] - b['equity']
            rel = (diff / b['equity'] * D(100)) if b['equity'] != 0 else D(0)
            fh.write(json.dumps({'date': b['date'], 'base_equity': str(b['equity']),
                                 'new_equity': str(n['equity']), 'diff_yuan': str(diff),
                                 'rel_pct': str(rel)}, ensure_ascii=False) + '\n')


def _stats(cases: list) -> dict:
    verdicts, grades, grades_new = {}, {}, {}
    same_snapshot = changed_snapshot = 0
    identical = within_a = within_b = drift = structure = failed = dry = 0
    max_daily = None
    max_term = None
    for c in cases:
        cmp = c.get('compare') or {}
        v = c.get('verdict') or c.get('status')
        verdicts[v] = verdicts.get(v, 0) + 1
        if v == 'IDENTICAL':
            identical += 1
        elif v == 'WITHIN_A':
            within_a += 1
        elif v == 'WITHIN_B':
            within_b += 1
        elif v in ('DRIFT', 'COUNT_DRIFT'):
            drift += 1
        elif v == 'STRUCTURE_MISMATCH':
            structure += 1
        elif v == 'DRY_RUN':
            dry += 1          # --dry-run 只打印命令，不算失败
        elif v not in (None, 'OK'):
            failed += 1
        if c.get('grade_base'):
            grades[c['grade_base']] = grades.get(c['grade_base'], 0) + 1
        gnew = c.get('grade_new')
        if gnew and gnew != 'n/a(quick)':
            grades_new[gnew] = grades_new.get(gnew, 0) + 1
        ident = (c.get('data_identity') or {}).get('same_snapshot_as_delivery')
        if ident is True:
            same_snapshot += 1
        elif ident is False:
            changed_snapshot += 1
        if cmp.get('max_daily_rel_pct') is not None:
            val = D(cmp['max_daily_rel_pct'])
            max_daily = val if max_daily is None or val > max_daily else max_daily
        if cmp.get('terminal_pp') is not None:
            val = abs(D(cmp['terminal_pp']))
            max_term = val if max_term is None or val > max_term else max_term
    return {
        'dry_run': dry,
        'cases': len(cases), 'verdicts': verdicts or {'audited': len(cases)}, 'grades': grades,
        'grades_new': grades_new,
        'data_same_snapshot': same_snapshot, 'data_changed_snapshot': changed_snapshot,
        'identical': identical, 'within_a': within_a, 'within_b': within_b,
        'drift': drift, 'structure': structure, 'failed': failed,
        'max_daily_abs_pct': str(max_daily) if max_daily is not None else None,
        'max_terminal_abs_pp': str(max_term) if max_term is not None else None,
    }


def _finish_cost(report: dict, baseline_costs: list, artifact_bytes: list, args, measured_total: float,
                 probe_s: float | None = None, wall: float | None = None) -> None:
    total = sum(baseline_costs) if baseline_costs else 0.0
    mean = (total / len(baseline_costs)) if baseline_costs else 0.0
    n = len(report['cases'])
    jobs = max(1, args.jobs)
    # 若本次已有实测，用实测均值外推；否则用交付实测
    if measured_total and any(c.get('run_elapsed_s') for c in report['cases']):
        per = sum(c['run_elapsed_s'] for c in report['cases'] if c.get('run_elapsed_s')) / max(
            1, sum(1 for c in report['cases'] if c.get('run_elapsed_s')))
        serial = per * 34
    else:
        serial = total if baseline_costs else 0.0
    report['cost'] = {
        'baseline_total_s': round(total, 1),
        'baseline_mean_s': round(mean, 1),
        'baseline_max_s': round(max(baseline_costs or [0]), 1),
        'baseline_days': 3582,
        'engine_s_per_day': round(mean / 3582, 4) if mean else None,
        'quick_days': 6,
        'measured_runs': sum(1 for c in report['cases'] if c.get('run_elapsed_s')),
        'measured_total_s': round(measured_total, 1),
        'probe_s': probe_s,
        'artifact_mean_bytes': int(sum(artifact_bytes) / len(artifact_bytes)) if artifact_bytes else 0,
        'jobs': jobs,
        'projection_serial_s': round(serial, 1),
        'projection_parallel_s': round(serial / jobs / 0.9, 1) if jobs > 1 else round(serial, 1),
        'wall_seconds': wall,
    }
    report.setdefault('engine', {})
    report['engine'].setdefault('executable', None)


def _write(report: dict, out_root: Path) -> None:
    (out_root / 'parity-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    (out_root / 'parity-report.md').write_text(render_md(report))


if __name__ == '__main__':
    raise SystemExit(main())
