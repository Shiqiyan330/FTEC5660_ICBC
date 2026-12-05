# 全量流程真实结果

本目录保留当前完整流程的真实输入和结果：第二步生成 query，人工 review 后进入第四步检索、证据筛选、判断和独立复核，最后导出第五步网页数据。使用的材料为 `data/Simulation3031_Credit_Assessment.docx`、`data/03031.pdf` 和 `data/0303_financials.xlsx`。

## 保留文件

| 文件 | 用途 |
| --- | --- |
| `query_manifest_raw_run.json` | 第二步真实模型输出，56 个片段、65 个 query |
| `reviewed_query_manifest.json` | review 后的完整输入，46 条声明、55 个问题 |
| `retrieval_reviewed_final.json` | 对应 55 个问题的完整检索候选，供第四步复用 |
| `verification_pipeline_llm_20261018.json` | DeepSeek 完成筛选、判断和独立复核后的完整结果，46 条声明、55 个问题，`complete: true` |
| `ground_truth_draft.json` | 55 个问题的人工 ground truth 草案，供评估使用 |
| `ground_truth_descriptive_stats.json` | ground truth 的描述统计 |
| `ground_truth_eval_llm_20261018.json` | 全量最终结果与 ground truth 的逐项对比 |
| `status_report_20261018.md` | 匹配率、错误原因和不匹配项说明 |
| `verification_translations.en.json` | 最终结果中 127 条中文解释的英文译文 |
| `verification_web.json` | 第五步英文网页数据：26 段正文、5 张表格、46 条声明、55 个问题、92 条去重证据 |

## 运行范围与结果

最终结果保留 44 条已成功的真实调用，并补跑此前连接失败的 2 条；所有声明均有结果，最终模型错误为 0。它覆盖完整样本，但不是从第二步开始单次连续重跑的产物。第四步复用了检索候选，每个问题读取前 20 条，重新调用 DeepSeek 完成筛选、判断和独立复核。

问题状态匹配率为 46/55（83.64%）；声明聚合状态匹配率为 36/46（78.26%）。ground truth 仍为待人工确认的草案。评估口径见 `status_report_20261018.md`。

`run_provenance` 中保留原始运行及局部补跑的文件名，用于记录结果来源。这些历史中间文件已从当前工作区清理，可在 Git 历史提交 `0effaea` 中查阅。

## 目录维护

- 只保留当前完整流程所需的真实输入、最终结果、评估和网页数据。
- smoke、局部补跑、规则回退、失败版本、重复检索、模型或索引缓存、验收截图和逐次运行日志放在仓库根目录的 `.local/`。
- 本地测试代码和测试输出放在根目录 `tests/` 或 `test/`；两者由 `.gitignore` 排除。
- 原 PDF 标注模板继续使用 `report-generator/public/report_queries-fe.json`。
