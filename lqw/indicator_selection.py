"""Registered multi-frequency validation strategies. The engine supplies only as-of indicator observations."""
def evaluate(context,parameters,state):
    day=context['date']
    family=parameters['case']['id']
    active=day<=parameters['last_signal'] and (family=='IND_01_KDJ_DAILY' or day in parameters['week_ends'])
    if not active:
        return {'candidates':[],'exits':[],'state':{'date':day,'rebalance':False,'selected':(state or {}).get('selected',[])}}
    ranked=[]; rejected={}
    for sid in context['securities']:
        row=context['current'].get(sid)
        if not row or context['membership'][sid]['status']!='included' or any(row.get(k) is not False for k in ('st','delisting','suspended')):
            rejected[sid]='eligibility';continue
        ind=row.get('technical') or {}
        score=ind.get('week_j') if family=='IND_02_KDJ_WEEKLY' else ind.get('daily_j')
        if score is None or family=='IND_03_MACD_KDJ_RESONANCE' and not ind.get('weekly_bull'):
            rejected[sid]='warmup_or_filter';continue
        ranked.append((score,sid))
    ranked.sort()
    chosen=[sid for _,sid in ranked[:5]]
    result={'date':day,'rebalance':True,'selected':chosen,'scores':[[str(-score),sid] for score,sid in ranked],'rejected':rejected}
    candidates=[]
    if context['phase']=='new_opportunities':
        for score,sid in ranked[:5]:
            row=context['current'][sid]
            candidates.append({'security_id':sid,'score':str(-score),'target_weight':str(1.0/len(chosen)),
                         'anchors':{'signal_date':day,'signal_low':row['low'],'signal_close':row['close']},'reason':family})
    return {'candidates':candidates,'exits':[],'state':result}
