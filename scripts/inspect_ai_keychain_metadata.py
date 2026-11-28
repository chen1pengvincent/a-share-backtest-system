"""Read only two scoped items' metadata; never request password bytes or edit ACLs."""
from __future__ import annotations

import ctypes as C
import hashlib
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from attended_permissions import ROOT, PLAN, SOURCE, read_ledger, verify_fixed_app, utcnow
from lqw.ai_budget import ANCHOR_SERVICE, ANCHOR_ACCOUNT, KEY_SERVICE
from lqw.store import digest


def inspect_items(items):
    security = C.CDLL('/System/Library/Frameworks/Security.framework/Security')
    cf = C.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    ptr, status = C.c_void_p, C.c_int32
    outptr = C.POINTER(ptr)

    def bind(lib, name, args, result):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
        return fn

    disable = bind(security, 'SecKeychainSetUserInteractionAllowed', [C.c_ubyte], status)
    find = bind(security, 'SecKeychainFindGenericPassword',
                [ptr, C.c_uint32, C.c_char_p, C.c_uint32, C.c_char_p, ptr, ptr, outptr], status)
    keychain = bind(security, 'SecKeychainItemCopyKeychain', [ptr, outptr], status)
    state = bind(security, 'SecKeychainGetStatus', [ptr, C.POINTER(C.c_uint32)], status)
    access = bind(security, 'SecKeychainItemCopyAccess', [ptr, outptr], status)
    acls = bind(security, 'SecAccessCopyACLList', [ptr, outptr], status)
    contents = bind(security, 'SecACLCopyContents', [ptr, outptr, outptr, C.POINTER(C.c_uint16)], status)
    authorizations = bind(security, 'SecACLCopyAuthorizations', [ptr], ptr)
    # Read-only diagnostic SPI verified against Apple's published source.
    # This script is not packaged in the app; absence is reported, never bypassed.
    validate = (bind(security, 'SecTrustedApplicationValidateWithPath', [ptr, C.c_char_p], status)
                if hasattr(security, 'SecTrustedApplicationValidateWithPath') else None)
    candidates = {
        'current_43c': Path('/Applications/Local Quant Workbench.app'),
        'previous_004': ROOT / 'releases/0.2.0-before-ai-lock-fix/installed-app-004.app',
        'previous_915': ROOT / 'releases/0.2.0-before-local-draft-fix/installed-app-915.app',
    }
    count = bind(cf, 'CFArrayGetCount', [ptr], C.c_long)
    element = bind(cf, 'CFArrayGetValueAtIndex', [ptr, C.c_long], ptr)
    string = bind(cf, 'CFStringGetCString', [ptr, C.c_void_p, C.c_long, C.c_uint32], C.c_ubyte)
    typeid = bind(cf, 'CFGetTypeID', [ptr], C.c_ulong)
    stringid = bind(cf, 'CFStringGetTypeID', [], C.c_ulong)
    release = bind(cf, 'CFRelease', [ptr], None)

    if disable(False):
        raise RuntimeError('Could not disable interaction; no item inspected')

    reports = []
    for label, service, account in items:
        owned = []
        row = {'item': label, 'service': service, 'account_sha256': hashlib.sha256(account.encode()).hexdigest()}
        reports.append(row)
        try:
            ref = ptr()
            sb, ab = service.encode(), account.encode()
            row['find_status'] = find(None, len(sb), sb, len(ab), ab, None, None, C.byref(ref))
            if row['find_status']:
                continue
            owned.append(ref)
            kc = ptr()
            row['keychain_lookup_status'] = keychain(ref, C.byref(kc))
            if not row['keychain_lookup_status']:
                owned.append(kc)
                flags = C.c_uint32()
                row['keychain_status_code'] = state(kc, C.byref(flags))
                if not row['keychain_status_code']:
                    row['keychain_unlocked'] = bool(flags.value & 1)
                    row['keychain_readable'] = bool(flags.value & 2)
            ar = ptr()
            row['access_metadata_status'] = access(ref, C.byref(ar))
            if row['access_metadata_status']:
                continue
            owned.append(ar)
            acl_array = ptr()
            row['acl_list_status'] = acls(ar, C.byref(acl_array))
            if row['acl_list_status']:
                continue
            owned.append(acl_array)
            row['acls'] = []
            for i in range(count(acl_array)):
                acl = element(acl_array, i)
                app_array, description, flags = ptr(), ptr(), C.c_uint16()
                item = {'index': i}
                row['acls'].append(item)
                code = contents(acl, C.byref(app_array), C.byref(description), C.byref(flags))
                item['contents_status'] = code
                if app_array:
                    owned.append(app_array)
                if description:
                    owned.append(description)
                if not code:
                    item['application_list_is_null'] = not bool(app_array)
                    item['trusted_application_count'] = count(app_array) if app_array else None
                    item['prompt_selector'] = flags.value
                    if app_array and validate:
                        item['application_identity_checks'] = []
                        for n in range(count(app_array)):
                            app_ref = element(app_array, n)
                            item['application_identity_checks'].append({
                                'index': n,
                                'status_by_build': {name: validate(app_ref, str(path).encode())
                                                    for name, path in candidates.items() if path.exists()},
                            })
                    else:
                        item['application_identity_check_available'] = validate is not None
                tags = authorizations(acl)
                if tags:
                    owned.append(tags)
                    item['authorization_tags'] = []
                    for j in range(count(tags)):
                        tag = element(tags, j)
                        if typeid(tag) != stringid():
                            item['authorization_tags'].append('NON_STRING_TAG')
                            continue
                        buf = C.create_string_buffer(512)
                        if string(tag, buf, len(buf), 0x08000100):
                            value = buf.value.decode('utf-8')
                            # Authorization identifiers only, no ACL descriptions or app data.
                            item['authorization_tags'].append(value if value.isascii() and len(value) < 200 else 'UNEXPECTED_TAG')
        finally:
            for value in reversed(owned):
                release(value)
    return reports


def main():
    verify_fixed_app()
    plan = json.loads(PLAN.read_text())
    before = read_ledger(plan)
    report = {'schema': 'lqw-keychain-metadata-v1', 'started_at_utc': utcnow().isoformat(),
              'source_sha256': SOURCE, 'password_bytes_requested': False, 'prompts_allowed': False,
              'keychain_writes': 0, 'acl_modified': False, 'model_requests': 0,
              'user_confirmation_reference': 'user-20261009-password-always-allow-continue'}
    report['items'] = inspect_items([
        ('budget_anchor', ANCHOR_SERVICE, ANCHOR_ACCOUNT),
        ('selected_ai_key', KEY_SERVICE, before['policy']['credential_account']),
    ])
    after = read_ledger(plan)
    report.update(ended_at_utc=utcnow().isoformat(), ledger_unchanged=before == after,
                  ledger_sha256=digest(after), request_count=len(after['attempts']),
                  charged_nanos=sum(x['charged_nanos'] for x in after['attempts']))
    path = ROOT / 'evidence/round2' / ('keychain-metadata-' + uuid.uuid4().hex + '.json')
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'report': str(path), **report}, ensure_ascii=False))


if __name__ == '__main__':
    main()
