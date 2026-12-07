"""transport_lab —— 本机可控输送节奏的传输实验台。

模块组成:
  config     实验参数与场景预设
  budget     在途台账 + 固定点令牌桶(确认处理与发包预算的统一闸门)
  cc         速率估计器与拥塞控制 / 停顿恢复策略
  receiver   接收方累积确认与合并(ACK 压缩)
  engine     确定性离散事件仿真引擎(链路 / 路由器缓冲 / 丢包 / 恢复)
  metrics    指标与不变量校验
  trace      可重放逐包记录(JSONL)读写
  replay     记录回放与重新仿真校验
  experiments 场景与策略矩阵
  report     Markdown 报告 + SVG 图表
  cli        命令行入口: python -m transport_lab ...
"""

__version__ = "1.0.0"
