# Status 核验结果 2026年10月18日

本次使用现有 ground truth 草案。复用每个问题前 20 个检索候选，调用 DeepSeek 完成证据筛选、判断和独立复核。保留已成功的 44 条结果，并补跑此前连接失败的 2 条。模型输入不含 ground truth。

| 指标 | 结果 |
| --- | --- |
| Question 最终状态匹配率 | 46/55（83.64%） |
| Claim 聚合状态匹配率 | 36/46（78.26%） |
| 输出协议修复前的 Claim 匹配率 | 3/46（6.52%） |
| 最终仍有 LLM 错误的 Claim | 0/46 |
| 预期证据 ID 覆盖 | 68/92（73.91%） |

`question_results` 使用独立复核后的最终状态。Claim 指标沿用现有聚合规则：同一 claim 的问题标签不一致时，预期 claim 状态为 `needs_review`。两者口径不同。证据覆盖按人工列出的 expected_evidence_ids 计算，不能单独代表内容是否充分。

错误原因与修复：原提示未给模型输出结构，造成复制输入、缺少 status 或 JSON 解析失败；筛选阶段还会接受空结构。现已提供 JSON Schema、启用 JSON Output、校验问题及证据 ID，并对结构错误重试。最终问题状态改为采用复核结果。最后两条连接失败在沙箱外补跑后成功，不能归为模型内容判断错误。

状态分布：{"insufficient_evidence": 12, "supported": 24, "partially_supported": 8, "refuted": 2}。

## 与草案不一致的问题

| Question | Ground truth | 最终 status | 复核说明 |
| --- | --- | --- | --- |
| query_021_q4 | partially_supported | supported | 营业利润率8.7%→8.4%、净利润率7.2%→6.6%，毛利率31.5%→32.7%；收入下降6.9%、营业费用占比23.0%→24.2%、税率15.4%→19.6%，支持毛利率改善未能完全抵消销售下降及其他成本压力。 |
| query_022_q5 | supported | partially_supported | 净利润从156.8降至134.1百万、净利率从7.2%降至6.6%、EPS从62.0降至52.9美分，且利润与股东应占利润仍为正，支持盈利放缓且保持正数；但无ROA/ROE或平均资产/权益数据，无法直接证实资产与权益回报率放缓。 |
| query_028_q5 | supported | partially_supported | 由存货、流动资产、流动负债数据可算得速动比率由FY2025约1.23降至FY2026约1.14，存货占流动资产比重由35.0%升至39.4%，支持下降与存货占比上升；但无直接披露的速动比率或明确因果归因，故部分支持。 |
| query_029_q6 | supported | partially_supported | 总负债由674.8m降至651.6m有直接证据；但杠杆比率改善缺乏直接比率数值，仅能由负债、权益、资产数据间接推断。 |
| query_030_q7 | partially_supported | insufficient_evidence | 仅有债务与利息数据，无EBIT或偿付计划，无法验证利息覆盖充裕及与债务偿付义务的区分。 |
| query_040_q2 | supported | partially_supported | 证据显示成熟品牌保持领导地位、产品多元化及品牌营销措施，但未明确表述为对收入波动的部分缓解。 |
| query_052_q1 | insufficient_evidence | refuted | p137提及2025年7月15日股东周年大会批准末期股息，p106财务日历显示2026年股东周年大会为7月23日，均非2026年7月15日的信贷评估申请记录。 |
| query_055_q4 | insufficient_evidence | refuted | Muar扩建与Tecate已运营表明存在已批准/已承诺设施，与claim相反。 |
| query_056_q2 | supported | partially_supported | 证据显示财务数据明确对应截至2026年3月31日及2025年等具体报告年度，支持财务数字指向特定报告年度；但贷款申请虚构部分无证据。 |

逐条结果见 [ground_truth_eval_llm_20261018.json](ground_truth_eval_llm_20261018.json)。完整的最终状态与证据见 [verification_pipeline_llm_20261018.json](verification_pipeline_llm_20261018.json)。
