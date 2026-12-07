"""速率估计器与拥塞控制(含应用停顿后的两种恢复策略)。"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

from .config import Config


@dataclass
class RateEstimator:
    """基于 ACK 确认字节的滑动窗口投递速率估计 + EWMA。

    应用长时间空闲后没有新的 ACK 样本, ``last_update_us`` 变旧,
    ``age_us`` 增大, 调用方据此判定估计是否失效(stale)。
    """

    window_us: int = 500_000
    alpha: float = 0.3
    samples: deque[tuple[int, int]] = field(default_factory=deque)  # (t_us, acked_bytes)
    ewma_bps: float | None = None
    last_update_us: int | None = None
    last_batch_rate_bps: float | None = None

    def update(self, now_us: int, acked_bytes: int) -> None:
        if acked_bytes <= 0:
            return
        prev = self.last_update_us
        self.samples.append((now_us, acked_bytes))
        cutoff = now_us - self.window_us
        while self.samples and self.samples[0][0] < cutoff:
            self.samples.popleft()
        if prev is not None and now_us > prev:
            inst = acked_bytes * 1_000_000.0 / (now_us - prev)
            self.last_batch_rate_bps = inst
            self.ewma_bps = inst if self.ewma_bps is None else (
                self.alpha * inst + (1 - self.alpha) * self.ewma_bps
            )
        self.last_update_us = now_us

    def window_rate_bps(self, now_us: int) -> float | None:
        if not self.samples:
            return None
        total = sum(b for _, b in self.samples)
        oldest = self.samples[0][0]
        span_us = max(1, now_us - oldest)
        return total * 1_000_000.0 / span_us

    def age_us(self, now_us: int) -> int | None:
        if self.last_update_us is None:
            return None
        return now_us - self.last_update_us

    def is_stale(self, now_us: int, horizon_us: int) -> bool:
        age = self.age_us(now_us)
        return age is None or age > horizon_us

    def reset(self) -> None:
        self.samples.clear()
        self.ewma_bps = None
        self.last_update_us = None
        self.last_batch_rate_bps = None


@dataclass
class CCState:
    cfg: Config
    cwnd_bytes: int = 0
    ssthresh_bytes: int = 0
    in_slow_start: bool = True
    last_loss_us: int | None = None
    loss_events: int = 0
    resume_log: list[dict] = field(default_factory=list)
    estimator: RateEstimator = field(default_factory=RateEstimator)
    # RTT 估计(用于 RTO)
    srtt_us: float | None = None
    rttvar_us: float = 0.0
    rto_us: int = 0
    rto_backoff: int = 1

    def __post_init__(self) -> None:
        mss = self.cfg.mss_bytes
        if self.cwnd_bytes == 0:
            self.cwnd_bytes = self.cfg.init_cwnd_packets * mss
        if self.ssthresh_bytes == 0:
            self.ssthresh_bytes = self.cfg.init_ssthresh_packets * mss
        if self.rto_us == 0:
            self.rto_us = self.cfg.rto_init_us

    # ---- RTT / RTO ----
    def sample_rtt(self, rtt_us: int) -> None:
        if rtt_us <= 0:
            return
        if self.srtt_us is None:
            self.srtt_us = float(rtt_us)
            self.rttvar_us = rtt_us / 2.0
        else:
            beta = 0.25
            self.rttvar_us = (1 - beta) * self.rttvar_us + beta * abs(self.srtt_us - rtt_us)
            self.srtt_us = 0.875 * self.srtt_us + 0.125 * rtt_us
        self.rto_us = min(
            self.cfg.rto_max_us,
            max(self.cfg.rto_min_us, int(self.srtt_us + 4 * self.rttvar_us)),
        )
        self.rto_backoff = 1  # 收到有效 RTT 样本后退出退避

    def timeout_rto(self) -> int:
        """超时后返回退避后的 RTO(有上界)。"""
        self.rto_us = min(self.rto_us * self.rto_backoff * 2,
                          self.cfg.rto_max_us)
        self.rto_backoff = min(self.rto_backoff * 2, 8)
        return self.rto_us

    # ---- ACK 驱动的窗口增长 ----
    def on_ack(self, acked_bytes: int, now_us: int) -> None:
        self.estimator.update(now_us, acked_bytes)
        if acked_bytes <= 0:
            return
        mss = self.cfg.mss_bytes
        if self.in_slow_start or self.cwnd_bytes < self.ssthresh_bytes:
            # 字节计数慢启动: 一个合并 ACK 批确认 N 包就增长 N*MSS
            # (这正是 ACK 压缩会让 cwnd 批量跳变的地方)
            self.cwnd_bytes += acked_bytes
            if self.cwnd_bytes >= self.ssthresh_bytes:
                self.in_slow_start = False
        else:
            # AIMD: 每个 RTT 约增长 1 MSS
            self.cwnd_bytes += int(mss * acked_bytes / max(1, self.cwnd_bytes))

    def on_fast_loss(self, now_us: int) -> None:
        """3 个重复 ACK -> 快重传: 减半 ssthresh/cwnd(简化的快恢复)。"""
        self.loss_events += 1
        self.last_loss_us = now_us
        mss = self.cfg.mss_bytes
        self.ssthresh_bytes = max(2 * mss, int(self.cwnd_bytes * self.cfg.cc_aimd_decrease))
        self.cwnd_bytes = self.ssthresh_bytes
        self.in_slow_start = False

    def on_timeout(self, now_us: int) -> None:
        """RTO 超时: 进入慢启动, cwnd 回到初始值。"""
        self.loss_events += 1
        self.last_loss_us = now_us
        mss = self.cfg.mss_bytes
        self.ssthresh_bytes = max(2 * mss, int(self.cwnd_bytes * self.cfg.cc_aimd_decrease))
        self.cwnd_bytes = self.cfg.init_cwnd_packets * mss
        self.in_slow_start = True
        self.timeout_rto()

    # ---- 应用停顿恢复 ----
    def on_app_resume(self, now_us: int, policy: str, pause_us: int,
                      link_rate_bps: int) -> dict:
        """应用从空闲恢复时决定历史额度如何处理。"""
        old_cwnd = self.cwnd_bytes
        est_age = self.estimator.age_us(now_us)
        est_rate = self.estimator.window_rate_bps(now_us)
        stale = self.estimator.is_stale(now_us, self.cfg.stale_horizon_us)
        mss = self.cfg.mss_bytes
        init_cwnd = self.cfg.init_cwnd_packets * mss

        if policy == "restart":
            # 重新慢启动: 丢弃旧窗口与旧速率估计
            self.cwnd_bytes = init_cwnd
            self.in_slow_start = True
            self.estimator.reset()
            action = "reset_to_init"
            retained_cwnd = init_cwnd
            freshness = 1.0
        elif policy == "retain":
            # 保留部分历史额度: 比例 * 新鲜度衰减, 并有初始窗口地板
            if pause_us <= self.cfg.stale_horizon_us:
                freshness = 1.0
            else:
                freshness = math.exp(
                    -(pause_us - self.cfg.stale_horizon_us) / max(1, self.cfg.stale_tau_us)
                )
            keep = self.cfg.retain_fraction * freshness
            target = int(old_cwnd * keep)
            self.cwnd_bytes = max(init_cwnd, target)
            self.in_slow_start = self.cwnd_bytes < self.ssthresh_bytes
            # 速率估计保留但被标记为 stale(实验中可观察其与真实速率的偏差)
            action = "retain_decayed"
            retained_cwnd = self.cwnd_bytes
        else:
            raise ValueError(f"unknown resume_policy: {policy}")

        rec = {
            "resume_us": now_us,
            "policy": policy,
            "pause_us": pause_us,
            "old_cwnd_pkts": round(old_cwnd / mss, 3),
            "new_cwnd_pkts": round(self.cwnd_bytes / mss, 3),
            "retained_fraction_applied": round(
                (self.cwnd_bytes - init_cwnd) / max(1, old_cwnd - init_cwnd), 3
            ) if old_cwnd > init_cwnd else 0.0,
            "freshness": round(freshness, 4),
            "estimator_age_us": est_age,
            "estimator_rate_bps": round(est_rate, 1) if est_rate is not None else None,
            "link_rate_bps": link_rate_bps,
            "estimate_stale": stale,
            "action": action,
        }
        self.resume_log.append(rec)
        return rec

    def cwnd_packets(self) -> float:
        return self.cwnd_bytes / self.cfg.mss_bytes
