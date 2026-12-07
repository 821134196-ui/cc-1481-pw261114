"""实验运行器: 运行 Config -> 计算指标 -> 落盘可重放记录 -> 断言门 -> 汇总。

三个入口:

* :func:`run_verification` —— 12 个标准场景, 对确认压缩 / 应用停顿 /
  缓冲变小三条验证轴给出显式量化断言(``verification_checks.json``);
* :func:`run_matrix` —— 36 格策略矩阵 + 5 格缓冲扫描 + 6 个恢复溢出
  探针, 输出 ``matrix_results.json/csv`` 与 ``matrix_analysis.json``;
* :func:`run_config` —— 单个配置的运行与落盘, 供 CLI / 测试 / 回放使用。

所有运行都是确定性的(整数时间、无随机数); 记录目录含 config / events /
packets / metrics / run_meta(哈希) / SHA256SUMS。
"""
from __future__ import annotations

import csv
import json
import math
import os
import platform
import sys
from datetime import datetime, timezone
from typing import Any

from . import __version__
from .config import (
    Config,
    buffer_sweep_configs,
    policy_matrix,
    regime_probe_configs,
    verification_scenarios,
)
from .engine import Simulation
from .metrics import compute_metrics
from .trace import write_trace_dir

RESULTS_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "results")


# --------------------------------------------------------------------------- 运行
def run_config(cfg: Config, out_dir: str | None = None) -> dict[str, Any]:
    """跑一个配置; 给定 ``out_dir`` 时写出完整可重放记录目录。"""
    sim = Simulation(cfg).run()
    metrics = compute_metrics(sim)
    trace_dir = None
    if out_dir is not None:
        meta = {
            "tool": "transport_lab",
            "package_version": __version__,
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "ran_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "config_name": cfg.name,
            "seed": cfg.seed,
            "wall_seconds": round(sim.wall_seconds, 6),
            "note": "ran_at/wall_seconds 不参与确定性哈希; packets/events 哈希才是重放依据",
        }
        write_trace_dir(
            out_dir, cfg.to_dict(), sim.events, list(sim.packets.values()),
            metrics, meta,
        )
        trace_dir = out_dir
    return {"cfg": cfg, "metrics": metrics, "sim": sim, "trace_dir": trace_dir}


def compact_row(out: dict[str, Any]) -> dict[str, Any]:
    """从运行结果提取报告/断言用的扁平指标行(JSON 安全)。"""
    m = out["metrics"]
    c: Config = out["cfg"]
    rw = m.get("resume_windows") or {}
    rs = m.get("resume") or {}
    # 恢复时刻之前的丢包(衡量历史阶段是否污染恢复对比)
    r0 = rs.get("resume_us") if rs else None
    pre_resume_drops = sum(
        1 for e in out["sim"].events
        if e["type"] == "PACKET_DROP" and (r0 is None or e["t_us"] < r0)
    )
    return {
        "name": c.name,
        "trace_dir": out.get("trace_dir"),
        "completed": m["completed"],
        "stop_reason": m["stop_reason"],
        "timed_out": m["timed_out"],
        "all_checks_passed": m["all_checks_passed"],
        "finish_us": m["finish_us"],
        "duration_s": m["duration_s"],
        "wall_seconds": m["wall_seconds"],
        "total_packets": m["total_packets"],
        "throughput_bps": m["throughput_bps"],
        "acks_emitted": m["acks_emitted"],
        "acks_received": m["acks_received"],
        "ack_ratio_per_packet": m["ack_ratio_per_packet"],
        "packets_per_ack": m["packets_per_ack"],
        "sender_burst_max_pkts": m["sender_burst_max_pkts"],
        "ack_arrival_burst_max_pkts": m["ack_arrival_burst_max_pkts"],
        "drops": m["drops"],
        "drop_seqs": m["drop_seqs"],
        "pre_resume_drops": pre_resume_drops,
        "retransmissions": m["retransmissions_total"],
        "fast_rex": m["fast_retransmits"],
        "timeout_rex": m["timeout_retransmits"],
        "queue_peak_pkts": m["queue_peak_pkts"],
        "queue_mean_pkts": m["queue_mean_pkts"],
        "cwnd_peak_pkts": m["cwnd_peak_pkts"],
        "queue_wait_p95_us": (m["queue_wait_us"] or {}).get("p95"),
        "queue_wait_max_us": (m["queue_wait_us"] or {}).get("max"),
        "rtt_p50_us": (m["rtt_us"] or {}).get("p50"),
        "rtt_p95_us": (m["rtt_us"] or {}).get("p95"),
        # 配置维度
        "buffer_packets": c.buffer_packets,
        "mss_bytes": c.mss_bytes,
        "ack_mode": c.ack_mode,
        "ack_every": c.ack_every,
        "ack_delay_us": c.ack_delay_us,
        "budget_binding": c.budget_binding,
        "token_cap_packets": c.token_cap_packets,
        "pacing_ratio": c.pacing_ratio,
        "pause_us": c.pause_us,
        "pause_ms": c.pause_us // 1000,
        "resume_policy": c.resume_policy,
        "retain_fraction": c.retain_fraction,
        "stale_horizon_us": c.stale_horizon_us,
        "stale_tau_us": c.stale_tau_us,
        # 恢复归因
        "resume": rs,
        "resume_instant_burst_pkts": rw.get("resume_instant_burst_pkts"),
        "instant_5ms_peak_q_pkts": rw.get("instant_5ms_peak_q_pkts"),
        "ramp_5_250ms_peak_q_pkts": rw.get("ramp_5_250ms_peak_q_pkts"),
        "early_250ms_peak_q_pkts": rw.get("early_250ms_peak_q_pkts"),
        "late_peak_q_pkts": rw.get("late_peak_q_pkts"),
        "early_drops": rw.get("early_drops"),
        "late_drops": rw.get("late_drops"),
        "cwnd_recover_us": rw.get("cwnd_recover_us"),
        "state_at_resume": rw.get("state_at_resume"),
        "invariants": [
            {"name": ch["name"], "ok": ch["ok"], "detail": ch["detail"]}
            for ch in m["checks"]
        ],
    }


