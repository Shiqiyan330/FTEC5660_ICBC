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

## 原生 PDF 披露值核验

`CaseManifest.value_refs` 可登记人工确认的 PDF 货币单元格。每条引用包含案件、原件文件名及 SHA-256、物理页、证据 ID、未旋转页坐标、原始金额，以及同页行名、期间、单位和报表口径的文字与坐标。审阅者确认主体、科目、期间、`as_reported` 版本和 Word 原句后，冻结 manifest。运行时通过 `--approved-pdf-manifest-sha256` 传入审阅通过的 `CaseManifest.fingerprint()`。

每条原子声明使用一个 `value_id` 及其对应 `evidence_id`。工具从已授权的原始 PDF 字节重读金额和表头，用 `Decimal` 按币种和倍率归一后以零容差比较。坐标越界、符号歧义、期间错列、跨页表头、扫图和未批准的范围进入人工复核。已批准的单元格可直接核验，检索评测继续使用补入前的候选。公式依赖和派生指标沿用 Excel 工具。

运行原子核验时可用 `--review-handoff-output .local/review-handoff.json` 生成本地交接队列。文件记录预测与原件指纹。每条 `Abstain` 包含声明锚点、原因和下一项核查，并分别列出支持查询与反证查询中排名靠前的三处候选。候选展示经案件策略处理的片段和原件位置。队列与裁决引文分开，保存在案件的本地审阅目录。该参数要求新的输出文件。

采用 [FinQA §5–6](https://aclanthology.org/2021.emnlp-main.300.pdf) 分开取证和程序执行的做法，审阅者选定原件单元格，执行器重读与比较，记录原始金额、倍率、差异和轨迹 ID。按照 [PyMuPDF 原生文字与页坐标说明](https://pymupdf.readthedocs.io/en/latest/page.html#Page.get_text)，以未旋转页坐标匹配完整词框，避开紧裁剪时的字符边界误差。

## v2 置信校准验收

v2 的校准器根据证据数量、是否含工具轨迹、反证检索和重算复验信号估计现有明确裁决的正确概率。校准器只能把已经通过证据硬门槛的 `Verified` 或 `Contradicted` 转为 `Abstain`。`Abstain` 保持交给人工。当前仓库没有通过独立盲测的校准工件。

1. 按发行人预先冻结 `development`、`calibration`、`blind` 三组材料。使用同一核验配置输出完整 v2 JSON。预测必须具有相同 `pipeline_fingerprint`，且未启用校准器。
2. 在查看盲测结果前冻结配置 JSON 和 SHA-256。配置需要填写 `pipeline_fingerprint` 和 `threshold`，其余门槛可保留默认值。标注文件顶层为 `{"source":"independent_human_review","labels":[...]}`。每条记录包含 `issuer_id`、`report_id`、`report_sha256`、`atomic_claim_id`、`split`、`ratings`。两名独立审阅者各提供 `reviewer_id`、`decision`（三种状态之一）和 `serious_if_wrong`。分歧以第三位审阅者填写相同结构的 `adjudication` 仲裁。ID 使用数据集内统一标识。标注者查阅原件，盲测时隐藏系统输出。标注文件不上模型接口。
3. 用冻结配置及标注运行评估。每份报告传一个 `--run` 参数。

   ```powershell
   python scripts/evaluate_atomic_calibration.py --config .local/calibration-config.json `
     --config-sha256 CONFIG_SHA256 --gold .local/calibration-gold.json `
     --run .local/report-1.json --run .local/report-2.json --output .local/calibration-assessment.json
   ```

4. 只有盲测已保留声明达到门槛、明确裁决保留率至少 80%、Brier 优于使用校准样本平均正确率的对照、同保留量严重错误不增、发行人严重错误风险单侧 95% 上限不超过 1% 时，评估才将工件标记为可放行。严重事件以同一发行人有任一严重错误计。工件记录输入 SHA-256、风险与覆盖率、可靠性图分箱和 ECE。发布者独立核验后固定工件 SHA-256。用于测试的合成标注不作为发布证明。
5. 通过后，在同一文本离线配置下附加工件及发布者提供的完整 SHA-256。校准器默认关闭，视觉模型或付费 API 模式无法启用。软件、依赖版本或影响裁决的参数变更后，重新核验工件。校准只改变裁决及原因码，原证据和工具轨迹仍可供审阅。

   ```powershell
   python scripts/run_atomic_verification.py .local/case.json --source-root data `
     --output .local/atomic-reviewed.json --calibration-artifact .local/calibration-assessment.json `
     --calibration-sha256 APPROVED_ARTIFACT_SHA256
   ```

方法参考 [概率校准的独立数据要求](https://scikit-learn.org/stable/modules/calibration.html)、[风险与覆盖率的选择性分类](https://arxiv.org/abs/1705.08500)。

## 反思配对评估

付费运行的 `metrics.usage.budget_denials` 记录因预算或调用次数上限被拦截的模型请求数。出现拦截时，原子核验 CLI 仍保存已生成的裁决和检索产物，两份产物均标记 `complete: false`。核验阶段预算不足的退出码为 `3`，有抽取错误时优先返回 `2`。反思评估要求完成的运行，旧产物中出现 `model_budget_exhausted` 也会被拒收。

从同一次完整、启用反思且未启用校准的 v2 运行提取首轮与反思后裁决。首轮裁决仅用于离线评估。每条触发声明记录三态裁决、首轮定位证据及计算日志计数、触发原因、复验证据 ID、通道降级和两段耗时。高重要性声明的反证检索可以送审首轮未采用的旧候选。启用的检索通道故障、高重要性复核关闭或正文反证需要模型而模型不可用时，转人工。仅含表格的离线复算记录工具回放状态，语义异议需另验。前瞻意见或口径尚未映射的声明直接转人工，并在统计中记录为复核豁免。

沿用校准金标的双审和仲裁格式，冻结 `blind` 金标文件及其 SHA-256。每个 `--run` 指向一个完整报告结果，核验配置与金标声明集合须一致。把金标、原始运行和评估结果保存在本地工作目录。

```powershell
python scripts/evaluate_atomic_reflection.py --gold .local/reflection-gold.json `
  --gold-sha256 FROZEN_GOLD_SHA256 --run .local/report-1.json `
  --run .local/report-2.json --output .local/reflection-assessment.json
```

评估固定同一个触发集合，汇总首轮和最终裁决的覆盖率、错误 `Verified`、实证位置与重算日志覆盖、净纠错率和高重要性改坏数，并另报高重要性复核状态的分母。转为 `Abstain` 只有在人工金标为 `Abstain` 时计为纠错。其他转人工另计。反思耗时报告触发样本的 p95，范围从启动反证检索到产生最终裁决。两段耗时都按单条声明计量。结果仅含配置指纹、金标文件指纹和汇总指标。

## Todo

- [x] 为三阶段提供输出结构、校验返回 ID，并对格式错误重试。
- [x] 将复核后的问题状态写入最终结果，分别评估 question 和 claim 匹配率。
- [x] 在调用数值工具前校验报告锚点中明确写出的数值、比较符、币种、单位和倍率。无法唯一对应时交人工。
- [x] 支持已批准的原生 PDF 直接货币披露，静态阅读器显示可回放的表值、倍率及页坐标。
- [ ] 验证更多发行人的版式和币种、跨页表头及 PDF 派生指标。
- [ ] 扩大人工标注样本，增加明确反驳和同口径证据冲突案例。
