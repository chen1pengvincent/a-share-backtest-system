"""Create append-only source/materials archives and a locked provider-ledger snapshot.

This is a delivery tool, not a market-data or workspace mutation path.  It never
reads credentials.  Workspace data must come from the application's sanitized
export; live SQLite workspace files and session files are excluded.
"""
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
import argparse
import ast
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import tomllib
import zipfile

from lqw.build_info import build_identity
from lqw.multiyear_provider import ledger_root
from lqw.multiyear_provider import ledger, begin_storage_stage, complete_storage_stage
from lqw.migration import import_workspace, SAFE_META
from scripts.audit_delivery import (scan_member, sha, zip_sha, SHAPES, SESSION_URL,
                                   FORBIDDEN, TEXT_SUFFIXES)
from scripts import delivery_resources as resources
from scripts import validate_restored_workspace_archive as restored_validation


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence/multiyear-research-20261011"
RELEASE = ROOT / "releases/multiyear-research-20261011"
INSTALLED_APP = Path('/Applications/Local Quant Workbench.app')
SOURCE_PATTERNS = (
    "README.md", "requirements.in", "requirements.lock", "pyproject.toml",
    "*.spec", "*.command", "lqw/*.py", "scripts/*.py", "tests/*.py",
    "tests/fixtures/**/*", "docs/*.md", "templates/*.json", "web/src/**/*",
    "web/scripts/*.mjs", "web/*.json", "web/*.js", "web/*.html", "web/*.md",
    "web/dist/**/*", "evidence/build-manifest.json",
)
VOLATILE_NAMES = {".service.json", ".worker.lock", ".publish.lock", "budget.lock", ".DS_Store"}
VOLATILE_PARTS = {"__pycache__", ".pytest_cache", ".ingestion-staging", ".normalization-staging"}

