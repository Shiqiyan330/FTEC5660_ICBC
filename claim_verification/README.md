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

内部每个问题默认检索 20 条候选，调用方可以通过 `top_k` 调整；证据筛选保留 5–10 条，`top5` 只在中间结果中用于展示。独立复核只接收筛选后的证据、代码检查和判断摘要，不再把全部候选证据放入提示词。DeepSeek 不支持 JSON Schema structured output 时，运行器使用普通 JSON 指令并用 Pydantic 校验；供应商调用失败会降级到确定性判断，并在 `review.llm_errors` 中留下错误。

离线回归可使用：

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/run_verification_pipeline.py `
  data/results/reviewed_query_manifest.json `
  --output data/results/verification_pipeline_fallback.json --no-llm
```

默认 result 只保留最终判断、筛选证据和复核信息，避免重复嵌套。需要排查单条结果时，加上 `--trace`，完整的检索候选、筛选、代码检查和原始判断会写入顶层 `trace` 字段。
