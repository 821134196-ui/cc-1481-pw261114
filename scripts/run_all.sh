#!/usr/bin/env bash
# 端到端复现流水线: 单元测试 -> 三专项验证(17 断言) -> 策略矩阵+探针(9 断言)
# -> 中文报告与 SVG 图表 -> 记录回放/重仿真抽查 -> SVG 良构校验。
# 纯 Python 3.11 标准库, 无需联网、无需第三方依赖。
set -euo pipefail

# 无论从哪个目录调用, 都切到仓库根(本脚本位于 <root>/scripts/)
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-python3}"
echo "=============================================================="
echo " transport_lab 全量复现  (python: $($PY --version 2>&1))"
echo " root: $ROOT"
echo "=============================================================="

echo
echo "== [1/6] 单元测试 (unittest discover) =="
$PY -m unittest discover -s tests -t . -v 2>&1 | tail -n 12

echo
echo "== [2/6] 三专项验证: 确认压缩 / 应用停顿 / 缓冲变小 (12 场景, 17 断言) =="
$PY -m transport_lab verify

echo
echo "== [3/6] 策略矩阵 36 格 + 缓冲扫描 5 格 + 恢复溢出探针 6 个 (9 断言) =="
$PY -m transport_lab matrix

echo
echo "== [4/6] 生成 results/report.md 与 results/figures/*.svg =="
$PY -m transport_lab report

echo
echo "== [5/6] 可重放记录抽查: 完整性校验 + 重仿真哈希比对 =="
$PY -m transport_lab replay \
    results/verification/ackcmp-count-e4-d1500-clock_gated --resim
echo "----"
$PY -m transport_lab replay \
    results/probes/probe-overflow-retain-k100-p1500-b8 --resim

echo
echo "== [6/6] SVG XML 良构校验 =="
$PY - <<'PYEOF'
import glob
import xml.etree.ElementTree as ET
svgs = sorted(glob.glob("results/figures/*.svg"))
assert len(svgs) == 5, f"期望 5 张 SVG, 实际 {len(svgs)}"
for f in svgs:
    ET.parse(f)
    print(f"  OK  {f}")
print(f"  {len(svgs)} 张 SVG 全部为良构 XML")
PYEOF

echo
echo "=============================================================="
echo " 全流程通过。报告: results/report.md"
echo " 验证断言: results/verification/verification_checks.json"
echo " 矩阵分析: results/matrix/matrix_analysis.json"
echo " 探针断言: results/probes/probe_checks.json"
echo "=============================================================="
