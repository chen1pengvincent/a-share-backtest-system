"""Run a delivered comparison recipe through the installed formal entry."""
from pathlib import Path
from datetime import datetime
import argparse
import hashlib
import json
import subprocess
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def main():
    recipes = json.loads((HERE / '运行设置.json').read_text())['cases']
    parser = argparse.ArgumentParser(description='按报告的股票池、费用和下单设置运行示例策略。')
    parser.add_argument('--case', choices=[r['case'] for r in recipes])
    parser.add_argument('--cash', type=int, help='初始资金；省略时使用该策略的第一档。')
    parser.add_argument('--quick', action='store_true', help='只运行最初6个交易日，验证入口；不作全区间精度结论。')
    parser.add_argument('--out', type=Path, help='新的空结果目录。省略时自动保存到workspace。')
    args = parser.parse_args()
    if args.case is None:
        for r in recipes:
            print(r['case'], r['name'], '资金:', '/'.join(str(c) for c in r['cash_cases']))
        print('\n使用 --case 策略编号 运行；加 --quick 可先做6日功能检查。')
        return 0
    recipe = next(r for r in recipes if r['case'] == args.case)
    cash = args.cash if args.cash is not None else recipe['cash_cases'][0]
    if cash not in recipe['cash_cases']:
        parser.error('复现报告须使用该策略已登记的资金档。其他资金可在工作台创建新实验。')
    definition = HERE / recipe['definition']
    if hashlib.sha256(definition.read_bytes()).hexdigest() != recipe['sha256']:
        raise ValueError('示例公式已改变。请在工作台作为新策略运行，或恢复原样示例。')
    output = args.out.resolve() if args.out is not None else ROOT / 'workspace' / ('comparison-' + args.case + '-' +
        datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
    command = [str(ROOT / 'source/.venv/bin/python'), str(ROOT / 'source/scripts/run_verified_backtest.py'),
        '--data', str(ROOT / recipe['data_path']),
        '--strategy', str(definition),
        '--start', recipe['start'], '--end', '2012-01-11' if args.quick else recipe['end'],
        '--cash', str(cash), '--out', str(output), '--tag', 'run', '--jq-parity',
        '--quantity-mode', 'jq_100']
    options = recipe['execution_options']
    if options['rebalance_at_open']:
        command.append('--rebalance-at-open')
    if options['history_calendar_window'] is not None:
        command.extend(['--history-calendar-window', str(options['history_calendar_window'])])
    print('策略：' + recipe['name'], flush=True)
    print('结果目录：' + str(output), flush=True)
    print('范围：' + ('最初6个交易日，功能检查' if args.quick else '报告完整区间'), flush=True)
    return subprocess.run(command, cwd=ROOT / 'source').returncode


if __name__ == '__main__':
    raise SystemExit(main())
