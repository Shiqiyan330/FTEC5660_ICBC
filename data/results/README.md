# 信贷报告搜索结果说明

## 输入材料

- 待追溯报告：`data/Simulation3031_Credit_Assessment.docx`
- 原始材料：`data/03031.pdf`、`data/0303_financials.xlsx`
- 报告段落数：26
- 检索证据数：329

## 结果文件

- `report_queries.json`：从报告中整理出的结构化 query。
- `report_search_evaluation.json`：每条 query 的前 5 条检索结果、来源位置和核验状态。
- `query_manifest_raw_run.json`：本次第二步实时生成的原始 query manifest。
- `reviewed_query_manifest.json`：经过标题过滤和 query 上下文 review 的第四步输入。
- `retrieval_reviewed_final.json`、`retrieval_reviewed_final2.json`：历史全量检索结果；旧运行每条记录最多保留 40 条候选。后续运行由检索 runner 统一限制为最多 20 条候选。

本次运行结果：原始 manifest 为 56 个片段、65 个 query；review 后为 46 个片段、55 个 query。两次运行的 55 个 query 的 Top5 evidence ID 全部一致。9 个已知财务核验样例的目标证据均进入 Top5。

当前结果验证到第四步的检索层。仓库尚未提供可执行的大模型证据筛选、最终判断和独立复核 runner，因此这些文件不包含最终 `status` 准确率。

## 状态解释

当前 `status` 来自结果生成时的严格后处理规则：前 5 条结果中必须出现指定来源文件，并且同一条证据文本必须包含 `expected_terms` 中的全部字符串。

- `supported`：来源和预期字符串均匹配。
- `needs_review`：出现指定来源，但没有匹配全部预期字符串。
- `unsupported`：前 5 条结果中没有指定来源。

该状态用于标记核验任务，不等同于最终证据结论。PDF 可能已经直接披露了报告中的数值，但如果 query 将 Excel 设为唯一预期来源，或数字格式不同，结果仍可能显示为 `unsupported`。

## 当前结果核对

收入、毛利率、流动性、负债率、存货和经营现金流相关 query 均能在年报或财务 Excel 中找到对应材料。可直接核对的年报位置包括：

- 集团收入和毛利率：`03031.pdf` 第 12 页。
- 流动资产、流动负债、存货和总资产：`03031.pdf` 第 119、164 页。
- 经营现金流：`03031.pdf` 第 122 页。
- 存货变化和周转天数：`03031.pdf` 第 15–16 页。

本次结果中的 `unsupported` 主要表示来源约束或字符串格式没有匹配，不表示年报中不存在相关证据。授信建议中的 `US$20.0 million` 是模拟分析判断，原始材料没有对应的审批事实。

- `report_queries-fe.json`：PDF 阅读器测试数据，沿用 `report_queries.json` 的顶层结构和查询字段。`query` 为 PDF 中的原文，`report_desc` 为批注，`page_number` 为 PDF 页码（独立于 `report_section`），`color` 和 `links` 为前端展示字段。启动或构建 report-generator 时自动同步到 public。
