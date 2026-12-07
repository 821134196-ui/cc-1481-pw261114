"""引擎端到端基础性质: 完成 / 全确认 / 台账清零 / 不变量。"""
import unittest

from transport_lab.config import Config
from transport_lab.engine import Simulation
from transport_lab.metrics import compute_metrics


def run_small(**overrides):
    cfg = Config(
        name="unit-basic",
        total_packets=24,
        ack_mode="immediate",
        buffer_packets=32,
        token_cap_packets=8,
        sample_interval_us=10_000,
        **overrides,
    )
    sim = Simulation(cfg).run()
    metrics = compute_metrics(sim)
    return sim, metrics


class TestEngineBasic(unittest.TestCase):
    def test_all_packets_acked_and_ledger_empty(self):
        sim, m = run_small()
        self.assertTrue(sim.completed, msg=f"stop={sim.stop_reason}")
        self.assertEqual(sim.stop_reason, "all_acked")
        self.assertEqual(len(sim.packets), 24)
        self.assertTrue(all(p.status == "acked" for p in sim.packets.values()))
        self.assertEqual(sim.budget.ledger.packets, 0)
        self.assertEqual(sim.drops, 0)

    def test_all_invariants_pass(self):
        _, m = run_small()
        failed = [c for c in m["checks"] if not c["ok"]]
        self.assertEqual(failed, [], msg=[c["detail"] for c in failed])
        self.assertTrue(m["all_checks_passed"])

    def test_event_time_monotonic_and_complete_event(self):
        sim, _ = run_small()
        ts = [e["t_us"] for e in sim.events]
        self.assertEqual(ts, sorted(ts))
        self.assertIn("SIM_COMPLETE", {e["type"] for e in sim.events})

    def test_token_conservation(self):
        sim, m = run_small()
        attempt_bytes = sum(p.size * len(p.attempts) for p in sim.packets.values())
        self.assertEqual(attempt_bytes, sim.budget.total_token_bytes_consumed)
        self.assertEqual(len(sim.send_times), sim.wire_attempts)

    def test_deterministic_two_runs_same_event_count(self):
        s1 = Simulation(Config(name="det", total_packets=20, ack_mode="combined",
                              ack_every=3, ack_delay_us=1_000)).run()
        s2 = Simulation(Config(name="det", total_packets=20, ack_mode="combined",
                              ack_every=3, ack_delay_us=1_000)).run()
        self.assertEqual([(e["i"], e["t_us"], e["type"]) for e in s1.events],
                         [(e["i"], e["t_us"], e["type"]) for e in s2.events])
        self.assertEqual([p.to_dict() for p in s1.packets.values()],
                         [p.to_dict() for p in s2.packets.values()])


if __name__ == "__main__":
    unittest.main()
