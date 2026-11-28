# Point-in-time universe for precision evaluation; its membership is fixed before outcomes.
import json,hashlib
codes=sorted(get_index_stocks('000300.XSHG',date='2011-12-30'))
print('POOL_COUNT',len(codes))
print('POOL',json.dumps(codes))
print('API_FACTOR',str(inspect.signature(get_fundamentals_continuously)))
print('ALG_DATA_PROBE_READY')
