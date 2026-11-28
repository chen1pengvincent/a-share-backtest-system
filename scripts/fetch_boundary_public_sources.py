"""Preserve a fixed set of public exchange notices; no paid API or credentials."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import httpx

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE / 'evidence/round2/boundary-public-sources'
SOURCES = [
    {'id': 'sse-haitong-delisting', 'url': 'https://www.sse.com.cn/disclosure/announcement/listing/stock/c/c_20250226_10773005.shtml', 'published_date': '2025-02-26', 'extension': 'html', 'purpose': '600837.SH absorbed-merger delisting, effective 2025-03-04'},
    {'id': 'szse-zuojiang-delisting', 'url': 'https://disc.static.szse.cn/disc/disk03/finalpage/2024-07-26/26e7b39c-144e-4a82-875e-bc125b0b43ea.PDF', 'published_date': None, 'url_path_date': '2024-07-26', 'document_signed_date': '2024-07-29', 'publication_date_verified': False, 'extension': 'pdf', 'purpose': '300799.SZ last trading day 2024-07-26 and delisting 2024-07-29; path date differs from document date'},
    {'id': 'bse-code-switch-notice', 'url': 'https://www.bse.cn/important_news/200026735.html', 'published_date': '2025-09-12', 'extension': 'html', 'purpose': 'BSE existing-security code switch effective 2025-10-09'},
    {'id': 'bse-code-mapping', 'url': 'https://www.bse.cn/service/code_mapping.html', 'published_date': None, 'extension': 'html', 'purpose': 'Public code mapping and original listing-date semantics; current page, not historical vintage'},
    {'id': 'sse-merger-later-summary', 'url': 'https://static.sse.com.cn/disclosure/bond/announcement/company/c/new/2025-03-21/143301_20250321_700E.pdf', 'published_date': '2025-03-21', 'extension': 'pdf', 'purpose': 'Later summary of 600837 to 601211 conversion registration/delivery; not earliest known-at proof'},
    {'id': 'szse-zuojiang-entry-notice', 'url': 'https://disc.static.szse.cn/download/disc/disk03/finalpage/2024-06-28/c854a775-8bad-42c0-909a-f426a1a075cd.PDF', 'published_date': None, 'url_path_date': '2024-06-28', 'document_signed_date': '2024-06-28', 'publication_date_verified': False, 'extension': 'pdf', 'purpose': '300799.SZ enters delisting trading 2024-07-08: first day no price limit, subsequent days 20 percent'},
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--retry-public-failures', action='store_true')
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    results = []
    with httpx.Client(verify=True, trust_env=False, follow_redirects=False, timeout=25) as client:
        for source in SOURCES:
            receipt = ROOT / (source['id'] + '.json')
            if receipt.exists():
                previous = json.loads(receipt.read_bytes())
                if not args.retry_public_failures or previous['status'] == 'downloaded_unreviewed':
                    results.append(previous)
                    continue
                archive = ROOT / (source['id'] + '-attempt-' + hashlib.sha256(receipt.read_bytes()).hexdigest()[:16] + '.json')
                if not archive.exists():
                    archive.write_bytes(receipt.read_bytes())
            result = {**source, 'retrieved_at': datetime.now(timezone.utc).isoformat(),
                      'human_reviewed': False, 'historical_known_at_proven': False}
            try:
                with client.stream('GET', source['url'], headers={'User-Agent': 'Mozilla/5.0'}) as response:
                    result['http_status'] = response.status_code
                    result['content_type'] = response.headers.get('content-type', '')
                    if response.status_code != 200:
                        result['status'] = 'http_error_or_redirect_no_body_used'
                    else:
                        chunks, size = [], 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > 10 * 1024 * 1024:
                                raise ValueError('SOURCE_SIZE_LIMIT')
                            chunks.append(chunk)
                        raw = b''.join(chunks)
                        if source['extension'] == 'pdf' and not raw.startswith(b'%PDF-'):
                            result['status'] = 'pdf_signature_invalid'
                        else:
                            path = ROOT / (source['id'] + '.' + source['extension'])
                            path.write_bytes(raw)
                            result.update(status='downloaded_unreviewed', bytes=len(raw),
                                          sha256=hashlib.sha256(raw).hexdigest(),
                                          local_path=path.relative_to(BASE).as_posix())
            except Exception as exc:
                result.update(status='public_fetch_failed', error_category=type(exc).__name__)
            receipt.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            results.append(result)
            print(json.dumps({key: result.get(key) for key in ('id', 'status', 'http_status', 'bytes')}, ensure_ascii=False), flush=True)
    (ROOT / 'index.json').write_text(json.dumps({'schema_version': 'lqw-public-boundary-sources-v1',
                                               'paid_api_requests': 0, 'sources': results}, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == '__main__':
    main()
