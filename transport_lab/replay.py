"""可重放记录的校验与重新仿真。

两层校验:

1. :func:`verify_trace_dir` —— 离线检查记录目录本身:
   ``SHA256SUMS`` 文件摘要、``run_meta`` 中的规范化哈希、事件/包计数、
   逐包生命周期时序、metrics 内建不变量;
2. :func:`resimulate_trace_dir` —— 用 ``config.json`` 重建 Config 并重跑
   仿真, 比对重新生成的 canonical packets/events 哈希与 ``run_meta``
   中保存的哈希(确定性重放的强保证)。

另有 :func:`timeline_lines` 把事件流渲染成可读的逐包时间线。
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from .config import Config
from .engine import Simulation
from .trace import (
    canonical_events_hash,
    canonical_packets_hash,
    load_trace_dir,
)


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_trace_dir(trace_dir: str) -> dict[str, Any]:
    """校验一个记录目录的完整性与内部一致性。返回 ``{ok, problems, ...}``。"""
    problems: list[str] = []
    data = load_trace_dir(trace_dir)
    events = data["events"]
    packets = data["packets"]
    meta = data["meta"]
    metrics = data["metrics"]

    # 1) SHA256SUMS 逐文件比对(防篡改/防损坏)
    sums_path = os.path.join(trace_dir, "SHA256SUMS")
    if not os.path.exists(sums_path):
        problems.append("缺少 SHA256SUMS")
    else:
        with open(sums_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                digest, name = line.split("  ", 1)
                fpath = os.path.join(trace_dir, name)
                if not os.path.exists(fpath):
                    problems.append(f"SHA256SUMS 列出的文件不存在: {name}")
                    continue
                actual = _sha256_file(fpath)
                if actual != digest:
                    problems.append(f"文件摘要不匹配: {name} "
                                     f"(saved={digest[:12]}, actual={actual[:12]})")

    # 2) 规范化哈希与 run_meta 一致
    hp = canonical_packets_hash(packets)
    he = canonical_events_hash(events)
    if hp != meta.get("packets_sha256"):
        problems.append("packets 规范化哈希与 run_meta 不一致(记录被改动或版本不兼容)")
    if he != meta.get("events_sha256"):
        problems.append("events 规范化哈希与 run_meta 不一致(事件流被改动)")
    if meta.get("n_packets") != len(packets):
        problems.append(f"n_packets 元数据 {meta.get('n_packets')} != 实际 {len(packets)}")
    if meta.get("n_events") != len(events):
        problems.append(f"n_events 元数据 {meta.get('n_events')} != 实际 {len(events)}")

    # 3) 逐包记录结构与生命周期时序
    seqs = [p["seq"] for p in packets]
    if seqs != sorted(seqs):
        problems.append("packets.jsonl 未按 seq 排序")
    if len(set(seqs)) != len(seqs):
        problems.append("packets 中存在重复 seq")
    for p in packets:
        att = p.get("attempts") or []
        ts = [a["t_us"] for a in att]
        if any(ts[i] > ts[i + 1] for i in range(len(ts) - 1)):
            problems.append(f"seq={p['seq']} 尝试时间戳非单调")
        chain = [p.get("enqueue_us"), p.get("tx_start_us"), p.get("tx_done_us"),
                 p.get("rx_arrive_us"), p.get("acked_us")]
        chain = [x for x in chain if x is not None]
        if any(chain[i] > chain[i + 1] for i in range(len(chain) - 1)):
            problems.append(f"seq={p['seq']} 生命周期时序倒挂: {chain}")
        if p["status"] == "acked" and p.get("acked_us") is None:
            problems.append(f"seq={p['seq']} 状态 acked 但缺 acked_us")

    # 4) 事件时间单调 + 关键事件类型齐全
    ets = [e["t_us"] for e in events]
    if any(ets[i] > ets[i + 1] for i in range(len(ets) - 1)):
        problems.append("events.jsonl 时间戳非单调")
    types = {e["type"] for e in events}
    for required in ("APP_GENERATE", "PACKET_SEND", "ACK_ARRIVE"):
        if required not in types:
            problems.append(f"事件流缺少关键类型 {required}")

    # 5) metrics 内建不变量
    for chk in metrics.get("checks", []):
        if not chk.get("ok"):
            problems.append(f"metrics 不变量失败: {chk['name']} — {chk.get('detail')}")
    if metrics.get("completed") is not True:
        problems.append(f"metrics.completed={metrics.get('completed')}")

    return {
        "trace_dir": trace_dir,
        "ok": not problems,
        "problems": problems,
        "counts": {"events": len(events), "packets": len(packets),
                   "event_types": len(types)},
        "hashes": {"packets_sha256": hp, "events_sha256": he},
        "config_name": data["config"].get("name"),
    }


def resimulate_trace_dir(trace_dir: str) -> dict[str, Any]:
    """用保存的 config 重跑仿真, 比对规范化哈希(确定性重放)。"""
    data = load_trace_dir(trace_dir)
    cfg = Config.from_dict(data["config"])
    sim = Simulation(cfg).run()
    pkt_dicts = [p.to_dict() for p in sorted(sim.packets.values(), key=lambda p: p.seq)]
    hp_new = canonical_packets_hash(pkt_dicts)
    he_new = canonical_events_hash(sim.events)
    meta = data["meta"]
    packets_match = hp_new == meta.get("packets_sha256")
    events_match = he_new == meta.get("events_sha256")
    return {
        "trace_dir": trace_dir,
        "config_name": cfg.name,
        "ok": packets_match and events_match and sim.completed,
        "completed": sim.completed,
        "packets_match": packets_match,
        "events_match": events_match,
        "packets_hash_saved": meta.get("packets_sha256"),
        "packets_hash_resim": hp_new,
        "events_hash_saved": meta.get("events_sha256"),
        "events_hash_resim": he_new,
        "n_events_saved": meta.get("n_events"),
        "n_events_resim": len(sim.events),
        "n_packets_saved": meta.get("n_packets"),
        "n_packets_resim": len(pkt_dicts),
        "finish_us_resim": sim.finish_us,
    }


# --------------------------------------------------------------------------- 时间线
_KEY_TYPES = {
    "APP_RESUME", "PACKET_SEND", "PACKET_DROP", "QUEUE_ENQUEUE",
    "LINK_TX_START", "LINK_TX_DONE", "RX_ARRIVE", "ACK_SEND",
    "ACK_ARRIVE", "DUP_ACK", "FAST_RETX", "RTO_FIRE", "SIM_COMPLETE",
    "SIM_STOP",
}


def timeline_lines(trace_dir: str, limit: int | None = 200,
                   types: set[str] | None = None) -> list[str]:
    """把事件流渲染为可读时间线(默认只看关键事件, 可设 ``types`` 过滤)。"""
    data = load_trace_dir(trace_dir)
    want = types or _KEY_TYPES
    lines: list[str] = []
    shown = 0
    for e in data["events"]:
        if e["type"] not in want:
            continue
        if limit is not None and shown >= limit:
            lines.append(f"... (已达 limit={limit}, 共 {len(data['events'])} 事件)")
            break
        t_ms = e["t_us"] / 1000.0
        extra = []
        for k in ("seq", "ack_seq", "reason", "kind", "dup_count", "rto_us",
                  "cwnd_pkts", "q_pkts", "buffer_pkts", "drop_reason",
                  "new_cwnd_pkts", "policy"):
            if k in e and e[k] is not None:
                extra.append(f"{k}={e[k]}")
        lines.append(f"[{t_ms:9.3f} ms] {e['type']:16s} " + " ".join(extra))
        shown += 1
    return lines
