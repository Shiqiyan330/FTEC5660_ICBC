"""Retry only failed claims without modifying the previous completed artifact."""
import json
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
previous = json.loads((ROOT / 'data/results/verification_pipeline_llm_20261017_fixed.json').read_text(encoding='utf-8'))
failed = {r['claim_id'] for r in previous['results'] if r['review'].get('llm_errors')}
manifest = json.loads((ROOT / 'data/results/reviewed_query_manifest.json').read_text(encoding='utf-8'))
manifest['parts'] = [p for p in manifest['parts'] if p['part_id'] in failed]
assert len(manifest['parts']) == len(failed) == 2
manifest_path = ROOT / 'data/results/retry_failed_manifest_20261018.json'
manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
print('Retry claims:', sorted(failed), flush=True)
sys.argv = ['run_verification_pipeline.py', str(manifest_path), '--output',
            str(ROOT / 'data/results/verification_pipeline_llm_20261018_retry.json'),
            '--retrieval-json', str(ROOT / 'data/results/retrieval_reviewed_final.json'),
            '--workers', '1', '--trace']
runpy.run_path(str(ROOT / 'scripts/run_verification_pipeline.py'), run_name='__main__')
