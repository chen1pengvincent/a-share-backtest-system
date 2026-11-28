"""Bounded public exchange downloads; no vendor API, credentials or reviews."""
from datetime import datetime, timezone
import argparse
import hashlib
import json
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / 'evidence/round2/boundary-public-sources'
PLAN = [
    ('sse-merger-january-summary', 'https://big5.sse.com.cn/site/cht/www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2025-01-20/601211_20250120_9HL9.pdf', 'pdf', '2025-01-20', 'Earlier merger report summary; conversion terms and fractional-share treatment'),
    ('sse-merger-october-plan', 'https://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2024-10-10/601211_20241010_LCXJ.pdf', 'pdf', '2024-10-10', 'Earlier merger proposal; subject to approvals and subsequent implementation'),
    ('hkex-merger-march-implementation', 'https://www.hkexnews.hk/listedco/listconews/sehk/2025/0228/2025022801555_c.pdf', 'pdf', '2025-02-28', 'Issuer A-share implementation notice on official HKEX; record date, conversion ratio and fractional-share allocation'),
    ('sse-merger-march-results', 'https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2025-03-14/601211_20250314_HTR8.pdf', 'pdf', '2025-03-14', 'A-share conversion results, registration and new-share listing'),
    ('hkex-merger-march-listing', 'https://www.hkexnews.hk/listedco/listconews/sehk/2025/0313/2025031301549_c.pdf', 'pdf', '2025-03-13', 'Issuer implementation and new-share listing report on official HKEX'),
    ('bse-code-switch-notice-recheck', 'https://www.bse.cn/important_news/200026735.html', 'html', None, 'Original BSE code-switch notice; failed fetch remains unavailable bytes, not a human-reviewed source'),
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--batch-id', default='')
    parser.add_argument('--follow-recorded-october-redirect', action='store_true')
    args = parser.parse_args()
    if args.batch_id and (not args.batch_id.replace('-', '').isalnum() or len(args.batch_id) > 30):
        raise SystemExit('Invalid batch id')
    suffix = '-' + args.batch_id if args.batch_id else ''
    plan = PLAN
    if args.follow_recorded_october_redirect:
        prior = json.loads((DEST / 'sse-merger-october-plan-network-enabled.json').read_bytes())
        target = 'https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2024-10-10/601211_20241010_LCXJ.pdf'
        assert prior['http_status'] == 301 and prior['redirect_location'] == target
        plan = [('sse-merger-october-plan-static', target, 'pdf', '2024-10-10',
                 'Follow the previously recorded official SSE redirect for the earlier proposal')]
    DEST.mkdir(parents=True, exist_ok=True)
    report_path = DEST / ('supplement-downloads' + suffix + '.json')
    if report_path.exists():
        raise SystemExit('This bounded download batch already ran; inspect its receipts instead of repeating it.')
    report = {'schema_version': 'lqw-public-boundary-supplement-v1', 'paid_api_requests': 0,
              'real_human_reviews_created': 0, 'planned_public_requests': len(plan), 'sources': []}
    def save():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    save()
    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
        for identity, url, extension, url_date, purpose in plan:
            identity += suffix
            record = {'id': identity, 'url': url, 'extension': extension, 'purpose': purpose,
                      'retrieved_at': datetime.now(timezone.utc).isoformat(), 'url_path_date': url_date,
                      'published_date': None, 'publication_date_verified': False,
                      'historical_known_at_proven': False, 'human_reviewed': False,
                      'status': 'attempt_recorded_before_request'}
            report['sources'].append(record)
            save()
            try:
                with client.stream('GET', url) as response:
                    record.update(http_status=response.status_code, content_type=response.headers.get('content-type'))
                    if response.status_code != 200:
                        record['status'] = 'http_error_or_redirect_no_body_used'
                        if response.headers.get('location'):
                            record['redirect_location'] = response.headers['location']
                    else:
                        body = bytearray()
                        for chunk in response.iter_bytes():
                            body.extend(chunk)
                            if len(body) > 20 * 1024 * 1024:
                                raise ValueError('source_size_limit')
                        if extension == 'pdf' and not body.startswith(b'%PDF-'):
                            raise ValueError('not_original_pdf_bytes')
                        if extension == 'html' and ('北交所存量上市公司代码切换上线'.encode() not in body):
                            raise ValueError('expected_notice_text_missing')
                        path = DEST / (identity + '.' + extension)
                        path.write_bytes(body)
                        record.update(status='downloaded_unreviewed', bytes=len(body),
                                      sha256=hashlib.sha256(body).hexdigest(),
                                      local_path=path.relative_to(ROOT).as_posix())
            except (httpx.HTTPError, OSError, ValueError) as exc:
                record.update(status='fetch_failed_no_source_body_used', failure_type=type(exc).__name__)
                if isinstance(exc, ValueError):
                    record['failure_reason'] = str(exc)
            save()
            (DEST / (identity + '.json')).write_text(json.dumps(record, ensure_ascii=False, indent=2))
    index_path = DEST / 'index.json'
    index = json.loads(index_path.read_bytes())
    existing = {row['id'] for row in index['sources']}
    assert not existing.intersection(row['id'] for row in report['sources'])
    index['sources'].extend(report['sources'])
    temporary = index_path.with_suffix('.json.new')
    temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2))
    temporary.replace(index_path)
    print(json.dumps([{'id': row['id'], 'status': row['status'], 'http_status': row.get('http_status'),
                       'bytes': row.get('bytes')} for row in report['sources']], ensure_ascii=False))


if __name__ == '__main__':
    main()
