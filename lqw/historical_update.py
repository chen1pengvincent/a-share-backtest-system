"""Immutable acquisition versions over the existing user-wide provider ledger.

A version is an explicit new observation, never a reset of requests or failures.
Resuming the same plan replays successful cache entries and retains every run.
"""
from datetime import datetime, time, timezone
from pathlib import Path
from . import _filelock as fcntl
import json
import re
from zoneinfo import ZoneInfo

from .data import API_FIELDS, canonical
from .akshare_provider import ProviderError
from .multiyear_provider import PROGRAMME, digest, now, ledger, budget_atomic

VERSION = 'lqw-historical-update-plan-v1'


def _tables(db):
    db.executescript('''
      CREATE TABLE IF NOT EXISTS historical_observations
        (id TEXT PRIMARY KEY, payload TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS historical_observation_requests
        (provider TEXT, base_key TEXT, observation TEXT, request_key TEXT,
         PRIMARY KEY(provider,base_key,observation));
      CREATE TRIGGER IF NOT EXISTS observations_no_update BEFORE UPDATE ON historical_observations
        BEGIN SELECT RAISE(ABORT,'OBSERVATION_IMMUTABLE'); END;
      CREATE TRIGGER IF NOT EXISTS observations_no_delete BEFORE DELETE ON historical_observations
        BEGIN SELECT RAISE(ABORT,'OBSERVATION_IMMUTABLE'); END;
      CREATE TABLE IF NOT EXISTS historical_function_runs
        (sequence INTEGER PRIMARY KEY,id TEXT UNIQUE NOT NULL,base_key TEXT NOT NULL,observation TEXT NOT NULL,payload TEXT NOT NULL);
      CREATE TRIGGER IF NOT EXISTS historical_function_runs_no_update BEFORE UPDATE ON historical_function_runs
        BEGIN SELECT RAISE(ABORT,'FUNCTION_RUN_IMMUTABLE'); END;
      CREATE TRIGGER IF NOT EXISTS historical_function_runs_no_delete BEFORE DELETE ON historical_function_runs
        BEGIN SELECT RAISE(ABORT,'FUNCTION_RUN_IMMUTABLE'); END;
      CREATE TABLE IF NOT EXISTS historical_daily_observation_slots
        (provider TEXT,base_key TEXT,business_date TEXT,refresh_time TEXT,observation TEXT,
         PRIMARY KEY(provider,base_key,business_date));
      CREATE TRIGGER IF NOT EXISTS daily_observation_slots_no_update BEFORE UPDATE ON historical_daily_observation_slots
        BEGIN SELECT RAISE(ABORT,'DAILY_OBSERVATION_IMMUTABLE'); END;
      CREATE TRIGGER IF NOT EXISTS daily_observation_slots_no_delete BEFORE DELETE ON historical_daily_observation_slots
        BEGIN SELECT RAISE(ABORT,'DAILY_OBSERVATION_IMMUTABLE'); END;
    ''')


def full_tushare_call(request):
    return {**request, 'fields': request.get('fields', API_FIELDS[request['api']]),
            'provider': 'tushare', 'programme_sha256': PROGRAMME}


