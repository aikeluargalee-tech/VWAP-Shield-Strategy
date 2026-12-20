import copy
import json
from pathlib import Path
import unittest

import pack
import sources

SAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'candles.json'


class DataTests(unittest.TestCase):
    def setUp(self):
        self.p = json.loads(SAMPLE.read_text(encoding="utf-8"))
        self.t = self.p['observed_unix_s']
        self.b = self.p['candles']

    def check(self):
        return pack.build(self.t, self.b)

    def test_genuine_reference(self):
        packet = pack.verify(self.p)
        self.assertEqual(packet['data_status'],'READY')
        self.assertEqual(packet['matched_days'],132)
        self.assertEqual([len(self.b[k]) for k in ['4h','1d']], [800,500])

    def test_pack77_history(self):
        self.b['4h']=self.b['4h'][-396:]
        self.b['1d']=self.b['1d'][-465:]
        p = self.check()
        self.assertEqual(p['data_status'],'WARMING_UP')
        self.assertEqual(p['history']['4h']['shortfall'],354)
        self.assertEqual(p['history']['4h']['last_close'],44534.72)

    def test_minimums(self):
        for n,k in [(750,"4h"), (120,"1d")]:
            self.b[k]=self.b[k][-n:]
            self.assertEqual(self.check()['data_status'],'READY')
            self.b[k].pop(0)
            self.assertEqual(self.check()['data_status'],'WARMING_UP')
            self.setUp()

    def test_gap(self):
        self.b['4h'].pop(-58)
        self.assertEqual(self.check()['data_status'],'INCOMPLETE')

    def test_stale_daily(self):
        self.b['1d'].pop()
        self.assertEqual(self.check()['data_status'],'STALE')

    def test_duplicate_and_missing(self):
        self.b['4h'].append(self.b['4h'][-1])
        self.b['4h'].pop(0)
        with self.assertRaises(ValueError):
            self.check()
        self.b['4h']=[]
        self.assertEqual(self.check()['data_status'],'MISSING')

    def test_mismatched_ohlc(self):
        self.b['1d'][-1][2]+=1
        with self.assertRaisesRegex(ValueError,'disagree'):
            self.check()

    def test_bad_volume_or_price(self):
        for value in (float('nan'),0,-5):
            self.b['4h'][-1][5]=value
            with self.assertRaises(ValueError):
                self.check()

    def test_tamper(self):
        for field, bad in [('symbol','BTCUSD'),('venue','okx'),('sha256',''),('observed_unix_s',self.t+1)]:
            packet=copy.deepcopy(self.p)
            packet[field]=bad
            with self.assertRaises(ValueError):
                pack.verify(packet)

    def test_api_ignores_forming_and_future(self):
        def as_wire(row):
            ts = row[0]*1000
            return [ts,*row[1:6],ts+14400000-1,row[6]]
        rows=self.b['4h'][-4:]
        saved=sources.decode(list(map(as_wire,rows)), '4h', rows[2][0]+7)
        self.assertEqual(saved,rows[:2])

    def test_clock_skew(self):
        with self.assertRaisesRegex(ValueError,'clock'):
            sources.collect(get=lambda resource: dict(serverTime=self.t*1000),clock=lambda:self.t+500)


if __name__=='__main__':
    unittest.main()
