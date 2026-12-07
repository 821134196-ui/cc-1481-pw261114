# transport_lab — 本机输送节奏控制实验

一套**纯 Python 标准库、确定性离散事件仿真（DES）**的传输实验：发送方维护逐包
在途台账，接收方支持多种 ACK 合并；应用"突发 → 空闲 → 恢复"后旧速率估计可能
失效；**ACK 处理与真正发包的令牌预算绑定在同一个发送闸门**；所有运行保存可重放的
逐包记录（JSONL + 配置 + 事件流 + 哈希清单），并通过三个专项验证与一个策略矩阵
回答核心问题：

> **重新慢启动（restart）与保留部分历史额度（retain），分别在什么条件下会造成排队？**

完整中文报告（含 5 张 SVG 图表、全部数据表与机理推导）见
[`results/report.md`](results/report.md)（由 `python3 -m transport_lab report`
从落盘结果自动生成）。

## 一句话结论

排队不由"用哪种恢复策略"单独决定，而由**恢复瞬间放出的突发 `B0` 与缓冲/令牌桶
容量的相对关系、以及之后慢启动爬坡的二次突发**决定：

- 停顿短（估计仍新鲜）且 `buffer ≥ B0`（本参数域 b≥16、令牌桶 16 包）时，
  **retain 更快**：完成 0.691s vs restart 0.793s，cwnd 恢复 75ms vs 205ms，
  零丢包；代价是队列在恢复**同一时刻**就冲到缓冲的 94%（排队前移）。
- 长停顿导致估计 stale 时，retain 的新鲜度衰减 `exp(-(pause-600ms)/2s)`
  把额度从 64 压到 10.2/20.4/30.6；强衰减（k≤0.25）温和，高 keep 仍被 16 包
  桶截顶，优势收窄到 52–99ms。
- **缓冲小于恢复突发时结论反转**：6 个相位干净的探针（恢复前零丢包）显示，
  全额 retain 在 b8 下 `B0=12` → 瞬时填满 8 包缓冲 → 15 丢包/4.50s；b4 下
  19 丢包/6.14s；短停顿新鲜估计下 `B0=16` 撞 b8 仍有 17 丢包（stale 不是
  必要条件）。同条件 restart 的瞬时突发只有 `B0=4`、瞬时队列 3，即时不冲击，
  损失全部来自 SS 爬坡（8 丢包/2.91s），总代价低于激进 retain。
- 更上游的对照：ACK 合并本身无害（count-e4 把 300 个 ACK 压到 75）；但把
  ACK 批直接换成令牌（`ack_granted` 绑定）会让相同的 150 个 ACK 产生
  **qPeak 33、p95 排队 25ms** 的同步突发，而时钟令牌闸下 qPeak 恒为 2、
  p95=1ms。

## 快速开始

要求 Python 3.11（仅标准库；开发环境为 3.11.2）。在仓库根目录 `/workspace`：

```bash
bash scripts/run_all.sh
```

该脚本依次执行：43 个单元测试 → `verify`（12 场景 / 17 断言）→ `matrix`
（36 策略格 + 5 缓冲扫描 + 6 探针 / 9 断言）→ 生成报告与 5 张 SVG →
两个记录目录的 `replay --resim` 哈希比对 → SVG 良构校验。全流程约 1–3 分钟，
无网络依赖。

分步使用 CLI：

```bash
python3 -m unittest discover -s tests -t .          # 43 个测试
python3 -m transport_lab list                        # 列出全部预设
python3 -m transport_lab verify                      # 三专项验证 + 断言门
python3 -m transport_lab matrix                      # 矩阵/扫描/探针 + 断言门
python3 -m transport_lab report                      # 生成 results/report.md + figures/
python3 -m transport_lab all                         # verify + matrix + report

# 单个自定义实验（--set 覆盖任意 Config 字段，值为 JSON 字面量，可重复）
python3 -m transport_lab run --scenario pause-retain \
    --set retain_fraction=0.25 --set pause_us=900000 \
    --out results/runs/my-experiment

# 记录校验 / 重仿真 / 时间线
python3 -m transport_lab replay results/verification/ackcmp-count-e4-d1500-clock_gated \
    --resim --timeline --limit 80
```

退出码：`run`/`verify`/`matrix`/`replay` 在断言或校验失败时返回非 0
（verify 失败为 1，run 不变量失败为 2），可直接用于 CI。

## 目录结构

