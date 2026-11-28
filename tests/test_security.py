from concurrent.futures import ThreadPoolExecutor
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from lqw.security import CredentialError, Keychain, SessionGuard


class FakeStore:
    def __init__(self):
        self.reference = 'old-account'
        self.changes = []
    def meta(self, key, default=None):
        return self.reference
    def set_meta(self, key, value):
        self.changes.append((key, value))
        self.reference = value


class SessionContracts(unittest.TestCase):
    def setUp(self):
        self.guard = SessionGuard('127.0.0.1:9876')

    def test_nonce_single_use(self):
        nonce = self.guard.bootstrap_nonce
        cookie, csrf = self.guard.exchange(nonce)
        self.assertTrue(cookie and csrf)
        with self.assertRaises(PermissionError):
            self.guard.exchange(nonce)

    def test_concurrent_nonce_has_exactly_one_winner(self):
        nonce = self.guard.bootstrap_nonce
        def exchange(_):
            try:
                return self.guard.exchange(nonce)
            except PermissionError:
                return None
        with ThreadPoolExecutor(max_workers=8) as executor:
            values = list(executor.map(exchange, range(8)))
        self.assertEqual(len([value for value in values if value]), 1)

    def test_precise_host_origin_csrf_and_cookie(self):
        cookie, csrf = self.guard.exchange(self.guard.bootstrap_nonce)
        good = {'host': self.guard.host, 'origin': self.guard.origin, 'method': 'POST', 'cookie': cookie, 'csrf': csrf}
        self.assertIsNotNone(self.guard.request_allowed(**good))
        for changed in ({'host': 'localhost:9876'}, {'origin': 'http://attacker.invalid'}, {'origin': None},
                        {'csrf': ''}, {'csrf': 'wrong'}, {'cookie': 'wrong'}):
            with self.assertRaises(PermissionError):
                self.guard.request_allowed(**{**good, **changed})

    def test_get_with_no_origin_still_needs_cookie(self):
        with self.assertRaises(PermissionError):
            self.guard.request_allowed(host=self.guard.host, origin=None, method='GET', cookie=None, csrf=None)
        cookie, _ = self.guard.exchange(self.guard.bootstrap_nonce)
        self.assertIsNotNone(self.guard.request_allowed(host=self.guard.host, origin=None, method='GET', cookie=cookie, csrf=None))

    def test_unicode_nonce_and_csrf_fail_as_permissions(self):
        with self.assertRaises(PermissionError):
            self.guard.exchange('中文')
        cookie, _ = self.guard.exchange(self.guard.bootstrap_nonce)
        with self.assertRaises(PermissionError):
            self.guard.request_allowed(host=self.guard.host, origin=self.guard.origin, method='POST', cookie=cookie, csrf='中文')

    def test_expired_bootstrap_and_session(self):
        self.guard.bootstrap_expires = 0
        with self.assertRaises(PermissionError):
            self.guard.exchange(self.guard.bootstrap_nonce)
        nonce = self.guard.renew_bootstrap()
        cookie, _ = self.guard.exchange(nonce)
        self.guard.sessions[cookie].expires = 0
        with self.assertRaises(PermissionError):
            self.guard.validate(cookie)


