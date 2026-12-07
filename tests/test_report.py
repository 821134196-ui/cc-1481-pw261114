"""报告生成器集成测试: 完整流水线产物 -> report.md + 5 张良构 SVG。"""
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET

from transport_lab.experiments import run_matrix, run_verification
from transport_lab.report import generate_report


class TestReportGeneration(unittest.TestCase):
    def test_report_and_figures_built_from_fresh_results(self):
        tmp = tempfile.mkdtemp(prefix="tl-report-")
        run_verification(tmp)
        run_matrix(tmp)
        report_path = generate_report(tmp)

        self.assertTrue(os.path.exists(report_path))
        with open(report_path, encoding="utf-8") as f:
            md = f.read()
        # 核心问题与动态断言计数必须出现在报告中
        self.assertIn("何时造成排队", md)
        self.assertIn("17/17", md)
        self.assertIn("9/9", md)
        self.assertIn("B0 = min", md)
        for fig in ("fig1_ack_compression.svg", "fig2_queue_timeseries.svg",
                    "fig3_policy_contrast.svg", "fig4_buffer_sweep.svg",
                    "fig5_regime_ladder.svg"):
            p = os.path.join(tmp, "figures", fig)
            self.assertTrue(os.path.exists(p), msg=f"缺少 {fig}")
            ET.parse(p)  # 良构 XML
            # Markdown 中的相对图片链接必须能解析到文件
            self.assertIn(f"figures/{fig}", md)
        # 报告引用的关键数据表数字来自本次运行(grant 臂 qPeak=33 量级)
        self.assertIn("ack_granted", md)


if __name__ == "__main__":
    unittest.main()