```
transport_lab/
  config.py    # Config 全部旋钮 + 预设: verification_scenarios(12) /
               # policy_matrix(36) / buffer_sweep_configs(5) / regime_probe_configs(6)
  budget.py    # InFlightLedger(逐包在途台账, 累计 ACK 结算, 重传不重复计)
               # + TokenBucket(整数定点 TOKEN_SCALE=1e6, 时钟补充/grant/钳顶/等待)
               # + SendBudget(窗口条件 cwnd + 令牌双闸门; clock_gated / ack_granted)
  receiver.py  # 接收方: 累计 ACK + immediate/count/time/combined 四模式,
               # 乱序前缀推进, 定时器代际(generation)失效
  cc.py        # 字节计数慢启动/AIMD/丢包减半; RateEstimator(500ms 滑窗+EWMA,
               # age/stale/reset); 恢复钩子 restart(重置 cwnd=init 与估计器)
               # 与 retain(cwnd=max(init, old*k*freshness), freshness 指数衰减)
  engine.py    # 最小堆 DES(整数微秒, tie_counter); 单瓶颈 1MB/s + 20ms 传播;
               # drop-tail(包/字节双限); 3 dup ACK 快重传 + 20ms RTO 看门狗
               # (SRTT/RTTVAR/Karn/钳位/退避); 应用突发-空闲-恢复相位
  metrics.py   # 吞吐/时延/队列/ACK 压缩/恢复归因四窗口(0-5ms, 5-250ms, ...)
               # + 7 项不变量检查
  trace.py     # JSONL 事件流与逐包生命周期记录 + 规范化 SHA256
  replay.py    # SHA256SUMS 校验 / 规范化哈希 / 生命周期校验 / Config 重仿真比对
  experiments.py # 批量运行、CSV/JSON 汇总、17+9 断言门、矩阵对比与 regime 规则
  report.py    # 读取结果生成 results/report.md 与 5 张手写 SVG(无第三方绘图库)
  cli.py / __main__.py
tests/         # 43 个 unittest(budget / engine / ack 合并 / 停顿恢复 /
               # 缓冲 / replay 篡改检测 / 实验断言门 / 报告生成)
scripts/run_all.sh
results/       # 全部落盘产物(已随本仓库工作区生成; 重新运行会覆盖刷新)
  verification/  12 场景目录 + verification_summary.json + verification_checks.json + .csv
  matrix/       36+5 配置目录 + matrix_results.json/.csv + matrix_analysis.json
  probes/       6 探针目录 + probe_checks.json
  figures/      fig1..fig5 SVG
  report.md     中文总报告
```

## 记录格式与可重放性

每个运行目录包含：

| 文件 | 内容 |
|---|---|
| `config.json` | 完整 Config（所有参数与预设名） |
| `events.jsonl` | 有序事件流，每行一个 `sort_keys` JSON（`PACKET_SEND`/`QUEUE_ENQUEUE`/`LINK_TX_*`/`RX_ARRIVE`/`ACK_SEND`/`ACK_ARRIVE`/`DUP_ACK`/`PACKET_DROP`/`FAST_RETX`/`RTO_FIRE`/`SAMPLE`/`APP_RESUME`/`SIM_COMPLETE` …） |
| `packets.jsonl` | 每个逻辑包一行：状态、每次尝试（首发/快重传/超时重传的时间与类型）、入队/发送/到达/确认时间、排队时延、RTT、丢包原因 |
| `metrics.json` | 全部指标、恢复窗口归因、7 项不变量 |
| `run_meta.json` | `packets_sha256`/`events_sha256`（规范化 JSON 哈希）、计数、版本、Python、墙钟（不参与哈希） |
| `SHA256SUMS` | 各文件 SHA-256 摘要 |

确定性保证：仿真时钟为整数微秒、事件堆用 `(t_us, tie_counter, kind, data)`
全序、**无任何随机数**；同一 Config 重复运行，`packets/events` 的规范化哈希
逐字节一致（测试 `test_engine_basic` 与 `replay --resim` 双重锁定）。
`replay` 还能检出事件时间戳篡改、config 篡改与摘要不一致（`tests/test_replay.py`）。

## 实验矩阵与断言

- **验证套件 12 场景 / 17 断言**（`results/verification/verification_checks.json`）：
  5 个 ACK 压缩对照（immediate=300 ACK、count-e4=75、time/combined≈150、
  ack_granted 对照 qPeak 33 vs 时钟闸 2）；4 个停顿恢复标准场景
  （恢复点 inflight=q=0；restart new_cwnd=4；p500 fresh；p1500 stale 且
  freshness∈[0.55,0.72]、new_cwnd∈[25,35]；retain 恢复更快且零丢包）；
  3 个缓冲缩小场景（b64/16 零丢包、b8 丢包≥5 且重传≥5）。
- **策略矩阵 36 格**：`pause ∈ {0, 500ms, 1500ms}` × `buffer ∈ {64,32,16}`
  × `policy ∈ {restart, retain}`，retain 再扫 `keep ∈ {0.25,0.5,0.75}`
  （restart 3 格 + retain 27 格），输出 18 个 matched 对比单元。
- **缓冲扫描 5 格**：b ∈ {64,32,16,8,4} 的激进恢复预设（k=0.75、P=1.5s、
  桶 16、60+140 包负载）。
- **恢复溢出探针 6 个 / 9 断言**：相位干净（历史仅 8–16 包、恢复前零丢包），
  逐格标定 `B0` 与瞬时队列，直接验证第 1 节的排队条件公式。

修改 `config.py` 中的预设或用 `--set` 扫描新参数域后，重跑 `matrix` 与
`report` 即可刷新全部表格与图。

## 设计边界

单瓶颈单流 drop-tail、固定链路参数、无背景流/ECN/SACK/接收窗口；
`freshness` 指数衰减是显式的可扫描建模假设而非实测 TCP 行为；结论是给定
参数域（1 MB/s、单向传播 20ms、MSS 1000B、BDP≈40 包、令牌桶 16、
stale horizon 600ms、tau 2s）下的**机制性结论**，阈值可随参数移动，
但"排队由恢复突发 `B0=min(桶蓄额, 新cwnd, 剩余应用包)` 与缓冲/爬坡的
相对大小决定"这一因果链由确定性数据与断言钉死。

## 环境

- Python 3.11（仅标准库；`python3 -m transport_lab` 在仓库根运行）
- 无第三方依赖、无网络、无渲染器依赖（SVG 为手工生成的 XML，可用任意浏览器打开）
- 可选：`node` 仅在开发期用于调色板校验，运行流水线不需要