class KeychainMockContracts(unittest.TestCase):
    """Every OS credential access is patched; these tests never touch a keychain."""
    token = 'synthetic-token-only-0123456789'

    def setUp(self):
        self.store = FakeStore()
        self.chain = Keychain(self.store)
        self.platform_patch = patch('lqw.security.platform.system', return_value='Darwin')
        self.platform_patch.start()
        self.run_patch = patch('lqw.security.subprocess.run', side_effect=AssertionError('unmocked credential subprocess prohibited'))
        self.run = self.run_patch.start()
        self.library_patch = patch('lqw.security.ctypes.CDLL', side_effect=AssertionError('unmocked Keychain write prohibited'))
        self.library = self.library_patch.start()
        self.addCleanup(self.library_patch.stop)
        self.addCleanup(self.run_patch.stop)
        self.addCleanup(self.platform_patch.stop)

    def test_get_only_uses_account_and_service_in_args(self):
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 0, (self.token + '\n').encode(), b'')
        self.assertEqual(self.chain.get(), self.token)
        args = self.run.call_args.args[0]
        self.assertNotIn(self.token, ' '.join(args))
        self.assertIn('-w', args)
        self.assertEqual(self.store.changes, [])

    def test_status_does_not_request_secret(self):
        self.run.side_effect = None
        self.run.return_value = subprocess.CompletedProcess([], 0, b'metadata', b'')
        result = self.chain.status()
        self.assertTrue(result['configured'])
        self.assertNotIn('-w', self.run.call_args.args[0])
        self.assertNotIn(self.token, repr(result))

    def test_missing_locked_denied_unknown_are_distinct_and_keep_old(self):
        self.run.side_effect = None
        for stderr, expected in [(b'could not be found', 'TOKEN_MISSING'),
                                 (b'User interaction is not allowed', 'KEYCHAIN_LOCKED'),
                                 (b'User denied authorization', 'KEYCHAIN_DENIED'),
                                 (b'unrecognized OS result', 'KEYCHAIN_UNVERIFIED')]:
            self.run.return_value = subprocess.CompletedProcess([], 1, b'', stderr + b' synthetic-secret')
            with self.assertRaises(CredentialError) as caught:
                self.chain.get()
            self.assertEqual(caught.exception.code, expected)
            self.assertNotIn('synthetic-secret', str(caught.exception))
            self.assertEqual(self.store.reference, 'old-account')
            self.assertEqual(self.store.changes, [])

    def test_timeout_is_not_token_missing(self):
        self.run.side_effect = subprocess.TimeoutExpired('synthetic command', 30)
        with self.assertRaises(CredentialError) as caught:
            self.chain.get()
        self.assertEqual(caught.exception.code, 'KEYCHAIN_TIMEOUT')
        self.assertEqual(self.store.reference, 'old-account')

    def fake_library(self, result):
        library = MagicMock()
        library.SecKeychainAddGenericPassword.return_value = result
        self.library.side_effect = None
        self.library.return_value = library
        return library

    def test_write_failure_keeps_old_reference(self):
        self.fake_library(-25293)
        with self.assertRaises(CredentialError) as caught:
            self.chain.save_verified(self.token)
        self.assertEqual(caught.exception.code, 'KEYCHAIN_WRITE_FAILED')
        self.assertEqual(self.store.reference, 'old-account')
        self.assertEqual(self.store.changes, [])

    def test_readback_failure_keeps_old_reference(self):
        self.fake_library(0)
        with patch.object(self.chain, 'get', return_value='different synthetic value'):
            with self.assertRaises(CredentialError) as caught:
                self.chain.save_verified(self.token)
        self.assertEqual(caught.exception.code, 'KEYCHAIN_READBACK_FAILED')
        self.assertEqual(self.store.reference, 'old-account')
        self.assertEqual(self.store.changes, [])

    def test_reference_switch_happens_only_after_successful_readback(self):
        self.fake_library(0)
        def readback(account):
            self.assertTrue(account.startswith('candidate-'))
            self.assertEqual(self.store.reference, 'old-account')
            return self.token
        with patch.object(self.chain, 'get', side_effect=readback):
            result = self.chain.save_verified(self.token)
        self.assertEqual(self.store.reference, result['reference'])
        self.assertEqual(len(self.store.changes), 1)
        self.assertNotIn(self.token, repr(result))
        self.run.assert_not_called()

    def test_nonmac_has_no_plaintext_fallback(self):
        with patch('lqw.security.platform.system', return_value='Linux'):
            with self.assertRaises(CredentialError):
                self.chain.get()
            with self.assertRaises(CredentialError):
                self.chain.save_verified(self.token)
        self.run.assert_not_called()
        self.library.assert_not_called()
