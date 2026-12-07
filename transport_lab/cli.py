"""命令行入口: ``python3 -m transport_lab [...]``。

子命令:
  list              列出标准场景与矩阵配置
  run               运行单个配置(场景名子串 / --config JSON / --set 覆盖)
  verify            运行 12 个验证场景并执行断言门
  matrix            运行策略矩阵 + 缓冲扫描 + 恢复探针并生成分析
  report            从已有结果生成 results/report.md 与 figures/*.svg
  all               verify + matrix + report 全套
  replay DIR        校验记录目录; --resim 重仿真比对哈希; --timeline 打印时间线
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .config import (
    Config,
    policy_matrix,
    buffer_sweep_configs,
    regime_probe_configs,
    verification_scenarios,
)
from .experiments import (
    RESULTS_ROOT,
    run_all,
    run_config,
    run_matrix,
    run_verification,
)
from .replay import resimulate_trace_dir, timeline_lines, verify_trace_dir
from .report import generate_report


def _print_checks(checks: list[dict[str, Any]]) -> bool:
    all_ok = True
    for c in checks:
        mark = "PASS" if c["passed"] else "FAIL"
        if not c["passed"]:
            all_ok = False
        print(f"  [{mark}] {c['id']:<38s} {c['title']}")
        if not c["passed"]:
            print(f"         详情: {c['detail']}")
            print(f"         期望: {json.dumps(c['expected'], ensure_ascii=False)}")
            print(f"         实测: {json.dumps(c['observed'], ensure_ascii=False)}")
    return all_ok


def _cmd_list(_args: argparse.Namespace) -> int:
    print("== 验证场景 (verification_scenarios, 12) ==")
    for i, c in enumerate(verification_scenarios(), 1):
        print(f"  {i:2d}. {c.name}")
    print(f"\n== 策略矩阵 policy_matrix ({len(policy_matrix())}) ==")
    for c in policy_matrix():
        print(f"  - {c.name}")
    print(f"\n== 缓冲扫描 buffer_sweep_configs ({len(buffer_sweep_configs())}) ==")
    for c in buffer_sweep_configs():
        print(f"  - {c.name}")
    print(f"\n== 恢复探针 regime_probe_configs ({len(regime_probe_configs())}) ==")
    for c in regime_probe_configs():
        print(f"  - {c.name}")
    return 0


def _parse_set_overrides(items: list[str]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    fields = {f.name for f in Config.__dataclass_fields__.values()} \
        if hasattr(Config, "__dataclass_fields__") else set()
    for item in items or []:
        if "=" not in item:
            raise SystemExit(f"--set 需要 key=value 形式, 收到: {item}")
        key, raw = item.split("=", 1)
        key = key.strip()
        if key not in fields:
            raise SystemExit(f"未知 Config 字段: {key}; 用 `list` 或查看 config.py")
        val: Any = raw.strip()
        try:
            val = json.loads(val)
        except json.JSONDecodeError:
            # 裸字符串/数字兜底
            try:
                val = int(raw)
            except ValueError:
                try:
                    val = float(raw)
                except ValueError:
                    val = raw
        overrides[key] = val
    return overrides


def _cmd_run(args: argparse.Namespace) -> int:
    if args.config:
        cfg = Config.from_json(args.config)
    elif args.scenario:
        matches = [c for c in verification_scenarios()
                   if args.scenario in c.name]
        if not matches:
            # 也允许匹配矩阵/探针预设名
            pool = policy_matrix() + buffer_sweep_configs() + regime_probe_configs()
            matches = [c for c in pool if args.scenario in c.name]
        if len(matches) != 1:
            names = [c.name for c in matches]
            raise SystemExit(f"场景子串 {args.scenario!r} 匹配到 {len(matches)} 个: {names}")
        cfg = matches[0]
    else:
        cfg = Config()
    overrides = _parse_set_overrides(args.set or [])
    if overrides:
        cfg = cfg.with_overrides(**overrides)

    out_dir = args.out or os.path.join(RESULTS_ROOT, "runs", cfg.name)
    print(f"运行配置: {cfg.name}")
    print(f"  链路 {cfg.link_rate_bps} Bps, 缓冲 {cfg.buffer_packets} 包, "
          f"ACK {cfg.ack_mode}(e={cfg.ack_every},d={cfg.ack_delay_us}us), "
          f"绑定={cfg.budget_binding}, 策略={cfg.resume_policy}")
    out = run_config(cfg, out_dir)
    m = out["metrics"]
    print(f"完成: completed={m['completed']} reason={m['stop_reason']} "
          f"finish={m['duration_s']}s wall={m['wall_seconds']}s")
    print(f"  ACK={m['acks_emitted']} (pkt/ack={m['packets_per_ack']}), "
          f"drops={m['drops']}, rex={m['retransmissions_total']}, "
          f"qPeak={m['queue_peak_pkts']}, checks={m['all_checks_passed']}")
    rw = m.get("resume_windows") or {}
    if rw:
        print(f"  恢复: burst={rw.get('resume_instant_burst_pkts')}, "
              f"instantQ={rw.get('instant_5ms_peak_q_pkts')}, "
              f"rampQ={rw.get('ramp_5_250ms_peak_q_pkts')}, "
              f"recover={rw.get('cwnd_recover_us')}us")
    print(f"记录目录: {out_dir}")
    return 0 if m["all_checks_passed"] and m["completed"] else 2


def _cmd_verify(args: argparse.Namespace) -> int:
    summary = run_verification(args.out)
    print(f"\n== 确认压缩 / 应用停顿 / 缓冲变小 验证 ({summary['n_scenarios']} 场景, "
          f"{summary['n_checks']} 断言) ==")
    ok = _print_checks(summary["checks"])
    print(f"\n结果: {'全部通过' if summary['all_passed'] else '存在失败断言'}")
    print(f"摘要: {os.path.join(args.out, 'verification', 'verification_summary.json')}")
    return 0 if summary["all_passed"] else 1


def _cmd_matrix(args: argparse.Namespace) -> int:
    result = run_matrix(args.out)
    pc = result["probe_checks"]
    print("\n== 恢复溢出探针断言 ==")
    pok = _print_checks(pc)
    a = result["analysis"]
    print(f"\n矩阵 {a['n_matrix_rows']} 格 + 缓冲扫描 {a['n_sweep_rows']} 格 + "
          f"探针 {a['n_probe_rows']} 个")
    print(f"输出: {os.path.join(args.out, 'matrix', 'matrix_results.json')}")
    print(f"分析: {os.path.join(args.out, 'matrix', 'matrix_analysis.json')}")
    print(f"探针断言: {'全部通过' if pok else '存在失败'}")
    return 0 if pok else 1


def _cmd_report(args: argparse.Namespace) -> int:
    path = generate_report(args.out)
    figdir = os.path.join(args.out, "figures")
    svgs = sorted(f for f in os.listdir(figdir) if f.endswith(".svg")) \
        if os.path.isdir(figdir) else []
    print(f"报告已生成: {path}")
    for s in svgs:
        print(f"  图: {os.path.join(figdir, s)}")
    return 0


def _cmd_all(args: argparse.Namespace) -> int:
    v = run_verification(args.out)
    m = run_matrix(args.out)
    report_path = generate_report(args.out)
    print("\n== 总览 ==")
    print(f"  验证断言: {'PASS' if v['all_passed'] else 'FAIL'} "
          f"({v['n_checks']} 项)")
    print(f"  矩阵/探针: {m['matrix']['n_configs']} 配置, "
          f"探针断言 {'PASS' if all(c['passed'] for c in m['probe_checks']) else 'FAIL'}")
    print(f"  报告: {report_path}")
    return 0 if v["all_passed"] and all(c["passed"] for c in m["probe_checks"]) else 1


def _cmd_replay(args: argparse.Namespace) -> int:
    result = verify_trace_dir(args.dir)
    print(f"记录目录: {args.dir} ({result.get('config_name')})")
    print(f"  事件 {result['counts']['events']}, 逐包记录 {result['counts']['packets']}")
    print(f"  packets sha256={result['hashes']['packets_sha256'][:16]}...")
    print(f"  events  sha256={result['hashes']['events_sha256'][:16]}...")
    if result["ok"]:
        print("  完整性校验: PASS (SHA256SUMS / 规范化哈希 / 生命周期 / 不变量)")
    else:
        print("  完整性校验: FAIL")
        for p in result["problems"]:
            print(f"    - {p}")
    if args.resim:
        rs = resimulate_trace_dir(args.dir)
        print("\n重新仿真比对:")
        print(f"  completed={rs['completed']}")
        print(f"  packets hash 匹配: {rs['packets_match']} "
              f"({rs['n_packets_saved']} vs {rs['n_packets_resim']} 包)")
        print(f"  events  hash 匹配: {rs['events_match']} "
              f"({rs['n_events_saved']} vs {rs['n_events_resim']} 事件)")
        if not (rs["packets_match"] and rs["events_match"]):
            print(f"    saved packets={rs['packets_hash_saved']}")
            print(f"    resim packets={rs['packets_hash_resim']}")
            print(f"    saved events ={rs['events_hash_saved']}")
            print(f"    resim events ={rs['events_hash_resim']}")
        result["ok"] = result["ok"] and rs["ok"]
    if args.timeline:
        print("\n时间线:")
        for line in timeline_lines(args.dir, limit=args.limit):
            print(line)
    return 0 if result["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python3 -m transport_lab",
        description="确定性传输节奏实验: 在途台账 / ACK 合并 / 停顿恢复 / 缓冲变小 / 可重放记录")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="列出全部预设场景").set_defaults(func=_cmd_list)

    pr = sub.add_parser("run", help="运行单个配置")
    pr.add_argument("--scenario", help="预设场景名子串(如 ackcmp-count)")
    pr.add_argument("--config", help="Config JSON 路径")
    pr.add_argument("--set", dest="set", action="append", default=[],
                    help="覆盖 Config 字段, key=value(JSON 字面量), 可重复")
    pr.add_argument("--out", help="记录输出目录(默认 results/runs/<name>)")
    pr.set_defaults(func=_cmd_run)

    pv = sub.add_parser("verify", help="运行 12 个验证场景并执行断言门")
    pv.add_argument("--out", default=RESULTS_ROOT)
    pv.set_defaults(func=_cmd_verify)

    pm = sub.add_parser("matrix", help="运行策略矩阵 + 缓冲扫描 + 探针")
    pm.add_argument("--out", default=RESULTS_ROOT)
    pm.set_defaults(func=_cmd_matrix)

    pa = sub.add_parser("all", help="verify + matrix + report 全套流水线")
    pa.add_argument("--out", default=RESULTS_ROOT)
    pa.set_defaults(func=_cmd_all)

    prp2 = sub.add_parser("report", help="从已有结果生成 report.md 与 SVG 图表")
    prp2.add_argument("--out", default=RESULTS_ROOT)
    prp2.set_defaults(func=_cmd_report)

    prp = sub.add_parser("replay", help="校验/重放一个记录目录")
    prp.add_argument("dir")
    prp.add_argument("--resim", action="store_true", help="用 config 重跑并比对哈希")
    prp.add_argument("--timeline", action="store_true", help="打印关键事件时间线")
    prp.add_argument("--limit", type=int, default=200, help="时间线条数上限")
    prp.set_defaults(func=_cmd_replay)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyError as e:
        print(f"错误: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
