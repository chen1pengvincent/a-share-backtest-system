"""Decision boundaries and falsification tests for the independent acceptance kit."""
import copy
import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('standalone_acceptance',Path(__file__).resolve().parents[1]/'scripts/acceptance_kit.py')
A=importlib.util.module_from_spec(spec);spec.loader.exec_module(A)

class AcceptanceTests(unittest.TestCase):
    def test_registered_execution_and_parameters_cannot_drift(self):
        import hashlib
        registered={'execution':{'commission_rate':'.0001','minimum_commission':'5','slippage_bps':'7.5','stamp_tax_sell':'.0005','transfer_fee':'0','cash_policy':'shrink_before_publish','quantity':'jq_100; odd lots on exit','fractional_shares':'account_nearest comparison','delisting':'last_close_cash simulation'},
            'cases':[{'id':'X','window':6}],'period':{'start':'2012-01-04','last_signal':'2026-09-30'},'universe':{'codes':['X']}}
        config={'execution':{'commission_rate':'.0001','minimum_commission':'5','slippage_bps':'7.5','cash_policy':'shrink_before_publish'},
            'stamp_tax_sell':'.0005','transfer_fee':'0','quantity_mode':'jq_100','fractional_shares':'account_nearest','delisting_policy':'last_close_cash',
            'signal_time':'session_close','execution_time':'next_session_open','corporate_profile':'joinquant_fixed20','rebalance_at_open':True}
        strategy={'parameters':{'case':registered['cases'][0],'signal_start':'2012-01-04','last_signal':'2026-09-30'},'universe':{'include_codes':['X']},'source':'frozen source'}
        case={'id':'X','source_sha256':hashlib.sha256(b'frozen source').hexdigest()}
        self.assertEqual(A.contract_errors(config,strategy,case,registered),[])
        changed=copy.deepcopy(config);changed['execution']['minimum_commission']='0'
        self.assertIn('EXECUTION_CONTRACT_MISMATCH:minimum_commission',A.contract_errors(changed,strategy,case,registered))
        changed=copy.deepcopy(strategy);changed['parameters']['case']['window']=7
        self.assertIn('STRATEGY_PARAMETERS_CHANGED',A.contract_errors(config,changed,case,registered))
        changed=copy.deepcopy(strategy);changed['source']='changed source'
        self.assertIn('STRATEGY_SOURCE_CHANGED',A.contract_errors(config,changed,case,registered))

    def test_both_thresholds_inclusive(self):
        self.assertEqual(A.numeric_grade('.05','.05'),'A')
        self.assertEqual(A.numeric_grade('-.3','.2'),'B')
        self.assertEqual(A.numeric_grade('.05000001','.05'),'B')
        self.assertIsNone(A.numeric_grade('.3','.20000001'))
        self.assertIsNone(A.numeric_grade('.30000001','.1'))

    def test_native_filled_overdraft_is_scoped_proof(self):
        n={'orders':[{'date':'2012-01-05','order_id':'x','code':'X','filled':100,'is_buy':True,'cash_before':'1000','cash_after':'-5'}],
           'trades':[{'date':'2012-01-05','order_id':'x','quantity':100,'price':'10'}]}
        p=A.overdraft_proofs(n)
        self.assertEqual(len(p),1);self.assertEqual(p[0]['fees'],'5')
        self.assertFalse(p[0]['global_B_unreachability_proved'])
        # Removing decisive execution evidence must kill the proof.
        mutated=copy.deepcopy(n);mutated['trades']=[]
        self.assertEqual(A.overdraft_proofs(mutated),[])
        # A rejected zero-fill order must not be counted as actual overdraft.
        mutated=copy.deepcopy(n);mutated['orders'][0]['filled']=0
        self.assertEqual(A.overdraft_proofs(mutated),[])
        # Impossible cash arithmetic is not an admissible proof.
        mutated=copy.deepcopy(n);mutated['trades'][0]['price']='11'
        self.assertEqual(A.overdraft_proofs(mutated),[])
        mutated=copy.deepcopy(n);mutated['orders'][0]['is_buy']=False
        self.assertEqual(A.overdraft_proofs(mutated),[])
        mutated=copy.deepcopy(n);mutated['orders'][0]['cash_after']='-0.000000001'
        self.assertEqual(A.overdraft_proofs(mutated),[])

    def test_independent_cash_and_quantity_mutations(self):
        config={'initial_cash':'2000','execution':{'minimum_commission':'5','commission_rate':'.0001'},'stamp_tax_sell':'.0005','transfer_fee':'0'}
        trades=[{'date':'2012-01-05','order_id':'x','security_id':'X','side':'buy','quantity':100,'fill_price':'10','notional':'1000','fees':{'commission':'5','transfer_fee':'0','stamp_tax':'0'}}]
        daily=[{'date':'2012-01-05','cash':'995','receivables':'0','holdings_value':'1100','equity':'2095','conversion_claims_value':'0','valuation_prices':{'X':{'price':'11'}}}]
        self.assertTrue(A.audit_records(daily,trades,[],config)[0]['passed'])
        changed=copy.deepcopy(daily);changed[0]['cash']='996'
        self.assertFalse(A.audit_records(changed,trades,[],config)[0]['passed'])
        changed=copy.deepcopy(trades);changed[0]['quantity']=101
        self.assertFalse(A.audit_records(daily,changed,[],config)[0]['passed'])
        changed=copy.deepcopy(trades);changed[0]['fees']['commission']='0'
        self.assertFalse(A.audit_records(daily,changed,[],config)[0]['passed'])

    def test_unknown_corporate_movement_rejected(self):
        config={'initial_cash':'2000','execution':{'minimum_commission':'5','commission_rate':'.0001'},'stamp_tax_sell':'.0005','transfer_fee':'0'}
        daily=[{'date':'2012-01-05','cash':'2000','receivables':'0','holdings_value':'0','equity':'2000','conversion_claims_value':'0','valuation_prices':{}}]
        self.assertFalse(A.audit_records(daily,[],[{'date':'2012-01-05','unrecognized_money':['10']}],config)[0]['passed'])

    def test_no_production_imports(self):
        import ast
        tree=ast.parse(Path(A.__file__).read_text())
        modules={n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n,ast.ImportFrom)}
        modules|={m.name.split('.')[0] for n in ast.walk(tree) if isinstance(n,ast.Import) for m in n.names}
        self.assertLessEqual(modules,{'argparse','collections','decimal','hashlib','json','pathlib'})

if __name__=='__main__':unittest.main()
