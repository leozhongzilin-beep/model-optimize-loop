# 写作 Agent 项目 Profile

项目 profile 用来把“某个成员的方法目录长什么样”与通用 bridge 解耦。新增方法时，通常不需要把源码中的 `LPD-ILT` 文件名全局替换；复制一个 YAML，并修改其中的路径和运行模块即可。

## 哪些文件保持通用

以下是跨项目交换协议，建议不要带方法名：

- `EXPERIMENT_REQUESTS.jsonl`：写作 Agent 提出的实验请求；
- `EXPERIMENT_RESPONSES.jsonl`：自优化 loop 返回的结构化结果；
- `evidence_bundle.json`：写作前自检和写作上下文；
- `WRITING_STATE.json`：暂停、恢复和待完成请求状态。

`pw_lpd_ilt/`、LPD 专用 search space、历史结果扫描器等可以保留，它们是 LPD-ILT 的具体适配内容，不是通用协议文件。

## Profile 字段

```yaml
schema_version: "1.0"
project_id: "member-method"
goal_id: "GOAL-MEMBER-METHOD"
adapter: "config_seed_sweep"
workspace_root: null

runner:
  module: "member_method.run_experiment"

experiment:
  search_space: "member_method/configs/search_space.json"
  fixed_protocol: "member_method/configs/fixed_protocol.json"

results:
  root: "runs/agent_experiments"
  result_file: "result.json"
  config_file: "generated_config.json"

bundle:
  exporter: "registry"
```

- `workspace_root` 可以留空，由每位成员通过 `--workspace-root` 传入自己的绝对路径。
- `runner.module` 是在该工作目录下执行的 Python 模块，即 `python -m <module>`。
- profile 中的实验和结果路径必须位于工作目录内，bridge 会在提交前检查，避免写错到其他项目。
- `bundle.exporter: registry` 是通用模式；`lithobench_results` 只用于兼容已有 LPD/LithoBench 历史结果。

## 当前自动运行契约

通用 runner 需要接受：

```text
python -m <runner.module> --spec <spec.json> --search-space <search.json> --protocol <protocol.json>
```

search space 需要提供 `search_parameters[].config_path`。每个完成的运行目录需要包含 profile 声明的 config/result 文件，其中：

- config 中用 `train.seed` 标识随机种子；
- result 中至少包含 `status: completed`、`experiment_id` 和 `objective.normalized_score`；
- 若要让写作 Agent 报告 L2/PVBand/EPE，result 还需提供 `official_evaluation.mean.l2/pvb/epe`。

这套约束保证 bridge 能做配置签名、复用已有种子、只补缺失实验，并把可追溯指标写回 registry。

## 使用方式

在写作 Agent 仓库执行：

```powershell
python -m write_agent.cli `
  --narrative "NARRATIVE_REPORT.md" `
  --experiment-bundle "D:\path\to\evidence_bundle.json" `
  --auto-experiments `
  --loop-root "D:\path\to\model-optimize-loop" `
  --project-profile "D:\path\to\model-optimize-loop\projects\member_method.yaml" `
  --workspace-root "D:\path\to\member-method" `
  --experiment-python "D:\path\to\env\python.exe"
```

旧的 LPD-ILT 命令仍兼容：不传 `--project-profile`，并使用 `--lithobench-root` 或 `--workspace-root`，bridge 会加载历史默认配置。
