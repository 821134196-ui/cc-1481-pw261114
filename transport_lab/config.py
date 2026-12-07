"""实验配置: 所有节奏 / 拓扑 / 确认 / 恢复参数集中在这里。

时间单位统一为微秒(us, 整数), 速率单位为字节/秒(Bps), 令牌桶使用
固定点整数(scale=TOKEN_SCALE)以保证两次运行逐字节一致(确定性可重放)。
"""
from __future__ import annotations

import dataclasses
import json
from typing import Any

TOKEN_SCALE = 1_000_000  # 令牌余额 = 字节 * TOKEN_SCALE


@dataclasses.dataclass(frozen=True)
class Config:
    # ---- 标识 / 确定性 ----
    name: str = "experiment"
    seed: int = 26111481

    # ---- 路径与链路 ----
    link_rate_bps: int = 1_000_000        # 瓶颈链路服务速率 (1 MB/s ≈ 8 Mbps)
    prop_delay_us: int = 20_000           # 发送方 -> 接收方 单向传播延迟
    ack_prop_delay_us: int = 20_000       # ACK 回程传播延迟
    ack_rate_bps: int = 1_000_000         # ACK 链路序列化速率
    mss_bytes: int = 1000                 # 数据分组线上大小(字节)
    ack_size_bytes: int = 64               # ACK 分组大小

    # ---- 路由器缓冲(变小实验的旋钮) ----
    buffer_packets: int = 64               # drop-tail 缓冲(按包计)
    buffer_bytes: int = 0                  # 0 => buffer_packets * mss

    # ---- 令牌预算 / 输送节奏 ----
    pacing_ratio: float = 1.0             # 令牌补充速率 = link_rate * ratio
    token_cap_packets: int = 4             # 令牌桶容量(突发额度, 包数)
    # clock_gated: 令牌只按虚拟时钟补充; ACK 处理只释放窗口, 发送仍过令牌闸
    # ack_granted: ACK 批处理按新确认字节直接发放令牌(对照臂: 确认压缩直接驱动发包)
    budget_binding: str = "clock_gated"
    ack_grant_factor: float = 1.0          # ack_granted 模式下 授予令牌 = acked_bytes * factor
    ack_grant_cap_packets: int = 64        # ack_granted 模式桶容量(允许压缩批量释放)

    # ---- 接收方确认合并 ----
    # immediate: 每包必 ACK; count: 每 ack_every 包; time: 每 ack_delay_us;
    # combined: 两者先到先得(标准延迟 ACK + 累计确认)
    ack_mode: str = "combined"
    ack_every: int = 2
    ack_delay_us: int = 2_000

    # ---- 拥塞控制 ----
    init_cwnd_packets: int = 4             # 初始拥塞窗口
    init_ssthresh_packets: int = 64
    cc_aimd_decrease: float = 0.5          # 丢包后 cwnd *= 该系数

    # ---- 应用负载(阶段化: (时刻us, 生成包数)) ----
    # pause_us>0 时使用两阶段: t=0 给 app_first_pkts, t=pause_us 给 app_second_pkts
    app_first_pkts: int = 80
    pause_us: int = 0
    app_second_pkts: int = 120
    total_packets: int = 200               # pause_us==0 时单阶段总量

    # ---- 停顿恢复策略 ----
    # restart : 恢复时重新慢启动(cwnd 回到 init, 速率估计重置)
    # retain  : 恢复时保留部分历史额度 cwnd = max(init, old_cwnd * keep * freshness)
    resume_policy: str = "restart"
    retain_fraction: float = 0.5            # 保留比例
    stale_horizon_us: int = 600_000        # 速率估计有效期(约 15 个基础 RTT)
    stale_tau_us: int = 2_000_000          # 超过有效期后的指数衰减时间常数

    # ---- 丢包恢复 ----
    rto_init_us: int = 150_000
    rto_min_us: int = 50_000
    rto_max_us: int = 1_000_000
    watchdog_us: int = 20_000          # RTO 看门狗扫描周期
    fast_rexmit_dups: int = 3

    # ---- 仿真控制 ----
    sample_interval_us: int = 5_000
    duration_limit_us: int = 30_000_000
    tick_us: int = 200                      # 兜底节拍(安全网)

    def buffer_capacity_bytes(self) -> int:
        return self.buffer_bytes or self.buffer_packets * self.mss_bytes

    def pacing_rate_bps(self) -> int:
        return max(1, int(self.link_rate_bps * self.pacing_ratio))

    def token_capacity_bytes(self) -> int:
        if self.budget_binding == "ack_granted":
            return self.ack_grant_cap_packets * self.mss_bytes
        return self.token_cap_packets * self.mss_bytes

    def phases(self) -> list[tuple[int, int]]:
        if self.pause_us and self.app_second_pkts > 0:
            return [(0, self.app_first_pkts), (int(self.pause_us), self.app_second_pkts)]
        return [(0, self.total_packets)]

    def total_data_packets(self) -> int:
        return sum(c for _, c in self.phases())

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Config":
        fields = {f.name for f in dataclasses.fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in fields})

    def to_json(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, path: str) -> "Config":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def with_overrides(self, **overrides: Any) -> "Config":
        d = self.to_dict()
        d.update(overrides)
        return Config.from_dict(d)


