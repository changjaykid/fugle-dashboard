import json,tempfile,unittest
from datetime import date,datetime,timedelta
from pathlib import Path
from stock_radar.domain import TW
from stock_radar.store import Store
from stock_radar import lessons,paper,swing,weekend

NOW=datetime(2026,10,17,10,0,tzinfo=TW)   # a Saturday
MONDAY='2026-10-12'


def sessions(count):
    """`count` weekdays ending on the Friday before NOW."""
    out,d=[],date(2026,10,16)
    while len(out)<count:
        if d.weekday()<5:out.append(d.isoformat())
        d-=timedelta(days=1)
    return out[::-1]


class LessonsTests(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory();self.s=Store(Path(self.dir.name)/'t.db')
        self.book=paper.Book(100000,started_day='2026-10-02')

    def tearDown(self):self.s.close();self.dir.cleanup()

    def pick(self,n,net,version=swing.VERSION,held_back=False):
        self.s.db.execute('INSERT INTO scan_journal VALUES(?,?,?,?)',(str(n)+version+str(held_back),'2026-10-01',str(n),json.dumps(
            {'day':'2026-10-01','symbol':str(n),'version':version,'held_back':held_back,
             'outcome':{'status':'closed','net_pct':net,'exit_day':f'2026-10-{2+n%20:02}'}})))

    def market(self,moves,flat_index=False):
        """130 sessions of three liquid shares and 0050, quiet until this week, when each moves by `moves`."""
        days=sessions(130)
        for k,day in enumerate(days):
            week=max(0,k-124)/5
            table={'0050':[100+k*.1*(not flat_index)]*4+[9000]}
            for symbol,move in moves.items():
                close=100+k*.05+100*move*week
                table[symbol]=[close,close*1.01,close*.99,close,1000]
            self.s.db.execute('INSERT INTO market_days VALUES(?,?,?)',(day,'prices',json.dumps(table)))
            self.s.db.execute('INSERT INTO market_days VALUES(?,?,?)',(day,'flows',json.dumps({m:[1,1] for m in moves})))
        self.s.instruments=lambda:[{'symbol':m,'name':'甲乙丙丁'[n],'kind':'stock'} for n,m in enumerate(moves)]

    def test_the_present_rule_has_its_lines(self):
        floors=json.loads(lessons.FLOORS.read_text())
        self.assertEqual((list(floors['rules']),list(floors['refused'])),([swing.VERSION],[lessons.GATE]),
                         'run tools/diagnosis_floors.py stock in kidaiagent')

    def test_ordinary_results_and_another_version_say_nothing(self):
        for n in range(40):self.pick(n,-3.0);self.pick(n,-30.0,version='swing-v2');self.pick(n,2.0,held_back=True)
        self.assertEqual(lessons.alarms(self.s),[])

    def test_results_history_could_not_give_are_said(self):
        for n in range(40):self.pick(n,-8.0);self.pick(n,9.0,held_back=True)
        rule,gate=lessons.alarms(self.s)
        self.assertIn('⚠️ 波段規則可能失效：40 筆平均每筆 -8.0%',rule)
        self.assertIn('可能擋太嚴：擋下 40 筆，買進平均每筆會賺 9.0%',gate)

    def test_the_risers_say_what_the_account_did(self):
        self.market({'1101':.3,'1102':.1,'1103':.2,'1104':-.1})
        self.book.buy('1103','丙','stock',10,100,'2026-10-13','2026-10-13T09:00:00+08:00')
        said=lessons.lines(self.s,self.book,MONDAY,[])
        self.assertEqual([x.split('：')[0][:6] for x in said[1:]],['・甲 110','・丙 110','・乙 110'])
        self.assertRegex(said[1],'漲 28%：沒買，當時沒有明顯強過大盤')
        self.assertIn('：有買到',said[2])

    def test_a_pick_the_market_gate_refused_is_not_called_a_rule_that_failed(self):
        from unittest import mock
        self.market({'1101':.3},flat_index=True)
        with mock.patch.object(swing,'judge',return_value=(True,'',swing.PASSED)):
            self.assertIn('符合買點，但大盤轉弱沒有買',lessons.lines(self.s,self.book,MONDAY,[])[1])
            with mock.patch.object(swing,'market_state',return_value=(True,None)):
                self.assertIn('符合買點，有掛單沒買到',lessons.lines(self.s,self.book,MONDAY,[])[1])

    def test_what_a_sale_gave_back_is_in_money(self):
        sold=[{'entry':100,'peak':120,'exit':110,'shares':10,'profit':90},{'entry':50,'exit':45,'shares':10,'profit':-55}]
        self.assertEqual(lessons.kept(sold),['賣出的股票最多曾賺 200 元，實拿 +35 元'])

    def test_a_fault_here_costs_its_own_lines_not_the_report(self):
        self.book.save(self.s)
        self.s.db.execute("INSERT INTO market_days VALUES('2026-10-16','prices','{broken')")
        text=weekend.build('weekly',NOW,self.s)
        self.assertIn('波段帳戶 100,000 元',text);self.assertIn('⚠️ 這週的檢討沒有算出來',text)
