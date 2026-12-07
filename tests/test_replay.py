"""可重放记录: 写出 -> 校验 -> 重新仿真哈希一致 -> 篡改检测。"""
import json
import os
import tempfile
import unittest

from transport_lab.config import Config
from transport_lab.experiments import run_config
from transport_lab.replay import resimulate_trace_dir, verify_trace_dir


class TestTraceReplay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tl-replay-")
        self.cfg = Config(
            name="replay-unit", total_packets=30, ack_mode="combined",
            ack_every=3, ack_delay_us=1_200, buffer_packets=16,
            token_cap_packets=4,
        )
        self.dir = os.path.join(self.tmp, "trace")
        run_config(self.cfg, self.dir)

    def test_verify_passes_on_fresh_trace(self):
        result = verify_trace_dir(self.dir)
        self.assertTrue(result["ok"], msg=result["problems"])
        self.assertEqual(result["counts"]["packets"], 30)

    def test_resimulate_matches_canonical_hashes(self):
        result = resimulate_trace_dir(self.dir)
        self.assertTrue(result["ok"], msg=result)
        self.assertTrue(result["packets_match"])
        self.assertTrue(result["events_match"])
        self.assertEqual(result["n_events_saved"], result["n_events_resim"])

    def test_tampered_events_detected(self):
        path = os.path.join(self.dir, "events.jsonl")
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        # 篡改第一条事件的时间戳
        ev = json.loads(lines[0])
        ev["t_us"] = ev["t_us"] + 1
        lines[0] = json.dumps(ev, sort_keys=True) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(lines)
        result = verify_trace_dir(self.dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("哈希" in p or "摘要" in p for p in result["problems"]))

    def test_tampered_file_checksum_detected(self):
        cfg_path = os.path.join(self.dir, "config.json")
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        cfg["buffer_packets"] = 999
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        result = verify_trace_dir(self.dir)
        self.assertFalse(result["ok"])
        self.assertTrue(any("SHA256SUMS" in p or "摘要不匹配" in p
                            for p in result["problems"]))

    def test_timeline_renders_key_events(self):
        from transport_lab.replay import timeline_lines
        lines = timeline_lines(self.dir, limit=50)
        self.assertTrue(any("PACKET_SEND" in ln for ln in lines))
        timed = [ln for ln in lines if not ln.startswith("...")]
        self.assertTrue(timed)
        self.assertTrue(all("ms]" in ln for ln in timed))


if __name__ == "__main__":
    unittest.main()
