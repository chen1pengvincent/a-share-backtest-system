"""Validate a hidden Tushare token, then save it to this Mac's Keychain."""
import argparse
import getpass
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.data import TushareClient
from lqw.security import Keychain,CredentialError
from lqw.store import Store


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--workspace',type=Path,required=True);p.add_argument('--status',action='store_true')
    a=p.parse_args();chain=Keychain(Store(a.workspace))
    if a.status:
        print(json.dumps(chain.status(),ensure_ascii=False));return 0
    if not sys.stdin.isatty():
        raise SystemExit('请在本机终端运行以隐藏输入 Token；不要把密钥放入命令参数或聊天。')
    try:
        candidate=getpass.getpass('Tushare Token（隐藏输入，验证后保存到本机钥匙串）：').strip()
        if not candidate:
            return 2
        with TushareClient(candidate) as client:
            result=client.request('trade_cal',{'exchange':'SSE','start_date':'20240102','end_date':'20240102'},limit=100)
        if not result.get('accepted') or not any(v.get('cal_date')=='20240102' and v.get('is_open')==1 for v in result['rows']):
            print(json.dumps({'saved':False,'status':result['status']},ensure_ascii=False));return 3
        chain.save_verified(candidate)
        print(json.dumps({'saved':True,'provider':'tushare','storage':'macOS Keychain'},ensure_ascii=False));return 0
    except CredentialError as error:
        print(json.dumps({'saved':False,'status':error.code},ensure_ascii=False));return 4
    except (EOFError,KeyboardInterrupt):
        return 2
    except Exception as error:
        print(json.dumps({'saved':False,'status':'setup_failed','exception_type':type(error).__name__}));return 5


if __name__=='__main__':
    raise SystemExit(main())
