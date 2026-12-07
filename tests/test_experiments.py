"""实验流水线断言门的集成测试(落盘到临时目录)。"""
import tempfile
import unittest

from transport_lab.config import regime_probe_configs
from transport_lab.experiments import (
    compact_row,
    evaluate_probes,
    run_config,
    run_verification,
)


class TestVerificationGate(unittest.TestCase):
    def test_full_verification_suite_passes(self):
        tmp = tempfile.mkdtemp(prefix="tl-verify-")
        summary = run_verification(tmp)
        self.assertEqual(summary["n_scenarios"], 12)
        failed = [c for c in summary["checks"] if not c["passed"]]
        self.assertEqual(failed, [],
                         msg="\n".join(f"{c['id']}: {c['detail']}" for c in failed))
        self.assertTrue(summary["all_passed"])
        # 摘要文件已落盘
        import os
        self.assertTrue(os.path.exists(
            os.path.join(tmp, "verification", "verification_summary.json")))
        self.assertTrue(os.path.exists(
            os.path.join(tmp, "verification", "verification_checks.json")))
        # 每个场景都有记录目录与 SHA256SUMS
        for row in summary["rows"]:
            self.assertTrue(os.path.exists(
                os.path.join(row["trace_dir"], "SHA256SUMS")))


class TestProbeGate(unittest.TestCase):
    def test_probe_ladder_assertions_pass(self):
        rows = [compact_row(run_config(c)) for c in regime_probe_configs()]
        checks = evaluate_probes(rows)
        failed = [c for c in checks if not c["passed"]]
        self.assertEqual(failed, [],
                         msg="\n".join(f"{c['id']}: {c['detail']}" for c in failed))


if __name__ == "__main__":
    unittest.main()
