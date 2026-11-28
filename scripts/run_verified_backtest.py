"""One local entry: preflight -> frozen run -> independent accounting.

Accepts the same parameters as audit/rebuild/run_backtest.py.
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'audit/rebuild'))
import run_backtest
from lqw.daily_verification import verify, file_hash
from lqw.parity_streams import export as export_parity_streams


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args = run_backtest.argument_parser().parse_args(argv)
    if args.formal or args.preflight_only or args.preflight_report:
        raise ValueError('本入口自动进行预检和正式运行，无需再传预检选项')
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if not args.resume and any(out.iterdir()):
        raise ValueError('请使用新的空结果目录，以保留既有研究记录')
    if args.resume:
        if not (out / 'checkpoint.json').is_file() or (out / 'verification.json').is_file():
            raise ValueError('请选择有保存点且尚未完成核账的运行。')
        preflight = json.loads((out / f'preflight-{args.tag}.json').read_text())
    else:
        preflight = run_backtest.main(argv + ['--preflight-only'])
    if not preflight['passed']:
        return 2
    run_backtest.main(argv + ['--formal', '--preflight-report', str(out / f'preflight-{args.tag}.json')])
    verification = verify(out, args.data or run_backtest.I.DATA)
    verification['manifest_sha256'] = file_hash(out / 'run_manifest.json')
    if verification['passed']:
        verification['economic_stream_sha256'] = export_parity_streams(out, out / '可复算输出')
    (out / 'verification.json').write_text(json.dumps(verification, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'independent_verification': verification['passed'], 'checks': len(verification['checks'])}))
    return 0 if verification['passed'] else 3


if __name__ == '__main__':
    raise SystemExit(main())
