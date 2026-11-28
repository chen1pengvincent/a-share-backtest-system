"""Build/replay a historical scope version under existing measured disk limits."""
import argparse
import json
from pathlib import Path
from lqw.historical_data import build_version, build_request, reuse_version
from scripts import delivery_resources as resources


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--latest',type=Path,required=True)
    parser.add_argument('--stage-name',required=True)
    parser.add_argument('--update',type=Path,action='append',default=[])
    args=parser.parse_args()
    output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
    latest=json.loads(args.latest.read_bytes())
    if (output/'manifest.json').exists():
        value=reuse_version(output,build_request(args.evidence,end=latest['latest_closed_day'],latest_evidence=latest,updates=args.update))
        print(json.dumps({'version_id':value['id'],'reused_existing_version':True}));return
    if not args.stage_name.replace('-','').isalnum():parser.error('stage-name invalid')
    budget=1024**3
    stage,plan=resources.reserve('phase1_historical_data_version',[output],budget,2*budget,
        {'normalised_and_results':budget,'temporary':budget,'backup':0},
        {'purpose':'Replay primary originals, retain every identity, derive an immutable qualification index','maximum_database_bytes':budget},
        resources.EVIDENCE/f'{args.stage_name}-storage-preflight.json',
        registration_path=resources.EVIDENCE/'resource-storage-registration-v3.json')
    try:
        value=build_version(args.evidence,output,end=latest['latest_closed_day'],latest_evidence=latest,updates=args.update,
            progress=lambda p:print(json.dumps(p),flush=True),cancelled=lambda:(output/'CANCEL').exists())
    except BaseException as exc:
        resources.finish(stage,plan,{'status':'failed','error':type(exc).__name__,
            'message':str(exc),'partial_files_preserved':True},resources.EVIDENCE/f'{args.stage_name}-storage-completion.json')
        raise
    resources.finish(stage,plan,{'status':'completed','version_id':value['id'],'database':value['database']},
        resources.EVIDENCE/f'{args.stage_name}-storage-completion.json')
    print(json.dumps({'version_id':value['id'],'database':value['database'],'replay':value['metadata']['replay']}))


if __name__=='__main__':main()