def checked_plan(value):
    if not isinstance(value, dict) or value.get('schema_version') != VERSION:
        raise ProviderError('OBSERVATION_PLAN_SCHEMA')
    if value.get('programme_sha256') != PROGRAMME or not value.get('reason'):
        raise ProviderError('OBSERVATION_PROGRAMME_OR_REASON')
    after = datetime.fromisoformat(value['observe_not_before'])
    if after.tzinfo is None or after > datetime.now(timezone.utc):
        raise ProviderError('OBSERVATION_TIME_INVALID')
    if not isinstance(value.get('requests'), list) or not value['requests']:
        raise ProviderError('OBSERVATION_REQUESTS_EMPTY')
    daily = value.get('daily_refresh')
    if daily is not None:
        if (not isinstance(daily,dict) or set(daily) != {'business_date','refresh_time'}
                or not isinstance(daily['refresh_time'],str)
                or not re.fullmatch(r'(?:1[5-9]|20):[0-5]\d|21:[0-2]\d',daily['refresh_time'])):
            raise ProviderError('DAILY_OBSERVATION_WINDOW_INVALID')
        from datetime import date
        day = date.fromisoformat(daily['business_date'])
        expected = datetime.combine(day,time.fromisoformat(daily['refresh_time']),ZoneInfo('Asia/Shanghai'))
        if day.isoformat() != daily['business_date'] or after != expected:
            raise ProviderError('DAILY_OBSERVATION_WINDOW_INVALID')
    keys = []
    for row in value['requests']:
        if set(row) != {'provider', 'request', 'refresh'} or type(row['refresh']) is not bool:
            raise ProviderError('OBSERVATION_REQUEST_SCHEMA')
        request = row['request']
        if row['provider'] == 'tushare':
            if (not isinstance(request,dict) or not {'api','params','limit'} <= set(request)
                    or set(request) - {'api','params','limit','fields'} or request['api'] not in API_FIELDS):
                raise ProviderError('OBSERVATION_TUSHARE_REQUEST')
            if 'fields' in request:
                fields = request['fields'].split(',') if isinstance(request['fields'],str) else []
                # API_FIELDS supplies defaults, not the provider's full field
                # catalogue. Explicit callers bind their exact ordered fields.
                if not fields or len(fields) != len(set(fields)) or any(not re.fullmatch(r'[a-z][a-z0-9_]*',field) for field in fields):
                    raise ProviderError('OBSERVATION_TUSHARE_FIELDS')
        elif row['provider'] == 'akshare':
            from .multiyear_provider import FUNCTIONS
            if set(request) != {'function', 'params'} or request['function'] not in FUNCTIONS:
                raise ProviderError('OBSERVATION_AKSHARE_REQUEST')
        else:
            raise ProviderError('OBSERVATION_PROVIDER')
        if daily is not None and (row['provider'] != 'tushare' or row['refresh'] is not True):
            raise ProviderError('DAILY_OBSERVATION_REQUEST_INVALID')
        keys.append(digest(canonical(full_tushare_call(request) if row['provider']=='tushare'
                                     else {'provider': row['provider'], 'request': request})))
    if len(keys) != len(set(keys)):
        raise ProviderError('OBSERVATION_DUPLICATE_REQUEST')
    return digest(canonical(value))


def register_plan(db, value):
    identity = checked_plan(value)
    _tables(db)
    payload = canonical(value).decode()
    old = db.execute('SELECT payload FROM historical_observations WHERE id=?', (identity,)).fetchone()
    if old and old[0] != payload:
        raise ProviderError('OBSERVATION_PLAN_CHANGED')
    slots = []
    if value.get('daily_refresh'):
        daily = value['daily_refresh']
        for row in value['requests']:
            base = digest(canonical(full_tushare_call(row['request'])))
            slot = ('tushare',base,daily['business_date'],daily['refresh_time'],identity)
            prior = db.execute('SELECT refresh_time,observation FROM historical_daily_observation_slots '
                               'WHERE provider=? AND base_key=? AND business_date=?',slot[:3]).fetchone()
            if prior is not None and tuple(prior) != slot[3:]:
                raise ProviderError('DAILY_OBSERVATION_WINDOW_ALREADY_FIXED')
            slots.append(slot)
    db.execute('INSERT OR IGNORE INTO historical_observations VALUES(?,?)', (identity, payload))
    db.executemany('INSERT OR IGNORE INTO historical_daily_observation_slots VALUES(?,?,?,?,?)',slots)
    db.commit()
    return identity


def _plan(db, observation):
    # Calling the provider directly with an arbitrary new key cannot reset retries.
    try:
        old = db.execute('SELECT payload FROM historical_observations WHERE id=?', (observation,)).fetchone()
    except Exception as exc:
        raise ProviderError('OBSERVATION_NOT_REGISTERED') from exc
    if not old or digest(old[0].encode()) != observation:
        raise ProviderError('OBSERVATION_NOT_REGISTERED')
    return json.loads(old[0])


def require_observation_call(db, observation, provider, request):
    plan = _plan(db, observation)
    if {'provider': provider, 'request': request, 'refresh': True} not in plan['requests']:
        raise ProviderError('OBSERVATION_CALL_NOT_REGISTERED')


def bind_observation(db, observation, provider, base_key, key, *, http=False):
    plan = _plan(db, observation)
    if not http and not any(row['provider'] == provider and row['refresh'] and
            digest(canonical(full_tushare_call(row['request']))) == base_key for row in plan['requests']):
        raise ProviderError('OBSERVATION_CALL_NOT_REGISTERED')
    old = db.execute('SELECT request_key FROM historical_observation_requests '
                     'WHERE provider=? AND base_key=? AND observation=?',
                     (provider, base_key, observation)).fetchone()
    if old:
        if old[0] != key:
            raise ProviderError('OBSERVATION_REQUEST_CHANGED')
        if db.execute('SELECT 1 FROM cache WHERE key=?',(key,)).fetchone():
            return  # A failed newer refresh cannot disable old successful replay.
    # A failed/in-flight older observation must be resumed under its original
    # two-attempt allowance. Changing the version cannot evade that limit.
    previous = [base_key] + [r[0] for r in db.execute(
        'SELECT request_key FROM historical_observation_requests WHERE provider=? AND base_key=?', (provider, base_key))]
    for prior_key in previous:
        if prior_key == key:
            continue  # Resuming this exact observation retains its own retry cap.
        latest = db.execute('SELECT receipt FROM attempts WHERE provider=? AND request_key=? ORDER BY rowid DESC LIMIT 1',
                            (provider, prior_key)).fetchone()
        cached = db.execute('SELECT receipt FROM cache WHERE key=?', (prior_key,)).fetchone()
        # A retained earlier success is still replayable, but it cannot hide a
        # later failed or interrupted retry when authorizing a new observation.
        if latest and (not cached or latest[0] is None or latest[0] != cached[0]):
            raise ProviderError('PREVIOUS_OBSERVATION_UNRESOLVED_RESUME_OR_REVIEW')
    db.execute('INSERT OR IGNORE INTO historical_observation_requests VALUES(?,?,?,?)', (provider, base_key, observation, key))
    db.commit()


