"""Run the existing pipeline with progress and recoverable partial results."""
import json
import runpy
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from claim_verification import VerificationPipeline

original = VerificationPipeline.invoke
completed = []
started = time.monotonic()
output = ROOT / 'data/results/verification_pipeline_llm_20261017.json'

def tracked(self, request):
    print(f'START {len(completed) + 1}/46 {request.claim_id}', flush=True)
    result = original(self, request)
    completed.append(result.model_dump())
    output.with_suffix('.partial.json').write_text(
        json.dumps({'results': completed, 'complete': False}, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    print(f'DONE {len(completed)}/46 {request.claim_id} status={result.status} '
          f'errors={len(result.review.llm_errors)} elapsed={time.monotonic() - started:.0f}s', flush=True)
    return result

VerificationPipeline.invoke = tracked
sys.argv = ['scripts/run_verification_pipeline.py', 'data/results/reviewed_query_manifest.json',
            '--output', str(output), '--retrieval-json', 'data/results/retrieval_reviewed_final.json']
runpy.run_path(str(ROOT / 'scripts/run_verification_pipeline.py'), run_name='__main__')
