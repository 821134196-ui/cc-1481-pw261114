"""发送方预算台账。

``SendBudget`` 把两件事绑在同一个闸门里:

1. 在途台账 ``inflight``: 逐包追踪已发送未确认的字节/包数, ACK 处理时
   按累计确认号批量结算(支持合并 ACK 一次确认多包);
2. 令牌桶 ``tokens``: 真正把分组放到线上之前必须消费足够令牌。
   - ``clock_gated`` 模式: 令牌只按虚拟时钟以 pacing_rate 补充, 桶有容量上限;
   - ``ack_granted`` 模式: 处理 ACK 批时按新确认字节发放令牌(对照臂,
     用于暴露"确认压缩 -> 批量发放 -> 突发排队"的因果链)。

所有余额用整数定点(单位 byte * TOKEN_SCALE), 时间用整数 us, 保证确定性。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .config import TOKEN_SCALE, Config


class BudgetError(RuntimeError):
    pass


@dataclass
class TokenBucket:
    rate_bps: int            # 每秒补充字节数
    capacity_bytes: int      # 桶容量(字节)
    balance_scaled: int = 0  # 当前余额 * TOKEN_SCALE
    last_us: int = 0

    def __post_init__(self) -> None:
        if self.balance_scaled == 0:
            self.balance_scaled = self.capacity_bytes * TOKEN_SCALE

    def advance(self, now_us: int) -> None:
        """按经过的虚拟时间补充令牌(整数定点, 无浮点)。"""
        if now_us <= self.last_us:
            return
        dt = now_us - self.last_us
        # balance_scaled 单位是 byte*SCALE; 每 us 补充 rate_bps 个 scaled 单位
        self.balance_scaled += self.rate_bps * dt
        cap_scaled = self.capacity_bytes * TOKEN_SCALE
        if self.balance_scaled > cap_scaled:
            self.balance_scaled = cap_scaled
        self.last_us = now_us

    def can_consume(self, size_bytes: int, now_us: int) -> bool:
        self.advance(now_us)
        return self.balance_scaled >= size_bytes * TOKEN_SCALE

    def consume(self, size_bytes: int, now_us: int) -> bool:
        self.advance(now_us)
        need = size_bytes * TOKEN_SCALE
        if self.balance_scaled < need:
            return False
        self.balance_scaled -= need
        return True

    def deficit_wait_us(self, size_bytes: int, now_us: int) -> int | None:
        """距离能消费 size_bytes 还需要多少 us(至少 1us)。

        速率为 0(ACK 资助模式, 令牌只由 ACK 批发放)且余额不足时返回 None,
        表示不应按时钟安排唤醒, 而应由 ACK 事件驱动发送。
        """
        self.advance(now_us)
        need = size_bytes * TOKEN_SCALE
        if self.balance_scaled >= need:
            return 0
        if self.rate_bps <= 0:
            return None
        deficit = need - self.balance_scaled
        return max(1, (deficit + self.rate_bps - 1) // self.rate_bps)

    def grant(self, bytes_count: int, now_us: int, factor: float = 1.0) -> int:
        """ACK 处理直接发放令牌(ack_granted 对照模式)。返回实际发放的字节数。"""
        self.advance(now_us)
        add_scaled = int(bytes_count * factor * TOKEN_SCALE)
        cap_scaled = self.capacity_bytes * TOKEN_SCALE
        before = self.balance_scaled
        self.balance_scaled = min(cap_scaled, self.balance_scaled + add_scaled)
        granted_bytes = (self.balance_scaled - before) // TOKEN_SCALE
        return granted_bytes

    def balance_bytes(self, now_us: int) -> int:
        self.advance(now_us)
        return self.balance_scaled // TOKEN_SCALE


@dataclass
class InFlightLedger:
    """逐包在途追踪: seq -> 该包大小(仅逻辑数据, 重传不重复计入)。"""

    sizes: dict[int, int] = field(default_factory=dict)

    def add(self, seq: int, size: int) -> None:
        if seq in self.sizes:
            # 重传: 同一 seq 已在途, 不得重复计入
            return
        self.sizes[seq] = size

    def settle_up_to(self, ack_seq: int) -> tuple[list[int], int]:
        """结算所有 seq < ack_seq 的在途包(累计 ACK)。

        返回 (被确认的 seq 列表, 释放字节数)。
        """
        acked = [s for s in self.sizes if s < ack_seq]
        freed = sum(self.sizes[s] for s in acked)
        for s in acked:
            del self.sizes[s]
        return sorted(acked), freed

    def remove(self, seq: int) -> int:
        return self.sizes.pop(seq, 0)

    @property
    def bytes(self) -> int:
        return sum(self.sizes.values())

    @property
    def packets(self) -> int:
        return len(self.sizes)

    def oldest_seq(self) -> int | None:
        return min(self.sizes) if self.sizes else None


class SendBudget:
    """统一发送闸门: 在途窗口台账 + 令牌桶。

    引擎中所有真正的发包动作(首发 / 快重传 / 超时重传)都必须经过
    :meth:`reserve`; ACK 到达时调用 :meth:`process_ack_settlement`
    结算在途并(在 ack_granted 模式)发放令牌。
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.ledger = InFlightLedger()
        rate = 0 if cfg.budget_binding == "ack_granted" else cfg.pacing_rate_bps()
        self.tokens = TokenBucket(
            rate_bps=rate,
            capacity_bytes=cfg.token_capacity_bytes(),
        )
        # 统计
        self.total_token_bytes_consumed = 0
        self.ack_grant_bytes = 0

    def advance_clock(self, now_us: int) -> None:
        self.tokens.advance(now_us)

    def window_room_bytes(self, cwnd_bytes: int) -> int:
        return max(0, cwnd_bytes - self.ledger.bytes)

    def can_send_new(self, size: int, cwnd_bytes: int, now_us: int) -> bool:
        """新数据发包条件: 窗口有空间 且 令牌足够。"""
        if self.window_room_bytes(cwnd_bytes) < size:
            return False
        return self.tokens.can_consume(size, now_us)

    def can_retransmit(self, size: int, now_us: int) -> bool:
        """重传不新增在途字节(同 seq 已记账), 但仍消耗令牌。"""
        return self.tokens.can_consume(size, now_us)

    def reserve_new(self, seq: int, size: int, cwnd_bytes: int, now_us: int) -> bool:
        if not self.can_send_new(size, cwnd_bytes, now_us):
            return False
        if not self.tokens.consume(size, now_us):
            raise BudgetError("token check raced")
        self.ledger.add(seq, size)
        self.total_token_bytes_consumed += size
        return True

    def reserve_retransmit(self, seq: int, size: int, now_us: int) -> bool:
        if not self.tokens.consume(size, now_us):
            return False
        # 确保该 seq 仍在台账中(丢包/未确认期间一直保留)
        self.ledger.add(seq, size)
        self.total_token_bytes_consumed += size
        return True

    def wait_for_tokens_us(self, size: int, now_us: int) -> int | None:
        return self.tokens.deficit_wait_us(size, now_us)

    def on_ack_batch(self, ack_seq: int, now_us: int) -> tuple[list[int], int]:
        """处理一个(可能合并的)累计 ACK 批。

        结算在途台账; 若配置为 ack_granted, 按新确认字节发放发送令牌。
        """
        acked_seqs, freed = self.ledger.settle_up_to(ack_seq)
        if freed and self.cfg.budget_binding == "ack_granted":
            self.ack_grant_bytes += self.tokens.grant(
                freed, now_us, factor=self.cfg.ack_grant_factor
            )
        return acked_seqs, freed

    def snapshot(self, now_us: int) -> dict:
        return {
            "inflight_pkts": self.ledger.packets,
            "inflight_bytes": self.ledger.bytes,
            "token_balance_bytes": self.tokens.balance_bytes(now_us),
            "token_cap_bytes": self.tokens.capacity_bytes,
        }
