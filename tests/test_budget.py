"""令牌桶与在途台账的单元测试。"""
import unittest

from transport_lab.budget import InFlightLedger, SendBudget, TokenBucket
from transport_lab.config import TOKEN_SCALE, Config


class TestTokenBucket(unittest.TestCase):
    def test_full_bucket_at_start(self):
        tb = TokenBucket(rate_bps=1_000_000, capacity_bytes=2000)
        self.assertEqual(tb.balance_bytes(0), 2000)

    def test_fixed_point_refill_is_exact(self):
        tb = TokenBucket(rate_bps=1_000_000, capacity_bytes=10_000)
        tb.consume(4000, 0)  # 余 6000 包额度
        # 1000us 补充 1000 字节(整数定点, 无浮点误差)
        tb.advance(1000)
        self.assertEqual(tb.balance_scaled, (6000 + 1000) * TOKEN_SCALE)
        self.assertEqual(tb.balance_bytes(1000), 7000)

    def test_cap_clamp(self):
        tb = TokenBucket(rate_bps=1_000_000, capacity_bytes=2000)
        tb.advance(10_000_000)  # 长时间空闲
        self.assertEqual(tb.balance_bytes(10_000_000), 2000)

    def test_consume_insufficient(self):
        tb = TokenBucket(rate_bps=1_000_000, capacity_bytes=1000)
        self.assertFalse(tb.consume(1001, 0))
        self.assertEqual(tb.balance_bytes(0), 1000)

    def test_deficit_wait(self):
        tb = TokenBucket(rate_bps=1_000_000, capacity_bytes=1000)
        tb.consume(1000, 0)
        self.assertEqual(tb.deficit_wait_us(1000, 0), 1000)
        # 速率 0(ACK 资助模式)且余额不足 -> None, 由 ACK 事件驱动
        zero = TokenBucket(rate_bps=0, capacity_bytes=64_000)
        self.assertTrue(zero.consume(64_000, 0))  # 排空初始满桶
        self.assertIsNone(zero.deficit_wait_us(1000, 0))

    def test_grant_respects_cap(self):
        tb = TokenBucket(rate_bps=0, capacity_bytes=16_000)
        self.assertTrue(tb.consume(16_000, 0))  # 排空
        granted = tb.grant(100_000, 0, factor=1.0)
        self.assertEqual(granted, 16_000)
        self.assertEqual(tb.balance_bytes(0), 16_000)


class TestInFlightLedger(unittest.TestCase):
    def test_add_retransmit_no_double_count(self):
        led = InFlightLedger()
        led.add(0, 1000)
        led.add(0, 1000)  # 重传同一 seq
        led.add(1, 1000)
        self.assertEqual(led.packets, 2)
        self.assertEqual(led.bytes, 2000)
        self.assertEqual(led.oldest_seq(), 0)

    def test_settle_cumulative_batch(self):
        led = InFlightLedger()
        for s in range(6):
            led.add(s, 1000)
        acked, freed = led.settle_up_to(4)  # 累计 ACK 4 => 结算 seq 0..3
        self.assertEqual(acked, [0, 1, 2, 3])
        self.assertEqual(freed, 4000)
        self.assertEqual(list(led.sizes), [4, 5])
        self.assertEqual(led.oldest_seq(), 4)

    def test_remove(self):
        led = InFlightLedger()
        led.add(7, 1000)
        self.assertEqual(led.remove(7), 1000)
        self.assertEqual(led.packets, 0)


class TestSendBudgetGate(unittest.TestCase):
    def test_new_requires_window_and_tokens(self):
        cfg = Config(init_cwnd_packets=2, token_cap_packets=2)
        b = SendBudget(cfg)
        cwnd = 2 * cfg.mss_bytes
        self.assertTrue(b.reserve_new(0, 1000, cwnd, 0))
        self.assertTrue(b.reserve_new(1, 1000, cwnd, 0))
        # 窗口已满
        self.assertFalse(b.reserve_new(2, 1000, cwnd, 0))
        # 台账守恒
        self.assertEqual(b.ledger.bytes, 2000)
        self.assertEqual(b.total_token_bytes_consumed, 2000)

    def test_retransmit_consumes_tokens_but_not_window(self):
        cfg = Config(init_cwnd_packets=1, token_cap_packets=4)
        b = SendBudget(cfg)
        b.reserve_new(0, 1000, 1000, 0)  # 窗口 1 已满, seq0 在途
        # 重传 seq0: 不增加在途, 但仍耗令牌
        self.assertTrue(b.reserve_retransmit(0, 1000, 0))
        self.assertEqual(b.ledger.packets, 1)
        self.assertEqual(b.ledger.bytes, 1000)
        self.assertEqual(b.total_token_bytes_consumed, 2000)

    def test_ack_batch_settles_and_grants_in_ack_mode(self):
        cfg = Config(budget_binding="ack_granted", ack_grant_cap_packets=64)
        b = SendBudget(cfg)
        self.assertEqual(b.tokens.rate_bps, 0)
        b.reserve_new(0, 1000, 100_000, 0)
        b.reserve_new(1, 1000, 100_000, 0)
        # 初始桶在 ack_granted 下也满容量? __post_init__ 默认满桶 -> 可首发
        acked, freed = b.on_ack_batch(2, 1000)
        self.assertEqual(acked, [0, 1])
        self.assertEqual(freed, 2000)
        self.assertEqual(b.ack_grant_bytes, 2000)
        self.assertEqual(b.ledger.packets, 0)


if __name__ == "__main__":
    unittest.main()
