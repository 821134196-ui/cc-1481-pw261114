"""接收方: 累计确认 + ACK 合并(延迟 ACK / 按包数合并 / 组合)。

纯状态机, 不直接持有事件队列; 引擎根据 :class:`AckDecision`
调度 ACK 回程与定时器事件, 便于重放与测试。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .config import Config


@dataclass
class AckDecision:
    ack: dict | None = None          # 需要立即发出的 ACK(不含传播延迟)
    arm_timer_us: int | None = None  # 需要(重新)武装的延迟 ACK 定时器
    timer_gen: int = 0


@dataclass
class Receiver:
    cfg: Config
    next_expected: int = 0           # 下一个期望连续收到的 seq(累计 ACK 号)
    received: set[int] = field(default_factory=set)
    pending_count: int = 0           # 自上一个 ACK 以来到达的分组数
    timer_armed: bool = False
    timer_gen: int = 0
    acks_emitted: int = 0
    dup_arrivals: int = 0
    ack_log: list[dict] = field(default_factory=list)

    def _make_ack(self, now_us: int, reason: str) -> dict:
        ack = {
            "ack_id": self.acks_emitted + 1,
            "t_us": now_us,
            "ack_seq": self.next_expected,
            "reason": reason,           # immediate | count | timer
            "packets_since_last": self.pending_count,
            "mode": self.cfg.ack_mode,
        }
        self.acks_emitted += 1
        self.ack_log.append(ack)
        self.pending_count = 0
        self.timer_armed = False
        self.timer_gen += 1            # 使旧定时器失效
        return ack

    def on_packet_arrival(self, seq: int, now_us: int) -> AckDecision:
        is_dup = seq in self.received or seq < self.next_expected
        if is_dup:
            self.dup_arrivals += 1
        else:
            self.received.add(seq)
            while self.next_expected in self.received:
                self.next_expected += 1
        self.pending_count += 1

        mode = self.cfg.ack_mode
        if mode == "immediate":
            return AckDecision(ack=self._make_ack(now_us, "immediate"))

        hit_count = mode in ("count", "combined") and \
            self.pending_count >= max(1, self.cfg.ack_every)
        if hit_count:
            reason = "count"
            return AckDecision(ack=self._make_ack(now_us, reason))

        arm = None
        if mode in ("time", "combined") and not self.timer_armed:
            self.timer_armed = True
            self.timer_gen += 1
            arm = self.cfg.ack_delay_us
        return AckDecision(arm_timer_us=arm, timer_gen=self.timer_gen)

    def on_timer(self, now_us: int, gen: int) -> AckDecision:
        if not self.timer_armed or gen != self.timer_gen:
            return AckDecision()  # 过期/已被计数 ACK 取代
        # 定时器触发时即使 pending 为 0 也不发(理论上不会)
        if self.pending_count <= 0:
            self.timer_armed = False
            return AckDecision()
        return AckDecision(ack=self._make_ack(now_us, "timer"))
