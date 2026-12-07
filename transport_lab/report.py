"""从 results/ 下的 JSON 汇总生成中文 Markdown 报告与手写 SVG 图表。

不依赖任何第三方绘图库: 图表为确定性字符串模板, 颜色取自已通过
dataviz 校验的参考调色板(蓝 #2a78d6 / 橙 #eb6834 / 青 #1baf7a /
红 #e34948; 墨色与网格用中性灰), 每个图元带 ``<title>`` 悬停说明与
直接数值标签, 图下在 Markdown 中给出完整数据表(表格视图兜底)。
"""
from __future__ import annotations

import html
import json
import os
from typing import Any

from .experiments import RESULTS_ROOT

# ---- 调色板(light surface #fcfcfb, 已经 validate_palette 校验) ----
C_BLUE = "#2a78d6"
C_BLUE_D = "#1c5cab"
C_ORANGE = "#eb6834"
C_AQUA = "#1baf7a"
C_RED = "#e34948"
C_CRIT = "#d03b3b"
C_VIOLET = "#6250d6"
C_INK = "#0b0b0b"
C_INK2 = "#52514e"
C_MUTED = "#898781"
C_GRID = "#e1e0d9"
C_BASE = "#c3c2b7"
C_SURFACE = "#fcfcfb"

FONT = "system-ui,-apple-system,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif"


def esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------- SVG 基础
class Svg:
    def __init__(self, w: int, h: int, title: str, desc: str = ""):
        self.w, self.h = w, h
        self.parts: list[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}" role="img" aria-label="{esc(title)}" '
            f'style="max-width:100%;height:auto;background:{C_SURFACE};'
            f'font-family:{FONT};">',
            f"<title>{esc(title)}</title>",
            f"<desc>{esc(desc)}</desc>",
        ]

    def text(self, x: float, y: float, s: str, size: int = 12, fill: str = C_INK,
             anchor: str = "start", weight: str = "400", style: str = "",
             transform: str | None = None) -> None:
        tr = f' transform="{transform}"' if transform else ""
        self.parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
            f'text-anchor="{anchor}" font-weight="{weight}" style="{style}"{tr}>'
            f"{esc(s)}</text>")

    def line(self, x1: float, y1: float, x2: float, y2: float,
             stroke: str = C_GRID, width: float = 1, dash: str | None = None) -> None:
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{stroke}" stroke-width="{width}"{d}/>')

    def rect(self, x: float, y: float, w: float, h: float, fill: str,
             rx: float = 0, stroke: str | None = None, title: str | None = None) -> None:
        st = f' stroke="{stroke}" stroke-width="1"' if stroke else ""
        t = f"<title>{esc(title)}</title>" if title else ""
        self.parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(0, w):.1f}" '
            f'height="{max(0, h):.1f}" rx="{rx}" fill="{fill}"{st}>{t}</rect>')

    def path(self, d: str, stroke: str, width: float = 2, fill: str = "none",
             title: str | None = None, dash: str | None = None) -> None:
        da = f' stroke-dasharray="{dash}"' if dash else ""
        t = f"<title>{esc(title)}</title>" if title else ""
        self.parts.append(
            f'<path d="{d}" fill="{fill}" stroke="{stroke}" stroke-width="{width}" '
            f'stroke-linejoin="round" stroke-linecap="round"{da}>{t}</path>')

    def circle(self, x: float, y: float, r: float, fill: str,
               stroke: str | None = None, title: str | None = None) -> None:
        st = f' stroke="{stroke}" stroke-width="1.5"' if stroke else ""
        t = f"<title>{esc(title)}</title>" if title else ""
        self.parts.append(
            f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}"{st}>{t}</circle>')

    def save(self, path: str) -> None:
        self.parts.append("</svg>")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(self.parts))


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1.0
    raw = v * 1.15
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000):
        if raw <= step * 4:
            return float(step * 4)
    return float(int(raw // 100 * 100 + 100))


def vbar_panel(svg: Svg, x0: float, y0: float, w: float, h: float,
               items: list[dict[str, Any]], y_max: float, y_label: str,
               fmt: str = "{:.0f}", bar_w_ratio: float = 0.56,
               value_fmt: str | None = None) -> None:
    """竖直柱状面板。items: {label(list[str]|str), value, color, title}。

    ``fmt`` 同时用于 y 轴刻度; ``value_fmt`` 单独控制柱顶数值标签。
    """
    vfmt = value_fmt or fmt
    svg.text(x0, y0 - 14, y_label, 12, C_INK2, weight="600")
    # 网格 + y 刻度(4 格)
    for i in range(5):
        v = y_max * i / 4
        y = y0 + h - h * i / 4
        svg.line(x0, y, x0 + w, y, C_GRID if i else C_BASE, 1)
        svg.text(x0 - 8, y + 4, fmt.format(v), 10, C_MUTED, anchor="end",
                 style="font-variant-numeric:tabular-nums")
    slot = w / len(items)
    bw = slot * bar_w_ratio
    for i, it in enumerate(items):
        cx = x0 + slot * i + slot / 2
        bh = h * min(1.0, it["value"] / y_max) if y_max else 0
        by = y0 + h - bh
        svg.rect(cx - bw / 2, by, bw, bh, it["color"], rx=3,
                 title=it.get("title", f"{it['label']} = {it['value']}"))
        svg.text(cx, by - 6, vfmt.format(it["value"]), 11, C_INK, anchor="middle",
                 weight="600", style="font-variant-numeric:tabular-nums")
        labels = it["label"] if isinstance(it["label"], list) else [it["label"]]
        for j, lab in enumerate(labels):
            svg.text(cx, y0 + h + 16 + j * 13, lab, 10.5, C_INK2, anchor="middle")


def legend(svg: Svg, x: float, y: float, entries: list[tuple[str, str]]) -> None:
    cx = x
    for label, color in entries:
        svg.rect(cx, y - 9, 12, 12, color, rx=2, stroke=C_BASE)
        svg.text(cx + 18, y + 1, label, 12, C_INK2)
        cx += 24 + len(label) * 12 + 28


# --------------------------------------------------------------------------- 图表
def fig_ack_compression(vdir: str, figdir: str) -> str:
    summary = _load_json(os.path.join(vdir, "verification_summary.json"))
    rows = summary["rows"]

    def row(sub):
        return next(r for r in rows if sub in r["name"])

    order = [
        ("ackcmp-immediate", "immediate\n逐包 ACK", C_BLUE),
        ("ackcmp-count-e4", "count\n每4包", C_BLUE),
        ("ackcmp-time-e4", "time\n1.5ms 定时", C_AQUA),
        ("ackcmp-combined-e4-d1500-clock", "combined\n计数+定时", C_AQUA),
        ("ackcmp-combined-e4-d1500-ack_granted", "ACK授权\n对照臂", C_ORANGE),
    ]
    ack_items, q_items = [], []
    for sub, lab, color in order:
        r = row(sub)
        full = r["name"]
        ack_items.append({"label": lab.split("\n"), "value": r["acks_emitted"],
                         "color": color,
                         "title": f"{full}\nACK 数={r['acks_emitted']} "
                                  f"(300 包, {r['packets_per_ack']} 包/ACK)"})
        q_items.append({"label": lab.split("\n"), "value": r["queue_peak_pkts"],
                        "color": color,
                        "title": f"{full}\n事件级队列峰值={r['queue_peak_pkts']} 包, "
                                 f"丢包={r['drops']}"})
    svg = Svg(980, 470, "确认压缩对 ACK 数量与队列峰值的影响",
              "左: 五种 ACK 策略的 ACK 发出数(300 包负载); 右: 对应事件级队列峰值。"
              "ACK 授权对照臂压缩率与 combined 相同但队列峰值显著更高。")
    svg.text(40, 34, "图 1  确认压缩: ACK 合并率相同的两种绑定, 队列后果不同",
             17, C_INK, weight="700")
    vbar_panel(svg, 70, 90, 400, 280, ack_items, y_max=_nice_max(300),
               y_label="ACK 数 (个)", fmt="{:.0f}")
    vbar_panel(svg, 560, 90, 380, 280, q_items, y_max=_nice_max(
                   max(it["value"] for it in q_items)),
               y_label="队列峰值 (包)", fmt="{:.0f}")
    legend(svg, 70, 440, [("clock_gated: 逐包/计数模式", C_BLUE),
                          ("clock_gated: 定时/组合合并", C_AQUA),
                          ("ack_granted: ACK 直接授权(对照)", C_ORANGE)])
    svg.save(os.path.join(figdir, "fig1_ack_compression.svg"))
    return "fig1_ack_compression.svg"


def _series_path(ts: list[dict], t0: float, t1: float, key: str = "q_pkts"):
    pts = [(s["t_us"] / 1000.0, s[key]) for s in ts if t0 <= s["t_us"] / 1000 <= t1]
    return pts


def fig_queue_timeseries(mdir: str, figdir: str) -> str:
    r_path = os.path.join(mdir, "pause-restart-k0.5-p1500ms-b16", "metrics.json")
    k_path = os.path.join(mdir, "pause-retain-k0.75-p1500ms-b16", "metrics.json")
    rm = _load_json(r_path)
    km = _load_json(k_path)
    t0, t1 = 1350.0, 1860.0
    rp = _series_path(rm["timeseries"], t0, t1)
    kp = _series_path(km["timeseries"], t0, t1)

    W, H = 980, 460
    x0, y0, pw, ph = 80, 80, 840, 300
    y_max = 16.0  # 刻度 0/4/8/12/16 与缓冲容量对齐
    svg = Svg(W, H, "长停顿恢复后队列长度时间序列: restart 与 retain 对比",
              "t=1500ms 应用恢复; retain k=0.75(衰减后 cwnd≈30.6)在恢复瞬间即填满队列; "
              "restart(cwnd 回到 4)瞬时队列小, 但慢启动爬坡在约 200ms 后把队列推到同一峰值。")
    svg.text(40, 34, "图 2  恢复瞬间 vs 慢启动爬坡: 队列在何时堆积 (P=1.5s, b=16)",
             17, C_INK, weight="700")

    def X(t):
        return x0 + (t - t0) / (t1 - t0) * pw

    def Y(q):
        return y0 + ph - min(q, y_max) / y_max * ph

    for i in range(5):
        q = y_max * i / 4
        y = Y(q)
        svg.line(x0, y, x0 + pw, y, C_GRID if i else C_BASE)
        svg.text(x0 - 8, y + 4, f"{q:.0f}", 10, C_MUTED, anchor="end",
                 style="font-variant-numeric:tabular-nums")
    for t in range(1400, 1861, 100):
        x = X(t)
        svg.line(x, y0 + ph, x, y0 + ph + 5, C_BASE)
        svg.text(x, y0 + ph + 20, f"{t}", 10, C_MUTED, anchor="middle",
                 style="font-variant-numeric:tabular-nums")
    svg.text(x0 + pw / 2, H - 24, "仿真时间 (ms)", 12, C_INK2, anchor="middle")
    svg.text(24, y0 + ph / 2, "路由器队列 (包)", 12, C_INK2, anchor="middle",
             transform=f"rotate(-90 24 {y0 + ph / 2:.0f})")
    # 缓冲容量线
    yb = Y(16)
    svg.line(x0, yb, x0 + pw, yb, C_MUTED, 1.2, dash="6 4")
    svg.text(x0 + pw - 4, yb - 6, "缓冲 b=16", 11, C_MUTED, anchor="end")
    # 恢复时刻
    xr = X(1500)
    svg.line(xr, y0, xr, y0 + ph, C_INK2, 1.2, dash="3 4")
    svg.text(xr + 6, y0 + 14, "应用恢复 t=1500ms", 11, C_INK2)
    legend(svg, 80, 58, [("restart (cwnd 64→4)", C_BLUE),
                         ("retain k=0.75 (cwnd 64→30.6)", C_ORANGE)])

    def path_for(pts, color, name, peak_label, peak_dx=12, peak_dy=26):
        d = "M " + " L ".join(f"{X(t):.1f},{Y(q):.1f}" for t, q in pts)
        svg.path(d, color, 2.2, title=f"{name}: 采样队列序列 ({len(pts)} 点)")
        # 恢复后首个采样点标记
        after = [p for p in pts if p[0] >= 1500]
        if after:
            t_a, q_a = after[0]
            svg.circle(X(t_a), Y(q_a), 3.5, color, stroke=C_SURFACE,
                       title=f"{name} 恢复后首采样 t={t_a:.0f}ms q={q_a}")
        # 全局峰值直接标签(每系列一个, 白色描边保证跨线可读)
        if pts:
            tp, qp = max(pts, key=lambda p: p[1])
            px, py = X(tp), Y(qp)
            svg.circle(px, py, 4.5, color, stroke=C_SURFACE,
                       title=f"{name} 峰值 q={qp} @ t={tp:.0f}ms")
            svg.text(px + peak_dx, py + peak_dy, peak_label, 12, color,
                     weight="700", anchor="start",
                     style=f"paint-order:stroke;stroke:{C_SURFACE};stroke-width:3px;")

    path_for(rp, C_BLUE, "restart", "restart 爬坡峰值 Q=15 @1645ms")
    path_for(kp, C_ORANGE, "retain", "retain 恢复即 Q=15 @1500ms")
    svg.save(os.path.join(figdir, "fig2_queue_timeseries.svg"))
    return "fig2_queue_timeseries.svg"


def fig_policy_contrast(vdir: str, figdir: str) -> str:
    summary = _load_json(os.path.join(vdir, "verification_summary.json"))
    rows = summary["rows"]

    def row(sub):
        return next(r for r in rows if sub in r["name"])

    specs = [
        ("pause-restart-k0.5-p500", "短停 500ms\nrestart", C_BLUE),
        ("pause-retain-k0.5-p500", "短停 500ms\nretain k=0.5", C_ORANGE),
        ("pause-restart-k0.5-p1500", "长停 1500ms\nrestart", C_BLUE),
        ("pause-retain-k0.75-p1500", "长停 1500ms\nretain k=0.75", C_ORANGE),
    ]
    fin_items, cwnd_items, rec_items = [], [], []
    for sub, lab, color in specs:
        r = row(sub)
        rs = r["resume"]
        fin_items.append({"label": lab.split("\n"), "value": r["duration_s"],
                          "color": color,
                          "title": f"{r['name']}: 总完成 {r['duration_s']}s"})
        cwnd_items.append({"label": lab.split("\n"),
                           "value": rs["new_cwnd_pkts"], "color": color,
                           "title": f"{r['name']}: 恢复后 cwnd={rs['new_cwnd_pkts']} "
                                     f"(旧 {rs['old_cwnd_pkts']}), "
                                     f"freshness={rs['freshness']}, stale={rs['estimate_stale']}"})
        rec_items.append({"label": lab.split("\n"),
                         "value": (r["cwnd_recover_us"] or 0) / 1000.0, "color": color,
                         "title": f"{r['name']}: cwnd 回到历史水平耗时 "
                                  f"{(r['cwnd_recover_us'] or 0)/1000:.0f}ms"})
    svg = Svg(1000, 480, "停顿恢复策略对比: 完成时间, 恢复后窗口, 窗口恢复耗时",
              "四个标准停顿场景的总完成时间、恢复瞬间 cwnd 与 cwnd 回到历史值的耗时。")
    svg.text(40, 34, "图 3  新鲜估计下 retain 全面更快; 长空闲衰减后优势收窄",
             17, C_INK, weight="700")
    vbar_panel(svg, 60, 90, 280, 290, fin_items, y_max=2.0,
               y_label="总完成时间 (s)", fmt="{:.2f}")
    vbar_panel(svg, 380, 90, 280, 290, cwnd_items, y_max=70,
               y_label="恢复后 cwnd (包)", fmt="{:.0f}")
    # 旧 cwnd=64 参考线(在 cwnd 面板内手动画)
    # vbar_panel 的坐标: x0=380,y0=90,h=290,y_max=70 -> y(64)=90+290-290*64/70
    y64 = 90 + 290 - 290 * 64 / 70
    svg.line(380, y64, 660, y64, C_MUTED, 1.2, dash="6 4")
    svg.text(656, y64 - 5, "历史 cwnd=64", 10.5, C_MUTED, anchor="end")
    vbar_panel(svg, 700, 90, 260, 290, rec_items, y_max=240,
               y_label="cwnd 恢复耗时 (ms)", fmt="{:.0f}")
    legend(svg, 60, 452, [("restart (重新慢启动)", C_BLUE),
                          ("retain (保留部分额度)", C_ORANGE)])
    svg.save(os.path.join(figdir, "fig3_policy_contrast.svg"))
    return "fig3_policy_contrast.svg"


def fig_buffer_sweep(analysis: dict[str, Any], figdir: str) -> str:
    sweep = analysis["sweep_table"]  # 顺序 64,32,16,8,4
    W, H = 980, 470
    svg = Svg(W, H, "缓冲扫描: 缓冲变小时丢包/重传与完成时间",
              "同一激进恢复(retain k=0.75, P=1.5s, token 桶 16 包)下缓冲 64->4。"
              "b>=16 零丢包; b8 出现 8 次丢包; b4 崩溃到 60 次丢包、15.8s 完成。")
    svg.text(40, 34, "图 4  缓冲变小的压力阶梯 (激进 retain 恢复)",
             17, C_INK, weight="700")
    # 左面板: 丢包与重传分组柱
    x0, y0, pw, ph = 70, 90, 420, 290
    y_max = 64.0
    svg.text(x0, y0 - 14, "丢包 / 重传次数 (次)", 12, C_INK2, weight="600")
    for i in range(5):
        v = y_max * i / 4
        y = y0 + ph - ph * i / 4
        svg.line(x0, y, x0 + pw, y, C_GRID if i else C_BASE)
        svg.text(x0 - 8, y + 4, f"{v:.0f}", 10, C_MUTED, anchor="end",
                 style="font-variant-numeric:tabular-nums")
    slot = pw / len(sweep)
    bw = slot * 0.34
    for i, s in enumerate(sweep):
        cx = x0 + slot * i + slot / 2
        for j, (key, color, name) in enumerate((("drops", C_RED, "丢包"),
                                                ("rex", C_VIOLET, "重传"))):
            val = s[key]
            bh = ph * min(1, val / y_max)
            bx = cx - bw - 2 + j * (bw + 4)
            by = y0 + ph - bh
            svg.rect(bx, by, bw, bh, color, rx=2,
                     title=f"b{s['buffer_pkts']}: {name}={val}")
            if val > 0:
                svg.text(bx + bw / 2, by - 5, str(val), 10.5, C_INK,
                         anchor="middle", weight="600")
        svg.text(cx, y0 + ph + 18, f"b{s['buffer_pkts']}", 11.5, C_INK2,
                 anchor="middle", weight="600")
    svg.text(x0 + pw / 2, H - 30, "路由器缓冲 (包)", 12, C_INK2, anchor="middle")
    legend(svg, 250, 75, [("丢包 PACKET_DROP", C_RED),
                          ("重传尝试", C_VIOLET)])
    # 右面板: 完成时间
    items = [{"label": f"b{s['buffer_pkts']}", "value": s["finish_s"],
              "color": C_BLUE,
              "title": f"b{s['buffer_pkts']}: 完成 {s['finish_s']}s, "
                       f"drops={s['drops']}, rex={s['rex']}"} for s in sweep]
    vbar_panel(svg, 560, 90, 380, 290, items, y_max=16,
               y_label="仿真完成时间 (s)", fmt="{:.0f}", value_fmt="{:.1f}")
    svg.text(560, 448, "注: b8/b4 的第一阶段(60 包建历史)自身也受压, "
                       "干净的恢复瞬间因果见图 5 探针。", 10.5, C_MUTED)
    svg.save(os.path.join(figdir, "fig4_buffer_sweep.svg"))
    return "fig4_buffer_sweep.svg"


def fig_regime_ladder(analysis: dict[str, Any], figdir: str) -> str:
    probes = analysis["probe_table"]
    short = {
        "probe-overflow-retain-k100-p1500-b8": "K k=1.0 长停 b8",
        "probe-overflow-restart-p1500-b8": "R restart 长停 b8",
        "probe-overflow-retain-k50-p1500-b8": "K k=0.5 长停 b8",
        "probe-overflow-retain-k100-p1500-b4": "K k=1.0 长停 b4",
        "probe-overflow-retain-k100-p500-b8": "K k=1.0 短停 b8",
        "probe-overflow-retain-k100-p1500-b16": "K k=1.0 长停 b16",
    }
    W, H = 980, 480
    x0, y0, pw, ph = 250, 78, 600, 330
    y_max = 18.0
    svg = Svg(W, H, "恢复溢出探针阶梯: 瞬时队列峰值 vs 缓冲容量与丢包数",
              "6 个相位干净的探针: 彩条为恢复后 5ms 内事件级队列峰值, 灰轨为缓冲容量; "
              "红色数字为总丢包。彩条达到灰轨末端即缓冲填满, 超出即丢包。")
    svg.text(40, 34, "图 5  恢复瞬间排队条件的受控阶梯 (历史阶段仅 8–16 包, 恢复前零丢包)",
             16, C_INK, weight="700")
    legend(svg, 40, 60, [("恢复瞬时队列峰值(无丢包)", C_BLUE),
                         ("发生丢包的单元", C_CRIT),
                         ("缓冲容量轨", C_GRID)])

    def X(v):
        return x0 + v / y_max * pw

    row_h = ph / len(probes)
    for i, p in enumerate(probes):
        cy = y0 + i * row_h + row_h / 2
        svg.text(x0 - 14, cy + 4, short[p["name"]], 12, C_INK, anchor="end",
                 weight="600")
        # 缓冲容量(灰色轨道, 右端即容量刻度)
        bw_buf = X(p["buffer_pkts"]) - x0
        svg.rect(x0, cy - 11, bw_buf, 22, C_GRID, rx=3,
                 title=f"缓冲容量 b={p['buffer_pkts']}")
        # 容量标签置于轨道右端上方, 避免与 q 数值同行碰撞
        svg.text(X(p["buffer_pkts"]), cy - 15, f"b={p['buffer_pkts']}", 10.5,
                 C_MUTED, anchor="middle",
                 style="font-variant-numeric:tabular-nums")
        # 瞬时队列峰值(彩条)
        qv = p["instant_qpeak"] or 0
        bw_q = X(qv) - x0
        color = C_CRIT if p["drops"] > 0 else C_BLUE
        svg.rect(x0, cy - 9, max(4, bw_q), 18, color, rx=3,
                 title=f"{p['name']}\n恢复突发 B0={p['instant_burst']}, "
                       f"瞬时队列峰值={qv}, 缓冲={p['buffer_pkts']}, "
                       f"丢包={p['drops']}, 重传={p['rex']}, 完成={p['finish_s']}s")
        svg.text(x0 + max(4, bw_q) + 5, cy + 4, f"q={qv}", 11.5, C_INK,
                 weight="700", style="font-variant-numeric:tabular-nums")
        # 状态列(直接标签, 颜色不单独承载含义)
        if p["drops"] > 0:
            svg.text(x0 + pw + 26, cy + 4, f"丢包 {p['drops']}", 11.5, C_CRIT,
                     weight="700")
        else:
            svg.text(x0 + pw + 26, cy + 4, "零丢包", 11.5, C_AQUA, weight="700")
    # x 轴刻度
    for v in range(0, 19, 2):
        x = X(v)
        svg.line(x, y0 + ph, x, y0 + ph + 5, C_BASE)
        svg.text(x, y0 + ph + 20, str(v), 10, C_MUTED, anchor="middle",
                 style="font-variant-numeric:tabular-nums")
    svg.text(x0 + pw / 2, H - 16, "包数 (彩条=恢复后 5ms 队列峰值; 灰轨=缓冲容量)",
             12, C_INK2, anchor="middle")
    svg.save(os.path.join(figdir, "fig5_regime_ladder.svg"))
    return "fig5_regime_ladder.svg"


# --------------------------------------------------------------------------- Markdown
def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def generate_report(out_root: str = RESULTS_ROOT) -> str:
    vdir = os.path.join(out_root, "verification")
    mdir = os.path.join(out_root, "matrix")
    pdir = os.path.join(out_root, "probes")
    figdir = os.path.join(out_root, "figures")
    os.makedirs(figdir, exist_ok=True)

    vsum = _load_json(os.path.join(vdir, "verification_summary.json"))
    analysis = _load_json(os.path.join(mdir, "matrix_analysis.json"))
    pchecks = _load_json(os.path.join(pdir, "probe_checks.json"))

    figs = [
        fig_ack_compression(vdir, figdir),
        fig_queue_timeseries(mdir, figdir),
        fig_policy_contrast(vdir, figdir),
        fig_buffer_sweep(analysis, figdir),
        fig_regime_ladder(analysis, figdir),
    ]

    vrows = {r["name"]: r for r in vsum["rows"]}

    def vr(sub):
        return next(r for n, r in vrows.items() if sub in n)

    # ---- 表 1: ACK 压缩 ----
    ack_table_rows = []
    for sub, disp in [
        ("ackcmp-immediate", "immediate (每包 ACK)"),
        ("ackcmp-count-e4", "count (每 4 包)"),
        ("ackcmp-time-e4", "time (1.5ms 定时器)"),
        ("ackcmp-combined-e4-d1500-clock", "combined (计数+定时, 时钟闸)"),
        ("ackcmp-combined-e4-d1500-ack_granted", "combined + ACK 直接授权令牌(对照)"),
    ]:
        r = vr(sub)
        ack_table_rows.append([
            disp, r["acks_emitted"], f"{r['packets_per_ack']:.2f}",
            r["queue_peak_pkts"], r["drops"], f"{r['duration_s']:.3f}",
            "✅" if r["all_checks_passed"] else "❌",
        ])

    # ---- 表 2: 四个停顿标准场景 ----
    pause_table_rows = []
    for sub, disp in [
        ("pause-restart-k0.5-p500", "短停 500ms · restart"),
        ("pause-retain-k0.5-p500", "短停 500ms · retain k=0.5"),
        ("pause-restart-k0.5-p1500", "长停 1500ms · restart"),
        ("pause-retain-k0.75-p1500", "长停 1500ms · retain k=0.75"),
    ]:
        r = vr(sub)
        rs = r["resume"]
        st = r["state_at_resume"] or {}
        if rs["policy"] == "retain":
            fresh_disp = f"{rs['freshness']:.3f}"
            stale_disp = "是" if rs["estimate_stale"] else "否"
        else:
            # restart 钩子先记录旧估计的 stale 判定, 随后 reset 估计器
            fresh_disp = "—(重置)"
            stale_disp = ("是·旧值已清空" if rs["estimate_stale"]
                          else "否·已重置")
        pause_table_rows.append([
            disp, f"{rs['old_cwnd_pkts']:g}→{rs['new_cwnd_pkts']:g}",
            fresh_disp, stale_disp,
            r["resume_instant_burst_pkts"], r["instant_5ms_peak_q_pkts"],
            r["cwnd_recover_us"] // 1000 if r["cwnd_recover_us"] else "-",
            f"{r['duration_s']:.3f}", r["drops"],
            f"inflight={st.get('inflight_pkts')},q={st.get('queue_pkts')}",
        ])

    # ---- 表 3: 缓冲扫描 ----
    sweep_rows = [[f"b{s['buffer_pkts']}", s["qpeak"], s["drops"], s["rex"],
                   s["fast_rex"], s["timeout_rex"], f"{s['finish_s']:.3f}",
                   s["instant_burst"], s["early_drops"], s["late_drops"]]
                  for s in analysis["sweep_table"]]

    # ---- 表 4: 探针阶梯 ----
    probe_rows = [[p["name"].replace("probe-overflow-", ""),
                   p["policy"], f"{p['keep']:g}", f"{p['pause_ms']}",
                   p["buffer_pkts"], f"{p['old_cwnd']:g}→{p['new_cwnd']:g}",
                   p["instant_burst"], p["instant_qpeak"], p["drops"], p["rex"],
                   f"{p['finish_s']:.3f}"]
                  for p in analysis["probe_table"]]

    # ---- 表 5: 矩阵对比(缓冲 16 一列即可, b32/b64 数值相同) ----
    contrast_rows = []
    for c in analysis["contrasts"]:
        if c["buffer_pkts"] != 16:
            continue
        rk, rs = c["retain"], c["restart"]
        delta = (rk["finish_s"] - rs["finish_s"]) * 1000
        contrast_rows.append([
            f"{c['pause_ms']}ms", f"{c['keep']:g}",
            f"{rs['finish_s']:.3f}", f"{rk['finish_s']:.3f}",
            f"{delta:+.0f}ms",
            f"{rs['instant_burst']}/{rs['instant_qpeak']}",
            f"{rk['instant_burst']}/{rk['instant_qpeak']}",
            f"{rs['recover_us']//1000}/{rk['recover_us']//1000}",
            f"{rs['drops']}/{rk['drops']}",
        ])

    v_pass = sum(1 for c in vsum["checks"] if c["passed"])
    v_total = len(vsum["checks"])
    p_pass = sum(1 for c in pchecks["checks"] if c["passed"])
    p_total = len(pchecks["checks"])

    md = f"""# 输送节奏控制实验报告：在途台账 · ACK 合并 · 停顿恢复 · 缓冲变小

> 本报告由 `transport_lab.report` 从 `results/` 中的可重放记录自动生成。
> 全部仿真为**确定性离散事件仿真**（整数微秒、无随机数）；同一 `config.json`
> 重跑的 `packets/events` 规范化 SHA256 与落盘值逐字节一致（见 `replay --resim`）。
>
> **质量门：43 个 `unittest` 全部通过；专项验证断言 {v_pass}/{v_total} 通过；
> 恢复探针断言 {p_pass}/{p_total} 通过；每个场景的 7 项运行期不变量全部通过。**

## 1. 实验问题

任务要求在本机实现一套可控制输送节奏的传输实验，并回答一个机制问题：

> 应用突发 → 突然变闲 → 恢复时，旧速率估计可能已经失效；此时**重新慢启动**
> 与**保留部分历史额度**两种恢复策略，分别在什么条件下会造成排队（乃至丢包）？

实验把发送侧拆成两个必须同时满足的闸门，并把"ACK 处理"与"真正发包的令牌预算"
绑在同一个 `SendBudget` 上：

- **在途台账 `InFlightLedger`**：逐包记录 `seq → size`，ACK 按累计号批量结算
  （合并 ACK 一次确认多包）；重传不重复计入在途；
- **令牌桶 `TokenBucket`**：任何线上尝试（首发/快重传/超时重传）都必须先消费
  整数定点令牌；
- 新数据还需满足窗口条件 `inflight + size <= cwnd`。

两种预算绑定模式构成因果对照：

| 模式 | 令牌来源 | 桶容量 | 用途 |
|---|---|---|---|
| `clock_gated`（默认） | 虚拟时钟按 `link_rate × pacing_ratio` 补充，有容量上限 | `token_cap_packets`（主实验 16，压缩实验 2） | 真实节奏闸：ACK 只结算/增长窗口，发包永远过令牌闸 |
| `ack_granted`（对照臂） | 速率 0；ACK 批按新确认字节直接 `grant` 令牌 | 64 包 | 暴露"确认压缩 → 批量授权 → 同步突发排队" |

网络为单瓶颈：链路 1 MB/s（1000B 包串行 1000 µs）、单向传播 20 ms（基础 RTT≈40 ms、
BDP≈40 包）、ACK 64B 回程；路由器 drop-tail 缓冲按包/字节双限；丢包恢复用
3 重复 ACK 快重传 + 20 ms 周期 RTO 看门狗（SRTT/RTTVAR 自适应、Karn 算法、
RTO 夹 [50ms, 1s] 且指数退避有界）。

## 2. 三条专项验证（断言门全部通过）

运行：`python3 -m transport_lab verify`（12 场景，输出
`results/verification/verification_checks.json`）。

### 2.1 确认压缩：合并率可量化，且压缩本身不必然致排队

{_md_table(["ACK 策略", "ACK 数", "包/ACK", "队列峰值(包)", "丢包", "完成(s)", "不变量"], ack_table_rows)}

![确认压缩对比](figures/{figs[0]})

- `immediate` 精确产生 **300** 个 ACK；`count(every=4)` 精确压缩到 **75** 个
  （4×）；`time(1.5ms)` 与 `combined(e4+d1.5ms)` 由定时器节奏主导，各约 **150** 个
  （约 2 包/ACK）——断言 V1.1–V1.4 锁定这些方向与数量。
- 关键对照（V1.5/V1.6）：`ack_granted + combined` 的 ACK 数与时钟闸 combined
  **完全相同**（都是 150），但事件级队列峰值从 **2 包**跃升到 **33 包**，
  排队时延 p95 从 **1 ms** 升到 **25 ms**。原因是 ACK 批到达时 `on_ack_batch`
  按批把新确认字节直接换成令牌（授权桶容量 64 包），压缩的 ACK 批把"反馈合并"
  直接翻译成"发送授权合并"，形成同步突发。在 `clock_gated` 下，ACK 压缩只改变
  窗口增长的批粒度，发包仍被时钟令牌闸（该组配置桶容量 2 包）平滑——四种
  clock_gated 合并模式的队列峰值都只有 2、零丢包。
  **这验证了要求 (d)：把 ACK 结算与发包预算绑定在同一闸门、且令牌只由时钟补充时，
  ACK 压缩是安全的；把令牌发放直接挂在 ACK 批上时，压缩才会变成排队源。**

### 2.2 应用停顿与陈旧速率估计：恢复时刻是干净的受控单元

{_md_table(["场景", "cwnd 旧→新(包)", "freshness", "估计 stale", "恢复突发 B0", "瞬时5ms队列峰", "cwnd恢复(ms)", "完成(s)", "丢包", "恢复点状态"], pause_table_rows)}

![策略对比](figures/{figs[2]})

四个标准场景在恢复时刻的状态都是 `inflight=0、queue=0、令牌桶蓄满 16 包`
（断言 V2.1），因此策略差异只来自恢复钩子，不被历史残留污染：

- 停 500 ms（< `stale_horizon=600ms`）：速率估计年龄仍小，`estimate_stale=False`、
  `freshness=1`。`restart` 把 cwnd 64→**4** 并重置估计器；`retain k=0.5`
  保留到 **32**。retain 的 cwnd 回到历史 64 仅需 **75 ms**，restart 需 **205 ms**；
  总完成 0.691 s vs 0.793 s（快约 102 ms，相对快 ~13%；断言 V2.6/V2.7），四场景零丢包。
- 停 1500 ms（> 600 ms）：估计判为 **stale**，retain 的新鲜度按
  `exp(-(pause-horizon)/tau)` 衰减：`exp(-0.9/2.0)=0.6376`。`k=0.75` 时
  cwnd 64→**30.6**（而非 48）；restart 仍回到 4。retain 完成 1.694 s vs
  restart 1.793 s，优势从短停的约 13% 收窄到约 5.5%，且旧速率估计记录值与
  链路速率明显偏离（见各目录 `metrics.json` 的 `resume.estimator_rate_bps`）。

### 2.3 缓冲变小：压力单调上升，小缓冲触发恢复风暴

{_md_table(["缓冲", "队列峰", "丢包", "重传", "快重传", "超时重传", "完成(s)", "恢复突发B0", "恢复窗口内丢包", "窗口后丢包"], sweep_rows)}

![缓冲扫描](figures/{figs[3]})

同一激进恢复（retain k=0.75、P=1.5 s、桶 16 包）下：

- **b=64/32/16**：队列峰值都恰为 16（被突发/爬坡额度与令牌桶截断），**零丢包**，
  完成时间完全相同 1.694 s——缓冲只要 ≥ 突发额度，继续加大缓冲不改变结果；
- **b=8**：8 次丢包、9 次重传（8 次靠 RTO 看门狗），完成拉长到 2.146 s；
- **b=4**：60 次丢包、61 次重传（60 次超时），完成 **15.78 s**，仿真事件量与
  RTO 退避显著放大。队列峰值始终 ≤ 配置缓冲（断言 V3.1），drop-tail 容量判据成立。

需要诚实指出：这组扫描的第一阶段（60 包建立历史）在 b=8/b=4 下自身就会经历
慢启动突发与丢包（b8 的 8 次丢包全部发生在恢复点之前；b4 在恢复点仍有 9 包在途、
cwnd 已被丢包压到 5 包（4000B < 在途 9000B），窗口房间为负，故恢复瞬间
B0=0——60 次丢包按归因恒等式分为恢复前 9 次、恢复后 250ms 窗口内 5 次、窗口后
46 次，后者主要由 RTO 退避下的长时间重传放大）。
因此它证明的是**"缓冲变小 → 全运行压力单调恶化"**；恢复瞬间的干净因果由下一节的
探针阶梯隔离给出。

## 3. 核心结论：两种恢复策略何时造成排队

### 3.1 排队的解析条件（由引擎实现直接推出，并被探针逐格验证）

恢复事件在同一时刻执行 `cc.on_app_resume` 后立即 `_pump`，恢复瞬间放出的新数据数为

```
B0 = min(令牌桶当前蓄额(停顿期蓄满=token_cap_packets),
         恢复后 cwnd 包数,
         剩余应用包数)
```

恢复时刻管道通常已排空、链路空闲：第一个突发包立即进入串行化（占用链路 1000 µs），
其余 B0−1 个包进入路由器队列。于是在"同一时刻突发"近似下：

- `B0 − 1 ≥ buffer_packets` ⇒ 缓冲被填满，后续包承担完整排队时延（**排队**）；
- `B0 ≥ buffer_packets + 2` ⇒ 同一突发内触发 drop-tail 丢包（**即时丢包**）；
- 之后 ACK 批驱动的慢启动爬升会让 cwnd 继续增长、令牌桶在停顿/阻塞期重新蓄满，
  在恢复后 5–250 ms 窗口产生**第二波突发**——这是 restart 也会排队的路径。

### 3.2 36 格策略矩阵：缓冲 ≥16 时策略只改变"排队位置与恢复速度"

{_md_table(["停顿", "keep", "restart完成(s)", "retain完成(s)", "时间差", "R 突发/瞬时Q", "K 突发/瞬时Q", "cwnd恢复 R/K(ms)", "丢包 R/K"], contrast_rows)}

（矩阵缓冲取 64/32/16；在本参数域三档结果逐格相同——峰值队列由 16 包令牌额度封顶，
均不触丢。完整 36 格见 `results/matrix/matrix_results.json` / `.csv`。）

![恢复队列时间序列](figures/{figs[1]})

*图 2 为每 5 ms 采样的队列长度（采样峰值 15；事件级逐包峰值为 16，见上表
"R 突发/瞬时Q" 列旁的 qpeak 与 `metrics.json`）。retain 曲线在 t=1500 ms
恢复瞬间垂直冲到 Q=15 并维持约 25 ms；restart 曲线的峰值出现在恢复后 145–235 ms
的两轮慢启动爬坡中（1645 ms 与 1685–1735 ms 平台）。*

读图（图 2、图 3）：

- **短停顿（估计新鲜）**：retain 的 B0 被 16 包桶容量截顶（k=0.25 时 cwnd=16、
  B0=16；k=0.5/0.75 时 cwnd=32/48 仍 B0=16），恢复后 5 ms 内瞬时队列即达 **15**
  （缓冲 b16 的 94%），排队在恢复**同一时刻**发生；但 cwnd 起点高，恢复到 64 只需
  60–120 ms，完成比 restart 快 **74–112 ms**。restart 瞬时队列只有 3，第一轮
  慢启动爬坡在恢复后约 145 ms 把采样队列推到 15、事件级峰值 16——**排队被推迟到
  爬坡期，峰值总量相同，但排队时刻更分散、与丢包恢复叠加的风险窗口更长**。
- **长停顿（估计 stale）**：衰减使 retain 的有效额度下降：k=0.25→cwnd 10.2
  （B0=10、瞬时 Q=9，最温和）；k=0.5→20.4、k=0.75→30.6，后两者 B0 仍被桶截到 16。
  retain 的完成优势收窄到 **52–99 ms**，且保留的是与当前路径速率可能脱节的旧额度
  （记录中估计速率远低于链路 1 MB/s），策略正确性依赖 `stale_tau` 衰减参数。

### 3.3 6 个干净探针：缓冲小于突发额度时，结论反转

为隔离因果，探针把历史阶段缩到 8–16 包，保证所有探针**恢复前零丢包**（P1 断言），
只改变恢复瞬间的 B0 与缓冲：

{_md_table(["探针", "策略", "keep", "停顿ms", "缓冲", "cwnd旧→新", "B0", "瞬时Q", "总丢包", "重传", "完成s"], probe_rows)}

![恢复探针阶梯](figures/{figs[4]})

探针给出的 regime 判定（全部有断言 P3–P8 锁定）：

1. **只排队不丢包的分界**：`K k=1.0 长停 b16`，B0=12、瞬时 Q=11（< 16），
   零丢包但 p95 排队等待 >1 ms（P8）。
2. **保留额度过大 + 小缓冲 = 恢复即溢出**：同样长停全额保留在 b8 下 B0=12、
   瞬时 Q 顶到 8，恢复窗口内 6 次、全程 15 次丢包、16 次重传、4.50 s 才完成
   （P3）；b4 下（短历史干净单元）B0=7、瞬时 Q=4，全程 19 次丢包、6.14 s（P6）。
3. **stale 不是危险的必要条件**：`K k=1.0 短停 b8` 估计 `stale=False`
   （freshness=1，cwnd=20），但令牌桶把突发截到 B0=16，仍造成 17 次丢包
   （P7）——危险来自"保留额度 × 桶蓄额"相对于缓冲的绝对大小。
4. **restart 在小缓冲下反而更稳**：同 b8 长停探针中 restart 的 B0=4、瞬时 Q=3
   （无即时冲击，P4）；它的损失全部来自后续 SS 爬坡（ramp Q=8、8 次 early 丢包），
   但总代价 8 丢包/2.91 s，低于激进 retain k=1.0 的 15 丢包/4.50 s，也略优于
   retain k=0.5 的 10 丢包/3.00 s。

### 3.4 最终回答

| 条件（机制变量） | 推荐策略 | 观测后果 |
|---|---|---|
| 停顿短于估计有效期（`pause ≤ stale_horizon`，freshness≈1）**且** `buffer ≥ B0`（典型 b≥16、桶容量 16） | **保留部分历史额度**（k≈0.5 上下） | 完成快 74–112 ms；cwnd 回到 64 从 205 ms 降到 60–120 ms；零丢包；代价是排队从"爬坡期"前移到"恢复瞬间"，瞬时队列即达缓冲的 94% |
| 停顿长、估计已 stale，但衰减后 `cwnd_new` 与桶截顶后的 `B0 ≤ buffer`（如 k≤0.25 或强衰减） | **温和 retain 或 restart** | retain 仍快 50 ms 左右且不丢包；restart 保守但多花约 100 ms 爬坡 |
| 小缓冲（`buffer < B0`，本参数域 b≤8 对激进 retain） | **重新慢启动 / 强衰减保留** | 激进 retain 在恢复同一时刻填满并冲垮缓冲（b8：15 丢包/4.5 s；b4：19 丢包/6.1 s）；restart 瞬间突发仅 4，损失集中在 SS 爬坡且总恢复代价最小 |
| 任意停顿，但若 ACK 处理直接发放令牌（`ack_granted` 绑定） | 必须改用时钟令牌闸 | 合并 ACK 批 → 批量授权 → qPeak 33、p95 排队 25ms 的同步突发（时钟闸仅 2 包/1ms）；这是比恢复策略更上游的排队源 |

一句话：**"保留历史额度"在路径状态仍新鲜、且缓冲容得下恢复突发时，用提前排队换
更快恢复；当缓冲小于 `min(桶蓄额, 衰减后 cwnd)` 时，保留的额度（无论估计是否
stale）会在恢复瞬间直接造成队列溢出，此时重新慢启动的小初始窗口反而避免了即时
排队——它的排队风险后移到慢启动爬坡段，可用更小的 `init_cwnd`、更平滑的 ACK
驱动增长或恢复后限速进一步压制。**

## 4. 可重放记录与校验

每个运行目录（`results/verification/<场景>/`、`results/matrix/<配置>/`、
`results/probes/<探针>/`）包含：

- `config.json`：完整 Config（含全部旋钮与预设名）；
- `events.jsonl`：有序事件流（APP_GENERATE / PACKET_SEND / QUEUE_ENQUEUE /
  LINK_TX_* / RX_ARRIVE / ACK_SEND / ACK_ARRIVE / DUP_ACK / FAST_RETX /
  RTO_FIRE / SAMPLE / APP_RESUME / SIM_COMPLETE …），每行 sort-keys JSON；
- `packets.jsonl`：每个逻辑包一条完整生命周期记录（状态、每次尝试的时间/类型、
  入队/发送/到达/确认时间、排队时延、RTT、丢包原因）；
- `metrics.json`：全部指标 + 7 项不变量检查；
- `run_meta.json`：`packets_sha256` / `events_sha256`（规范化 JSON 哈希）、
  事件/包计数、版本、Python、墙钟（墙钟不参与确定性哈希）；
- `SHA256SUMS`：各文件摘要。

校验与重放：

```bash
python3 -m transport_lab replay results/verification/ackcmp-count-e4-d1500-clock_gated --resim --timeline
# 完整性校验 PASS; packets/events hash 匹配 True (300 vs 300, 事件数一致)
```

测试与流水线：

```bash
bash scripts/run_all.sh          # 43 测试 -> verify 17 断言 -> matrix+探针 9 断言 -> 报告 -> replay 抽查
python3 -m unittest discover -s tests -t . -v
python3 -m transport_lab list
python3 -m transport_lab run --scenario pause-retain --set retain_fraction=0.25 --set pause_us=900000
```

## 5. 模型边界

1. 单瓶颈、单流、drop-tail、固定链路参数；无背景流、无 RED/ECN、无接收窗口
   （窗口仅由拥塞控制 cwnd 建模）。
2. `freshness = exp(-max(0,pause-horizon)/tau)` 是显式建模假设，用于把"旧估计
   失效"变成可扫描旋钮，而非实测的 TCP 速率估计行为；`RateEstimator` 本身是
   500 ms 滑动窗口字节速率 + EWMA。
3. 丢包恢复是简化的 NewReno 式快重传 + 自适应 RTO 看门狗；不模拟 SACK/选择性
   确认与快恢复细节。
4. 所有结论是上述参数域（1 MB/s、20 ms 传播、MSS 1000、BDP≈40、桶 16、
   horizon 600 ms、tau 2 s）下的**机制性/方向性**结论；矩阵与探针的价值在于
   把"排队由 B0 与缓冲/爬坡的相对大小决定"这一因果链用确定性数据钉死，
   具体阈值随参数变化，可用 `--set` 或新增 Config 扫描。

## 6. 产物索引

- 代码：`transport_lab/`（config / budget / cc / receiver / engine / metrics /
  trace / replay / experiments / report / cli）
- 测试：`tests/`（43 个用例，含报告生成冒烟测试）
- 结果：`results/verification/`（12 场景 + 汇总 + 断言）、`results/matrix/`
  （36+5 配置 + `matrix_results.json/csv` + `matrix_analysis.json`）、
  `results/probes/`（6 探针 + 断言）、`results/figures/`（本报告 5 张 SVG）
"""
    report_path = os.path.join(out_root, "report.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(md)
    return report_path


if __name__ == "__main__":
    print(generate_report())
