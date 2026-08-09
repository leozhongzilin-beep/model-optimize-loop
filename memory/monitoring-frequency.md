---
name: monitoring-frequency
description: 训练时每2分钟检查一次GPU和训练状态
metadata:
  type: user
---

训练启动后必须每 2 分钟主动轮询一次：
1. `nvidia-smi` 检查 GPU 利用率和显存
2. `tail -1` 检查训练日志最新一行
3. 若训练完成立即评测、注册、启动下一轮

**Why:** 训练完成后 GPU 空闲浪费算力。Wakeup 机制被打断时必须有 Cron 兜底。不能依赖估计时间来唤醒——那样浪费数十分钟。
**How to apply:** CronCreate `*/2 * * * *` 自动检查，不要依赖 ScheduleWakeup 预估。
Related: [[optimization-priority-order]]
