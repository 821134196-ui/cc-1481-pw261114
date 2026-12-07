"""应用突发->空闲->恢复: 陈旧估计与两种恢复策略的测试。"""
import math
import unittest

from transport_lab.cc import RateEstimator
from transport_lab.config import Config
from transport_lab.engine import Simulation


def pause_cfg(pause_us, policy, keep=0.5, **kw):
    return Config(
        name=f"pause-test-{policy}-{pause_us}",
        app_first_pkts=8, app_second_pkts=12,
        pause_us=pause_us,
        resume_policy=policy, retain_fraction=keep,
        ack_mode="immediate",           # 小负载用即时 ACK, 阶段排空确定
        buffer_packets=32, token_cap_packets=16,
        stale_horizon_us=600_000, stale_tau_us=2_000_000,
        **kw,
    )


def run(cfg):
    sim = Simulation(cfg).run()
    assert sim.completed, sim.stop_reason
    return sim


class TestRateEstimatorStaleness(unittest.TestCase):
    def test_fresh_then_stale(self):
        est = RateEstimator(window_us=500_000)
        est.update(0, 10_000)
        est.update(100_000, 10_000)
        self.assertFalse(est.is_stale(200_000, horizon_us=600_000))
        self.assertTrue(est.is_stale(1_500_000, horizon_us=600_000))
        self.assertIsNotNone(est.window_rate_bps(1_500_000))
        est.reset()
        self.assertIsNone(est.last_update_us)
        self.assertTrue(est.is_stale(10, 600_000))


class TestPauseResume(unittest.TestCase):
    def test_resume_state_quiescent(self):
        sim = run(pause_cfg(500_000, "restart"))
        rec = sim.resume_record
        self.assertIsNotNone(rec)
        st = rec["state_at_resume"]
        self.assertEqual(st["inflight_pkts"], 0)
        self.assertEqual(st["queue_pkts"], 0)
        self.assertEqual(st["token_balance_bytes"], 16_000)  # 桶在空闲中蓄满

    def test_restart_resets_cwnd_and_estimator(self):
        sim = run(pause_cfg(1_500_000, "restart"))
        rec = sim.resume_record
        self.assertEqual(rec["action"], "reset_to_init")
        self.assertEqual(rec["new_cwnd_pkts"], 4.0)
        self.assertTrue(rec["estimate_stale"])

    def test_restart_resume_hook_clears_estimator(self):
        # 直接验证恢复钩子在 restart 分支清空速率估计
        from transport_lab.cc import CCState
        cfg = pause_cfg(1_500_000, "restart")
        cc = CCState(cfg)
        cc.cwnd_bytes = 12_000
        cc.estimator.update(0, 10_000)
        cc.estimator.update(100_000, 10_000)
        self.assertIsNotNone(cc.estimator.last_update_us)
        rec = cc.on_app_resume(1_500_000, "restart", 1_500_000, 1_000_000)
        self.assertEqual(rec["new_cwnd_pkts"], 4.0)
        self.assertIsNone(cc.estimator.last_update_us)
        self.assertIsNone(cc.estimator.ewma_bps)

    def test_retain_short_pause_keeps_quota(self):
        sim = run(pause_cfg(500_000, "retain", keep=0.5))
        rec = sim.resume_record
        self.assertFalse(rec["estimate_stale"])
        self.assertEqual(rec["freshness"], 1.0)
        # 第一阶段 8 包 + 初始 4 => old_cwnd=12; 12*0.5=6
        self.assertEqual(rec["old_cwnd_pkts"], 12.0)
        self.assertEqual(rec["new_cwnd_pkts"], 6.0)

    def test_retain_long_pause_decays(self):
        sim = run(pause_cfg(1_500_000, "retain", keep=0.75))
        rec = sim.resume_record
        self.assertTrue(rec["estimate_stale"])
        expected_fresh = math.exp(-(1_500_000 - 600_000) / 2_000_000)
        self.assertAlmostEqual(rec["freshness"], round(expected_fresh, 4), places=3)
        # int(12000 * 0.75 * 0.6376) = 5738 -> 5.738 包, 高于 init 4
        self.assertGreater(rec["new_cwnd_pkts"], 4.0)
        self.assertLess(rec["new_cwnd_pkts"], rec["old_cwnd_pkts"])

    def test_both_policies_complete_with_invariants(self):
        for policy in ("restart", "retain"):
            sim = run(pause_cfg(1_500_000, policy, keep=0.75))
            self.assertEqual(sim.budget.ledger.packets, 0)
            self.assertEqual(sim.drops, 0)


if __name__ == "__main__":
    unittest.main()
