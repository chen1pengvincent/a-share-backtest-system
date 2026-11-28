import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import httpx

from lqw.security import Keychain
from lqw.tickflow_provider import TickFlowClient, daily_rows, midnight_ms


class TickFlowContracts(unittest.TestCase):
    def bars(self):
        return {"timestamp": [midnight_ms("2018-05-02")], "open": [11.33], "high": [11.33],
                "low": [10.97], "close": [10.98], "volume": [42100000], "amount": [462258000]}

    def test_public_prices_are_explicitly_raw_and_time_bounded(self):
        def serve(request):
            self.assertEqual(request.url.host, "free-api.tickflow.org")
            self.assertNotIn("x-api-key", request.headers)
            self.assertEqual(request.url.params["adjust"], "none")
            return httpx.Response(200, json={"data": self.bars()})
        with TickFlowClient(transport=httpx.MockTransport(serve), min_interval=0) as client:
            r = client.daily("600000.SH", "2018-05-02", "2018-05-04", count=10)
        result = daily_rows(r)
        self.assertEqual(result["rows"][0]["date"], "2018-05-02")
        self.assertEqual(result["rows"][0]["open"], 11.33)
        self.assertFalse(result["coverage_verified"])
        self.assertEqual(result["rows"][0]["volume_unit"], "provider_unspecified")

    def test_key_only_enters_auth_header_and_no_implicit_retry(self):
        key = "synthetic-key-for-offline-test"
        calls = []
        def serve(request):
            calls.append(request)
            self.assertEqual(request.url.host, "api.tickflow.org")
            self.assertEqual(request.headers["x-api-key"], key)
            self.assertNotIn(key, str(request.url))
            return httpx.Response(429, json={"code": "RATE_LIMIT", "message": "retry later"})
        with TickFlowClient(key, transport=httpx.MockTransport(serve)) as client:
            result = client.request("/v1/instruments", {"symbols": "600000.SH"})
            self.assertNotIn(key, repr(client))
        self.assertEqual(result["status"], "rate_limited")
        self.assertEqual(len(calls), 1)
        self.assertNotIn(key, json.dumps(result))

    def test_reflected_secret_is_never_written_even_with_json_escapes(self):
        key = "synthetic-secret"
        escaped = ''.join('\\u%04x' % ord(c) for c in key)
        body = ('{"data":{"echo":"' + escaped + '"}}').encode()
        with tempfile.TemporaryDirectory() as folder:
            with TickFlowClient(key, transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body))) as client:
                result = client.request("/v1/instruments", {"symbols": "600000.SH"}, output_dir=folder)
            self.assertEqual(result["diagnostic"], "CREDENTIAL_REFLECTION")
            self.assertEqual(list(Path(folder).iterdir()), [])
            self.assertNotIn(key, json.dumps(result))

    def test_receipt_preserves_original_body_and_missing_days(self):
        with tempfile.TemporaryDirectory() as folder:
            with TickFlowClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"data": self.bars()}))) as client:
                result = client.daily("600000.SH", "2018-05-02", "2018-05-04", count=1, output_dir=folder)
            self.assertEqual(json.loads(Path(result["body_file"]).read_text())["data"], self.bars())
            normalized = daily_rows(result)
            self.assertTrue(normalized["at_limit"])
            self.assertEqual(len(normalized["rows"]), 1)

    def test_adjusted_or_bad_columns_cannot_be_used_as_raw_bars(self):
        with TickFlowClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"data": self.bars()}))) as client:
            r = client.daily("600000.SH", "2018-05-02", "2018-05-04")
        altered = json.loads(json.dumps(r))
        altered["params"]["adjust"] = "forward"
        with self.assertRaises(ValueError): daily_rows(altered)
        for field, values in [("open", []), ("close", [float('nan')]), ("timestamp", [midnight_ms("2017-05-02")])]:
            altered = json.loads(json.dumps(r))
            altered["data"][field] = values
            with self.assertRaises(ValueError): daily_rows(altered)

    def test_permission_error_is_not_empty_success(self):
        with TickFlowClient(transport=httpx.MockTransport(lambda _: httpx.Response(403, json={"code": "FREE_TIER_RESTRICTED", "message": "upgrade"}))) as client:
            r = client.request("/v1/financials/shares", {"symbols": "600000.SH"})
        self.assertFalse(r["accepted"])
        self.assertEqual(r["status"], "permission_denied")
        self.assertIsNone(r["data"])

    def test_provider_credential_namespaces_are_separate(self):
        class Store:
            def meta(self, key, default=None):
                return {"credential_tushare": "ts-ref", "credential_tickflow": "tf-ref"}.get(key, default)
        with patch("lqw.security.platform.system", return_value="Darwin"), patch(
                "lqw.security.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"test-only-secret", b"")) as run:
            ts, tf = Keychain(Store()), Keychain(Store(), provider="tickflow")
            self.assertEqual(ts.current_account(), "ts-ref")
            self.assertEqual(tf.current_account(), "tf-ref")
            tf.get()
            args = run.call_args.args[0]
            self.assertIn("local-quant-workbench.tickflow", args)
            self.assertIn("tf-ref", args)
            self.assertNotIn("test-only-secret", str(args))


if __name__ == "__main__":
    unittest.main()
