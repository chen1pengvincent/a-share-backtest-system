"""对用来签发本次成绩的登记原件建立按哈希寻址的本地硬链接。"""
import json,hashlib,os
from pathlib import Path
p=Path(__file__).resolve().parent;root=p.parents[1];d=json.loads((p.parent/'34组及新增实测.json').read_bytes())
dest=p/'对账原件';dest.mkdir(exist_ok=True)
srcs={}
for v in d['historical']:srcs[root/v['native_path']]=v['native_sha256']
for v in d['full_market']+d['sample300']:
    for name,info in v['native_originals'].items():srcs[p.parent/'聚宽/研究原件'/name]=info['sha256']
for f in (p/'底座').glob('*/manifest.json'):
    manifest=json.loads(f.read_bytes())
    for name in ('meta.json','bars.npz','day_index.npz','corporate.json','precision-report.json'):
        srcs[f.parent/name]=manifest['files_sha256'][name]
index={}
for src,expected in srcs.items():
    target=dest/(expected+src.suffix)
    if not target.exists():
        with src.open('rb') as fp:assert hashlib.file_digest(fp,'sha256').hexdigest()==expected
        os.link(src.resolve(),target)
    index[str(src.relative_to(root))]=target.name
(p/'对账原件索引.json').write_text(json.dumps(index,ensure_ascii=False,indent=2));print(len(srcs),len(set(index.values())))