def record_function_run(db, observation, function, params, status, *, receipt_id=None):
    _tables(db)
    payload={'at':now(),'function':function,'params':params,'observation':observation or 'original',
             'status':status,'receipt_id':receipt_id}
    raw=canonical(payload);base=digest(canonical({'function':function,'params':params}))
    db.execute('INSERT INTO historical_function_runs(id,base_key,observation,payload) VALUES(?,?,?,?)',
        (digest(raw),base,observation or 'original',raw.decode()))
    db.commit()


def prepare_function_observation(db, observation, function, params):
    """HTTP success does not imply that the enclosing parser succeeded."""
    _tables(db)
    base=digest(canonical({'function':function,'params':params}))
    existing=db.execute('SELECT 1 FROM historical_function_runs WHERE base_key=?',(base,)).fetchone()
    if not existing:
        # Initial adoption retains prior parser failures already saved by the
        # provider. No market requests or successful-cache fabrication.
        prior={}
        for row in db.execute("SELECT path FROM artifacts WHERE path LIKE '%.receipt.json'"):
            path=Path(row[0])
            if not path.is_file():continue
            value=json.loads(path.read_bytes());call=value.get('call',{})
            if call.get('function')==function and call.get('params')==params and 'http_receipts' in value:
                from .multiyear_provider import validate_akshare
                validate_akshare(value,path.parent);prior[value['id']]=value
        for value in sorted(prior.values(),key=lambda value:datetime.fromisoformat(value['finished_at']).timestamp()):
            record_function_run(db,value['call'].get('observation_version'),function,params,value['status'],receipt_id=value['id'])
    last={}
    for row in db.execute('SELECT observation,payload FROM historical_function_runs WHERE base_key=? ORDER BY sequence',(base,)):
        last[row[0]]=json.loads(row[1])
    current=observation or 'original'
    unresolved=any(value['status']!='success' for key,value in last.items() if key!=current)
    if unresolved and last.get(current,{}).get('status')!='success':
        raise ProviderError('PREVIOUS_FUNCTION_OBSERVATION_UNRESOLVED')
    record_function_run(db,observation,function,params,'running')
    return not unresolved


def latest_closed(calendar_rows, captured_at, *, exchange):
    """Infer a cutoff only from a complete dated calendar through observation day."""
    stamp = datetime.fromisoformat(captured_at)
    if stamp.tzinfo is None:
        raise ProviderError('LATEST_CAPTURE_TIMEZONE_REQUIRED')
    stamp = stamp.astimezone(ZoneInfo('Asia/Shanghai'))
    today = stamp.date().isoformat()
    rows = {}
    for row in calendar_rows:
        if row['exchange'] != exchange:
            continue
        day = row['cal_date']
        day = day[:4] + '-' + day[4:6] + '-' + day[6:] if len(day) == 8 else day
        from datetime import date
        if date.fromisoformat(day).isoformat() != day:
            raise ProviderError('LATEST_CALENDAR_DATE_INVALID')
        if day in rows or type(row['is_open']) is not int or row['is_open'] not in (0, 1):
            raise ProviderError('LATEST_CALENDAR_DUPLICATE_OR_UNKNOWN')
        rows[day] = row['is_open']
    if today not in rows:
        raise ProviderError('LATEST_CALENDAR_DOES_NOT_REACH_OBSERVATION')
    closed = [d for d, opened in rows.items() if opened and (d < today or d == today and stamp.time() >= time(15))]
    if not closed:
        raise ProviderError('LATEST_CALENDAR_HAS_NO_CLOSED_DAY')
    last = max(closed)
    from datetime import date, timedelta
    cursor = date.fromisoformat(last)
    while cursor <= stamp.date():
        if cursor.isoformat() not in rows:
            raise ProviderError('LATEST_CALENDAR_GAP')
        cursor += timedelta(days=1)
    return {'exchange': exchange, 'captured_at': captured_at, 'last_closed_day': last,
            'boundary': 'provider_calendar_and_15_00_Asia_Shanghai_cutoff_not_intraday_quote_availability'}