# ---------------------------------------------------------------------------
# 场景预设: 三个专项验证 + 策略对比矩阵
# ---------------------------------------------------------------------------

def ack_compression_config(ack_mode: str, ack_every: int = 4,
                           binding: str = "clock_gated",
                           ack_delay_us: int = 1_500) -> Config:
    """确认压缩专项: 连续负载, 无停顿, 固定大缓冲(排除缓冲因素)。

    clock_gated 臂使用小桶容量(2 包)做严格节拍; ack_granted 对照臂中
    ACK 批直接资助令牌(桶容量 64 包), 用于暴露压缩驱动的突发排队。
    """
    return Config(
        name=f"ackcmp-{ack_mode}-e{ack_every}-d{ack_delay_us}-{binding}",
        ack_mode=ack_mode,
        ack_every=ack_every,
        ack_delay_us=ack_delay_us,
        budget_binding=binding,
        token_cap_packets=2,
        buffer_packets=64,
        total_packets=300,
        resume_policy="restart",
    )


def pause_config(pause_us: int, policy: str, retain_fraction: float = 0.5,
                 buffer_packets: int = 16, binding: str = "clock_gated",
                 token_cap_packets: int = 16,
                 first_pkts: int = 60, second_pkts: int = 140) -> Config:
    """应用停顿专项: 先送 first_pkts 建立速率/cwnd 并排空, 空闲 pause_us
    后再送 second_pkts。token_cap=16 表示停顿期间令牌桶可蓄满 16 包突发
    额度, 恢复瞬间能放出的突发 = min(桶容量, 恢复后 cwnd)。"""
    return Config(
        name=f"pause-{policy}-k{retain_fraction:g}-p{pause_us//1000}ms-b{buffer_packets}",
        pause_us=pause_us,
        app_first_pkts=first_pkts,
        app_second_pkts=second_pkts,
        resume_policy=policy,
        retain_fraction=retain_fraction,
        buffer_packets=buffer_packets,
        token_cap_packets=token_cap_packets,
        ack_mode="combined",
        ack_every=4,
        ack_delay_us=2_000,
        budget_binding=binding,
    )


def buffer_shrink_config(buffer_packets: int, policy: str = "retain",
                         pause_us: int = 1_500_000,
                         retain_fraction: float = 0.75) -> Config:
    """缓冲变小专项: 长停顿 + 高保留额度, 逐级缩小路由器缓冲。"""
    return pause_config(
        pause_us=pause_us,
        policy=policy,
        retain_fraction=retain_fraction,
        buffer_packets=buffer_packets,
        token_cap_packets=16,
    ).with_overrides(name=f"bufshrink-b{buffer_packets}-{policy}")


def buffer_sweep_configs() -> list[Config]:
    """缓冲扫描: 同一激进恢复下缓冲 64 -> 32 -> 16 -> 8 -> 4。"""
    return [buffer_shrink_config(b) for b in (64, 32, 16, 8, 4)]


def policy_matrix() -> list[Config]:
    """回答核心问题的完整矩阵: 恢复策略 x 停顿时长 x 缓冲 x 保留比例。

    缓冲取 64/32/16(均不小于恢复突发额度 16), 保证恢复时刻相位干净;
    更小缓冲的压力情形由 :func:`buffer_sweep_configs` 单独覆盖。
    """
    cfgs: list[Config] = []
    pauses = [0, 500_000, 1_500_000]      # 无停顿基线 / 估计仍新鲜 / 长时间空闲
    buffers = [64, 32, 16]                  # 大 / 中 / 中偏小缓冲
    keeps = [0.25, 0.5, 0.75]
    # restart 与停顿/缓冲组合(保留比例对它无意义, 只取一次)
    for pause in pauses:
        for buf in buffers:
            cfgs.append(pause_config(pause, "restart", buffer_packets=buf))
    # retain 全因子
    for pause in pauses:
        for buf in buffers:
            for k in keeps:
                cfgs.append(pause_config(pause, "retain", retain_fraction=k,
                                         buffer_packets=buf))
    return cfgs


