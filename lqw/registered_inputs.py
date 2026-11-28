"""Input dependencies of the frozen round-four strategy source, by case."""
from datetime import date
from hashlib import sha256


SOURCE_SHA256 = '7706ca00918dd31319f521515a06f906e206fd59e4c4c02f6fc0d925bd4fbbba'
PRICE_CASES = {'R4_01_CHANNEL55','R4_02_RSI2','R4_03_REV5','R4_05_DOWNSIDE60',
               'R4_06_VOLUME_EVENT','R4_07_ROT120_20','R4_08_RANGE20'}
VALUE_CASE = 'R4_04_VALUE_BLEND'
LIQUIDITY_SOURCE_SHA256 = '4d89e118bb266f8d113d02427657740348c2f90e08c3c38d2c8a7593200519d8'


INDICATOR_FAMILIES = {'IND_01_KDJ_DAILY','IND_02_KDJ_WEEKLY','IND_03_MACD_KDJ_RESONANCE'}
INDICATOR_SOURCE_SHA256 = '177b542fa558d20295439d88e5f6b27b52b1b3acb996c68448f48ac392e69c3e'


def registered_case(spec):
    if spec.get('kind') != 'python':
        return None
    digest = sha256(spec['source'].encode()).hexdigest()
    if digest == INDICATOR_SOURCE_SHA256:
        case=spec.get('parameters',{}).get('case',{})
        return case if case.get('id') in INDICATOR_FAMILIES else None
    if digest == LIQUIDITY_SOURCE_SHA256:
        case = spec.get('parameters',{}).get('case',{})
        return case if case.get('id') == 'PXVOL10' else None
    for key, registered, frequency, window in (
        ('eef2aad92e0be021b2328cc8c91e968b518ff62fe8a50e527c5689e0965dbecf','S04_MOM_ROT','monthly',280),
        ('6ea814a5e3ce7d73d9136dc00b04d23fd6669247de7459e11edb0eac64a4f6f3','S05_VALUE','quarterly_month_start',0)):
        if digest == key and spec['parameters'].get('case_id') == registered:
            return {'id': registered, 'frequency': frequency, 'window': window}
    if digest != SOURCE_SHA256:
        return None
    case = spec.get('parameters',{}).get('case',{})
    if case.get('id') in PRICE_CASES | {VALUE_CASE}:
        return case
    return None


def reads_market(parameters, day, previous, case=None):
    if day > parameters['last_signal']:
        return False
    descriptor=case or parameters['case']
    if descriptor['id'] in INDICATOR_FAMILIES:
        return descriptor['frequency']=='daily' or day in parameters['week_ends']
    frequency = descriptor['frequency']
    if frequency in ('monthly','quarterly_month_start'):
        first = previous is None or previous < parameters['signal_start'] or day[:7] != previous[:7]
        return first and (frequency=='monthly' or day[5:7] in ('01','04','07','10'))
    if previous is None or previous < parameters['signal_start'] or frequency == 'daily':
        return True
    if frequency == 'weekly':
        return (date.fromisoformat(day).toordinal()-1)//7 != (date.fromisoformat(previous).toordinal()-1)//7
    return (day[:4],(int(day[5:7])-1)//3) != (previous[:4],(int(previous[5:7])-1)//3)
