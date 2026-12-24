import unittest,tempfile,json
from pathlib import Path
from datetime import datetime,timedelta
from stock_radar.domain import TW
from stock_radar.store import Store
from stock_radar.research_brief import parse_closes,scan_morning

class ResearchTests(unittest.TestCase):
 def test_close_dates_and_not_intraday(self):
  now=datetime(2026,9,14,8,50,tzinfo=TW)
  text='日期,證券代號,收盤價\n1150911,2330,2410\n1150914,2317,248\n1150915,2303,140\n1150911,0000,NaN\n'
  rows=parse_closes(text,now)
  self.assertEqual(list(rows),['2330']);self.assertEqual(rows['2330']['trade_date'],'2026-09-11')

class ScanMorningTests(unittest.TestCase):
 NOW=datetime(2026,10,14,8,55,tzinfo=TW)
 def scan(self,**over):
  c={'symbol':'2330','name':'台積電','close':1000.0,'limit':960.0,'target':1060.0,'stop':864.0,'middle':1010.0,
     'target_pct':10.42,'below_close_pct':4.0,'why':'上升趨勢中回檔 5.0%、貼近月線','flow_share':0.03,'flow_lots':900,'relative_volume':0.8}
  base={'version':'swing-v1','day':'2026-10-13','market_open':True,'tally':{'universe':1000,'judged':900,'buy':1},
        'candidates':[c],'held_back':[],'near':[]}
  base.update(over);return base
 def run_with(self,payload,quotes=None):
  with tempfile.TemporaryDirectory() as d:
   s=Store(Path(d)/'t.db')
   if payload is not None:s.set_meta('daily_scan',payload)
   for symbol,q in (quotes or {}).items():s.observe({'symbol':symbol,'as_of':self.NOW.isoformat()}|q)
   text=scan_morning(s,self.NOW);s.close()
  return text
 def test_each_order_is_one_line_with_its_levels(self):
  text=self.run_with(self.scan())
  self.assertEqual(text,'【股票 模擬】10-14 今天掛單 1 檔（跌到掛價才買）\n・台積電 2330：掛 960，停損 864，先看 1060，約 10 股 9,600 元')
 def test_a_morning_with_nothing_to_do_has_no_message(self):
  self.assertIsNone(self.run_with(self.scan(candidates=[])))
  self.assertIsNone(self.run_with(self.scan(market_open=False,market_why='全市場平均（等權重）在 20 日線之下')))
 def test_a_missing_scan_is_not_read_as_no_trade(self):
  self.assertIn('請勿依此下單',self.run_with(None))
 def test_a_trial_price_under_the_stop_cancels_the_order(self):
  text=self.run_with(self.scan(),{'2330':{'is_trial':True,'trial_price':850}})
  self.assertIn('試撮 850 已在停損之下，今天不買',text)
 def test_yesterdays_price_is_not_this_mornings_trial(self):
  stale={'2330':{'is_trial':True,'trial_price':850,'as_of':(self.NOW-timedelta(days=1)).isoformat()}}
  self.assertNotIn('試撮',self.run_with(self.scan(),stale))

class LengthTests(unittest.TestCase):
 def test_a_full_list_and_a_rebalance_fit_one_message(self):
  c=ScanMorningTests().scan()['candidates'][0]
  plan={'day':'2026-10-14','month':'2026-09','planned_at':'2026-10-14T06:31:00+08:00','version':'x',
        'picks':[{'symbol':str(1000+i),'cap':1234.5} for i in range(40)],'names':{str(1000+i):'很長的公司名稱' for i in range(40)}}
  with tempfile.TemporaryDirectory() as d:
   s=Store(Path(d)/'t.db');s.set_meta('daily_scan',ScanMorningTests().scan(candidates=[c]*12));s.set_meta('revenue_plan',plan)
   text=scan_morning(s,ScanMorningTests.NOW);s.close()
  self.assertLessEqual(len(text),1900);self.assertIn('另有 2 檔見網站',text);self.assertIn('營收帳戶今天換股：40 檔',text)