def regime_probe_configs() -> list[Config]:
    """恢复瞬间排队条件的受控探针阶梯(6 个)。

    与矩阵的区别: 第一阶段只发 16 包(慢启动窗口最多到 ~20), 使小缓冲
    (4/8) 在"建立历史"阶段也不丢包; 于是恢复时刻的突发完全由
    ``min(令牌桶蓄额 16, 恢复后 cwnd)`` 决定, 可以干净地观察
    restart vs retain / keep 比例 / 停顿时长 / 缓冲大小 如何在恢复
    同一时刻造成队列填满或即时丢包。
    """
    probes: list[Config] = []
    # 长空闲(估计衰减 freshness≈0.638) + 全额保留 + b8: 恢复突发 12 > 缓冲 8
    probes.append(pause_config(
        1_500_000, "retain", retain_fraction=1.0, buffer_packets=8,
        token_cap_packets=16, first_pkts=16, second_pkts=64,
    ).with_overrides(name="probe-overflow-retain-k100-p1500-b8"))
    # 同条件 restart: cwnd 回到 4, 突发 4, 不应溢出
    probes.append(pause_config(
        1_500_000, "restart", buffer_packets=8,
        token_cap_packets=16, first_pkts=16, second_pkts=64,
    ).with_overrides(name="probe-overflow-restart-p1500-b8"))
    # 长空闲 + 半额保留: 恢复 cwnd≈6, 突发 6 < b8, 不溢出
    probes.append(pause_config(
        1_500_000, "retain", retain_fraction=0.5, buffer_packets=8,
        token_cap_packets=16, first_pkts=16, second_pkts=64,
    ).with_overrides(name="probe-overflow-retain-k50-p1500-b8"))
    # 长空闲 + 全额保留 + b4: 恢复突发 ~7 远超缓冲 4, 恢复瞬间应出现成批丢包
    # (第一阶段只用 8 包, 保证 b4 下历史阶段自身不丢包)
    probes.append(pause_config(
        1_500_000, "retain", retain_fraction=1.0, buffer_packets=4,
        token_cap_packets=16, first_pkts=8, second_pkts=64,
    ).with_overrides(name="probe-overflow-retain-k100-p1500-b4"))
    # 短空闲(估计新鲜 freshness=1) + 全额保留 + b8: cwnd≈20 -> 突发被桶
    # 截到 16, 与 stale 无关的纯额度冲击
    probes.append(pause_config(
        500_000, "retain", retain_fraction=1.0, buffer_packets=8,
        token_cap_packets=16, first_pkts=16, second_pkts=64,
    ).with_overrides(name="probe-overflow-retain-k100-p500-b8"))
    # 同长空闲全额保留但 b16: 突发 12 <= 16, 只排队不丢包(对照)
    probes.append(pause_config(
        1_500_000, "retain", retain_fraction=1.0, buffer_packets=16,
        token_cap_packets=16, first_pkts=16, second_pkts=64,
    ).with_overrides(name="probe-overflow-retain-k100-p1500-b16"))
    return probes


def verification_scenarios() -> list[Config]:
    """三个专项验证场景的标准运行集合(12 个)。"""
    return [
        # 1) 确认压缩: 逐包 ACK / 按 4 包合并 / 纯定时合并 / 组合, 外加 ACK 直接资助令牌对照
        ack_compression_config("immediate", ack_every=1),
        ack_compression_config("count", ack_every=4),
        ack_compression_config("time", ack_every=4, ack_delay_us=1_500),
        ack_compression_config("combined", ack_every=4, ack_delay_us=1_500),
        ack_compression_config("combined", ack_every=4,
                               ack_delay_us=1_500, binding="ack_granted"),
        # 2) 应用停顿: 短停顿(估计新鲜)与长停顿(估计失效) x 两种恢复策略
        pause_config(500_000, "restart", buffer_packets=16),
        pause_config(500_000, "retain", retain_fraction=0.5, buffer_packets=16),
        pause_config(1_500_000, "restart", buffer_packets=16),
        pause_config(1_500_000, "retain", retain_fraction=0.75, buffer_packets=16),
        # 3) 缓冲变小: 同一激进恢复下缓冲 64 -> 16 -> 8
        buffer_shrink_config(64),
        buffer_shrink_config(16),
        buffer_shrink_config(8),
    ]
