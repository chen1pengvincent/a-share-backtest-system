"""Independent attacks on complete same-code full-text use."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import pytest
from lqw.contracts import ResearchBlocked

from scripts.v04_readiness_szse_disclosures import load_szse_disclosures

ROOT=Path(__file__).resolve().parents[1]
BASE=ROOT/'evidence/v04-readiness/szse-residual-halt-disclosures-v2'
if not BASE.is_dir():
    pytest.skip(f"精简交接包未附历史归档 {BASE.relative_to(ROOT)}", allow_module_level=True)


def modified_article_index(tmp_path, doc_id, transform):
    index=json.loads((BASE/'article-index.json').read_text())
    entry=next(item for item in index['sources'] if item['doc_id']==doc_id)
    raw=json.loads(Path(entry['body']['path']).read_text())
    transform(raw)
    body=tmp_path/'article.json';body.write_text(json.dumps(raw,ensure_ascii=False,separators=(',',':')))
    identity=hashlib.sha256(body.read_bytes()).hexdigest()
    receipt_value=json.loads(Path(entry['receipt']['path']).read_text())
    receipt_value['body_path']=str(body);receipt_value['body_sha256']=identity;receipt_value['body_bytes']=body.stat().st_size
    if 'transport' in receipt_value:receipt_value['transport']['size_download']=body.stat().st_size
    receipt=tmp_path/'receipt.json';receipt.write_text(json.dumps(receipt_value,ensure_ascii=False))
    entry['body']={'path':str(body),'sha256':identity}
    entry['receipt']={'path':str(receipt),'sha256':hashlib.sha256(receipt.read_bytes()).hexdigest()}
    output=tmp_path/'article-index.json';output.write_text(json.dumps(index,ensure_ascii=False))
    return output


def test_unsupported_html_cannot_hide_a_competing_same_code_article(tmp_path):
    # The actual date has two notices for 000863. A bad second notice must
    # invalidate the date, not disappear when its code spans inline tags.
    def change(raw):
        text=raw['data']['content']
        assert '000863' in text
        raw['data']['content']=text.replace('000863','000<span>863</span>')+'<script>unsupported</script>'
    index=modified_article_index(tmp_path,'503885',change)
    result=load_szse_disclosures(BASE/'query-index.json',index)
    assert ('000863.SZ','2012-08-03') not in result['facts']


@pytest.mark.parametrize('content',['','   ','<p>&nbsp;</p>'])
def test_empty_full_text_cannot_count_as_a_reviewed_article(tmp_path,content):
    index=modified_article_index(tmp_path,'503885',lambda raw:raw['data'].__setitem__('content',content))
    with pytest.raises(ResearchBlocked):
        load_szse_disclosures(BASE/'query-index.json',index)
