"""确定性离散事件传输仿真引擎。

拓扑(单瓶颈):

  应用阶段源 -> 发送方发送泵(窗口闸门 + 令牌桶) -> 路由器 drop-tail 缓冲
  -> 瓶颈链路(串行化 + 传播) -> 接收方(累计/合并 ACK)
  -> ACK 回程(传播) -> 发送方 ACK 处理(结算在途 / CC / 重传决策)

时间为整数微秒, 事件用堆 + 单调 tie-break, 无随机数, 相同 Config
两次运行产生完全相同的事件流与逐包记录。
"""
from __future__ import annotations

import heapq
import itertools
import time as wall_time
from collections import deque
from typing import Any

from .budget import SendBudget
from .cc import CCState
from .config import Config
from .receiver import Receiver
from .trace import PacketRecord


class Simulation:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.heap: list[tuple[int, int, str, dict]] = []
        self._tie = itertools.count()
        self.events: list[dict[str, Any]] = []

        self.packets: dict[int, PacketRecord] = {}
        self.seq_counter = 0
        self.app_queue: deque[PacketRecord] = deque()
        self.router_queue: deque[PacketRecord] = deque()
        self.pending_rexmit: deque[int] = deque()

        self.budget = SendBudget(cfg)
        self.cc = CCState(cfg)
        self.receiver = Receiver(cfg)

        # 链路状态
        self.link_free_at = 0
        self.q_bytes = 0

        # 定时器世代(使旧唤醒失效)
        self.wake_gen = 0

        # 恢复 / 重复 ACK
        self.dup_counts: dict[int, int] = {}
        self.fast_rexmit_seq: int | None = None

        # 统计
        self.now = 0
        self.wire_attempts = 0
        self.drops = 0
        self.drop_seqs: list[int] = []
        self.acks_received = 0
        self.send_times: list[int] = []
        self.samples: list[dict] = []
        self.q_history: list[tuple[int, int]] = []   # (t_us, 队列包数) 每次入/出队
        self.q_peak_pkts = 0
        self.q_peak_us = 0
        self.resume_record: dict | None = None

        # 终止状态
        self.completed = False
        self.timed_out = False
        self.stop_reason = "not_started"
        self.finish_us: int | None = None
        self.wall_seconds = 0.0

        self.phases = cfg.phases()

    # ------------------------------------------------------------------ 事件
    def schedule(self, t_us: int, kind: str, **data: Any) -> None:
        heapq.heappush(self.heap, (int(t_us), next(self._tie), kind, data))

    def log(self, t_us: int, etype: str, **fields: Any) -> None:
        fields.pop("t_us", None)  # 展开的快照/ACK 字典可能自带同值 t_us
        rec = {"i": len(self.events), "t_us": int(t_us), "type": etype}
        rec.update(fields)
        self.events.append(rec)

    # ------------------------------------------------------------------ 运行
    def run(self) -> "Simulation":
        t0 = wall_time.perf_counter()
        for idx, (at_us, count) in enumerate(self.phases):
            self.schedule(at_us, "phase", phase_idx=idx, count=count)
        self.schedule(self.cfg.sample_interval_us, "sample")
        self.schedule(self.cfg.watchdog_us, "watchdog")

        while self.heap:
            t, _tie, kind, data = heapq.heappop(self.heap)
            if self.completed:
                break
            if t > self.cfg.duration_limit_us:
                self.timed_out = True
                self.stop_reason = "duration_limit"
                self.finish_us = self.cfg.duration_limit_us
                self.log(t, "SIM_STOP", reason=self.stop_reason)
                break
            self.now = t
            handler = getattr(self, f"_on_{kind}", None)
            if handler is None:
                raise RuntimeError(f"no handler for event kind: {kind}")
            handler(t, data)

        if not self.completed and self.finish_us is None:
            self.stop_reason = "event_queue_empty"
            self.finish_us = self.now
            self.log(self.now, "SIM_STOP", reason=self.stop_reason)

        self.wall_seconds = wall_time.perf_counter() - t0
        return self

    # ------------------------------------------------------------- 应用阶段
    def _on_phase(self, t: int, d: dict) -> None:
        idx = d["phase_idx"]
        count = d["count"]
        phase_at = self.phases[idx][0]
        for _ in range(count):
            seq = self.seq_counter
            self.seq_counter += 1
            pkt = PacketRecord(seq=seq, size=self.cfg.mss_bytes, phase=idx, born_us=t)
            self.packets[seq] = pkt
            self.app_queue.append(pkt)
            self.log(t, "APP_GENERATE", seq=seq, phase=idx, born_us=t,
                    phase_at_us=phase_at)

        if idx > 0:
            gap = t - self.phases[idx - 1][0]
            rec = self.cc.on_app_resume(t, self.cfg.resume_policy, gap,
                                        self.cfg.link_rate_bps)
            rec["state_at_resume"] = {
                "inflight_pkts": self.budget.ledger.packets,
                "inflight_bytes": self.budget.ledger.bytes,
                "queue_pkts": len(self.router_queue),
                "queue_bytes": self.q_bytes,
                "token_balance_bytes": self.budget.tokens.balance_bytes(t),
                "app_queue_pkts": len(self.app_queue),
            }
            self.resume_record = rec
            self.log(t, "APP_RESUME", **rec)

        self._pump(t)

    # ------------------------------------------------------------- 发送泵
    def _schedule_wake(self, now: int, delay_us: int) -> None:
        self.wake_gen += 1
        self.schedule(now + max(1, delay_us), "send_wake", gen=self.wake_gen)

    def _schedule_next_wake(self, now: int) -> None:
        # 有待重传分组被令牌挡住
        if self.pending_rexmit:
            seq = self.pending_rexmit[0]
            pkt = self.packets[seq]
            if not self.budget.tokens.can_consume(pkt.size, now):
                wait = self.budget.wait_for_tokens_us(pkt.size, now)
                if wait is not None:
                    self._schedule_wake(now, wait)
                # wait is None: ACK 资助模式, 等 ACK 事件驱动
                return
        # 有新数据
        if self.app_queue:
            head = self.app_queue[0]
            if self.budget.window_room_bytes(self.cc.cwnd_bytes) < head.size:
                # 窗口耗尽: 等 ACK 事件驱动, 不设定时器
                return
            if not self.budget.tokens.can_consume(head.size, now):
                wait = self.budget.wait_for_tokens_us(head.size, now)
                if wait is not None:
                    self._schedule_wake(now, wait)

    def _on_send_wake(self, t: int, d: dict) -> None:
        if d.get("gen") != self.wake_gen:
            return
        self._pump(t)

    def _pump(self, now: int) -> None:
        # 1) 先冲刷重传队列(严格经过令牌预算)
        while self.pending_rexmit:
            seq = self.pending_rexmit[0]
            pkt = self.packets[seq]
            if seq not in self.budget.ledger.sizes or pkt.status == "acked":
                self.pending_rexmit.popleft()
                continue
            if self.budget.reserve_retransmit(seq, pkt.size, now):
                self.pending_rexmit.popleft()
                kind = pkt.attempts[-1]["kind"] if pkt.attempts else "retransmit"
                # 尝试类型由请求方记录在最后一次 attempt 之前? 这里用队列标记
                self._wire_send(pkt, now, self._rexmit_kind(seq))
            else:
                wait = self.budget.wait_for_tokens_us(pkt.size, now)
                if wait is not None:
                    self._schedule_wake(now, wait)
                return

        # 2) 新数据: 同一时刻可按桶余额/窗口连续突发
        while self.app_queue:
            pkt = self.app_queue[0]
            if self.budget.reserve_new(pkt.seq, pkt.size, self.cc.cwnd_bytes, now):
                self.app_queue.popleft()
                self._wire_send(pkt, now, "data")
            else:
                break

        # 3) 为剩余工作安排下一次令牌唤醒
        self._schedule_next_wake(now)

    def _rexmit_kind(self, seq: int) -> str:
        return getattr(self, "_rexmit_kinds", {}).pop(seq, "retransmit")

    def _request_rexmit(self, seq: int, now: int, kind: str) -> None:
        if not hasattr(self, "_rexmit_kinds"):
            self._rexmit_kinds = {}
        self._rexmit_kinds[seq] = kind
        if seq not in self.pending_rexmit:
            self.pending_rexmit.append(seq)

    def _wire_send(self, pkt: PacketRecord, now: int, kind: str) -> None:
        pkt.add_attempt(now, kind)
        pkt.status = "sent"
        self.wire_attempts += 1
        self.send_times.append(now)
        self.log(now, "PACKET_SEND", seq=pkt.seq, kind=kind,
                 attempt_index=len(pkt.attempts),
                 cwnd_pkts=round(self.cc.cwnd_packets(), 3),
                 **self.budget.snapshot(now))
        self._router_enqueue(pkt, now)

    # ------------------------------------------------------------- 路由器/链路
    def _router_enqueue(self, pkt: PacketRecord, now: int) -> None:
        cap_pkts = self.cfg.buffer_packets
        cap_bytes = self.cfg.buffer_capacity_bytes()
        if len(self.router_queue) >= cap_pkts or self.q_bytes + pkt.size > cap_bytes:
            pkt.status = "dropped"
            pkt.drop_us = now
            pkt.drop_reason = "buffer_full"
            self.drops += 1
            self.drop_seqs.append(pkt.seq)
            self.log(now, "PACKET_DROP", seq=pkt.seq,
                     q_pkts=len(self.router_queue), q_bytes=self.q_bytes,
                     buffer_pkts=cap_pkts, reason="buffer_full")
            return
        if pkt.enqueue_us is None:
            pkt.enqueue_us = now
        self.router_queue.append(pkt)
        self.q_bytes += pkt.size
        self._record_q(now)
        self.log(now, "QUEUE_ENQUEUE", seq=pkt.seq,
                 q_pkts=len(self.router_queue), q_bytes=self.q_bytes)
        self._pump_link(now)

    def _record_q(self, now: int) -> None:
        q = len(self.router_queue)
        self.q_history.append((now, q))
        if q > self.q_peak_pkts:
            self.q_peak_pkts = q
            self.q_peak_us = now

    def _pump_link(self, now: int) -> None:
        if self.link_free_at > now or not self.router_queue:
            return
        pkt = self.router_queue.popleft()
        self.q_bytes -= pkt.size
        self._record_q(now)
        if pkt.tx_start_us is None:
            pkt.tx_start_us = now
        if pkt.queue_wait_us is None and pkt.enqueue_us is not None:
            pkt.queue_wait_us = now - pkt.enqueue_us
        serial_us = (pkt.size * 1_000_000 + self.cfg.link_rate_bps - 1) \
            // self.cfg.link_rate_bps
        done = now + serial_us
        if pkt.tx_done_us is None:
            pkt.tx_done_us = done
        self.link_free_at = done
        attempt_index = len(pkt.attempts)
        self.log(now, "LINK_TX_START", seq=pkt.seq, attempt_index=attempt_index,
                 serial_us=serial_us, q_pkts_after=len(self.router_queue),
                 queue_wait_us=pkt.queue_wait_us)
        self.schedule(done, "link_tx_done", seq=pkt.seq,
                      attempt_index=attempt_index)

    def _on_link_tx_done(self, t: int, d: dict) -> None:
        seq = d["seq"]
        pkt = self.packets[seq]
        self.log(t, "LINK_TX_DONE", seq=seq, attempt_index=d["attempt_index"])
        self.schedule(t + self.cfg.prop_delay_us, "rx_arrive",
                      seq=seq, attempt_index=d["attempt_index"])
        self._pump_link(t)

    # ------------------------------------------------------------- 接收方/ACK
    def _ack_serial_us(self) -> int:
        return (self.cfg.ack_size_bytes * 1_000_000
                + self.cfg.ack_rate_bps - 1) // self.cfg.ack_rate_bps

    def _send_ack(self, t: int, ack: dict) -> None:
        self.log(t, "ACK_SEND", **{k: v for k, v in ack.items()
                                   if k != "t_us"})
        arrive = t + self._ack_serial_us() + self.cfg.ack_prop_delay_us
        self.schedule(arrive, "ack_arrive",
                      ack_id=ack["ack_id"], ack_seq=ack["ack_seq"],
                      reason=ack["reason"])

    def _on_rx_arrive(self, t: int, d: dict) -> None:
        seq = d["seq"]
        pkt = self.packets[seq]
        if pkt.rx_arrive_us is None:
            pkt.rx_arrive_us = t
            pkt.status = "delivered"
        else:
            pkt.dup_arrivals += 1
        self.log(t, "RX_ARRIVE", seq=seq, attempt_index=d["attempt_index"],
                 dup_arrivals=pkt.dup_arrivals)
        decision = self.receiver.on_packet_arrival(seq, t)
        if decision.ack is not None:
            self._send_ack(t, decision.ack)
        if decision.arm_timer_us is not None:
            self.schedule(t + decision.arm_timer_us, "ack_timer",
                          gen=decision.timer_gen)

    def _on_ack_timer(self, t: int, d: dict) -> None:
        decision = self.receiver.on_timer(t, d.get("gen", -1))
        if decision.ack is not None:
            self._send_ack(t, decision.ack)

    def _on_ack_arrive(self, t: int, d: dict) -> None:
        ack_seq = d["ack_seq"]
        self.acks_received += 1
        self.log(t, "ACK_ARRIVE", ack_id=d["ack_id"], ack_seq=ack_seq,
                 reason=d["reason"], **self.budget.snapshot(t))

        acked_seqs, freed = self.budget.on_ack_batch(ack_seq, t)
        for seq in acked_seqs:
            pkt = self.packets[seq]
            pkt.acked_us = t
            pkt.status = "acked"
            last_send_us = pkt.attempts[-1]["t_us"] if pkt.attempts else t
            pkt.rtt_us = t - last_send_us
            # Karn 算法: 发生过重传的包其 ACK 对应哪次发送有歧义,
            # 不把(可能包含恢复等待的)RTT 样本送入 RTO 估计, 防止
            # "丢包 -> RTT 虚高 -> RTO 膨胀 -> 恢复更慢" 的死亡螺旋。
            rtt_used = len(pkt.attempts) == 1
            if rtt_used:
                self.cc.sample_rtt(pkt.rtt_us)
            self.log(t, "PACKET_ACK", seq=seq, rtt_us=pkt.rtt_us,
                     rtt_sample_used=rtt_used,
                     attempt_index=len(pkt.attempts))

        if freed > 0:
            self.cc.on_ack(freed, t)
            self.dup_counts.clear()
            self.fast_rexmit_seq = None
        else:
            una = self.budget.ledger.oldest_seq()
            if una is not None and ack_seq == una:
                n = self.dup_counts.get(ack_seq, 0) + 1
                self.dup_counts[ack_seq] = n
                self.log(t, "DUP_ACK", ack_seq=ack_seq, dup_count=n)
                if n >= self.cfg.fast_rexmit_dups and \
                        self.fast_rexmit_seq != ack_seq:
                    self.fast_rexmit_seq = ack_seq
                    self.cc.on_fast_loss(t)
                    self.log(t, "FAST_RETX", seq=ack_seq,
                             cwnd_pkts=round(self.cc.cwnd_packets(), 3),
                             ssthresh_pkts=round(
                                 self.cc.ssthresh_bytes / self.cfg.mss_bytes, 3))
                    self._request_rexmit(ack_seq, t, "fast_retransmit")

        self._pump(t)
        self._check_completion(t)

    # ------------------------------------------------------------- RTO 看门狗
    def _on_watchdog(self, t: int, d: dict) -> None:
        """周期性检查最老在途包是否超过 RTO; 超时则重传并退避。

        用周期看门狗而非单一定时器, 避免多个丢包缺口时定时器目标错配
        导致的恢复饥饿; RTO 本身由 SRTT/RTTVAR 自适应并带指数退避上界。
        """
        oldest = self.budget.ledger.oldest_seq()
        if oldest is not None:
            pkt = self.packets[oldest]
            last_send_us = pkt.attempts[-1]["t_us"] if pkt.attempts else t
            if t - last_send_us >= self.cc.rto_us:
                self.log(t, "RTO_FIRE", seq=oldest, rto_us=self.cc.rto_us,
                         age_us=t - last_send_us,
                         cwnd_pkts=round(self.cc.cwnd_packets(), 3))
                self.cc.on_timeout(t)
                self.dup_counts.clear()
                self.fast_rexmit_seq = None
                self._request_rexmit(oldest, t, "timeout")
                self._pump(t)
        self.schedule(t + self.cfg.watchdog_us, "watchdog")

    # ------------------------------------------------------------- 采样/完成
    def _on_sample(self, t: int, d: dict) -> None:
        rate = self.cc.estimator.window_rate_bps(t)
        snap = {
            "t_us": t,
            "q_pkts": len(self.router_queue),
            "q_bytes": self.q_bytes,
            "app_queue_pkts": len(self.app_queue),
            "cwnd_pkts": round(self.cc.cwnd_packets(), 3),
            "in_slow_start": self.cc.in_slow_start,
            "rate_est_bps": round(rate, 1) if rate is not None else None,
            **self.budget.snapshot(t),
        }
        self.samples.append(snap)
        self.log(t, "SAMPLE", **{k: v for k, v in snap.items() if k != "t_us"})
        self.schedule(t + self.cfg.sample_interval_us, "sample")

    def _all_phases_generated(self) -> bool:
        return self.seq_counter >= sum(c for _, c in self.phases)

    def _check_completion(self, t: int) -> None:
        if (self._all_phases_generated() and not self.app_queue
                and not self.pending_rexmit
                and self.budget.ledger.packets == 0):
            self.completed = True
            self.stop_reason = "all_acked"
            self.finish_us = t
            self.log(t, "SIM_COMPLETE", finish_us=t,
                     total_packets=self.seq_counter,
                     cwnd_pkts=round(self.cc.cwnd_packets(), 3))