NON_CREDENTIAL_EXACT_SOURCE_EXCEPTIONS = [{'path': 'evidence/multiyear-research-20261011/independent-account/rule-sources/szse-2011-rules.pdf.txt', 'sha256': '14b0a704fd405dc043c798e70e124e098403f64cdf0fb4e4753df326b70ee6b9', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/rule-sources/szse-2012-rules.pdf.txt', 'sha256': '1e40b1a55743e988b05369812fe4692f9d397cba3cea5c757a0d870d3c5158cb', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/rule-sources/szse-2013-11-rules.pdf.txt', 'sha256': '96f7b5e5fb0a161b52d7ea87810878266322266e8ffb6ba58492474f98331ba1', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/rule-sources/szse-2026-rules.pdf.txt', 'sha256': '30e2704c78797eac8a297c7daae805561f2db5dd572b3a1a0911cb0706ccb35b', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/legacy-native-regression-v7/driver-preparation.json', 'sha256': 'a2506fedddd6e38d4df74e7c40b5b7d61d77c6e7fee1ba96ff9a4cb173ccdc46', 'finding': {'kind': 'sensitive_field', 'field': '.authorization'}}, {'path': 'evidence/multiyear-research-20261011/review/public-docs/bse-920047/bse-2021-transition-notice-caixin.html', 'sha256': 'bebf0e5aa82a1f50f3daa0056a75bd7ef4d5284d84689a15ef3531e26163a979', 'finding': {'kind': 'session_url_value'}}, {'path': 'evidence/multiyear-research-20261011/async-import-tests-v1.log', 'sha256': 'd2aa3df6827d24644496b0472d79717d49e787185e0d5896ee6f71df3655a0cc', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/async-import-tests-v3.log', 'sha256': '8b2b814a3fc28407c83a0b0dcc7620c7f5e92a997c497dd9600cbf45cb136bbe', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/backend-pytest-final-v6.log', 'sha256': 'b664cd4a3a1d67daea1dd6abcd41339349d9ea3897940dfeedded6926aed0132', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/backend-pytest-final-v7.log', 'sha256': 'aacd6e125123c204fec6718cc281065bd970986414a6373cf27ddcba2738cf5a', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/backend-pytest-market-partitions-v1.log', 'sha256': '56cc43e4649db45cd408a89310993854b7ea344cfc06b63dc39258af5fa889ad', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/backend-tests-native-v8-v1.log', 'sha256': '2168b1ab5ba1bbd3115ddcc28e8b45eb88e46e41262d0e00d35ee7c9b7995900', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/build-app-v1.log', 'sha256': '1902e509e12aad5bef4f11cf2b0f7e0c19dd7fc6bd995dfc00f0745f04ae9b06', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/build-app-v2.log', 'sha256': '6839e9cd5edc0c7b8d78bd907c31be5badc117eab6eeca075f8224a24b0e59cd', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/build-app-v3.log', 'sha256': 'de5614ff9ad3fc4300b2b50c34d3242fb28a9d3e3e70153aa18df11e3a24072a', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/build-app-v4.log', 'sha256': '3ac6fcdd90edeffae465196c9676ac8263e92d9f918b6a037e5b2bc247d86e44', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/build-app-v5.log', 'sha256': '84be68fce8ec49da032d475e03a4cdd1b60935fe58241d9c4f355d76bece9461', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/frontend-build-final-v6.log', 'sha256': 'ecf9861e5aa74045d4f1b777ca730dc71815cbdff949c8b0229f16a154f494f4', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/frontend-build-native-v5.log', 'sha256': '6317525b35d4e159e4c3f247f7c10ac31fa1273922385793683c93c5a05cd4a1', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/helper-fix-regression-v1.log', 'sha256': 'e5efc8f396820e79c07b430ebe4b9c1d564d515e543b2689b067c4909f12130b', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/async-input-review-v1/reviewed-source/tests/test_app.py', 'sha256': '52abf8b2e5c75490bc05fc0a3d81d59fd10d99c16230b12946b4454ef2dee689', 'finding': {'kind': 'sensitive_field', 'field': '.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-review-v1/retest_packager.py', 'sha256': 'd6e8d9b39dea234c3855a41acebf0faaf22a53c1ab4a9e0b64bddffb1a73f4a0', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-review-v1/retest_packager_v2.py', 'sha256': 'b91e12c093ef0284577bc47fc954ae871f921d769ad7d8fd8f305d06d028470c', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-review-v1/retest_packager_v3.py', 'sha256': 'd962240dfb784a082e6d1d0560c71f637875b7f950137e753d0535ba6aeab072', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-review-v1/retest_packager_v4.py', 'sha256': '785e246738203aa15728cb722054d7ffacce669578a426c9942af58538ebb039', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming.py', 'sha256': '5ab2a9006050fb491295c967dd068d887a94b4ef0995d95238e3220b76ff1245', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming.py', 'sha256': '5ab2a9006050fb491295c967dd068d887a94b4ef0995d95238e3220b76ff1245', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_attempt_v1.py', 'sha256': 'be845ac9987fdbfa7d7b173ef91b8252c8b103ef42b26f4ae4d64b47ff56ef45', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_attempt_v1.py', 'sha256': 'be845ac9987fdbfa7d7b173ef91b8252c8b103ef42b26f4ae4d64b47ff56ef45', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v2.py', 'sha256': 'f39d142571cf5eee9cf8908b7f115f6e84c279c3b0b8c1d4c4b7613e1249589d', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v2.py', 'sha256': 'f39d142571cf5eee9cf8908b7f115f6e84c279c3b0b8c1d4c4b7613e1249589d', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v2_attempt_v1.py', 'sha256': '19e7dce41d9d33c51ec208240fb3b25b0618a7fb6889b9bbd1b0faf1cfb02bfd', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v2_attempt_v1.py', 'sha256': '19e7dce41d9d33c51ec208240fb3b25b0618a7fb6889b9bbd1b0faf1cfb02bfd', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v2_attempt_v2.py', 'sha256': 'e4ec127e8b1e6663a63915281224d64ac93b592fc8ace0646aa3fa3050d84cf7', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v2_attempt_v2.py', 'sha256': 'e4ec127e8b1e6663a63915281224d64ac93b592fc8ace0646aa3fa3050d84cf7', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v3.py', 'sha256': 'a27b152aa5ba4ba28215a9d2b5492a8840a1c24074e23a8eb98dc0720e38e05b', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/delivery-packager-streaming-review-v1/review_streaming_v3.py', 'sha256': 'a27b152aa5ba4ba28215a9d2b5492a8840a1c24074e23a8eb98dc0720e38e05b', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_package_review_v4.py', 'sha256': '0a5e4421441dfc0e9e466b6784d8d77b04de5718f9e2b41f2951db1179ee62f0', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_package_review_v5.py', 'sha256': '1fb3bdc1fb71b91e6965253904e0add1a7d95863c103cd66791189ba4da76864', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_package_review_v6.py', 'sha256': '0c3342d728b8257c79913b98f4de78c4649c5b1c3a165e77ba4842a215abaacd', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_package_review_v7.py', 'sha256': 'cd299bff630ef1c92d82c773832f755c4309a6261be0efda9b035d651e102cc8', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_package_review_v8.py', 'sha256': 'c85a0415bb5c4063fb5fb5df1b92627fab4cd1ab2110dd0c7f60ecfef245e7db', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_package_review_v9.py', 'sha256': 'a4cf602bce4a18be9d7e882aefcbd08e72eb7f2e93069395094fcfe41fe2dc95', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/native-build-v6.log', 'sha256': '2514089720224c15652efeca2d2c462dfc034170d8de8c3ac1d489c570ae36e2', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-build-v7.log', 'sha256': '50a22c3e5c544d09a1c579609d0614286a92c1b3da8fc26ceb5ef2107b27f6b2', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-build-v8-v2.log', 'sha256': 'a8774baeac474c8cf63e7f17d5244c7ba271979feb440b028b1848e5deb7c2d0', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-build-v8.log', 'sha256': '44f3e731474a86d59745a3ff951898ea9ff3b27c55692e27807786fd0ca0d959', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-service-reopened-v1.log', 'sha256': 'e7779f0410a874a2ab922ff31701b8e07889b844680b60959f9f60e5677ecff1', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-service-v2.log', 'sha256': '8a377305847c124d005018b70a2fb0f01b9add93d3db36df5cb9c7c5163c527e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-service-v3.log', 'sha256': 'a9b0e54a92d51520337f36b7a73e30307f409f400f51dd9b0b64af811adf646b', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v7-main.stdout.log', 'sha256': '87e6111da4fb489003581984a5ab8ecbc6d4ffd118eca7c951f6d70b0a957b07', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v8-reopened-service.log', 'sha256': '654bb310c85150b5f40fc254f78fd127fd3e6245f84f94484eaafeda7e37a45a', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v8-service.log', 'sha256': '059e735a23447937aa9ee3e5f3ff6e1978effed7d3ccd2e6b3e345875b77588e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-policy-provider-regression-v1.log', 'sha256': '0aa5a9529da608d0a1a926e3b9e46ebdfbc767735362e083752730db5e7aae00', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-policy-tests-v1.log', 'sha256': '0501ed37953b3778eb0e27d265ffdff405f4769a65e20dc078223d7fac09253f', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-policy-tests-v2.log', 'sha256': '87f3992af21954ecb7eac76f37a63ee1343c5465f763dec67b986ad17a211151', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-policy-tests-v3.log', 'sha256': '27157e239cc46edf903cf75e70109509d64698506c3f30ab8eed163411877229', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-stage-tests-v1.log', 'sha256': 'bb5771e77ae51931d14b3ca5857938364d00d6f91786cc2a19e86b139d75ad0e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-stage-tests-v2.log', 'sha256': '3ca500bae0d386e710d68fa2415c34b8f43b44b9c3d2ba5d5338b29a49570018', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-stage-tests-v3.log', 'sha256': '3ef2b2f73e6e49d123951e3e6c034cd1b9eae396f414d814b15ac95c9b1b867e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/storage-stage-tests-v4.log', 'sha256': '00012ff6b740c2474c3469c8ff3b3a73e3d8460b4964053577c2aa328fe0e391', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/build-v1.log', 'sha256': '9b42236d7cde8c9afd9909c7f3e9d5a497733022bdb998b042c5fd1bf451066d', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/build-v2.log', 'sha256': '209313c06fe35d7cbe265d9defc44f40cb5030dc67001295aa26241e306a204f', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/build-v3.log', 'sha256': '32dbf44327a08769c689f05e7b0e4586973f9b9a1511e4ec9b206f6b5e619c9e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/frontend-build-final-v1.log', 'sha256': 'bce53d3cab343310ebfdbf257d1ff5b46f1d5a6b8a5ab788ffecfd13e2528568', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/frontend-build-final-v2.log', 'sha256': 'a9f64624076dff72829030a1e1c08f6224167caf8b632b18c6c17dfafc944d4a', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/frontend-build-final-v3.log', 'sha256': 'a49d08fc42b0a2bcb00eb1ae0248b99e793867576e29bc25194943f966c3c593', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/frontend-build-v2.log', 'sha256': '5ce6d5ba10a287c84382893e4a80fec007702d87cc0b34a7cced2bc15cbe1961', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/frontend-tests-v2.log', 'sha256': '6dc3242de58fe8a3964954b99125e3c4d22324510c1f6718701f2deaeb8353cb', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/native-service.log', 'sha256': '2e6bab924b54b1063b81e6dd6052ede0cb9623458a16678860a24ad4d929db53', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/pytest-final-v1.log', 'sha256': '354620b6968eb0a60b155238d2e91217162f75209eb322b947f9e421a1a1f22f', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/daily-research-20261011/pytest-full-first.log', 'sha256': '945ac2d13395d3bb6230cbc52bb1dbfceb8367590ef9605c6173e511fd4c03e1', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_full_review_v1.py', 'sha256': '1814a0066429765c6f75bce1913bb75186c291c3b46f58b43eefa49d577f685c', 'finding': {'kind': 'sensitive_field', 'field': '.raw.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_full_review_v1.py', 'sha256': '1814a0066429765c6f75bce1913bb75186c291c3b46f58b43eefa49d577f685c', 'finding': {'kind': 'sensitive_field', 'field': '.raw.<encoded-json>.password'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_full_review_v1.py', 'sha256': '1814a0066429765c6f75bce1913bb75186c291c3b46f58b43eefa49d577f685c', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_full_review_v1.py', 'sha256': '1814a0066429765c6f75bce1913bb75186c291c3b46f58b43eefa49d577f685c', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.password'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_full_review_v1.py', 'sha256': '1814a0066429765c6f75bce1913bb75186c291c3b46f58b43eefa49d577f685c', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.body.token'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_full_review_v1.py', 'sha256': '1814a0066429765c6f75bce1913bb75186c291c3b46f58b43eefa49d577f685c', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api-key'}}, {'path': 'evidence/multiyear-research-20261011/full-market/continuation-2017-2026-v2.log', 'sha256': 'ad7abb0ea376d1a4cecfdcf027120c37881087e36886de801cb47427f30d2dbc', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/delivery_scanner_legacy_replay_v1.py', 'sha256': 'f10d5142ffaa4e9e8f3d64cd41c3c724f35f62cd11675ef55d41b5f651d3484b', 'finding': {'kind': 'sensitive_field', 'field': '.<encoded-json>.api_key'}}, {'path': 'evidence/multiyear-research-20261011/independent-account/scope-pipeline-review-v1/restored_workspace_validation_review_v1.py', 'sha256': '2928180e23699ef642e70ce88e739a0b8b67531c54bcc08f6e182d58602c95b9', 'finding': {'kind': 'sensitive_field', 'field': '.api_key'}}, {'path': 'evidence/multiyear-research-20261011/before-native-v9-test_app.py', 'sha256': '52abf8b2e5c75490bc05fc0a3d81d59fd10d99c16230b12946b4454ef2dee689', 'finding': {'field': '.token', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-integration-tests-v1.log', 'sha256': '1aa543ce1e402680efb64350cf2c89baa218680832592ba4c2d55d46a1297ee3', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-integration-tests-v3.log', 'sha256': '02a9898c35e0d9f3d317d82092b7256e8318157635b8ccabf6bf1c5bd1facd43', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-integration-tests-v4.log', 'sha256': 'e08dca02dbeca1cd6dc1f0f2ee535802f7d3866a5cc97febbb781f1fe8b8f07e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-integration-tests-v5.log', 'sha256': '6d7370ade1ed4ee41640381c32916d4bcbb54c00c0b871209e765360ef1d32a1', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-integration-tests-v6.log', 'sha256': 'eee596424d03c4a3e858dd893b4711e94ad3a1c4ec8047548a489a5a597dab75', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-integration-tests-v7.log', 'sha256': 'ed42486c9e85b024ef232cf0ffa7c70eac2c0498840e14ab9a195b774d485d52', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/conversion-claim-regression-v1.log', 'sha256': '0d3ab5aac213ff99f2383bd71fa9224b82bf005fe325e6904ae293a2577c883b', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v8-post-scope-service.log', 'sha256': '3f46e5cbc841b57e2c58f43b2f1a437df8876be4555d5795117d84d395bff029', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v9-build-app-v1.log', 'sha256': '46bc53c5b8a7ee7894e8acda3542ea902ce1a8a5289b592255188fda3128ada9', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v9-dispatch-regression.log', 'sha256': '911b5f4fe68c782cd8f16ac192d940d0e29cee72904ca0fe94f92e8ce0a256d0', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v9-full-regression-v1.log', 'sha256': '7c4ae8d68716d6fe9283829f70ceca76a2c8c734b948b044f249c32e0b6f7111', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/native-v9-web-build-v1.log', 'sha256': '75a460a94d7eb4965f4723b7ab9a96f43e6bac26e1a1d80f6a41919c8a304b14', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/nested-workspace-scanner-tests-v1.log', 'sha256': 'd3951998a84ae76d781399416c27ad1a30af014e6213e4f264b82684db88ab0b', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/nested-workspace-scanner-tests-v2.log', 'sha256': '4a29859ba797342fc64298644133c3d9ce379a09fd185c85d260656b43bd8acb', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/nested-workspace-scanner-tests-v3.log', 'sha256': 'b834552f945b069097c04e545a4d5f90a3f9bd997f3e306eed333dcc462db11f', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/nested-workspace-scanner-tests-v4.log', 'sha256': '4a16b45441740c239c525f473af046e98a33055c366a98106c2d746a0554745b', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/opening-share-integration-tests-v1.log', 'sha256': '54fcf5a7726df8aba6272a018dc0d0f66a53f5423817e40ecc1e8cc0f5599de9', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/opening-share-integration-tests-v2.log', 'sha256': '6ee2289db6249d8cdb2f2aca5bfb1df70ceb930a7cde9ead821d7149b7826f0c', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/precise-halts-implementation-tests-v1.log', 'sha256': '413b43fc3e68f0fcaf4294692ef440d48693eca9abcb41015ffe947af94a7c89', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/precise-halts-implementation-tests-v2.log', 'sha256': '212181ec528e2d60f1111418cd0b92dc5ef361e1c6b104ea15f91de7a7a4e00c', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/cninfo-szse-2014-first-day-notice/receipt.json', 'sha256': '02a7fb3d91d5e5c0bf3797e6c19a32b9900c78992908df1f627bc2a6be360d02', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/initial-fetch-index-v1.json', 'sha256': '29e7604d887444a9d7d8e74301d80e0c8582c1d1533dae8a3851bd8b799277cc', 'finding': {'field': '.sources[0].authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/initial-fetch-index-v1.json', 'sha256': '29e7604d887444a9d7d8e74301d80e0c8582c1d1533dae8a3851bd8b799277cc', 'finding': {'field': '.sources[1].authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/initial-fetch-index-v1.json', 'sha256': '29e7604d887444a9d7d8e74301d80e0c8582c1d1533dae8a3851bd8b799277cc', 'finding': {'field': '.sources[2].authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/initial-fetch-index-v1.json', 'sha256': '29e7604d887444a9d7d8e74301d80e0c8582c1d1533dae8a3851bd8b799277cc', 'finding': {'field': '.sources[3].authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/initial-fetch-index-v1.json', 'sha256': '29e7604d887444a9d7d8e74301d80e0c8582c1d1533dae8a3851bd8b799277cc', 'finding': {'field': '.sources[4].authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/initial-fetch-index-v1.json', 'sha256': '29e7604d887444a9d7d8e74301d80e0c8582c1d1533dae8a3851bd8b799277cc', 'finding': {'field': '.sources[5].authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[0].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[1].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[2].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[3].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[4].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[5].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/source-index-v2.json', 'sha256': '7a7eb25dbafd635771eb5735e9a4a0f7341e86163f90326c54e8a2d49d5d7ac8', 'finding': {'field': '.receipts[6].capture.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/szse-2014-first-day-notice/receipt.json', 'sha256': '5b775c8548e41086801969c48f6d56d147672f15966f2113d7e61b123146575e', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/szse-2014-first-day-qa/receipt.json', 'sha256': 'fce27578eec55e2b57e4f8fafef1eb86222fa3574c30eb5c5e1ce779576a8565', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/szse-2020-chinext-adaptation/receipt.json', 'sha256': '08f2625e1d93853823e58363ddc20bcff2a8217eba8de9c427db7ae94c022baf', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/szse-2020-chinext-launch-qa/receipt.json', 'sha256': '45d0cee1690b92ea911bef6b762f4d21e5c285c6e5957fc3cc07479a35743289', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/szse-2020-chinext-notice/receipt.json', 'sha256': 'fc8ef6c75c28f4cf6acc72ed96b9fbccd85d0a5630f26cd4183ca678610f62ac', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/chinext-rule-followup-v1/szse-2020-chinext-rules/receipt.json', 'sha256': '7c52eb7f620766182730032663bf000205656562ae513ef95506b6ace5197198', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/fetch_chinext_rule_followup_v1.py', 'sha256': 'd4600411c71785ced8b48b9c3b86063c3d9f62687f8a935679a5ea4a398d5f32', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/cninfo-laigang-cash-option-20120207/receipt.json', 'sha256': '20e8ac8daee6dbb8484f2b8fcb47fa6ce0ab99c62891d3681eae6cd7d41cfb64', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/cninfo-zuojiang-listing-notice-20191028/receipt.json', 'sha256': 'bed663b8e7baa6e5b138bcd238dd9e22440ce8c0a235e5d9c1be3d45a461ad56', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/discovery-zuojiang-ipo/receipt.json', 'sha256': '64a8cecf5dfae26274c0796d8a7521190c65c7571522cdd86d6a1d08e49a7660', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/discovery-zuojiang-state/receipt.json', 'sha256': '15797302142fbec80f3626332ccbf72268fb8a0818930a37c089b02856637ad8', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/issuer-laigang-delisting-20120224/receipt.json', 'sha256': 'e8173dbcd7e94faf9e82c89eee29aa50cc929ffd766b80c1521ddae6455c6a6d', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/issuer-laigang-merger-result-20120306/receipt.json', 'sha256': 'c6ff5ea8f58e8d5f6634269e6865f21f6614722cc884ee134c82203216c913d7', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/issuer-laigang-resolution-20110519/receipt.json', 'sha256': 'e2c5bb8af3e9bb62c7fe175a108e37d7a1b47347123399dd7ea1524ab2d7337b', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/szse-2019-general-rule-amendment/receipt.json', 'sha256': '6ef5e4ebfc522a275c5e7a8313a32ef0c6e1abb3c8cd07aaa4622c5a4c2d8604', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/szse-2020-general-rules-archived/receipt.json', 'sha256': '0a588ab15181d3810cd7d34d85951d9b107e40698f41529d27b882f0c84bd78f', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/szse-zuojiang-ipo-result-20191023/receipt.json', 'sha256': '2b1663b1881af6058ba45abf1afe7a5e0a7177100e696516d7b351a7fd0fe242', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/issuer-terms-followup-v1/szse-zuojiang-risk-warning-20230428/receipt.json', 'sha256': '72176b377c82bedd0981022af657630638fc01804f95474fa62d7acb3ce2c198', 'finding': {'field': '.authorization', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/workspace-scanner-independent-review-v1/code/tests/test_delivery_workspace_scanner.py', 'sha256': 'b22adda574102aefd208fa4d77ad96a148ea298fe94c93bb594c9ba9b3a04d7f', 'finding': {'field': '.<encoded-json>.api_key', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/workspace-scanner-independent-review-v1/code/tests/test_delivery_workspace_scanner.py', 'sha256': 'b22adda574102aefd208fa4d77ad96a148ea298fe94c93bb594c9ba9b3a04d7f', 'finding': {'field': '.raw.<encoded-json>.api_key', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/workspace-scanner-independent-review-v2/code/tests/test_delivery_workspace_scanner.py', 'sha256': 'b22adda574102aefd208fa4d77ad96a148ea298fe94c93bb594c9ba9b3a04d7f', 'finding': {'field': '.<encoded-json>.api_key', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/review/workspace-scanner-independent-review-v2/code/tests/test_delivery_workspace_scanner.py', 'sha256': 'b22adda574102aefd208fa4d77ad96a148ea298fe94c93bb594c9ba9b3a04d7f', 'finding': {'field': '.raw.<encoded-json>.api_key', 'kind': 'sensitive_field'}}, {'path': 'evidence/multiyear-research-20261011/share-exchange-compiler-hook-tests-v1.log', 'sha256': 'caaeed245efe20293e6d43058f3a9c853761a65c13c56d7f87f29c64bc76c72e', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/share-exchange-component-tests-v1.log', 'sha256': '0f52e8940e29a8f77793e66153e8ee15200b634954284b997f9611dd8cbd1b0a', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/share-exchange-component-tests-v2.log', 'sha256': 'bfb275d05907beab61d61f46575299f65f9fa108cd85ce1701468a9de1eb5d32', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/share-scope-regression-v1.log', 'sha256': 'c9613811a2ec89aa3463c5431a058f703ab9e46d498cd3d364dd9e925494a1b7', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/state-admission-implementation-tests-v1.log', 'sha256': '9b176bdaacb6398fe15e8c4882d4cf31434871f224b046f5e62bb10f4ecd6304', 'finding': {'kind': 'unparseable_json_content'}}, {'path': 'evidence/multiyear-research-20261011/state-admission-implementation-tests-v2.log', 'sha256': '382626ec4898dd8538bfe108a004d3754005408011e44e1cf16960bc87be3958', 'finding': {'kind': 'unparseable_json_content'}}]


class ScanObject(list):
    """Object entries in source order, including duplicate JSON keys."""


class ScanFailure:
    """A structured fragment could not be decoded safely."""


def scan_json(value):
    return json.loads(value, object_pairs_hook=ScanObject)


def source_literals(content):
    tree = ast.parse(content)
    documents = []
    unresolved = object()
    def literal_or_unresolved(node):
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            return unresolved
    def target_name(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Subscript):
            return literal_or_unresolved(node.slice)
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            documents.append(node.value)
        elif isinstance(node, ast.Dict):
            entries = ScanObject()
            for key, value in zip(node.keys, node.values):
                try:
                    entries.append((ast.literal_eval(key), ast.literal_eval(value)))
                except (ValueError, TypeError, SyntaxError, RecursionError):
                    pass  # Dynamic expressions are never evaluated.
            documents.append(entries)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = literal_or_unresolved(node.value)
            if value is not unresolved:
                documents.append(ScanObject((name, value) for target in targets
                                            if (name := target_name(target)) is not unresolved and name is not None))
        elif isinstance(node, ast.keyword) and node.arg is not None:
            value = literal_or_unresolved(node.value)
            if value is not unresolved:
                documents.append(ScanObject([(node.arg, value)]))
    return documents


def alternate_text_documents(raw, name):
    """Recognize real textual artifact formats without exempting renamed JSON."""
    suffix = Path(name).suffix
    try:
        content = raw.decode('utf-8-sig')
        if suffix == '.py':
            return source_literals(content)
        if suffix == '.toml':
            return [tomllib.loads(content)]
        if suffix == '.log':
            try:
                literal = ast.literal_eval(content)
                if isinstance(literal, (dict, list, tuple, set)):
                    return [literal, *source_literals(content)]
            except (ValueError, SyntaxError, RecursionError):
                pass
            documents = []
            for line in content.splitlines():
                line = line.strip()
                starts = [line.find(character) for character in ('{', '[', '"', "'")]
                starts = [index for index in starts if index >= 0]
                if not starts:
                    continue
                line = line[min(starts):]
                try:
                    documents.append(scan_json(line))
                except (ValueError, RecursionError):
                    try:
                        documents.append(ast.literal_eval(line))
                        documents.extend(source_literals(line))
                    except (ValueError, SyntaxError, RecursionError):
                        documents.append(ScanFailure())
            return documents
    except (ValueError, SyntaxError, UnicodeDecodeError, RecursionError):
        return None
    return None




def scan_raw(raw, name, *, json_fields=True, require_json=False):
    findings = scan_raw_content(raw, name, json_fields=json_fields, require_json=require_json)
    relative = name.removeprefix('local-quant-workbench/')
    allowed = [entry['finding'] for entry in NON_CREDENTIAL_EXACT_SOURCE_EXCEPTIONS
               if entry['path'] == relative and entry['sha256'] == hashlib.sha256(raw).hexdigest()
               and not (require_json and entry['finding']['kind'] == 'unparseable_json_content')]
    return [finding for finding in findings
            if not any({k: v for k, v in finding.items() if k != 'path'} == exception for exception in allowed)]


# Each entry is approved only after the actual exported archive is frozen.
# Matching a source log's basename or content alone never grants an exception.
NON_CREDENTIAL_EXACT_WORKSPACE_EXCEPTIONS = [{'archive_path': 'workspaces/multiyear-cn-2012/exports/workspace-731170b26df542229126a15fae56f581.lqw.zip', 'archive_sha256': '2d1a44300c30b44fe7dd0caaad343221d77056dd2d29352bf3fcbebdcb1e4d14', 'finding': {'kind': 'unparseable_json_content'}, 'member': 'daily-inputs/31baa29e997fc09e8a02e9811c7eeeab2c1866fd8fc59c1adbf17088f683fe05/continuation-2017-2026-v2.log', 'sha256': 'ad7abb0ea376d1a4cecfdcf027120c37881087e36886de801cb47427f30d2dbc'}, {'archive_path': 'workspaces/multiyear-cn-2012/exports/workspace-731170b26df542229126a15fae56f581.lqw.zip', 'archive_sha256': '2d1a44300c30b44fe7dd0caaad343221d77056dd2d29352bf3fcbebdcb1e4d14', 'finding': {'kind': 'unparseable_json_content'}, 'member': 'evidence-sources/1f0ed640f6adbeb6b32dde09fcdce99e3a767d22706c5aa3f3e13bf2c31c7d10.bin', 'sha256': '1f0ed640f6adbeb6b32dde09fcdce99e3a767d22706c5aa3f3e13bf2c31c7d10'}, {'archive_path': 'workspaces/multiyear-cn-2012/exports/workspace-731170b26df542229126a15fae56f581.lqw.zip', 'archive_sha256': '2d1a44300c30b44fe7dd0caaad343221d77056dd2d29352bf3fcbebdcb1e4d14', 'finding': {'kind': 'unparseable_json_content'}, 'member': 'evidence-sources/74ddc8ad830c462d4e4ca544158c18e9d30b2dc26fc617fa12b5a40d5764d307.bin', 'sha256': '74ddc8ad830c462d4e4ca544158c18e9d30b2dc26fc617fa12b5a40d5764d307'}, {'archive_path': 'workspaces/multiyear-cn-2012/exports/workspace-731170b26df542229126a15fae56f581.lqw.zip', 'archive_sha256': '2d1a44300c30b44fe7dd0caaad343221d77056dd2d29352bf3fcbebdcb1e4d14', 'finding': {'kind': 'unparseable_json_content'}, 'member': 'evidence-sources/86f89fc4b1bc9c871ea86754586a368f6547c5befa21ff3016c57220e4c7dfac.bin', 'sha256': '86f89fc4b1bc9c871ea86754586a368f6547c5befa21ff3016c57220e4c7dfac'}, {'archive_path': 'workspaces/multiyear-cn-2012/exports/workspace-731170b26df542229126a15fae56f581.lqw.zip', 'archive_sha256': '2d1a44300c30b44fe7dd0caaad343221d77056dd2d29352bf3fcbebdcb1e4d14', 'finding': {'kind': 'unparseable_json_content'}, 'member': 'evidence-sources/c550e801226058d0da69301024781032f4feaa3751f5e53c94f9e084f803c2a7.bin', 'sha256': 'c550e801226058d0da69301024781032f4feaa3751f5e53c94f9e084f803c2a7'}]


def scan_workspace_member(raw, archive_path, archive_sha256, member, *, require_json=False):
    name = archive_path.name + ':' + member
    if member.endswith('.jsonl'):
        # Line-oriented structured evidence must parse on every line. No
        # reviewed prose/log exception can waive this contract.
        return [finding for index, line in enumerate(raw.splitlines(keepends=True))
                for finding in scan_raw(line, f'{name}:{index + 1}', require_json=True)]
    require_json = require_json or member.endswith('.json')
    findings = scan_raw(raw, name, require_json=require_json)
    # Callers verify the complete archive before and after validation. Refuse
    # path aliases here as well, so one approved transport cannot cover another.
    if not archive_path.is_absolute() or archive_path.resolve() != archive_path or not archive_path.is_relative_to(ROOT):
        return findings
    relative = archive_path.relative_to(ROOT).as_posix()
    raw_sha = hashlib.sha256(raw).hexdigest()
    allowed = [entry['finding'] for entry in NON_CREDENTIAL_EXACT_WORKSPACE_EXCEPTIONS
               if entry['archive_path'] == relative and entry['archive_sha256'] == archive_sha256
               and entry['member'] == member and entry['sha256'] == raw_sha
               and not (require_json and entry['finding']['kind'] == 'unparseable_json_content')]
    return [finding for finding in findings
            if not any({k: v for k, v in finding.items() if k != 'path'} == exception for exception in allowed)]


def stamp():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def volatile(path):
    return (bool(set(path.parts) & VOLATILE_PARTS) or path.name in VOLATILE_NAMES
            or any(part.startswith("native-release-") for part in path.parts)
            or path.suffix in {".pyc", ".tmp", ".sqlite3", ".sqlite3-wal", ".sqlite3-shm"})


def scan_raw_content(raw, name, *, json_fields=True, require_json=False):
    """Inspect decoded documents too; a suffix or encoding is not a safe bypass."""
    def text_shapes(value):
        found = [{"path": name, "kind": kind} for kind, pattern in SHAPES.items() if pattern.search(value)]
        if SESSION_URL.search(value):
            found.append({"path": name, "kind": "session_url_value"})
        return found
    findings = text_shapes(raw)
    if not json_fields:
        return findings
    try:
        documents = [scan_json(raw)]
    except (ValueError, UnicodeDecodeError, RecursionError):
        # Known JSON must parse, including a scalar root and UTF BOM variants.
        recognizable = raw.lstrip().startswith((b"{", b"[", b'"', b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff"))
        documents = None if require_json else alternate_text_documents(raw, name)
        if documents is None:
            if require_json or recognizable or Path(name).suffix in {'.py', '.toml'}:
                findings.append({"path": name, "kind": "unparseable_json_content"})
            return findings

    def walk(value, location="", depth=0, embedded=0):
        if depth > 256:
            findings.append({"path": name, "kind": "json_depth_exceeded", "field": location})
            return
        if isinstance(value, ScanFailure):
            findings.append({'path': name, 'kind': 'unparseable_json_content'})
        elif isinstance(value, (dict, ScanObject)):
            entries = value.items() if isinstance(value, dict) else value
            for key, child in entries:
                if isinstance(key, bytes):
                    try:
                        key = key.decode('utf-8-sig')
                    except UnicodeDecodeError:
                        findings.append({'path': name, 'kind': 'undecodable_source_key'})
                child_path = location + "." + str(key)
                if str(key).lower().replace("-", "_") in FORBIDDEN and child not in (None, "", False):
                    findings.append({"path": name, "kind": "sensitive_field", "field": child_path})
                walk(child, child_path, depth + 1, embedded)
        elif isinstance(value, (list, tuple, set)):
            for index, child in enumerate(value):
                walk(child, location + f"[{index}]", depth + 1, embedded)
        elif isinstance(value, bytes):
            findings.extend(text_shapes(value))
            try:
                child = scan_json(value)
            except (ValueError, UnicodeDecodeError, RecursionError):
                try:
                    encoding = ('utf-32' if value.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff'))
                                else 'utf-16' if value.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
                    walk(value.decode(encoding), location, depth + 1, embedded)
                except (ValueError, UnicodeDecodeError):
                    if value.lstrip().startswith((b'{', b'[', b'"')):
                        findings.append({'path': name, 'kind': 'unparseable_json_content'})
            else:
                walk(child, location + '.<encoded-json>', depth + 1, embedded + 1)
        elif isinstance(value, str):
            findings.extend(text_shapes(value.encode("utf-8", errors="surrogatepass")))
            candidate = value.lstrip("\ufeff \t\r\n")
            if not candidate.startswith(("{", "[", '"')):
                return
            if len(value) > 16 * 1024**2 or embedded >= 8:
                findings.append({"path": name, "kind": "embedded_json_bound_exceeded", "field": location})
                return
            try:
                child = scan_json(candidate)
            except (ValueError, RecursionError):
                return  # Ordinary prose/code string, not a JSON document.
            walk(child, location + ".<encoded-json>", depth + 1, embedded + 1)
    for document in documents:
        walk(document)
    return list({tuple(sorted(item.items())): item for item in findings}.values())


def scan_database(path, name):
    findings = []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            identifier = '"' + table.replace('"', '""') + '"'
            for row_index, row in enumerate(db.execute("SELECT * FROM " + identifier)):
                for column, value in enumerate(row):
                    if isinstance(value, str):
                        findings.extend(scan_raw(value.encode(), f"{name}:{table}[{row_index}][{column}]"))
    return findings


def validate_workspace_archive(path, *, temporary_root=None, source_archive_path=None):
    """Validate nested archives before publication, including their ORIGINAL DB."""
    before = sha(path)
    transport = path
    if source_archive_path is not None:
        transport = resources.safe_path(Path(source_archive_path), exists=True)
        if sha(transport) != before:
            raise RuntimeError('STABLE_WORKSPACE_TRANSPORT_IDENTITY_MISMATCH')
    findings = []
    with tempfile.TemporaryDirectory(prefix="lqw-delivery-workspace-check-", dir=temporary_root) as temporary:
        scratch = Path(temporary)
        # Existing product validator checks safe paths, all member hashes,
        # schema and the complete reference graph before its import sanitizing.
        restored = import_workspace(path, scratch / "restore")
        with zipfile.ZipFile(path) as z:
            manifest = json.loads(z.read("manifest.json"))
            original = scratch / "original.sqlite3"
            with z.open("workspace.sqlite3") as source, original.open("xb") as dest:
                shutil.copyfileobj(source, dest)
            with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as db:
                meta = dict(db.execute("SELECT key,value FROM meta"))
                if set(meta) - set(SAFE_META):
                    raise RuntimeError("WORKSPACE_EXPORT_HAS_UNSANITIZED_META")
                settings = json.loads(meta["settings"])
                if settings.get("ai_enabled") is not False or settings.get("schedule_enabled") is not False:
                    raise RuntimeError("WORKSPACE_EXPORT_HAS_ENABLED_AUTOMATION")
            findings.extend(scan_database(original, path.name + ":workspace.sqlite3"))
            for name in z.namelist():
                if name != "workspace.sqlite3":
                    findings.extend(scan_workspace_member(z.read(name), transport, before, name,
                                                          require_json=name.endswith(".json")))
        assert restored["status"] == "completed"
    assert sha(path) == before
    if source_archive_path is not None and sha(transport) != before:
        raise RuntimeError('WORKSPACE_TRANSPORT_CHANGED_DURING_VALIDATION')
    if findings:
        # Never echo the underlying value, only locations and kinds.
        raise RuntimeError("NESTED_WORKSPACE_SENSITIVE_FINDINGS:" + json.dumps(findings, ensure_ascii=False))
    return {"path": str(path), "sha256": before, "files": len(manifest["files"]),
            "all_hashes_and_references_valid": True, "original_database_sanitized": True,
            "original_database_and_all_member_content_scanned": True}


def ledger_source_inventory(root):
    """Fingerprint every non-database source, without making another raw copy."""
    files = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise RuntimeError("UNEXPECTED_LEDGER_SYMLINK")
        if path.is_file() and not volatile(path) and path.name != "budget.sqlite3-journal":
            files[path.relative_to(root).as_posix()] = {"bytes": path.stat().st_size, "sha256": sha(path)}
    return files


def snapshot_ledgers(destination, *, locks_held=False):
    """Freeze the small DB and raw-file inventory under the existing locks.

    Raw members stream from their original paths into the archive. They are
    checked against this inventory both in the ZIP and at final publication.
    SQLite connections close before raw files are hashed or compressed.
    """
    roots = [ledger_root().parent / "cn-first-listed-bank-2025", ledger_root()]
    summary = []
    snapshot_files = {}
    with ExitStack() as stack:
        if not locks_held:
            for root in roots:
                lock = stack.enter_context((root / "budget.lock").open("rb"))
                fcntl.flock(lock, fcntl.LOCK_EX)
        for root in roots:
            target = destination / root.name
            target.mkdir(parents=True)
            with closing(sqlite3.connect((root / "budget.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
                db.row_factory = sqlite3.Row
                counts = [dict(r) for r in db.execute("SELECT provider,status,count(*) AS attempts FROM attempts GROUP BY provider,status")]
                if any(r["status"].startswith("reserved") or r["status"] in {"running", "pending"} for r in counts):
                    raise RuntimeError("PROVIDER_REQUEST_IN_FLIGHT")
                with closing(sqlite3.connect(target / "budget.sqlite3")) as copied:
                    db.backup(copied)
                    assert copied.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                policies = [dict(r) for r in db.execute("SELECT * FROM policy ORDER BY provider")]
                logical_sha = ledger_logical_hash(db)
            copied_path = target / "budget.sqlite3"
            snapshot_files[copied_path.relative_to(destination).as_posix()] = {
                "bytes": copied_path.stat().st_size, "sha256": sha(copied_path)}
            sources = ledger_source_inventory(root)
            summary.append({"original_root": str(root), "archive_root": target.name,
                            "attempt_counts": counts, "policy": policies, "logical_sha256": logical_sha,
                            "streamed_raw_files": sources,
                            "raw_file_policy": "original_path_to_archive_path_and_exact_size_sha256; no additional_disk_copy"})
    snapshot_document = destination / "LEDGER-SNAPSHOT.json"
    write_json(snapshot_document, {
        "created_at": stamp(), "ledgers": summary,
        "credentials_read": False, "live_ledger_modified": False,
        "restore_policy": "Evidence snapshot. Never overwrite an existing newer ledger or reset counters. Frozen backtests do not require this ledger.",
    })
    snapshot_files[snapshot_document.name] = {"bytes": snapshot_document.stat().st_size,
                                               "sha256": sha(snapshot_document)}
    return {"ledgers": summary, "snapshot_files": snapshot_files}


def ledger_logical_hash(db):
    tables = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        quoted = '"' + name.replace('"', '""') + '"'
        tables[name] = sorted(json.dumps(list(row), ensure_ascii=False, separators=(",", ":"))
                              for row in db.execute("SELECT * FROM " + quoted))
    return hashlib.sha256(json.dumps(tables, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_ledgers_unchanged(summary, *, locks_held=False):
    # Do not block new requests for the entire compression period. Instead fail
    # publication if a request or policy/cache state changed since the snapshot.
    with ExitStack() as stack:
        if not locks_held:
            for item in summary:
                lock = stack.enter_context((Path(item["original_root"]) / "budget.lock").open("rb"))
                fcntl.flock(lock, fcntl.LOCK_EX)
        for item in summary:
            db_path = Path(item["original_root"]) / "budget.sqlite3"
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
                if ledger_logical_hash(db) != item["logical_sha256"]:
                    raise RuntimeError("PROVIDER_LEDGER_CHANGED_DURING_PACKAGING")
            if ledger_source_inventory(Path(item["original_root"])) != item["streamed_raw_files"]:
                raise RuntimeError("PROVIDER_SOURCE_FILES_CHANGED_DURING_PACKAGING")
        return {"checked_at": stamp(), "all_logical_tables_unchanged": True,
                "all_original_raw_paths_sizes_and_hashes_unchanged": True,
                "boundary": "Final locked check; later live requests must not be replaced by this older snapshot."}


def archive(output, selected, *, scan=True, frozen_inventory=None, workspace_reviews=None,
            temporary_root=None, maximum_bytes=None):
    """Inventory first, stream write, then reread every member and compare bytes."""
    names = [name for _, name in selected]
    if len(names) != len(set(names)):
        raise RuntimeError("DUPLICATE_ARCHIVE_PATH")
    frozen_inventory = frozen_inventory or {}
    if not set(frozen_inventory) <= set(names):
        raise RuntimeError("FROZEN_SOURCE_OMITTED_FROM_ARCHIVE")
    inventory = {}
    nested_reviews = []
    for path, name in selected:
        if path.is_symlink() or not path.is_file() or name.startswith("/") or ".." in Path(name).parts:
            raise RuntimeError("UNSAFE_ARCHIVE_SOURCE")
        inventory[name] = {"bytes": path.stat().st_size, "sha256": sha(path)}
        if name in frozen_inventory and inventory[name] != frozen_inventory[name]:
            raise RuntimeError("FROZEN_SOURCE_CHANGED_BEFORE_ARCHIVE")
        if name.endswith(".lqw.zip"):
            if workspace_reviews is None:
                checked = validate_workspace_archive(path, temporary_root=temporary_root)
            else:
                checked = workspace_reviews.get(str(path))
                if checked is None or checked.get("bytes") != inventory[name]["bytes"]:
                    raise RuntimeError("WORKSPACE_NOT_PREVALIDATED_FOR_THIS_PACKAGE")
            if checked["sha256"] != inventory[name]["sha256"]:
                raise RuntimeError("WORKSPACE_CHANGED_DURING_VALIDATION")
            nested_reviews.append(checked)
    partial = output.with_suffix(output.suffix + ".partial")
    findings = []
    with partial.open('xb') as stream:
        with zipfile.ZipFile(resources.BoundedWriter(stream, maximum_bytes), "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for path, name in selected:
                z.write(path, name)
            z.writestr("ARCHIVE-FILES.json", json.dumps(inventory, ensure_ascii=False, indent=2) + "\n")
    with zipfile.ZipFile(partial) as z:
        assert set(z.namelist()) == set(inventory) | {"ARCHIVE-FILES.json"}
        for name, item in inventory.items():
            assert z.getinfo(name).file_size == item["bytes"]
            assert zip_sha(z, name) == item["sha256"]
            if scan:
                is_evidence = "/evidence/" in name or name.startswith("provider-ledgers/")
                if is_evidence and name.endswith(".jsonl"):
                    with z.open(name) as stream:
                        for line_index, raw in enumerate(stream):
                            findings.extend(scan_raw(raw, f"{name}:{line_index + 1}", require_json=True))
                elif name.startswith("provider-ledgers/") and not name.endswith(".sqlite3"):
                    # The provider inventory admits files by content identity,
                    # so its scan cannot trust a file extension or its absence.
                    findings.extend(scan_raw(z.read(name), name, require_json=name.endswith(".json")))
                elif is_evidence and Path(name).suffix in TEXT_SUFFIXES | {".bin"}:
                    findings.extend(scan_raw(z.read(name), name, require_json=name.endswith(".json")))
                else:
                    findings.extend(scan_member(z, name, evidence_json=False))
                if name.endswith(".sqlite3"):
                    with tempfile.TemporaryDirectory(prefix="lqw-ledger-check-", dir=temporary_root) as temporary:
                        db_path = Path(temporary) / "ledger.sqlite3"
                        db_path.write_bytes(z.read(name))
                        findings.extend(scan_database(db_path, name))
                elif name.endswith(".tar.gz"):
                    with z.open(name) as stream, tarfile.open(fileobj=stream, mode="r|gz") as nested:
                        for member in nested:
                            if not member.isfile() or member.size > 50_000_000:
                                raise RuntimeError("UNEXPECTED_NESTED_SOURCE_MEMBER")
                            findings.extend(scan_raw(nested.extractfile(member).read(), name + ":" + member.name,
                                                     json_fields=member.name.endswith(".json"), require_json=member.name.endswith(".json")))
                elif name.endswith(".zip") and not name.endswith(".lqw.zip"):
                    raise RuntimeError("UNVERIFIED_NESTED_ZIP")
    write_json(output.with_suffix(output.suffix + ".audit.json"), {
        "checked_at": stamp(), "files": len(inventory), "bytes_before_compression": sum(i["bytes"] for i in inventory.values()),
        "all_member_hashes_rechecked": True, "sensitive_data_findings": findings,
        "nested_workspace_archives": nested_reviews,
    })
    if findings:
        raise RuntimeError("ARCHIVE_SCAN_FINDINGS_SEE_PATH_ONLY_AUDIT")
    if output.exists():
        raise RuntimeError("NEVER_OVERWRITE_EXISTING_DELIVERY")
    os.rename(partial, output)
    return {"path": str(output.relative_to(ROOT)), "bytes": output.stat().st_size,
            "sha256": sha(output), "files": len(inventory)}


def collect_materials(workspace, legacy):
    materials = []
    omitted = []
    for folder in (EVIDENCE, ROOT / "evidence/daily-research-20261011"):
        for path in sorted(folder.rglob("*")):
            if not path.is_file():
                continue
            # The legacy review's copied workspace is recoverable from its
            # sanitized export, supplied separately below; do not copy live DBs.
            legacy_workspace = any(
                part.startswith("legacy-native-regression-") and index + 1 < len(path.parts)
                and path.parts[index + 1] == "workspace"
                for index, part in enumerate(path.parts)
            )
            if volatile(path) or legacy_workspace:
                omitted.append({"path": str(path.relative_to(ROOT)), "reason": "volatile_or_legacy_workspace_copy; sanitized exports included instead"})
                continue
            if path == EVIDENCE / "native-v7-corrupted-backup-fixture.lqw.zip":
                recipe_path = path.with_name("native-v7-corrupted-backup-fixture.json")
                recipe = json.loads(recipe_path.read_bytes())
                if sha(path) != recipe["copy_sha256"]:
                    raise RuntimeError("CORRUPTION_FIXTURE_CHANGED")
                omitted.append({"path": str(path.relative_to(ROOT)),
                    "reason": "intentional_corruption_fixture_not_a_recoverable_workspace; recipe_and_failed_restore_evidence_included",
                    "sha256": recipe["copy_sha256"], "bytes": path.stat().st_size,
                    "recipe": str(recipe_path.relative_to(ROOT)), "recipe_sha256": sha(recipe_path)})
                continue
            materials.append((path, "local-quant-workbench/" + path.relative_to(ROOT).as_posix()))
    materials.append((workspace, "workspace-backups/" + workspace.name))
    materials.append((legacy, "workspace-backups/legacy-2025-" + legacy.name))
    return materials, omitted


def verify_final_delivery_inputs(manifest, native, native_record, sourcezip,
                                 source_record, materialzip, materialrecord):
    """Rebind final publication to the frozen build and generated ZIP bytes.

    Extra scripts/tests/docs in source.zip are delivery material, not native
    build inputs. Core Python files and compiled frontend have exact sets.
    This reads streams only; it does not extract archives or rebuild anything.
    """
    def file_identity(path):
        if path.is_symlink() or not path.is_file():
            raise RuntimeError('FINAL_DELIVERY_INPUT_NOT_REGULAR_FILE')
        return {'bytes': path.stat().st_size, 'sha256': sha(path)}

    def stat_identity(path):
        value = path.stat()
        return (value.st_dev, value.st_ino, value.st_size,
                value.st_mtime_ns, value.st_ctime_ns)

    def local_input_stats():
        paths = {ROOT / name for name in manifest['files']}
        paths.update((ROOT / 'lqw').glob('*.py'))
        # Match build_identity's optional non-lqw sources, including a path
        # newly created after either content check.
        for name in ('requirements.lock', 'web/package-lock.json',
                     'scripts/app_entry.py', 'LocalQuantWorkbench.spec'):
            path = ROOT / name
            if path.exists() or path.is_symlink():
                paths.add(path)
        paths.update(path for path in (ROOT / 'web/dist').rglob('*')
                     if path.is_file() or path.is_symlink())
        paths.update((ROOT / 'evidence/build-manifest.json',
                      INSTALLED_APP / 'Contents/Resources/build-manifest.json',
                      INSTALLED_APP / 'Contents/MacOS/LocalQuantWorkbench'))
        result = {}
        for path in sorted(paths):
            if path.is_symlink():
                raise RuntimeError('FINAL_LOCAL_INPUT_SYMLINK')
            # Keep missing paths in the snapshot. Initial absence is rejected
            # by content validation; later removal changes this exact mapping.
            result[str(path)] = stat_identity(path) if path.is_file() else None
        return result

    def check_archive_identity(path, record, label):
        before = stat_identity(path)
        measured = file_identity(path)
        if (measured != {key: record.get(key) for key in ('bytes', 'sha256')}
                or stat_identity(path) != before):
            raise RuntimeError('FINAL_' + label + '_ARCHIVE_IDENTITY_MISMATCH')
        return measured, before

    def members(archive):
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise RuntimeError('FINAL_ARCHIVE_DUPLICATE_MEMBER')
        return {item.filename for item in archive.infolist() if not item.is_dir()}

    def check_local_build():
        current = build_identity()
        if (current.get('source_sha256') != manifest['source_sha256']
                or current.get('files') != manifest['files']):
            raise RuntimeError('FINAL_SOURCE_IDENTITY_MISMATCH')
        frontend = {}
        for path in sorted((ROOT / 'web/dist').rglob('*')):
            if path.is_symlink():
                raise RuntimeError('FINAL_FRONTEND_SYMLINK')
            if path.is_file():
                frontend[path.relative_to(ROOT / 'web/dist').as_posix()] = sha(path)
        if frontend != manifest['frontend_files']:
            raise RuntimeError('FINAL_FRONTEND_IDENTITY_MISMATCH')
        raw = (ROOT / 'evidence/build-manifest.json').read_bytes()
        if (hashlib.sha256(raw).hexdigest() != native_record['build_manifest_sha256']
                or json.loads(raw) != manifest):
            raise RuntimeError('FINAL_BUILD_MANIFEST_MISMATCH')
        if (INSTALLED_APP / 'Contents/Resources/build-manifest.json').read_bytes() != raw:
            raise RuntimeError('FINAL_INSTALLED_MANIFEST_MISMATCH')
        executable = file_identity(INSTALLED_APP / 'Contents/MacOS/LocalQuantWorkbench')
        if executable['sha256'] != native_record['executable_sha256']:
            raise RuntimeError('FINAL_INSTALLED_EXECUTABLE_MISMATCH')
        return raw, executable

    # Verify again after archive reads as well: these files are not governed by
    # the provider/workspace locks, so an ordinary concurrent edit must fail.
    local_before = local_input_stats()
    manifest_raw, installed_executable = check_local_build()
    if native_record.get('source_sha256') != manifest['source_sha256']:
        raise RuntimeError('FINAL_NATIVE_SOURCE_IDENTITY_MISMATCH')
    native_identity, native_stat = check_archive_identity(native, native_record, 'NATIVE')
    with zipfile.ZipFile(native) as archive:
        names = members(archive)
        prefix = 'Local Quant Workbench.app/Contents/'
        manifest_name = prefix + 'Resources/build-manifest.json'
        executable_name = prefix + 'MacOS/LocalQuantWorkbench'
        if not {manifest_name, executable_name} <= names:
            raise RuntimeError('FINAL_NATIVE_REQUIRED_MEMBER_MISSING')
        if archive.read(manifest_name) != manifest_raw:
            raise RuntimeError('FINAL_NATIVE_MANIFEST_MISMATCH')
        if zip_sha(archive, executable_name) != native_record['executable_sha256']:
            raise RuntimeError('FINAL_NATIVE_EXECUTABLE_MISMATCH')

    source_identity, source_stat = check_archive_identity(sourcezip, source_record, 'SOURCE')
    with zipfile.ZipFile(sourcezip) as archive:
        names = members(archive)
        prefix = 'local-quant-workbench/'
        manifest_name = prefix + 'evidence/build-manifest.json'
        if manifest_name not in names or archive.read(manifest_name) != manifest_raw:
            raise RuntimeError('FINAL_SOURCE_ARCHIVE_MANIFEST_MISMATCH')
        expected = {prefix + name: digest for name, digest in manifest['files'].items()}
        expected.update({prefix + 'web/dist/' + name: digest
                         for name, digest in manifest['frontend_files'].items()})
        core_python = {name for name in names if name.startswith(prefix + 'lqw/')
                       and '/' not in name[len(prefix + 'lqw/'):] and name.endswith('.py')}
        expected_python = {prefix + name for name in manifest['files']
                           if name.startswith('lqw/') and '/' not in name[4:] and name.endswith('.py')}
        frontend = {name for name in names if name.startswith(prefix + 'web/dist/')}
        expected_frontend = {prefix + 'web/dist/' + name for name in manifest['frontend_files']}
        if core_python != expected_python or frontend != expected_frontend or not set(expected) <= names:
            raise RuntimeError('FINAL_SOURCE_ARCHIVE_FILE_SET_MISMATCH')
        for name, digest in expected.items():
            if zip_sha(archive, name) != digest:
                raise RuntimeError('FINAL_SOURCE_ARCHIVE_MEMBER_MISMATCH')

    material_identity, material_stat = check_archive_identity(materialzip, materialrecord, 'MATERIALS')
    if check_local_build() != (manifest_raw, installed_executable):
        raise RuntimeError('FINAL_LOCAL_BUILD_CHANGED_DURING_VERIFICATION')
    for path, before in ((native, native_stat), (sourcezip, source_stat), (materialzip, material_stat)):
        if path.is_symlink() or stat_identity(path) != before:
            raise RuntimeError('FINAL_ARCHIVE_CHANGED_DURING_VERIFICATION')
    if local_input_stats() != local_before:
        raise RuntimeError('FINAL_LOCAL_INPUTS_CHANGED_DURING_VERIFICATION')
    return {'checked_at': stamp(), 'source_sha256': manifest['source_sha256'],
            'build_manifest_sha256': native_record['build_manifest_sha256'],
            'source_file_count': len(manifest['files']),
            'frontend_file_count': len(manifest['frontend_files']),
            'installed_executable': installed_executable,
            'native_archive': native_identity, 'source_archive': source_identity,
            'materials_archive': material_identity,
            'local_input_path_and_stat_snapshot_unchanged': True,
            'local_input_stat_fields': ['device', 'inode', 'size', 'mtime_ns', 'ctime_ns'],
            'source_files_and_frontend_match_final_native': True,
            'boundary': 'Initial through final local path/stat snapshots under provider and workspace publication guards; later external writes are outside this check. No rebuild or extraction.'}


def _main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-archive", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--native-archive", type=Path, required=True)
    parser.add_argument("--restore-review", type=Path)
    parser.add_argument("--restore-review-sha256")
    parser.add_argument("--restore-config", type=Path)
    parser.add_argument("--registration", type=Path,
                        default=EVIDENCE / 'resource-storage-registration-v2.json')
    args = parser.parse_args()
    restore_options = [args.restore_review, args.restore_review_sha256, args.restore_config]
    if any(value is not None for value in restore_options) and not all(value is not None for value in restore_options):
        raise ValueError('RESTORE_REVIEW_OPTIONS_MUST_BE_COMPLETE')
    if not args.revision.isascii() or not args.revision.replace("-", "").isalnum():
        raise ValueError("INVALID_REVISION")
    workspace = args.workspace_archive.resolve(strict=True)
    if not workspace.name.endswith(".lqw.zip"):
        raise ValueError("APPLICATION_WORKSPACE_EXPORT_REQUIRED")
    published_dir = RELEASE / args.revision
    if published_dir.exists():
        raise RuntimeError("NEVER_OVERWRITE_EXISTING_DELIVERY")
    # The directory is published atomically only after both archives and the
    # final ledger check succeed. Failed work remains visibly incomplete.
    output_dir = RELEASE / ("." + args.revision + ".partial")
    output_dir.mkdir(parents=True, exist_ok=False)
    manifest_raw = (ROOT / "evidence/build-manifest.json").read_bytes()
    manifest = json.loads(manifest_raw)
    assert build_identity()["source_sha256"] == manifest["source_sha256"]
    for name, digest in manifest["files"].items():
        assert sha(ROOT / name) == digest
    for name, digest in manifest["frontend_files"].items():
        assert sha(ROOT / "web/dist" / name) == digest
    reuse_prepared = None
    if args.restore_review is not None:
        reuse_prepared = restored_validation.prepare(workspace, args.restore_review,
            args.restore_review_sha256, args.restore_config, manifest)
    native = args.native_archive.resolve(strict=True)
    if not native.is_relative_to(RELEASE) or native.suffix != '.zip':
        raise ValueError('NATIVE_ARCHIVE_OUTSIDE_RELEASE')
    with zipfile.ZipFile(native) as native_zip:
        prefix = 'Local Quant Workbench.app/Contents/'
        if json.loads(native_zip.read(prefix + 'Resources/build-manifest.json')) != manifest:
            raise ValueError('NATIVE_ARCHIVE_MANIFEST_MISMATCH')
        executable_sha = zip_sha(native_zip, prefix + 'MacOS/LocalQuantWorkbench')
        if executable_sha != sha(INSTALLED_APP / 'Contents/MacOS/LocalQuantWorkbench'):
            raise ValueError('NATIVE_ARCHIVE_INSTALLED_EXECUTABLE_MISMATCH')
    native_record = {'path': native.relative_to(ROOT).as_posix(), 'sha256': sha(native),
        'bytes': native.stat().st_size, 'build_manifest_sha256': hashlib.sha256(manifest_raw).hexdigest(),
        'executable_sha256': executable_sha, 'source_sha256': manifest['source_sha256']}
    legacy = ROOT / "workspaces/real-pilot-cn-first-bank-2025/exports/workspace-ed39f0d20c7d468c88a91b223fe63d2a.lqw.zip"
    materials, omitted = collect_materials(workspace, legacy)
    resource_evidence = EVIDENCE / ('delivery-resource-' + args.revision)
    resource_evidence.mkdir(exist_ok=False)
    resources.TEMPORARY.mkdir(parents=True, exist_ok=True)
    workspace_reviews = {}
    for index, path in enumerate(sorted({p for p, name in materials if name.endswith('.lqw.zip')})):
        identity_before = {'bytes': path.stat().st_size, 'sha256': sha(path)}
        if path == workspace and reuse_prepared is not None:
            if identity_before != reuse_prepared['archive_identity']:
                raise RuntimeError('RESTORE_ARCHIVE_CHANGED_BEFORE_RESERVATION')
            reserved = reuse_prepared['reserved_bytes']
            stage_id, stage = resources.reserve('delivery_reused_workspace_validation',
                [ROOT / 'workspaces', resources.TEMPORARY], reserved, reserved,
                {'normalised_and_results': 0, 'temporary': reserved, 'backup': reserved},
                {'archive': str(path), **identity_before, 'validation_method': 'reused_restored_files_full_product_validator_v1',
                 'original_database': reuse_prepared['metadata']['database'], 'stable_zip_copy_bytes': 0,
                 'review_path': reuse_prepared['review_path'], 'review_sha256': reuse_prepared['review_sha256']},
                resource_evidence / f'workspace-{index:03}-preflight.json',
                registration_path=args.registration)
            review = restored_validation.validate(reuse_prepared, resources.TEMPORARY,
                lambda raw, member, required: scan_workspace_member(raw, path, identity_before['sha256'], member,
                                                                   require_json=required),
                scan_database)
            review['resource_completion_ref'] = resources.finish(stage_id, stage, review,
                resource_evidence / f'workspace-{index:03}-completion.json')
            workspace_reviews[str(path)] = review
            continue
        measured = resources.workspace_peak(path)
        if {'bytes': path.stat().st_size, 'sha256': sha(path)} != identity_before:
            raise RuntimeError('WORKSPACE_CHANGED_DURING_MEASUREMENT')
        # A private stable ZIP copy binds the subsequent import to the measured
        # identity. Its bytes are reserved before any copy is written.
        reserved = measured['reserved_bytes'] + identity_before['bytes']
        stage_id, stage = resources.reserve('delivery_workspace_validation',
            [ROOT / 'workspaces', resources.TEMPORARY], reserved, reserved,
            {'normalised_and_results': 0, 'temporary': reserved, 'backup': reserved},
            {'archive': str(path), **identity_before, **measured, 'stable_zip_copy_bytes': identity_before['bytes']},
            resource_evidence / f'workspace-{index:03}-preflight.json',
            registration_path=args.registration)
        # On any failure, the durable stage stays active. A dead process or
        # a failed receipt is never taken as proof that its files disappeared.
        with tempfile.TemporaryDirectory(prefix='stable-workspace-', dir=resources.TEMPORARY) as stable_directory:
            stable = Path(stable_directory) / path.name
            if {'bytes': path.stat().st_size, 'sha256': sha(path)} != identity_before:
                raise RuntimeError('WORKSPACE_CHANGED_BEFORE_STABLE_COPY')
            copied_hash, copied_bytes = hashlib.sha256(), 0
            with path.open('rb') as source_stream, stable.open('xb') as target_stream:
                for block in iter(lambda: source_stream.read(1024 * 1024), b''):
                    copied_bytes += len(block)
                    if copied_bytes > identity_before['bytes']:
                        raise RuntimeError('WORKSPACE_COPY_EXCEEDS_RESERVED_BYTES')
                    copied_hash.update(block)
                    target_stream.write(block)
                target_stream.flush(); os.fsync(target_stream.fileno())
            if {'bytes': copied_bytes, 'sha256': copied_hash.hexdigest()} != identity_before:
                raise RuntimeError('WORKSPACE_CHANGED_DURING_STABLE_COPY')
            stable.chmod(0o400)
            review = validate_workspace_archive(stable, temporary_root=resources.TEMPORARY,
                                                source_archive_path=path)
            if review['sha256'] != identity_before['sha256']:
                raise RuntimeError('WORKSPACE_STABLE_COPY_CHANGED')
            review['path'] = str(path)
            review['measured_identity_used_for_import'] = True
        assert sha(path) == identity_before['sha256'] and path.stat().st_size == identity_before['bytes']
        review['bytes'] = identity_before['bytes']
        completion_ref = resources.finish(stage_id, stage, review,
            resource_evidence / f'workspace-{index:03}-completion.json')
        review['resource_completion_ref'] = completion_ref
        workspace_reviews[str(path)] = review
    nested_reviews = list(workspace_reviews.values())
    write_json(output_dir / 'workspace-archive-validation.json', nested_reviews)
    write_json(output_dir / 'excluded-transient-files.json', omitted)
    materials.extend([(output_dir / 'excluded-transient-files.json', 'excluded-transient-files.json'),
                      (output_dir / 'workspace-archive-validation.json', 'workspace-archive-validation.json')])
    materials.extend((p, 'local-quant-workbench/' + p.relative_to(ROOT).as_posix())
                     for p in sorted(resource_evidence.glob('*.json')))
    source = sorted({p for pattern in SOURCE_PATTERNS for p in ROOT.glob(pattern) if p.is_file() and not volatile(p)})
    source_selected = [(p, 'local-quant-workbench/' + p.relative_to(ROOT).as_posix()) for p in source]
    # The small ledger copies keep a fixed path through ZIP directory publication.
    ledger_evidence = RELEASE / (args.revision + '-ledger-evidence')
    ledger_evidence.mkdir(exist_ok=False)
    ledger_snapshot = ledger_evidence / 'in-package'
    ledger_snapshot.mkdir()
    roots = [ledger_root().parent / 'cn-first-listed-bank-2025', ledger_root()]
    raw_members = []
    for root in roots:
        raw_members.extend((root / relative, 'provider-ledgers/' + root.name + '/' + relative)
                           for relative in ledger_source_inventory(root))
    source_bound, source_inventory = resources.compressed_bound(source_selected)
    materials_bound, material_inventory = resources.compressed_bound([*materials, *raw_members])
    # Dynamic allowance for two SQLite snapshots, their full raw inventories,
    # completion reports and archive inventories; not another raw market copy.
    metadata_allowance = (8 * sum((root / 'budget.sqlite3').stat().st_size for root in roots)
                          + 4096 * (len(raw_members) + len(materials) + len(source)) + 32 * 1024**2)
    reserved = source_bound + materials_bound + metadata_allowance
    stage_id, stage = resources.reserve('delivery_final_archives',
        [ROOT / 'workspaces', resources.TEMPORARY, ledger_evidence], metadata_allowance, reserved,
        {'normalised_and_results': 0, 'temporary': reserved, 'backup': reserved},
        {'source_compressed_upper_bytes': source_bound, 'materials_compressed_upper_bytes': materials_bound,
         'metadata_allowance_bytes': metadata_allowance, 'source_inventory': source_inventory,
         'materials_inventory': material_inventory,
         'settled_sidecar': 'Created after stage completion under the same provider locks; no raw files copied.'},
        resource_evidence / 'archive-preflight.json',
        registration_path=args.registration,
        conditional_raw_outputs=[
            {'paths': [str(output_dir / 'source.zip'), str(published_dir / 'source.zip')], 'bytes': source_bound},
            {'paths': [str(output_dir / 'data-results-evidence.zip'), str(published_dir / 'data-results-evidence.zip')],
             'bytes': materials_bound + metadata_allowance}])
    ledger_snapshot_record = snapshot_ledgers(ledger_snapshot)
    ledger_summary = ledger_snapshot_record['ledgers']
    frozen_sources = dict(material_inventory)
    materials.extend((p, 'provider-ledgers/' + p.relative_to(ledger_snapshot).as_posix())
                     for p in sorted(ledger_snapshot.rglob('*')) if p.is_file())
    frozen_sources.update({'provider-ledgers/' + name: item
                          for name, item in ledger_snapshot_record['snapshot_files'].items()})
    for ledger_item in ledger_summary:
        for relative, identity in ledger_item['streamed_raw_files'].items():
            name = 'provider-ledgers/' + ledger_item['archive_root'] + '/' + relative
            if material_inventory.get(name) != identity:
                raise RuntimeError('PROVIDER_CHANGED_SINCE_RESOURCE_PREFLIGHT')
            materials.append((Path(ledger_item['original_root']) / relative, name))
    archive_preflight = resource_evidence / 'archive-preflight.json'
    materials.append((archive_preflight, 'local-quant-workbench/' + archive_preflight.relative_to(ROOT).as_posix()))
    source_record = archive(output_dir / 'source.zip', source_selected,
        frozen_inventory=source_inventory, workspace_reviews=workspace_reviews,
        temporary_root=resources.TEMPORARY, maximum_bytes=source_bound)
    source_record['path'] = (published_dir / 'source.zip').relative_to(ROOT).as_posix()
    material_record = archive(output_dir / 'data-results-evidence.zip', materials,
        frozen_inventory=frozen_sources, workspace_reviews=workspace_reviews,
        temporary_root=resources.TEMPORARY, maximum_bytes=materials_bound + metadata_allowance)
    material_record['path'] = (published_dir / 'data-results-evidence.zip').relative_to(ROOT).as_posix()
    with (roots[0] / 'budget.lock').open('rb') as legacy_lock:
        fcntl.flock(legacy_lock, fcntl.LOCK_EX)
        with ledger() as (db, root), resources.workspace_publish_guards():
            ledger_final_check = verify_ledgers_unchanged(ledger_summary, locks_held=True)
            final_inputs = verify_final_delivery_inputs(manifest, native, native_record,
                output_dir / 'source.zip', source_record,
                output_dir / 'data-results-evidence.zip', material_record)
            delivery = {
                'created_at': stamp(), 'status': 'recoverable_declared_subset; full_historical_market_incomplete',
                'source_identity': manifest['source_sha256'],
                'source_files_and_frontend_match_final_native': final_inputs['source_files_and_frontend_match_final_native'],
                'final_delivery_inputs_check': final_inputs,
                'archives': [source_record, material_record], 'provider_ledger_snapshot': ledger_summary,
                'provider_ledger_final_locked_check': ledger_final_check,
                'provider_snapshot_boundary': 'At package publication; the final archive resource stage is still active in this evidence snapshot.',
                'native_archive': native_record,
                'workspace_archive': {'original_path': str(workspace), 'sha256': sha(workspace)},
                'live_workspaces_included': False, 'sanitized_workspace_exports_included': True,
                'credentials_read_or_exported': False,
                'offline_execution': 'Use the bundled native application and import the workspace archive; no market re-download needed.',
                'source_rebuild_limit': 'Source, locks and compiled frontend included; clean-machine rebuild and offline development dependency installation not claimed.',
            }
            write_json(output_dir / 'delivery-manifest.json', delivery)
            if published_dir.exists():
                raise RuntimeError('NEVER_OVERWRITE_EXISTING_DELIVERY')
            os.rename(output_dir, published_dir)
            completion_ref = resources.write_evidence(resource_evidence / 'archive-completion.json',
                {'stage_id': stage_id, 'published_at': stamp(), 'archives': [source_record, material_record],
                 'delivery_manifest_sha256': sha(published_dir / 'delivery-manifest.json')})
            # A second durable barrier covers sidecar construction even if this process
            # dies. Its own snapshot truthfully contains that pending self-copy stage.
            complete_storage_stage(db, stage_id, resources.completion_verification(stage, [completion_ref]), evidence_root=EVIDENCE)
            sidecar_stage = {**stage, 'created_at': stamp(), 'operation': 'delivery_settled_ledger_snapshot',
                'additional_raw_bytes': metadata_allowance, 'peak_additional_disk_bytes': metadata_allowance,
                'evidence_refs': [completion_ref, *stage['evidence_refs']],
                'categories': {key: {**stage['categories'][key], 'used_bytes': measured['bytes'],
                    'additional_bytes': metadata_allowance if key in {'temporary', 'backup'} else 0}
                    for key, measured in resources.category_reading().items()}}
            sidecar_id = begin_storage_stage(db, sidecar_stage)
            settled = ledger_evidence / 'settled'
            settled.mkdir()
            settled_record = snapshot_ledgers(settled, locks_held=True)
            for copied in settled.rglob('*.sqlite3'):
                if scan_database(copied, copied.name):
                    raise RuntimeError('SETTLED_SIDECAR_SCAN_FAILED')
            settled_files = {p.relative_to(ledger_evidence).as_posix(): {'bytes': p.stat().st_size, 'sha256': sha(p)}
                             for p in sorted(settled.rglob('*')) if p.is_file()}
            sidecar_ref = resources.write_evidence(resource_evidence / 'sidecar-completion.json',
                {'stage_id': sidecar_id, 'finished_at': stamp(), 'settled_files': settled_files,
                 'snapshot_boundary': 'Archive stage completed. This snapshot predates completion of its own sidecar-copy stage.'})
            settled_files = {p.relative_to(ledger_evidence).as_posix(): {'bytes': p.stat().st_size, 'sha256': sha(p)}
                             for p in sorted(settled.rglob('*')) if p.is_file()}
            write_json(published_dir / 'DELIVERY-SETTLED.json', {
                'created_at': stamp(), 'archives': [source_record, material_record],
                'delivery_manifest_sha256': sha(published_dir / 'delivery-manifest.json'),
                'archive_resource_completion': completion_ref,
                'sidecar_resource_completion': sidecar_ref,
                'settled_ledger_directory': ledger_evidence.relative_to(ROOT).as_posix(), 'settled_files': settled_files,
                'settled_snapshot_boundary': 'Archive stage completed, sidecar-copy stage pending inside this evidence snapshot; both completion receipts are bound here. Requests, stops and caches are preserved.',
                'restore_policy': 'Evidence only. Never overwrite a newer live ledger or reset request counters. Frozen account replay needs no provider access.'})
            complete_storage_stage(db, sidecar_id, resources.completion_verification(sidecar_stage, [sidecar_ref]), evidence_root=EVIDENCE)
    print(json.dumps({'source': source_record, 'materials': material_record,
        'delivery_manifest': str(published_dir / 'delivery-manifest.json'),
        'settled_manifest': str(published_dir / 'DELIVERY-SETTLED.json')}), flush=True)


def main():
    import subprocess
    processes = subprocess.check_output(['/bin/ps', '-axo', 'pid=,command='], text=True)
    if any(any(module in line for module in ('-m scripts.resume_historical_market ', '-m scripts.collect_historical_year ',
        '-m scripts.collect_historical_suspensions ', '-m scripts.verify_historical_year ')) for line in processes.splitlines()):
        raise RuntimeError('HISTORICAL_COLLECTOR_STILL_RUNNING')
    # This is a reader of the sealed source. Share the collector's lock but
    # retain its separate prohibition on writing after sealing.
    with (EVIDENCE / 'full-market-write.lock').open('a+b') as market_lock:
        fcntl.flock(market_lock, fcntl.LOCK_EX)
        return _main()


if __name__ == '__main__':
    main()
