import copy
import unittest
from datetime import datetime,timezone,timedelta
from stockreview import decisions


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,11,30,2,0,tzinfo=timezone.utc)
        self.profile={'max_positions':4,'max_exposure_pct':60,'max_daily_loss_pct':2,'observation_max_age_minutes':30}
        self.review={'date':'2026-11-30','phase':'盘中','day_pnl_pct':0,'mood':'平稳','journal_text':'按计划检查',
            'market':{'regime':'震荡'},'holdings':[], 'candidates':[{'symbol':'sh600000','name':'测试标的','sector':'测试板块',
             'thesis':'测试逻辑','setup':'低吸','entry_trigger':'观察条件A','invalidation':'条件B','exit_plan':'条件C',
             'horizon':'两日','planned_weight_pct':10,'entry_met':True,'invalidation_met':False,
             'observation_time':'2026-11-30T10:00:00+08:00','observation_note':'已核验A且B未发生'}]}

    def result(self): return decisions.analyze(self.review,self.profile,[],now=self.now)
    def test_complete_check_is_not_prediction(self):
        result=self.result()
        self.assertEqual(result['assessments'][0]['status'],'ready')
        self.assertEqual(result['mode'],'规则核对')
        self.assertTrue(any('正收益' in r for r in result['assessments'][0]['reasons']))
    def test_missing_data_does_not_become_no(self):
        self.review['candidates'][0]['invalidation_met']=None
        self.assertEqual(self.result()['assessments'][0]['status'],'insufficient')
    def test_risk_override(self):
        self.review['day_pnl_pct']=-2
        self.review['candidates'][0]['thesis']=''
        self.assertEqual(self.result()['assessments'][0]['status'],'stop')
    def test_invalidation_override(self):
        self.review['candidates'][0]['invalidation_met']=True
        self.assertEqual(self.result()['assessments'][0]['status'],'stop')
    def test_stale_observation_cannot_stay_ready(self):
        self.review['candidates'][0]['observation_time']='2026-11-30T09:00:00+08:00'
        self.assertEqual(self.result()['assessments'][0]['status'],'wait')
    def test_future_plan_is_not_executable_now(self):
        self.review['date']='2026-12-01'
        self.assertEqual(self.result()['assessments'][0]['status'],'wait')
    def test_after_hours_is_plan_only(self):
        self.now=datetime(2026,11,30,11,0,tzinfo=timezone.utc)
        self.review['candidates'][0]['observation_time']='2026-11-30T19:00:00+08:00'
        self.assertEqual(self.result()['assessments'][0]['status'],'wait')
    def test_combination_not_individual_only(self):
        self.profile['max_exposure_pct']=15
        c=copy.deepcopy(self.review['candidates'][0]); c['symbol']='sz000001'
        self.review['candidates'].append(c)
        self.assertTrue(all(a['status']=='wait' for a in self.result()['assessments']))
    def test_closed_price_cannot_confirm_range(self):
        c=self.review['candidates'][0]; c['entry_low']=8;c['entry_high']=10
        result=decisions.analyze(self.review,self.profile,[],quotes=[{'symbol':'sh600000','price':9,'status':'closed'}],now=self.now)
        self.assertEqual(result['assessments'][0]['status'],'insufficient')
    def test_manual_price_timestamp_must_be_current(self):
        c=self.review['candidates'][0];c['entry_low']=8;c['entry_high']=10
        q={'symbol':'sh600000','price':9,'status':'manual','market_time':'2026-11-29T10:00:00+08:00'}
        result=decisions.analyze(self.review,self.profile,[],quotes=[q],now=self.now)
        self.assertEqual(result['assessments'][0]['status'],'insufficient')
    def test_price_outside_range_waits(self):
        c=self.review['candidates'][0];c['entry_low']=8;c['entry_high']=10
        q={'symbol':'sh600000','price':11,'status':'live'}
        result=decisions.analyze(self.review,self.profile,[],quotes=[q],now=self.now)
        self.assertEqual(result['assessments'][0]['status'],'wait')
    def test_nan_and_duplicate_codes_rejected(self):
        self.review['candidates'][0]['planned_weight_pct']=float('nan')
        with self.assertRaises(ValueError): decisions.validate_review(self.review)
        self.review['candidates'][0]['planned_weight_pct']=10
        self.review['candidates'].append(copy.deepcopy(self.review['candidates'][0]))
        with self.assertRaises(ValueError): decisions.validate_review(self.review)
    def test_pnl_missing_is_not_zero_or_win(self):
        results=decisions.analytics([{'date':'2026-11-30','outcome':{'adherence':'按计划','realized_pnl':None}}])
        self.assertIsNone(results['realized_pnl']['sum'])
        self.assertEqual(results['realized_pnl']['samples'],0)
        self.assertEqual(results['counts']['adherent'],1)


if __name__=='__main__': unittest.main()
