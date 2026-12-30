import unittest
from atl_replay.engine import Candle, ema, atr, rsi, relative_volume, validate_candles, simulate_long, dataset_sha256, regime_4h

class EngineTests(unittest.TestCase):
    def setUp(self):
        self.rows=[Candle(i*3600000,100,102,99,101,10,1000,(i+1)*3600000-1) for i in range(40)]
    def test_ema_seed(self): self.assertEqual(ema([1,2,3,4],3)[:3],[None,None,2.0])
    def test_atr_wilder_seed(self): self.assertEqual(atr(self.rows,14)[13],3.0)
    def test_rsi_flat(self): self.assertEqual(rsi([100]*20,14)[14],100.0)
    def test_rv(self): self.assertAlmostEqual(relative_volume(self.rows,19),1.0)
    def test_gap_detected(self):
        _,g=validate_candles(self.rows[:3]+[self.rows[4]],3600000); self.assertEqual(len(g),1)
    def test_stop_first(self):
        cs=self.rows[:]; cs[5]=Candle(5*3600000,100,120,80,110,10,1000,6*3600000-1)
        self.assertEqual(simulate_long(cs,5,90,24,10)['exit_reason'],'STOP')
    def test_pending_when_data_short(self): self.assertEqual(simulate_long(self.rows,5,90,336,10)['status'],'MATURITY_PENDING')
    def test_hash_stable(self): self.assertEqual(dataset_sha256(self.rows),dataset_sha256(self.rows))
    def test_volatility_regime_requires_full_540_prior_observations(self):
        rows = [Candle(i*14400000,100,102,99,101,10,1000,(i+1)*14400000-1) for i in range(554)]
        e50 = ema([c.close for c in rows],50)
        a14 = atr(rows,14)
        self.assertIsNone(regime_4h(rows,552,e50,a14)[1])
        self.assertIsNotNone(regime_4h(rows,553,e50,a14)[1])

    def test_regime_uses_ema50_slope_and_close(self):
        rising = [Candle(i*14400000,100+i,102+i,99+i,101+i,10,1000,(i+1)*14400000-1) for i in range(80)]
        falling = [Candle(i*14400000,200-i,202-i,199-i,201-i,10,1000,(i+1)*14400000-1) for i in range(80)]
        flat = [Candle(i*14400000,100,102,99,101,10,1000,(i+1)*14400000-1) for i in range(80)]
        self.assertEqual(regime_4h(rising,79,ema([c.close for c in rising],50),atr(rising,14))[0], "Bull")
        self.assertEqual(regime_4h(falling,79,ema([c.close for c in falling],50),atr(falling,14))[0], "Bear")
        self.assertEqual(regime_4h(flat,79,ema([c.close for c in flat],50),atr(flat,14))[0], "Sideways")

if __name__=='__main__': unittest.main()
