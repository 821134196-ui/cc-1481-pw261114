"""缓冲变小: drop-tail 容量约束与缓冲-丢包单调性测试。"""
import unittest

from transport_lab.config import Config
from transport_lab.engine import Simulation
from transport_lab.metrics import compute_metrics


def burst_run(buffer_packets, **kw):
    # 大初始窗口 + 大令牌桶 => 开局即 16 包突发, 直接压过小缓冲
    cfg = Config(
        name=f"buffer-test-b{buffer_packets}",
        total_packets=40,
        buffer_packets=buffer_packets,
        init_cwnd_packets=32,
        token_cap_packets=16,
        ack_mode="immediate",
        **kw,
    )
    sim = Simulation(cfg).run()
    m = compute_metrics(sim)
    assert sim.completed, sim.stop_reason
    return sim, m


class TestBufferShrink(unittest.TestCase):
    def test_queue_never_exceeds_capacity(self):
        for b in (16, 8, 4, 2):
            sim, m = burst_run(b)
            peak_event = max(q for _, q in sim.q_history)
            self.assertLessEqual(peak_event, b, msg=f"buffer={b} peak={peak_event}")
            self.assertLessEqual(m["queue_peak_pkts"], b)

    def test_large_buffer_no_drop_small_buffer_drops(self):
        big, m_big = burst_run(64)
        small, m_small = burst_run(4)
        self.assertEqual(big.drops, 0)
        self.assertGreater(small.drops, 0)
        self.assertGreaterEqual(m_small["retransmissions_total"], small.drops)

    def test_monotonic_pressure_as_buffer_shrinks(self):
        drops = {}
        rex = {}
        for b in (64, 16, 8, 4):
            sim, m = burst_run(b)
            drops[b] = sim.drops
            rex[b] = m["retransmissions_total"]
        # 缓冲越小, 丢包/重传压力单调不减(允许相等)
        self.assertGreaterEqual(drops[64], 0)
        self.assertEqual(drops[64], 0)
        self.assertGreater(drops[4], drops[16])
        self.assertGreaterEqual(rex[4], rex[8])
        self.assertGreaterEqual(rex[8], rex[16])

    def test_dropped_packets_still_tracked_and_recovered(self):
        sim, _ = burst_run(4)
        # 被路由器丢弃的 seq 仍在发送方台账中, 经重传后最终全部确认
        dropped_seqs = set(sim.drop_seqs)
        self.assertTrue(dropped_seqs)
        for seq in dropped_seqs:
            pkt = sim.packets[seq]
            self.assertEqual(pkt.status, "acked")
            self.assertTrue(
                any(a["kind"] != "data" for a in pkt.attempts),
                msg=f"seq={seq} 被丢弃但没有任何重传尝试")


if __name__ == "__main__":
    unittest.main()