def checked_latest_evidence(value):
    """The displayed cutoff is derived from actual retained calendar bodies."""
    from .multiyear_provider import validate_tushare
    import hashlib
    observations=value.get('observations',[])
    if {row.get('exchange') for row in observations}!={'SSE','SZSE'} or len(observations)!=2:
        raise ProviderError('LATEST_EXCHANGE_EVIDENCE_REQUIRED')
    for observation in observations:
        reference=observation['receipt'];path=Path(reference['path'])
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=reference['sha256']:
            raise ProviderError('LATEST_RECEIPT_CHANGED')
        source=json.loads(raw)
        if (source.get('id')!=digest(canonical({key:item for key,item in source.items() if key!='id'}))
            or source.get('id')!=observation['receipt_id'] or source['call']['api']!='trade_cal'
            or source['call']['params'].get('exchange')!=observation['exchange']):
            raise ProviderError('LATEST_RECEIPT_SCOPE')
        validate_tushare(source,path.parent,source['call'])
        if source['result']['at_limit'] or not source['result']['accepted']:
            raise ProviderError('LATEST_CALENDAR_NOT_COMPLETE')
        expected=latest_closed(source['result']['rows'],source['finished_at'],exchange=observation['exchange'])
        if any(observation.get(key)!=item for key,item in expected.items()) or expected['last_closed_day']!=value['latest_closed_day']:
            raise ProviderError('LATEST_CUTOFF_NOT_REPRODUCIBLE')
    return value


def run_plan(plan, directory, *, token, root=None, stop_at, cancelled=lambda: False, transport=None, progress=lambda value:None):
    from .multiyear_provider import request_tushare, collect_akshare
    identity = checked_plan(plan)
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'update.lock').open('a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with ledger(root) as (db, _):
            register_plan(db, plan)
            target = directory / 'plan.json'
            if target.exists() and target.read_bytes() != canonical(plan):
                raise ProviderError('UPDATE_DIRECTORY_ALREADY_BOUND')
            if not target.exists():
                budget_atomic(db, target, canonical(plan))
        run = {'plan_id': identity, 'started_at': now(), 'completed': [], 'status': 'running'}
        try:
            for index, row in enumerate(plan['requests']):
                if cancelled():
                    run['status'] = 'cancelled'
                    break
                ceiling=plan.get('maximum_output_bytes')
                if ceiling is not None:
                    if type(ceiling) is not int or ceiling < 40_000_000:
                        raise ProviderError('OBSERVATION_OUTPUT_BOUND_INVALID')
                    used=sum(p.stat().st_size for p in directory.rglob('*') if p.is_file())
                    if used + (40_000_000 if row['provider']=='tushare' else 220_000_000) > ceiling:
                        raise ProviderError('OBSERVATION_OUTPUT_BOUND_REACHED')
                observation = identity if row['refresh'] else None
                request = row['request']
                if row['provider'] == 'tushare':
                    fields = {**API_FIELDS,request['api']:request['fields']} if 'fields' in request else None
                    result = request_tushare(token, {key:request[key] for key in ('api','params','limit')}, directory / 'primary', root=root,
                        observation=observation, attempt_checkpoint=stop_at, transport=transport,fields=fields)
                    acceptable = result.get('result', {}).get('accepted') and not result.get('result', {}).get('at_limit')
                else:
                    result = collect_akshare(request['function'], request['params'], directory / 'secondary',
                                            root=root, observation=observation)
                    acceptable = result['status'] == 'success'
                run['completed'].append({'index': index, 'receipt_id': result['id'], 'status': result['status'],
                    'captured_at': result['finished_at'], 'acceptable': bool(acceptable)})
                progress({'completed':index+1,'total':len(plan['requests']),'status':result['status']})
                if not acceptable:
                    run.update(status='blocked', reason='source_failure_or_truncation_requires_explicit_refinement')
                    break
            else:
                run['status'] = 'completed'
        except BaseException as exc:
            run.update(status='interrupted' if isinstance(exc, (KeyboardInterrupt, SystemExit)) else 'blocked',
                       reason=str(exc) if isinstance(exc, ProviderError) else type(exc).__name__)
            raise
        finally:
            run['finished_at'] = now()
            raw = canonical(run)
            with ledger(root) as (db, _):
                budget_atomic(db, directory / 'runs' / (digest(raw) + '.json'), raw)
        return run