# --------------------------------------------------------------------------- 断言
def check(cid: str, axis: str, title: str, ok: bool, detail: str,
          expected: Any = None, observed: Any = None) -> dict[str, Any]:
    return {
        "id": cid, "axis": axis, "title": title, "passed": bool(ok),
        "detail": detail, "expected": expected, "observed": observed,
    }


def find_row(rows: list[dict[str, Any]], *substrings: str) -> dict[str, Any]:
    for r in rows:
        if all(s in r["name"] for s in substrings):
            return r
    raise KeyError(
        f"未找到匹配 {substrings!r} 的场景; 现有: {[r['name'] for r in rows]}"
    )


def _gate_all_terminal(rows: list[dict[str, Any]], checks: list[dict]) -> None:
    bad = [r["name"] for r in rows
           if not r["completed"] or not r["all_checks_passed"]]
    checks.append(check(
        "G0-invariants", "全局", "所有场景终态完成且 7 项不变量全部通过",
        not bad,
        "失败场景: " + (", ".join(bad) if bad else "无"),
        expected="全部 completed=True 且 all_checks_passed=True",
        observed={"failed": bad},
    ))


def evaluate_verification(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """对 12 个标准场景执行三条验证轴的显式量化断言。"""
    ch: list[dict[str, Any]] = []
    _gate_all_terminal(rows, ch)

    # ---- 轴 1: 确认压缩 -------------------------------------------------
    imm = find_row(rows, "ackcmp-immediate")
    cnt = find_row(rows, "ackcmp-count")
    tim = find_row(rows, "ackcmp-time")
    comb = find_row(rows, "ackcmp-combined-e4", "clock_gated")
    grant = find_row(rows, "ackcmp-combined-e4", "ack_granted")

    ch.append(check(
        "V1.1-immediate-ack-every-packet", "确认压缩",
        "immediate 模式 300 包产生约 300 个 ACK(无合并)",
        imm["acks_emitted"] >= 299 and imm["packets_per_ack"] <= 1.02,
        f"acks={imm['acks_emitted']}, packets/ack={imm['packets_per_ack']}, "
        f"qPeak={imm['queue_peak_pkts']}",
        expected="acks≈300, packets/ack≈1", observed=imm["acks_emitted"]))

    ch.append(check(
        "V1.2-count-merge-4x", "确认压缩",
        "count 模式每 4 包一个 ACK => ACK 数精确压缩到 75",
        70 <= cnt["acks_emitted"] <= 76 and cnt["packets_per_ack"] >= 3.9,
        f"acks={cnt['acks_emitted']}, packets/ack={cnt['packets_per_ack']}",
        expected="acks=75 (300/4)", observed=cnt["acks_emitted"]))

    ch.append(check(
        "V1.3-time-merge", "确认压缩",
        "time 模式 1.5ms 定时器按到达节奏合并约 2 包/ACK",
        100 <= tim["acks_emitted"] <= 200 and tim["packets_per_ack"] >= 1.8,
        f"acks={tim['acks_emitted']}, packets/ack={tim['packets_per_ack']}",
        expected="acks≈150", observed=tim["acks_emitted"]))

    ch.append(check(
        "V1.4-combined-compresses", "确认压缩",
        "combined(计数+定时)同样把 ACK 数压缩到 immediate 的 40% 以下",
        100 <= comb["acks_emitted"] <= 200
        and comb["acks_emitted"] < 0.6 * imm["acks_emitted"],
        f"combined acks={comb['acks_emitted']} vs immediate={imm['acks_emitted']}, "
        f"packets/ack={comb['packets_per_ack']}, qPeak={comb['queue_peak_pkts']}",
        expected="acks≈150 (<180)", observed=comb["acks_emitted"]))

    ch.append(check(
        "V1.5-binding-control-ack-grant-burst", "确认压缩",
        "对照臂: ACK 批直接资助令牌时压缩率相同, 但批量授权造成显著排队",
        abs(grant["acks_emitted"] - comb["acks_emitted"]) <= 0.35 * comb["acks_emitted"]
        and grant["queue_peak_pkts"] >= 10
        and grant["queue_peak_pkts"] >= 2 * max(1, comb["queue_peak_pkts"]),
        f"ack_granted: acks={grant['acks_emitted']}, qPeak={grant['queue_peak_pkts']}, "
        f"drops={grant['drops']}; clock_gated combined: acks={comb['acks_emitted']}, "
        f"qPeak={comb['queue_peak_pkts']}",
        expected="ACK 数相近但 ack_granted qPeak>=10 且 >=2x clock_gated",
        observed={"grant_qpeak": grant["queue_peak_pkts"],
                 "clock_qpeak": comb["queue_peak_pkts"],
                 "grant_acks": grant["acks_emitted"],
                 "clock_acks": comb["acks_emitted"]}))

    ch.append(check(
        "V1.6-clock-gated-pacing-protects", "确认压缩",
        "同一合并策略走时钟令牌闸(小桶 2 包)时队列峰值被压在低位",
        comb["queue_peak_pkts"] <= 4 and comb["drops"] == 0,
        f"qPeak={comb['queue_peak_pkts']}, drops={comb['drops']}, "
        f"sender_burst_max={comb['sender_burst_max_pkts']}",
        expected="qPeak<=4, drops=0", observed=comb["queue_peak_pkts"]))

    # ---- 轴 2: 应用停顿 / 恢复策略 -------------------------------------
    p500r = find_row(rows, "pause-restart-k0.5-p500ms-b16")
    p500k = find_row(rows, "pause-retain-k0.5-p500ms-b16")
    p1500r = find_row(rows, "pause-restart-k0.5-p1500ms-b16")
    p1500k = find_row(rows, "pause-retain-k0.75-p1500ms-b16")

    def _qclean(r: dict[str, Any]) -> bool:
        st = r["state_at_resume"] or {}
        return st.get("inflight_pkts") == 0 and st.get("queue_pkts") == 0

    ch.append(check(
        "V2.1-resume-unit-quiescent", "应用停顿",
        "四个停顿场景恢复时刻管道已排空(在途=0, 路由器队列=0), 对比不受残留污染",
        all(_qclean(r) for r in (p500r, p500k, p1500r, p1500k)),
        "; ".join(
            f"{r['name']}: state={r['state_at_resume']}"
            for r in (p500r, p500k, p1500r, p1500k)),
        expected="inflight_pkts=0 且 queue_pkts=0",
        observed=[r["state_at_resume"] for r in (p500r, p500k, p1500r, p1500k)]))

    ch.append(check(
        "V2.2-restart-resets-cwnd", "应用停顿",
        "restart 恢复时 cwnd 回到初始 4 包且速率估计被重置",
        p500r["resume"]["new_cwnd_pkts"] == 4.0
        and p1500r["resume"]["new_cwnd_pkts"] == 4.0
        and p500r["resume"]["action"] == "reset_to_init"
        and p1500r["resume"]["action"] == "reset_to_init",
        f"p500: {p500r['resume']['old_cwnd_pkts']}->{p500r['resume']['new_cwnd_pkts']}; "
        f"p1500: {p1500r['resume']['old_cwnd_pkts']}->{p1500r['resume']['new_cwnd_pkts']}",
        expected="new_cwnd=4.0",
        observed=[p500r["resume"]["new_cwnd_pkts"],
                  p1500r["resume"]["new_cwnd_pkts"]]))

    ch.append(check(
        "V2.3-short-pause-estimate-fresh", "应用停顿",
        "停 500ms(< stale_horizon=600ms)时旧速率估计仍判为新鲜",
        p500r["resume"]["estimate_stale"] is False
        and p500k["resume"]["estimate_stale"] is False
        and abs(p500k["resume"]["freshness"] - 1.0) < 1e-9,
        f"p500 restart stale={p500r['resume']['estimate_stale']}, "
        f"age={p500r['resume']['estimator_age_us']}us; "
        f"retain freshness={p500k['resume']['freshness']}",
        expected="estimate_stale=False, freshness=1.0",
        observed=[p500r["resume"]["estimate_stale"],
                  p500k["resume"]["estimate_stale"]]))

    ch.append(check(
        "V2.4-long-pause-estimate-stale", "应用停顿",
        "停 1500ms(> 600ms)后旧速率估计判为失效, retain 额度按 exp 衰减",
        p1500r["resume"]["estimate_stale"] is True
        and p1500k["resume"]["estimate_stale"] is True
        and 0.55 <= p1500k["resume"]["freshness"] <= 0.72
        and 25 <= p1500k["resume"]["new_cwnd_pkts"] <= 35,
        f"freshness={p1500k['resume']['freshness']} "
        f"(解析值 exp(-0.9/2.0)={math.exp(-0.45):.4f}); "
        f"cwnd {p1500k['resume']['old_cwnd_pkts']}->"
        f"{p1500k['resume']['new_cwnd_pkts']}, "
        f"est_rate={p1500k['resume']['estimator_rate_bps']} vs "
        f"link={p1500k['resume']['link_rate_bps']}",
        expected="stale=True, freshness≈0.638, new_cwnd≈30.6",
        observed={"stale": p1500k["resume"]["estimate_stale"],
                  "freshness": p1500k["resume"]["freshness"],
                  "new_cwnd": p1500k["resume"]["new_cwnd_pkts"]}))

    ch.append(check(
        "V2.5-retain-keeps-partial-quota", "应用停顿",
        "短停顿 retain k=0.5 保留 cwnd≈32(远大于 restart 的 4)",
        p500k["resume"]["new_cwnd_pkts"] >= 28
        and p500k["resume"]["new_cwnd_pkts"] > 2 * p500r["resume"]["new_cwnd_pkts"],
        f"retain new_cwnd={p500k['resume']['new_cwnd_pkts']} "
        f"(old={p500k['resume']['old_cwnd_pkts']}); restart=4",
        expected="new_cwnd≈32", observed=p500k["resume"]["new_cwnd_pkts"]))

    rec_r = p500r["cwnd_recover_us"]
    rec_k = p500k["cwnd_recover_us"]
    ch.append(check(
        "V2.6-retain-recovers-faster", "应用停顿",
        "新鲜估计下保留额度使 cwnd 回到历史水平的时间显著短于重新慢启动",
        rec_r is not None and rec_k is not None and rec_k < 0.6 * rec_r,
        f"cwnd 恢复到 old=64 的耗时: restart={rec_r}us, retain={rec_k}us",
        expected="retain 恢复时间 < 0.6 × restart",
        observed={"restart_recover_us": rec_r, "retain_recover_us": rec_k}))

    ch.append(check(
        "V2.7-retain-finishes-sooner-clean-b16", "应用停顿",
        "b16 干净单元中 retain 短停顿场景总完成时间比 restart 快 ≥20ms, 且四场景零丢包",
        p500k["duration_s"] + 0.020 < p500r["duration_s"]
        and all(r["drops"] == 0 for r in (p500r, p500k, p1500r, p1500k)),
        f"finish: restart p500={p500r['duration_s']}s, retain p500={p500k['duration_s']}s; "
        f"drops: {[r['drops'] for r in (p500r, p500k, p1500r, p1500k)]}",
        expected="retain 快 ≥20ms 且 drops 全 0",
        observed={"restart_s": p500r["duration_s"], "retain_s": p500k["duration_s"],
                  "drops": [r["drops"] for r in (p500r, p500k, p1500r, p1500k)]}))

    # ---- 轴 3: 缓冲变小 -------------------------------------------------
    b64 = find_row(rows, "bufshrink-b64")
    b16 = find_row(rows, "bufshrink-b16")
    b8 = find_row(rows, "bufshrink-b8")

    ch.append(check(
        "V3.1-queue-never-exceeds-buffer", "缓冲变小",
        "所有缓冲场景事件级队列峰值不超过配置缓冲( drop-tail 容量判据成立)",
        all(r["queue_peak_pkts"] <= r["buffer_packets"]
            for r in (b64, b16, b8)),
        "; ".join(f"{r['name']}: qPeak={r['queue_peak_pkts']}<=b{r['buffer_packets']}"
                  for r in (b64, b16, b8)),
        expected="qPeak <= buffer_packets",
        observed=[(r["name"], r["queue_peak_pkts"], r["buffer_packets"])
                  for r in (b64, b16, b8)]))

    ch.append(check(
        "V3.2-large-buffer-no-loss", "缓冲变小",
        "b64/b16 下激进恢复(k=0.75, 长停顿)不丢包",
        b64["drops"] == 0 and b16["drops"] == 0,
        f"b64: qPeak={b64['queue_peak_pkts']}, drops={b64['drops']}; "
        f"b16: qPeak={b16['queue_peak_pkts']}, drops={b16['drops']}",
        expected="drops=0", observed=[b64["drops"], b16["drops"]]))

    ch.append(check(
        "V3.3-small-buffer-loss", "缓冲变小",
        "b8 时同一恢复出现成批丢包与重传(缓冲变小因果成立)",
        b8["drops"] >= 5 and b8["retransmissions"] >= 5,
        f"b8: qPeak={b8['queue_peak_pkts']}, drops={b8['drops']}, "
        f"rex={b8['retransmissions']}(fast={b8['fast_rex']}, "
        f"timeout={b8['timeout_rex']}), finish={b8['duration_s']}s",
        expected="drops>=5, retrans>=5",
        observed={"drops": b8["drops"], "rex": b8["retransmissions"]}))

    return ch


# --------------------------------------------------------------------------- 矩阵
def _row_key(r: dict[str, Any]) -> tuple:
    return (r["pause_ms"], r["buffer_packets"], r["resume_policy"],
            round(r["retain_fraction"], 0) if r["resume_policy"] == "retain" else 0.0)


def analyze_matrix(rows: list[dict[str, Any]],
                   probe_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """从矩阵/探针行提炼"何时排队"的结构化结论数据。"""
    indexed = {r["name"]: r for r in rows}
    matrix_rows = [r for r in rows if r["name"].startswith("pause-")]
    sweep_rows = [r for r in rows if r["name"].startswith("bufshrink-")]

    def matched(pause_ms: int, buf: int, policy: str, k: float = 0.5):
        for r in matrix_rows:
            if (r["pause_ms"] == pause_ms and r["buffer_packets"] == buf
                    and r["resume_policy"] == policy
                    and (policy == "restart" or abs(r["retain_fraction"] - k) < 1e-9)):
                return r
        return None

    contrasts: list[dict[str, Any]] = []
    for pause_ms in (500, 1500):
        for buf in (64, 32, 16):
            rs = matched(pause_ms, buf, "restart")
            if rs is None:
                continue
            for k in (0.25, 0.5, 0.75):
                rk = matched(pause_ms, buf, "retain", k)
                if rk is None:
                    continue
                contrasts.append({
                    "pause_ms": pause_ms, "buffer_pkts": buf, "keep": k,
                    "restart": {
                        "name": rs["name"], "finish_s": rs["duration_s"],
                        "instant_burst": rs["resume_instant_burst_pkts"],
                        "instant_qpeak": rs["instant_5ms_peak_q_pkts"],
                        "ramp_qpeak": rs["ramp_5_250ms_peak_q_pkts"],
                        "qpeak": rs["queue_peak_pkts"], "drops": rs["drops"],
                        "recover_us": rs["cwnd_recover_us"],
                    },
                    "retain": {
                        "name": rk["name"], "finish_s": rk["duration_s"],
                        "new_cwnd": (rk["resume"] or {}).get("new_cwnd_pkts"),
                        "freshness": (rk["resume"] or {}).get("freshness"),
                        "stale": (rk["resume"] or {}).get("estimate_stale"),
                        "instant_burst": rk["resume_instant_burst_pkts"],
                        "instant_qpeak": rk["instant_5ms_peak_q_pkts"],
                        "ramp_qpeak": rk["ramp_5_250ms_peak_q_pkts"],
                        "qpeak": rk["queue_peak_pkts"], "drops": rk["drops"],
                        "recover_us": rk["cwnd_recover_us"],
                    },
                })

    # 探针阶梯: 恢复瞬间突发 vs 缓冲
    probe_table = []
    for r in probe_rows:
        probe_table.append({
            "name": r["name"],
            "policy": r["resume_policy"],
            "keep": r["retain_fraction"],
            "pause_ms": r["pause_ms"],
            "buffer_pkts": r["buffer_packets"],
            "old_cwnd": (r["resume"] or {}).get("old_cwnd_pkts"),
            "new_cwnd": (r["resume"] or {}).get("new_cwnd_pkts"),
            "freshness": (r["resume"] or {}).get("freshness"),
            "stale": (r["resume"] or {}).get("estimate_stale"),
            "instant_burst": r["resume_instant_burst_pkts"],
            "instant_qpeak": r["instant_5ms_peak_q_pkts"],
            "early_drops": r["early_drops"],
            "drops": r["drops"],
            "rex": r["retransmissions"],
            "finish_s": r["duration_s"],
            "completed": r["completed"],
            "checks_passed": r["all_checks_passed"],
        })

    sweep_table = [{
        "name": r["name"], "buffer_pkts": r["buffer_packets"],
        "qpeak": r["queue_peak_pkts"], "drops": r["drops"],
        "rex": r["retransmissions"], "fast_rex": r["fast_rex"],
        "timeout_rex": r["timeout_rex"], "finish_s": r["duration_s"],
        "instant_burst": r["resume_instant_burst_pkts"],
        "instant_qpeak": r["instant_5ms_peak_q_pkts"],
        "early_drops": r["early_drops"], "late_drops": r["late_drops"],
    } for r in sweep_rows]

    # 机理解析条件(与探针数据对照):
    #   B0 = min(token_cap, new_cwnd, 剩余应用包)  恢复同一时刻注入
    #   首包立即进入串行化, 路由器瞬时队列深度 ≈ B0-1;
    #   B0-1 >= buffer  -> 缓冲被填满(排队);
    #   B0   >= buffer+2 -> 同一突发内出现 drop-tail 丢包。
    regime_rules = [
        {
            "rule": "resume_instant_queue_fill",
            "condition": "B0 - 1 >= buffer_packets  (B0=min(token_cap_packets, cwnd_new_pkts))",
            "meaning": "恢复瞬间突发把路由器缓冲填满, 后续包经历完整排队时延",
        },
        {
            "rule": "resume_instant_drop",
            "condition": "B0 >= buffer_packets + 2  (首包已占用链路串行化)",
            "meaning": "同一恢复突发超过 drop-tail 容量, 立即丢包并触发恢复",
        },
        {
            "rule": "restart_late_overshoot",
            "condition": "restart 后 SS 批量增长 + 合并 ACK 批反馈, 在 5~250ms 窗口内 "
                          "cwnd 越过 BDP/缓冲, 令牌桶重新蓄满后二次突发",
            "meaning": "restart 不产生恢复瞬间冲击, 但慢启动爬坡期可能在稍后造成排队",
        },
        {
            "rule": "retain_beneficial",
            "condition": "pause <= stale_horizon(估计新鲜, freshness=1) 且 B0 <= buffer "
                          "且历史 cwnd 仍代表当前路径容量",
            "meaning": "保留额度使 cwnd 无需从 4 爬回, 完成更快且不增加排队",
        },
        {
            "rule": "retain_dangerous",
            "condition": "长空闲使估计 stale 且 freshness 衰减不足(高 keep) 与 "
                          "小缓冲/大令牌桶组合, 使 B0 接近或超过 buffer",
            "meaning": "保留的是过期路径状态下的额度, 恢复即队列/丢包",
        },
    ]

    # 自动标注: 对比矩阵中 retain 相对 restart 的净效果
    verdict_cells = []
    for c in contrasts:
        rs, rk = c["restart"], c["retain"]
        faster = (rk["finish_s"] + 0.01 < rs["finish_s"])
        recover_better = (rk["recover_us"] is not None and rs["recover_us"] is not None
                          and rk["recover_us"] < rs["recover_us"])
        extra_q = (rk["qpeak"] - rs["qpeak"])
        extra_drops = rk["drops"] - rs["drops"]
        instant_risk = (rk["instant_qpeak"] is not None
                        and rk["instant_qpeak"] >= c["buffer_pkts"])
        verdict_cells.append({
            "pause_ms": c["pause_ms"], "buffer_pkts": c["buffer_pkts"], "keep": c["keep"],
            "retain_faster_finish": faster,
            "retain_recovers_faster": recover_better,
            "retain_instant_fills_buffer": instant_risk,
            "retain_extra_peak_q": extra_q,
            "retain_extra_drops": extra_drops,
            "restart_peak_q": rs["qpeak"], "retain_peak_q": rk["qpeak"],
            "restart_finish_s": rs["finish_s"], "retain_finish_s": rk["finish_s"],
        })

    return {
        "n_matrix_rows": len(matrix_rows),
        "n_sweep_rows": len(sweep_rows),
        "n_probe_rows": len(probe_rows),
        "contrasts": contrasts,
        "probe_table": probe_table,
        "sweep_table": sweep_table,
        "verdict_cells": verdict_cells,
        "regime_rules": regime_rules,
    }


# --------------------------------------------------------------------------- 批量入口
def _write_json(path: str, obj: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)


def _write_csv(path: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    keys: list[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            flat = {k: (json.dumps(v, ensure_ascii=False)
                        if isinstance(v, (dict, list)) else v)
                    for k, v in r.items()}
            w.writerow(flat)


def run_verification(out_root: str = RESULTS_ROOT) -> dict[str, Any]:
    vdir = os.path.join(out_root, "verification")
    rows: list[dict[str, Any]] = []
    for cfg in verification_scenarios():
        out = run_config(cfg, os.path.join(vdir, cfg.name))
        rows.append(compact_row(out))
    checks = evaluate_verification(rows)
    all_passed = all(c["passed"] for c in checks)
    summary = {
        "suite": "verification",
        "n_scenarios": len(rows),
        "n_checks": len(checks),
        "all_passed": all_passed,
        "checks": checks,
        "rows": rows,
    }
    _write_json(os.path.join(vdir, "verification_summary.json"), summary)
    _write_json(os.path.join(vdir, "verification_checks.json"),
                {"all_passed": all_passed, "checks": checks})
    _write_csv(os.path.join(vdir, "verification_rows.csv"), rows)
    return summary


def run_matrix(out_root: str = RESULTS_ROOT) -> dict[str, Any]:
    mdir = os.path.join(out_root, "matrix")
    pdir = os.path.join(out_root, "probes")
    sweep = buffer_sweep_configs()
    matrix_cfgs = policy_matrix()
    probe_cfgs = regime_probe_configs()

    rows: list[dict[str, Any]] = []
    for cfg in matrix_cfgs + sweep:
        out = run_config(cfg, os.path.join(mdir, cfg.name))
        rows.append(compact_row(out))
    probe_rows: list[dict[str, Any]] = []
    for cfg in probe_cfgs:
        out = run_config(cfg, os.path.join(pdir, cfg.name))
        probe_rows.append(compact_row(out))

    analysis = analyze_matrix(rows, probe_rows)
    payload = {
        "suite": "matrix",
        "n_configs": len(rows) + len(probe_rows),
        "rows": rows + probe_rows,
    }
    _write_json(os.path.join(mdir, "matrix_results.json"), payload)
    _write_csv(os.path.join(mdir, "matrix_results.csv"), rows + probe_rows)
    _write_json(os.path.join(mdir, "matrix_analysis.json"), analysis)

    # 探针断言门: 把解析条件的预期阶梯固化为回归检查
    probe_checks = evaluate_probes(probe_rows)
    _write_json(os.path.join(pdir, "probe_checks.json"),
                {"all_passed": all(c["passed"] for c in probe_checks),
                 "checks": probe_checks})
    return {"matrix": payload, "analysis": analysis, "probe_checks": probe_checks,
            "probe_rows": probe_rows}


def evaluate_probes(probe_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ch: list[dict[str, Any]] = []
    _gate_all_terminal(probe_rows, ch)
    k100_b8_long = find_row(probe_rows, "probe-overflow-retain-k100-p1500-b8")
    restart_b8 = find_row(probe_rows, "probe-overflow-restart-p1500-b8")
    k50_b8 = find_row(probe_rows, "probe-overflow-retain-k50-p1500-b8")
    k100_b4 = find_row(probe_rows, "probe-overflow-retain-k100-p1500-b4")
    k100_b8_short = find_row(probe_rows, "probe-overflow-retain-k100-p500-b8")
    k100_b16 = find_row(probe_rows, "probe-overflow-retain-k100-p1500-b16")

    ch.append(check(
        "P1-clean-history", "恢复探针",
        "所有探针第一阶段在恢复前零丢包(恢复对比不受历史污染)",
        all(r["pre_resume_drops"] == 0 for r in probe_rows),
        "; ".join(f"{r['name']}: preResumeDrops={r['pre_resume_drops']}, "
                  f"totalDrops={r['drops']}" for r in probe_rows),
        expected="所有探针 pre_resume_drops=0",
        observed={r["name"]: r["pre_resume_drops"] for r in probe_rows}))

    ch.append(check(
        "P2-drop-attribution-identity", "恢复探针",
        "丢包归因恒等式: 总丢包 = 恢复前 + 恢复后250ms窗口内 + 窗口后",
        all(r["drops"] == (r["pre_resume_drops"] or 0)
            + (r["early_drops"] or 0) + (r["late_drops"] or 0)
            for r in probe_rows),
        "; ".join(f"{r['name']}: total={r['drops']} pre={r['pre_resume_drops']}, "
                  f"early={r['early_drops']}, late={r['late_drops']}"
                  for r in probe_rows),
        expected="drops == pre + early + late"))

    ch.append(check(
        "P3-retain-k100-long-b8-instant-overflow", "恢复探针",
        "长空闲+全额保留+b8: 恢复瞬间突发 B0=12, 瞬时队列顶到 8, 窗口内≥3 丢包",
        k100_b8_long["resume_instant_burst_pkts"] == 12
        and k100_b8_long["instant_5ms_peak_q_pkts"] == 8
        and (k100_b8_long["early_drops"] or 0) >= 3,
        f"burst={k100_b8_long['resume_instant_burst_pkts']}, "
        f"instantQ={k100_b8_long['instant_5ms_peak_q_pkts']}, "
        f"earlyDrops={k100_b8_long['early_drops']}, totalDrops={k100_b8_long['drops']}",
        expected="burst=12, instantQ=8, early_drops>=3",
        observed={"burst": k100_b8_long["resume_instant_burst_pkts"],
                  "instant_q": k100_b8_long["instant_5ms_peak_q_pkts"],
                  "early_drops": k100_b8_long["early_drops"]}))

    ch.append(check(
        "P4-restart-b8-instant-safe-but-ramp-loss", "恢复探针",
        "同条件 restart 恢复瞬间突发仅 4、瞬时队列≤4(无即时冲击); "
        "但 SS 爬坡+合并 ACK 反馈在 5~250ms 窗口顶满 b8 并产生≥5 丢包",
        restart_b8["resume_instant_burst_pkts"] == 4
        and (restart_b8["instant_5ms_peak_q_pkts"] or 99) <= 4
        and (restart_b8["ramp_5_250ms_peak_q_pkts"] or 0) >= 8
        and (restart_b8["early_drops"] or 0) >= 5,
        f"instant: burst={restart_b8['resume_instant_burst_pkts']}, "
        f"iq={restart_b8['instant_5ms_peak_q_pkts']}; "
        f"ramp: rq={restart_b8['ramp_5_250ms_peak_q_pkts']}, "
        f"earlyDrops={restart_b8['early_drops']}, totalDrops={restart_b8['drops']}",
        expected="瞬间 burst=4/iq<=4; ramp q>=8 且 early_drops>=5",
        observed={"instant_burst": restart_b8["resume_instant_burst_pkts"],
                  "instant_q": restart_b8["instant_5ms_peak_q_pkts"],
                  "ramp_q": restart_b8["ramp_5_250ms_peak_q_pkts"],
                  "early_drops": restart_b8["early_drops"]}))

    ch.append(check(
        "P5-retain-k50-b8-instant-safe-ramp-still-pressured", "恢复探针",
        "长空闲+半额保留(衰减后 cwnd≈6.4): 初始突发 6 不填满 b8; "
        "但慢启动继续增长 + 令牌桶蓄额(16)使爬坡窗口仍出现排队/丢包",
        (k50_b8["resume"]["new_cwnd_pkts"] or 0) <= 7
        and k50_b8["resume_instant_burst_pkts"] <= 6
        and (k50_b8["instant_5ms_peak_q_pkts"] or 99) <= 6
        and (k50_b8["early_drops"] or 0) >= 5,
        f"new_cwnd={k50_b8['resume']['new_cwnd_pkts']}, "
        f"burst={k50_b8['resume_instant_burst_pkts']}, "
        f"iq={k50_b8['instant_5ms_peak_q_pkts']}, "
        f"rq={k50_b8['ramp_5_250ms_peak_q_pkts']}, "
        f"earlyDrops={k50_b8['early_drops']}",
        expected="初始 burst<=6/iq<=6; ramp 窗口 early_drops>=5"))

    ch.append(check(
        "P6-k100-long-b4-severe", "恢复探针",
        "长空闲+全额保留+b4(干净短历史): 恢复突发 7 超过缓冲 4, "
        "瞬时队列顶满 4 且窗口内≥2 丢包, 全程恢复代价高",
        k100_b4["resume_instant_burst_pkts"] == 7
        and k100_b4["instant_5ms_peak_q_pkts"] == 4
        and (k100_b4["early_drops"] or 0) >= 2
        and k100_b4["drops"] >= 10,
        f"old={k100_b4['resume']['old_cwnd_pkts']}, "
        f"new={k100_b4['resume']['new_cwnd_pkts']}, "
        f"burst={k100_b4['resume_instant_burst_pkts']}, "
        f"iq={k100_b4['instant_5ms_peak_q_pkts']}, "
        f"earlyDrops={k100_b4['early_drops']}, totalDrops={k100_b4['drops']}, "
        f"rex={k100_b4['retransmissions']}, fin={k100_b4['duration_s']}s",
        expected="burst=7, iq=4, early_drops>=2, total_drops>=10"))

    ch.append(check(
        "P7-k100-short-b8-stale-independent", "恢复探针",
        "短停顿(估计新鲜 freshness=1)+全额保留+b8: cwnd=20 被令牌桶截到 B0=16, "
        "与 stale 无关的纯额度冲击同样即时溢出(≥5 丢包)",
        k100_b8_short["resume"]["estimate_stale"] is False
        and k100_b8_short["resume_instant_burst_pkts"] == 16
        and (k100_b8_short["early_drops"] or 0) >= 5,
        f"stale={k100_b8_short['resume']['estimate_stale']}, "
        f"freshness={k100_b8_short['resume']['freshness']}, "
        f"burst={k100_b8_short['resume_instant_burst_pkts']}, "
        f"iq={k100_b8_short['instant_5ms_peak_q_pkts']}, "
        f"earlyDrops={k100_b8_short['early_drops']}",
        expected="stale=False, burst=16, early_drops>=5"))

    ch.append(check(
        "P8-k100-long-b16-queue-only", "恢复探针",
        "同一恢复额度(B0=12)在 b16 下零丢包但瞬时队列≥10、p95 排队等待>1ms: "
        "排队与丢包之间的缓冲阈值分界",
        k100_b16["drops"] == 0
        and (k100_b16["instant_5ms_peak_q_pkts"] or 0) >= 10
        and (k100_b16["queue_wait_p95_us"] or 0) > 1000,
        f"burst={k100_b16['resume_instant_burst_pkts']}, "
        f"iq={k100_b16['instant_5ms_peak_q_pkts']}, "
        f"rq={k100_b16['ramp_5_250ms_peak_q_pkts']}, drops={k100_b16['drops']}, "
        f"qWaitP95={k100_b16['queue_wait_p95_us']}us, "
        f"qWaitMax={k100_b16['queue_wait_max_us']}us",
        expected="drops=0, instantQ>=10, qWaitP95>1ms",
        observed={"instant_q": k100_b16["instant_5ms_peak_q_pkts"],
                  "qwait_p95": k100_b16["queue_wait_p95_us"]}))

    return ch


def run_all(out_root: str = RESULTS_ROOT) -> dict[str, Any]:
    v = run_verification(out_root)
    m = run_matrix(out_root)
    return {"verification": {"all_passed": v["all_passed"],
                             "n_checks": v["n_checks"]},
            "matrix": {"n_configs": m["matrix"]["n_configs"],
                       "probe_all_passed": all(c["passed"] for c in m["probe_checks"])}}
