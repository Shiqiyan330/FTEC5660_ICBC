# 本次 status 核验结果

- Claim 最终状态匹配率：37/46（80.43%）。此指标按现有脚本聚合 query 标签。
- Question 判断状态匹配率：45/55（81.82%）。此指标取独立复核之前的 question_results，包含规则回退。
- 上次 Claim 匹配率：6.52%；本次变化：+73.91 个百分点。
- 状态分布：{"insufficient_evidence": 11, "supported": 24, "partially_supported": 8, "refuted": 1, "needs_review": 2}。
- 出现模型调用或结构解析错误的 Claim：2/46；错误共 6 次。
- 独立复核失败并触发回退的 Claim：2/46。
- 根据证据关系补出的 Question 状态：0/55。
- 预期证据 ID 命中率：72.83%。
- 运行范围：复用 retrieval_reviewed_final.json，每个问题使用前 20 个候选；重新调用 DeepSeek 筛选、判断和复核。
- 标签来源：ground_truth_draft.json，仍标为 draft_for_user_review。

逐条对比与错误类型见 ground_truth_eval_llm_20261017.json；原始错误见 verification_pipeline_llm_20261017.json。
