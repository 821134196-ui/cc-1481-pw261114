"""可重放的逐包记录与 JSONL 持久化。

每个逻辑分组(seq)一条 :class:`PacketRecord`, 记录完整生命周期与每次
发送尝试; 另有全局有序事件流 ``events.jsonl``。两者 + ``config.json``
构成可重放/可校验的实验记录目录。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PacketRecord:
    seq: int
    size: int
    phase: int = 0
    born_us: int = 0
    status: str = "generated"          # generated|sent|queued|on_link|delivered|acked|dropped
    attempts: list[dict] = field(default_factory=list)
    enqueue_us: int | None = None      # 首次进入路由器队列
    tx_start_us: int | None = None    # 首次开始串行化
    tx_done_us: int | None = None      # 首次串行化完成
    rx_arrive_us: int | None = None   # 首次到达接收方
    acked_us: int | None = None
    drop_us: int | None = None
    drop_reason: str | None = None
    dup_arrivals: int = 0
    queue_wait_us: int | None = None
    rtt_us: int | None = None

    def add_attempt(self, t_us: int, kind: str) -> None:
        self.attempts.append({"t_us": t_us, "kind": kind,
                              "attempt_index": len(self.attempts) + 1})
        if self.first_send_us is None:
            self.first_send_us = t_us

    @property
    def first_send_us(self) -> int | None:
        return self.attempts[0]["t_us"] if self.attempts else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "size": self.size,
            "phase": self.phase,
            "born_us": self.born_us,
            "status": self.status,
            "attempts": list(self.attempts),
            "first_send_us": self.first_send_us,
            "enqueue_us": self.enqueue_us,
            "tx_start_us": self.tx_start_us,
            "tx_done_us": self.tx_done_us,
            "rx_arrive_us": self.rx_arrive_us,
            "acked_us": self.acked_us,
            "drop_us": self.drop_us,
            "drop_reason": self.drop_reason,
            "dup_arrivals": self.dup_arrivals,
            "queue_wait_us": self.queue_wait_us,
            "rtt_us": self.rtt_us,
        }


def canonical_packets_hash(packets: list[dict]) -> str:
    """对逐包记录做规范化哈希, 用于确定性重放比对。"""
    blob = json.dumps(packets, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def canonical_events_hash(events: list[dict]) -> str:
    blob = json.dumps(events, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def write_trace_dir(out_dir: str, config_dict: dict, events: list[dict],
                    packets: list[PacketRecord], metrics: dict,
                    meta: dict) -> dict[str, str]:
    """写出完整记录目录, 返回各文件 sha256。"""
    os.makedirs(out_dir, exist_ok=True)
    packet_dicts = [p.to_dict() for p in sorted(packets, key=lambda p: p.seq)]

    with open(os.path.join(out_dir, "config.json"), "w", encoding="utf-8") as f:
        json.dump(config_dict, f, ensure_ascii=False, indent=2, sort_keys=True)
    with open(os.path.join(out_dir, "events.jsonl"), "w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
    with open(os.path.join(out_dir, "packets.jsonl"), "w", encoding="utf-8") as f:
        for p in packet_dicts:
            f.write(json.dumps(p, ensure_ascii=False, sort_keys=True) + "\n")
    with open(os.path.join(out_dir, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2, sort_keys=True)
    meta = dict(meta)
    meta.update({
        "packets_sha256": canonical_packets_hash(packet_dicts),
        "events_sha256": canonical_events_hash(events),
        "n_events": len(events),
        "n_packets": len(packet_dicts),
    })
    with open(os.path.join(out_dir, "run_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2, sort_keys=True)

    hashes = {}
    for name in ("config.json", "events.jsonl", "packets.jsonl",
                 "metrics.json", "run_meta.json"):
        path = os.path.join(out_dir, name)
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        hashes[name] = h.hexdigest()
    with open(os.path.join(out_dir, "SHA256SUMS"), "w", encoding="utf-8") as f:
        for name, h in sorted(hashes.items()):
            f.write(f"{h}  {name}\n")
    return hashes


def load_trace_dir(trace_dir: str) -> dict[str, Any]:
    """读回记录目录, 供 replay/verify 使用。"""
    def read_json(name: str) -> Any:
        with open(os.path.join(trace_dir, name), "r", encoding="utf-8") as f:
            return json.load(f)

    events: list[dict] = []
    with open(os.path.join(trace_dir, "events.jsonl"), "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    packets: list[dict] = []
    with open(os.path.join(trace_dir, "packets.jsonl"), "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                packets.append(json.loads(line))
    return {
        "config": read_json("config.json"),
        "metrics": read_json("metrics.json"),
        "meta": read_json("run_meta.json"),
        "events": events,
        "packets": packets,
    }
