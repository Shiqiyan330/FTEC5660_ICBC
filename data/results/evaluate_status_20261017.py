"""Save both the existing claim proxy and query-level evaluation for this run."""
import json
import runpy
import sys
import subprocess
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
gt_path = ROOT / 'data/results/ground_truth_draft.json'
pred_path = ROOT / 'data/results/verification_pipeline_llm_20261017_fixed.json'
out_path = ROOT / 'data/results/ground_truth_eval_llm_20261017_fixed.json'
sys.argv = ['evaluate_ground_truth.py', str(gt_path), str(pred_path), '--output', str(out_path)]
runpy.run_path(str(ROOT / 'scripts/evaluate_ground_truth.py'), run_name='__main__')
evaluation = json.loads(out_path.read_text(encoding='utf-8'))
gt = json.loads(gt_path.read_text(encoding='utf-8'))['entries']
pred = json.loads(pred_path.read_text(encoding='utf-8'))
parts = {p['claim_id']: p for p in pred['results']}
rows = []
duplicates = []
for entry in gt:
    matches = [q for q in parts.get(entry['part_id'], {}).get('question_results', [])
               if q['question_id'] == entry['query_id']]
    if len(matches) > 1:
        duplicates.append(entry['query_id'])
    question = matches[0] if len(matches) == 1 else {}
    actual = question.get('status', 'missing_prediction')
    rows.append({'query_id': entry['query_id'], 'part_id': entry['part_id'],
                 'expected': entry['ground_truth_status'], 'predicted': actual,
                 'match': actual == entry['ground_truth_status'],
                 'reason': question.get('reason', '')})
correct = sum(row['match'] for row in rows)
confusion = Counter((row['expected'], row['predicted']) for row in rows)
errors = [error for part in parts.values() for error in part.get('review', {}).get('llm_errors', [])]
old = json.loads((ROOT / 'data/results/ground_truth_eval_llm_top20.json').read_text(encoding='utf-8'))
evaluation.update({
    'code_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
    'judge_model': 'deepseek-chat',
    'review_model': 'deepseek-chat',
    'ground_truth_status': 'draft_for_user_review',
    'query_status_stage': 'judgement_before_independent_review; may include deterministic fallback',
    'query_status_accuracy': correct / len(rows),
    'query_status_exact': {'correct': correct, 'total': len(rows)},
    'query_missing_predictions': sum(row['predicted'] == 'missing_prediction' for row in rows),
    'query_duplicate_predictions': duplicates,
    'query_confusion_matrix': [{'expected': e, 'predicted': p, 'count': n}
                               for (e, p), n in sorted(confusion.items())],
    'query_rows': rows,
    'status_distribution': dict(Counter(p['status'] for p in parts.values())),
    'claims_with_llm_errors': sum(bool(p.get('review', {}).get('llm_errors')) for p in parts.values()),
    'llm_error_count': len(errors),
    'llm_error_types': dict(Counter(e.split(':', 1)[0] for e in errors)),
    'llm_errors_by_claim': [{'claim_id': p['claim_id'], 'errors': p['review']['llm_errors']}
                           for p in parts.values() if p.get('review', {}).get('llm_errors')],
    'review_unavailable_claims': sum(
        p.get('review', {}).get('reason') == 'independent reviewer unavailable; manual review required'
        for p in parts.values()),
    'question_results_derived_from_relations': sum(
        row['reason'] == 'derived from selected evidence relations' for row in rows),
    'previous_part_status_accuracy_proxy': old['part_status_accuracy_proxy'],
    'part_accuracy_delta_percentage_points': 100 * (evaluation['part_status_accuracy_proxy'] - old['part_status_accuracy_proxy']),
    'retrieval_scope': 'Reused retrieval_reviewed_final.json; first 20 candidates per question; fresh DeepSeek selection, judgement and review.',
})
out_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding='utf-8')
summary = {key: evaluation[key] for key in (
    'part_status_exact', 'part_status_accuracy_proxy', 'query_status_exact', 'query_status_accuracy',
    'query_missing_predictions', 'query_duplicate_predictions', 'status_distribution',
    'claims_with_llm_errors', 'llm_error_count', 'llm_error_types',
    'question_results_derived_from_relations', 'part_accuracy_delta_percentage_points')}
print(json.dumps(summary, ensure_ascii=False, indent=2))
report = ['# 本次 status 核验结果', '',
          f"- Claim 最终状态匹配率：{evaluation['part_status_exact']['correct']}/{evaluation['part_count']}（{evaluation['part_status_accuracy_proxy']:.2%}）。此指标按现有脚本聚合 query 标签。",
          f'- Question 判断状态匹配率：{correct}/{len(rows)}（{correct / len(rows):.2%}）。此指标取独立复核之前的 question_results，包含规则回退。',
          f"- 上次 Claim 匹配率：{old['part_status_accuracy_proxy']:.2%}；本次变化：{evaluation['part_accuracy_delta_percentage_points']:+.2f} 个百分点。",
          f"- 状态分布：{json.dumps(evaluation['status_distribution'], ensure_ascii=False)}。",
          f"- 出现模型调用或结构解析错误的 Claim：{evaluation['claims_with_llm_errors']}/{evaluation['part_count']}；错误共 {len(errors)} 次。",
          f"- 独立复核失败并触发回退的 Claim：{evaluation['review_unavailable_claims']}/{evaluation['part_count']}。",
          f"- 根据证据关系补出的 Question 状态：{evaluation['question_results_derived_from_relations']}/{len(rows)}。",
          f"- 预期证据 ID 命中率：{evaluation['evidence_coverage']['micro_recall']:.2%}。",
          '- 运行范围：复用 retrieval_reviewed_final.json，每个问题使用前 20 个候选；重新调用 DeepSeek 筛选、判断和复核。',
          '- 标签来源：ground_truth_draft.json，仍标为 draft_for_user_review。',
          '', '逐条对比与错误类型见 ground_truth_eval_llm_20261017.json；原始错误见 verification_pipeline_llm_20261017.json。', '']
(ROOT / 'data/results/status_report_20261017.md').write_text('\n'.join(report), encoding='utf-8')
