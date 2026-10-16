# 第四步 LLM 核验 Pipeline

`claim_verification` 将第二步生成的 `claim`、`review_questions` 和原始证据串成可审计的核验流程：

```text
问题级支持/反驳/缺口检索 -> 证据筛选 -> 数值/期间/主体检查 -> status 判断 -> 独立复核
```

## 运行

在项目根目录执行：

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/run_verification_pipeline.py `
  data/results/reviewed_query_manifest.json `
  --output data/results/verification_pipeline_llm.json
```

内部每个问题默认检索 20 条候选，调用方可以通过 `top_k` 调整；证据筛选通常保留 5–10 条。相关证据不足时可少选或留空，程序不再自动补入模型未选择的证据。`top5` 只在中间结果中用于展示。

筛选、判断和独立复核都接收各自的 JSON Schema。运行器启用 DeepSeek JSON Output，Pydantic 校验字段；代码校验返回的证据 ID、问题 ID 和问题覆盖范围。格式或引用校验失败时，携带错误说明重试一次。重试仍失败时执行回退，并在 `review.llm_errors` 中记录最终错误。筛选输出必须显式包含 `selected_evidence_ids` 和 `decisions`，避免把复制输入等错误输出当作成功。

判断和复核均逐一填写 `question_results`。独立复核接收问题原文、筛选后的证据、代码检查和原始判断，返回最终 claim 状态和最终问题状态。输出顶层 `question_results` 使用复核结果；正常缺证据使用 `insufficient_evidence`，调用异常或无法解决的判断问题使用 `needs_review`。复核失败时，对应问题也标记 `needs_review`。原始判断可通过 `--trace` 保留。

运行器每完成一个 claim 保存一次输出，`complete` 表示全部 claim 是否完成。`--workers 3` 可同时处理 3 个独立 claim，默认值为 1。输出顺序与 manifest 相同；并发只改变执行顺序。

离线回归可使用：

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/run_verification_pipeline.py `
  data/results/reviewed_query_manifest.json `
  --output data/results/verification_pipeline_fallback.json --no-llm
```

默认 result 只保留最终判断、筛选证据和复核信息，避免重复嵌套。需要排查单条结果时，加上 `--trace`，完整的检索候选、筛选、代码检查和原始判断会写入顶层 `trace` 字段。

## Ground truth 评估

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/evaluate_ground_truth.py `
  data/results/ground_truth_draft.json data/results/verification_pipeline_llm.json `
  --output data/results/ground_truth_eval_llm.json
```

`query_status_accuracy` 按 `query_id` 对比最终 `question_results`。缺少或重复的问题计为未匹配。`part_status_accuracy_proxy` 沿用 claim 聚合口径：同一 claim 的标签不一致时，预期状态设为 `needs_review`。这两个指标分别报告。`evidence_coverage` 计算预期证据 ID 的覆盖情况。

## Todo

- [x] 为三阶段提供输出结构、校验返回 ID，并对格式错误重试。
- [x] 将复核后的问题状态写入最终结果，分别评估 question 和 claim 匹配率。
- [ ] 扩大人工标注样本，增加明确反驳和同口径证据冲突案例。
