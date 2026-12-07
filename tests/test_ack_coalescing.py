"""ACK 合并/压缩的接收方状态机与引擎级计数测试。"""
import unittest

from transport_lab.config import Config
from transport_lab.engine import Simulation
from transport_lab.receiver import Receiver


def make_receiver(**cfg_kw):
    return Receiver(Config(**cfg_kw))


class TestReceiverCoalescing(unittest.TestCase):
    def test_immediate_one_ack_per_packet(self):
        r = make_receiver(ack_mode="immediate", total_packets=10)
        acks = 0
        for seq in range(10):
            d = r.on_packet_arrival(seq, seq * 1000)
            if d.ack is not None:
                acks += 1
        self.assertEqual(acks, 10)
        self.assertEqual(r.acks_emitted, 10)

    def test_count_every_four(self):
        r = make_receiver(ack_mode="count", ack_every=4, total_packets=16)
        acks = []
        for seq in range(16):
            d = r.on_packet_arrival(seq, seq * 1000)
            if d.ack is not None:
                acks.append(d.ack["ack_seq"])
        self.assertEqual(r.acks_emitted, 4)
        # 累计 ACK 号依次为 4, 8, 12, 16
        self.assertEqual(acks, [4, 8, 12, 16])

    def test_timer_generation_invalidates_old_timer(self):
        r = make_receiver(ack_mode="combined", ack_every=4, ack_delay_us=2000)
        d1 = r.on_packet_arrival(0, 0)
        self.assertIsNotNone(d1.arm_timer_us)
        gen1 = d1.timer_gen
        # 第 4 个包触发计数 ACK, 旧定时器代际失效
        r.on_packet_arrival(1, 100)
        r.on_packet_arrival(2, 200)
        d4 = r.on_packet_arrival(3, 300)
        self.assertIsNotNone(d4.ack)
        # 旧 gen 的定时器回调不再产生 ACK
        stale = r.on_timer(2000, gen1)
        self.assertIsNone(stale.ack)
        # 新一批到达重新武装, 新 gen 定时器有效
        d5 = r.on_packet_arrival(4, 400)
        self.assertIsNotNone(d5.arm_timer_us)
        fired = r.on_timer(400 + 2000, d5.timer_gen)
        self.assertIsNotNone(fired.ack)

    def test_out_of_order_advances_cumulative_prefix(self):
        r = make_receiver(ack_mode="immediate")
        r.on_packet_arrival(0, 0)
        r.on_packet_arrival(2, 100)   # 缺口 1: ACK 仍为 1
        d = r.on_packet_arrival(1, 200)  # 补齐: ACK 跳到 3
        self.assertEqual(d.ack["ack_seq"], 3)


class TestEngineAckCounts(unittest.TestCase):
    def _run(self, **kw):
        kw.setdefault("token_cap_packets", 4)
        cfg = Config(name="ack-test", total_packets=40, buffer_packets=64, **kw)
        sim = Simulation(cfg).run()
        self.assertTrue(sim.completed)
        return sim

    def test_count_mode_exact_compression(self):
        sim = self._run(ack_mode="count", ack_every=4)
        self.assertEqual(sim.receiver.acks_emitted, 10)

    def test_immediate_more_acks_than_combined(self):
        imm = self._run(ack_mode="immediate", ack_every=1)
        comb = self._run(ack_mode="combined", ack_every=4, ack_delay_us=1_500)
        self.assertEqual(imm.receiver.acks_emitted, 40)
        self.assertLess(comb.receiver.acks_emitted, 40)
        self.assertGreaterEqual(comb.receiver.acks_emitted, 8)

    def test_ack_granted_binding_produces_larger_queue(self):
        clock = self._run(ack_mode="combined", ack_every=4, ack_delay_us=1_500,
                         budget_binding="clock_gated", token_cap_packets=2)
        granted = self._run(ack_mode="combined", ack_every=4, ack_delay_us=1_500,
                           budget_binding="ack_granted")
        q_clock = max(q for _, q in clock.q_history)
        q_grant = max(q for _, q in granted.q_history)
        # 压缩率相近
        self.assertLess(abs(clock.receiver.acks_emitted
                            - granted.receiver.acks_emitted),
                        0.35 * clock.receiver.acks_emitted + 2)
        # 但 ACK 直接授权令牌 -> 批量突发排队显著更严重(小负载下 9 vs 2)
        self.assertGreaterEqual(q_grant, 6)
        self.assertGreaterEqual(q_grant, 3 * max(1, q_clock))


if __name__ == "__main__":
    unittest.main()
