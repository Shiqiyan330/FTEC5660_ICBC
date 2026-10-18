"""Combine the successful status rerun with the two repaired requests."""
import json
import runpy
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / 'data/results'
previous = json.loads((RESULTS / 'verification_pipeline_llm_20261017_fixed.json').read_text(encoding='utf-8'))
retry = json.loads((RESULTS / 'verification_pipeline_llm_20261018_retry.json').read_text(encoding='utf-8'))
assert retry['part_count'] == 2
assert all(not r['review']['llm_errors'] for r in retry['results'])
replacements = {r['claim_id']: r for r in retry['results']}
final = []
for old in previous['results']:
    item = dict(replacements.get(old['claim_id'], old))
    item.pop('trace', None)
    final.append(item)
assert len(final) == len({r['claim_id'] for r in final}) == 46
assert all(not r['review']['llm_errors'] for r in final)
previous.update(results=final, part_count=46, expected_part_count=46, complete=True, trace_enabled=False)
previous['run_provenance'] = {
    'initial_prediction': 'verification_pipeline_llm_20261017_fixed.json',
    'retry_prediction': 'verification_pipeline_llm_20261018_retry.json',
    'retrieval': 'retrieval_reviewed_final.json',
    'retried_claim_ids': sorted(replacements),
    'model': 'deepseek-chat',
    'question_status_stage': 'after_independent_review',
    'note': '44 successful claims reused; two connection failures regenerated without sandbox network restriction. Ground truth was not supplied to the model.',
}
pred_path = RESULTS / 'verification_pipeline_llm_20261018.json'
eval_path = RESULTS / 'ground_truth_eval_llm_20261018.json'
pred_path.write_text(json.dumps(previous, ensure_ascii=False, indent=2), encoding='utf-8')
sys.argv = ['evaluate_ground_truth.py', str(RESULTS / 'ground_truth_draft.json'), str(pred_path), '--output', str(eval_path)]
runpy.run_path(str(ROOT / 'scripts/evaluate_ground_truth.py'), run_name='__main__')
evaluation = json.loads(eval_path.read_text(encoding='utf-8'))
evaluation.update(
    ground_truth_label_state='draft_for_user_review',
    question_status_stage='after_independent_review',
    status_distribution=dict(Counter(r['status'] for r in final)),
    claims_with_terminal_llm_errors=0,
    prior_failed_claims=2,
    repaired_claims=2,
    initial_claims_with_errors_before_protocol_fix=43,
    initial_part_status_exact={'correct': 3, 'total': 46},
    run_provenance=previous['run_provenance'],
)
eval_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding='utf-8')
by_id = {r['claim_id']: r for r in final}
lines = ['# Status 核验结果 2026年10月18日', '',
    '本次使用现有 ground truth 草案。复用每个问题前 20 个检索候选，调用 DeepSeek 完成证据筛选、判断和独立复核。保留已成功的 44 条结果，并补跑此前连接失败的 2 条。模型输入不含 ground truth。', '',
    '| 指标 | 结果 |', '| --- | --- |',
    f"| Question 最终状态匹配率 | {evaluation['query_status_exact']['correct']}/55（{evaluation['query_status_accuracy']:.2%}） |",
    f"| Claim 聚合状态匹配率 | {evaluation['part_status_exact']['correct']}/46（{evaluation['part_status_accuracy_proxy']:.2%}） |",
    '| 输出协议修复前的 Claim 匹配率 | 3/46（6.52%） |',
    '| 最终仍有 LLM 错误的 Claim | 0/46 |',
    f"| 预期证据 ID 覆盖 | {evaluation['evidence_coverage']['hit_id_count']}/{evaluation['evidence_coverage']['expected_id_count']}（{evaluation['evidence_coverage']['micro_recall']:.2%}） |", '',
    '`question_results` 使用独立复核后的最终状态。Claim 指标沿用现有聚合规则：同一 claim 的问题标签不一致时，预期 claim 状态为 `needs_review`。两者口径不同。证据覆盖按人工列出的 expected_evidence_ids 计算，不能单独代表内容是否充分。', '',
    '错误原因与修复：原提示未给模型输出结构，造成复制输入、缺少 status 或 JSON 解析失败；筛选阶段还会接受空结构。现已提供 JSON Schema、启用 JSON Output、校验问题及证据 ID，并对结构错误重试。最终问题状态改为采用复核结果。最后两条连接失败在沙箱外补跑后成功，不能归为模型内容判断错误。', '',
    '状态分布：' + json.dumps(evaluation['status_distribution'], ensure_ascii=False) + '。', '',
    '## 与草案不一致的问题', '',
    '| Question | Ground truth | 最终 status | 复核说明 |', '| --- | --- | --- | --- |']
for row in evaluation['query_rows']:
    if row['status_match']:
        continue
    item = by_id[row['part_id']]
    question = next(q for q in item['question_results'] if q['question_id'] == row['query_id'])
    reason = question['reason'].replace('|', '／').replace('\n', ' ')
    lines.append(f"| {row['query_id']} | {row['expected_status']} | {row['predicted_status']} | {reason} |")
lines += ['', '逐条结果见 [ground_truth_eval_llm_20261018.json](ground_truth_eval_llm_20261018.json)。完整的最终状态与证据见 [verification_pipeline_llm_20261018.json](verification_pipeline_llm_20261018.json)。', '']
(RESULTS / 'status_report_20261018.md').write_text('\n'.join(lines), encoding='utf-8')
print('Saved final run:', pred_path)
