"""指标汇总与正确性不变量校验。"""
from __future__ import annotations

import statistics
from typing import Any

from .engine import Simulation


def _percentile(sorted_vals: list[int], p: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    k = (len(sorted_vals) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = k - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def _max_count_in_window(times: list[int], window_us: int) -> int:
    """排序时间戳序列中, 任意长度 window_us 窗口内的最大点数(突发度)。"""
    if not times:
        return 0
    ts = sorted(times)
    best = 1
    left = 0
    for right in range(len(ts)):
        while ts[right] - ts[left] > window_us:
            left += 1
        best = max(best, right - left + 1)
    return best


def _downsample(series: list[dict], max_points: int = 720) -> list[dict]:
    if len(series) <= max_points:
        return series
    step = len(series) / max_points
    out = []
    for i in range(max_points):
        out.append(series[int(i * step)])
    out.append(series[-1])
    return out


def compute_metrics(sim: Simulation) -> dict[str, Any]:
    cfg = sim.cfg
    events = sim.events
    packets = list(sim.packets.values())
    n_total = cfg.total_data_packets()
    mss = cfg.mss_bytes
    finish = sim.finish_us if sim.finish_us is not None else sim.now

    ack_send_events = [e for e in events if e["type"] == "ACK_SEND"]
    ack_arrive_events = [e for e in events if e["type"] == "ACK_ARRIVE"]
    ack_pack_events = [e for e in events if e["type"] == "PACKET_ACK"]
    drop_events = [e for e in events if e["type"] == "PACKET_DROP"]
    send_events = [e for e in events if e["type"] == "PACKET_SEND"]

    rexmit_attempts = sum(
        1 for p in packets for a in p.attempts if a["kind"] != "data"
    )
    data_attempts = sum(
        1 for p in packets for a in p.attempts if a["kind"] == "data"
    )
    fast_rexmit = sum(1 for p in packets for a in p.attempts
                      if a["kind"] == "fast_retransmit")
    timeout_rexmit = sum(1 for p in packets for a in p.attempts
                         if a["kind"] == "timeout")

    waits = sorted(p.queue_wait_us for p in packets
                   if p.queue_wait_us is not None)
    rtts = sorted(p.rtt_us for p in packets if p.rtt_us is not None)

    q_series = [s["q_pkts"] for s in sim.samples]
    cwnd_series = [s["cwnd_pkts"] for s in sim.samples]
    inflight_series = [s["inflight_pkts"] for s in sim.samples]
    token_series = [s["token_balance_bytes"] for s in sim.samples]

    # 队列峰值以每次入/出队记录的 q_history 为准(采样可能漏掉瞬时突发)
    q_peak_event = max((q for _, q in sim.q_history), default=0)
    q_peak_pkts = max(q_peak_event, max(q_series, default=0))
    # 窗口内队列峰值(事件级精确)
    def _q_peak_between(t0: int, t1: int) -> int:
        return max((q for t, q in sim.q_history if t0 <= t <= t1), default=0)

    serial_us = (mss * 1_000_000 + cfg.link_rate_bps - 1) // cfg.link_rate_bps
    burst_max = _max_count_in_window(sim.send_times, serial_us)
    ack_arrival_times = [e["t_us"] for e in ack_arrive_events]
    ack_burst_max = _max_count_in_window(ack_arrival_times, serial_us)

    # 阶段完成时间(该阶段最后一个被确认的包)
    phase_done: dict[int, int] = {}
    for p in packets:
        if p.acked_us is not None:
            phase_done[p.phase] = max(phase_done.get(p.phase, 0), p.acked_us)

    # 恢复窗口内的排队归因
    resume = sim.resume_record
    resume_windows: dict[str, Any] = {}
    if resume is not None:
        r0 = resume["resume_us"]
        early = [s for s in sim.samples if r0 <= s["t_us"] <= r0 + 250_000]
        late = [s for s in sim.samples if s["t_us"] > r0 + 250_000]
        d_early = [e for e in drop_events if r0 <= e["t_us"] <= r0 + 250_000]
        d_late = [e for e in drop_events if e["t_us"] > r0 + 250_000]
        old_cwnd = resume["old_cwnd_pkts"]
        recover_us = None
        for s in sim.samples:
            if s["t_us"] >= r0 and s["cwnd_pkts"] >= old_cwnd - 1e-9:
                recover_us = s["t_us"] - r0
                break
        # 恢复瞬间(同一时刻)实际放出的新数据分组数 = min(令牌桶蓄额, 恢复后 cwnd)
        resume_burst_pkts = sum(
            1 for e in events
            if e["type"] == "PACKET_SEND" and e["t_us"] == r0
            and e.get("kind") == "data"
        )
        resume_windows = {
            "resume_us": r0,
            "resume_instant_burst_pkts": resume_burst_pkts,
            "instant_5ms_peak_q_pkts": _q_peak_between(r0, r0 + 5_000),
            "ramp_5_250ms_peak_q_pkts": _q_peak_between(r0 + 5_000, r0 + 250_000),
            "early_250ms_peak_q_pkts": _q_peak_between(r0, r0 + 250_000),
            "late_peak_q_pkts": _q_peak_between(r0 + 250_000, finish),
            "early_drops": len(d_early),
            "late_drops": len(d_late),
            "cwnd_recover_us": recover_us,
            "state_at_resume": resume.get("state_at_resume"),
            "queue_at_resume_samples": [
                {"t_us": s["t_us"] - r0, "q_pkts": s["q_pkts"],
                 "cwnd_pkts": s["cwnd_pkts"], "inflight_pkts": s["inflight_pkts"]}
                for s in early
            ],
        }

    total_bytes = n_total * mss
    metrics: dict[str, Any] = {
        "config_name": cfg.name,
        "completed": sim.completed,
        "stop_reason": sim.stop_reason,
        "timed_out": sim.timed_out,
        "finish_us": finish,
        "duration_s": round(finish / 1_000_000, 4),
        "wall_seconds": round(sim.wall_seconds, 4),
        "total_packets": n_total,
        "total_bytes": total_bytes,
        "throughput_bps": round(total_bytes * 1_000_000 / max(1, finish), 1),
        "data_send_attempts": data_attempts,
        "wire_attempts_total": sim.wire_attempts,
        "retransmissions_total": rexmit_attempts,
        "fast_retransmits": fast_rexmit,
        "timeout_retransmits": timeout_rexmit,
        "drops": sim.drops,
        "drop_seqs": sim.drop_seqs,
        "acks_emitted": len(ack_send_events),
        "acks_received": len(ack_arrive_events),
        "ack_ratio_per_packet": round(len(ack_send_events) / max(1, n_total), 4),
        "packets_per_ack": round(n_total / max(1, len(ack_send_events)), 3),
        "ack_arrival_burst_max_pkts": ack_burst_max,
        "sender_burst_max_pkts": burst_max,
        "serialization_us": serial_us,
        "queue_peak_pkts": q_peak_pkts,
        "queue_peak_us": sim.q_peak_us,
        "queue_mean_pkts": round(statistics.fmean(q_series), 3) if q_series else 0,
        "inflight_peak_pkts": max(inflight_series, default=0),
        "cwnd_peak_pkts": round(max(cwnd_series, default=0), 2),
        "token_balance_min_bytes": min(token_series, default=0),
        "queue_wait_us": {
            "min": waits[0] if waits else None,
            "p50": _percentile(waits, 0.5),
            "p95": _percentile(waits, 0.95),
            "p99": _percentile(waits, 0.99),
            "max": waits[-1] if waits else None,
            "mean": round(statistics.fmean(waits), 1) if waits else None,
        },
        "rtt_us": {
            "min": rtts[0] if rtts else None,
            "p50": _percentile(rtts, 0.5),
            "p95": _percentile(rtts, 0.95),
            "max": rtts[-1] if rtts else None,
            "mean": round(statistics.fmean(rtts), 1) if rtts else None,
            "samples": len(rtts),
        },
        "phase_done_us": {str(k): v for k, v in sorted(phase_done.items())},
        "resume": resume,
        "resume_windows": resume_windows,
        "timeseries": _downsample(sim.samples),
        "checks": check_invariants(sim),
    }
    metrics["all_checks_passed"] = all(c["ok"] for c in metrics["checks"])
    return metrics


def check_invariants(sim: Simulation) -> list[dict[str, Any]]:
    cfg = sim.cfg
    checks: list[dict[str, Any]] = []

    # 1) 终态: 全部确认且在途台账为空
    all_acked = all(p.status == "acked" for p in sim.packets.values()) \
        and len(sim.packets) == cfg.total_data_packets()
    checks.append({
        "name": "terminal_all_acked",
        "ok": sim.completed and all_acked and sim.budget.ledger.packets == 0,
        "detail": f"completed={sim.completed}, packets={len(sim.packets)}, "
                 f"acked={sum(1 for p in sim.packets.values() if p.status=='acked')}, "
                 f"inflight={sim.budget.ledger.packets}",
    })

    # 2) 令牌守恒: 每次线上尝试恰好消耗一个分组大小的令牌
    attempt_bytes = sum(p.size * len(p.attempts) for p in sim.packets.values())
    consumed = sim.budget.total_token_bytes_consumed
    checks.append({
        "name": "token_conservation",
        "ok": attempt_bytes == consumed and len(sim.send_times) == sim.wire_attempts,
        "detail": f"attempt_bytes={attempt_bytes}, token_consumed={consumed}, "
                 f"wire_attempts={sim.wire_attempts}, send_times={len(sim.send_times)}",
    })

    # 3) 令牌余额非负(采样点)
    min_tok = min((s["token_balance_bytes"] for s in sim.samples), default=0)
    checks.append({
        "name": "token_balance_nonnegative",
        "ok": min_tok >= 0,
        "detail": f"min sampled token balance = {min_tok} bytes",
    })

    # 4) 逐包生命周期时序合法
    bad: list[int] = []
    for p in sim.packets.values():
        if p.acked_us is not None:
            chain = [p.enqueue_us, p.tx_start_us, p.tx_done_us,
                     p.rx_arrive_us, p.acked_us]
            chain = [x for x in chain if x is not None]
            if any(chain[i] > chain[i + 1] for i in range(len(chain) - 1)):
                bad.append(p.seq)
    checks.append({
        "name": "packet_lifecycle_order",
        "ok": not bad,
        "detail": f"violating seqs={bad[:10]}",
    })

    # 5) 事件时间戳非递减(堆按时间弹出)
    ts = [e["t_us"] for e in sim.events]
    mono = all(ts[i] <= ts[i + 1] for i in range(len(ts) - 1))
    checks.append({
        "name": "event_time_monotonic",
        "ok": mono,
        "detail": f"events={len(ts)}, nondecreasing={mono}",
    })

    # 6) ACK 数与合并配置方向一致(immediate 不应少于 combined)
    n = cfg.total_data_packets()
    if cfg.ack_mode == "immediate":
        ok = sim.receiver.acks_emitted >= n - 1
        detail = f"acks={sim.receiver.acks_emitted}, packets={n}"
    else:
        ok = sim.receiver.acks_emitted <= n
        detail = f"acks={sim.receiver.acks_emitted}, packets={n}, mode={cfg.ack_mode}"
    checks.append({"name": "ack_count_sane", "ok": ok, "detail": detail})

    # 7) 在途台账字节 == 各在途包大小之和(台账自身不变量)
    ledger_ok = sim.budget.ledger.bytes == sum(
        sim.packets[s].size for s in sim.budget.ledger.sizes
        if s in sim.packets
    )
    checks.append({
        "name": "inflight_ledger_consistent",
        "ok": ledger_ok,
        "detail": f"ledger_bytes={sim.budget.ledger.bytes}, "
                 f"ledger_pkts={sim.budget.ledger.packets}",
    })
    return checks
