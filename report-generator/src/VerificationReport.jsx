import { useEffect, useMemo, useRef, useState } from 'react';
import './VerificationReport.css';

export const STATUS = {
  supported: 'Supported', refuted: 'Refuted', partially_supported: 'Partially supported',
  insufficient_evidence: 'Insufficient evidence', conflicting_evidence: 'Conflicting evidence', needs_review: 'Needs review',
};
const ATOMIC_STATUS = {
  Verified: 'Verified', Contradicted: 'Contradicted', Abstain: 'Abstain / Needs Human Follow-Up',
};
const statusLabel = status => ATOMIC_STATUS[status] || STATUS[status] || status;
const RELATION = {
  supports: 'Supports', refutes: 'Refutes', relevant_but_insufficient: 'Relevant but insufficient',
  irrelevant: 'Irrelevant', conflict: 'Conflicting', calculation_input: 'Calculation input',
  disclosed_value: 'Disclosed value', review_evidence: 'Review evidence',
};
const REFLECTION_STATUS = {
  assessed: 'Counter-evidence assessed',
  assessment_failed: 'Assessment needs review',
  model_unavailable: 'Semantic review unavailable',
  no_additional_evidence: 'No additional evidence found',
  retrieval_degraded: 'Evidence retrieval incomplete',
  tools_replayed: 'Financial checks repeated',
};
const asset = path => `${process.env.PUBLIC_URL || ''}/${path}`;

function officialUrl(value) {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function evidenceUrl(path) {
  if (typeof path !== 'string') return undefined;
  return officialUrl(path) || (path.startsWith('sources/') ? asset(path) : undefined);
}

function Badge({ status }) {
  return <span className={`status-badge status-${status}`} title={status}>{statusLabel(status)}</span>;
}

// Split at every claim boundary so overlapping claims keep their original text.
function MarkedParagraph({ paragraph, claims, activeId, onSelect, cellId }) {
  const ranges = paragraph.claim_ids.map(id => {
    const claim = claims.get(id);
    const start = paragraph.content.indexOf(claim.content);
    return { id, start, end: start + claim.content.length };
  });
  const boundaries = [...new Set([0, paragraph.content.length, ...ranges.flatMap(r => [r.start, r.end])])].sort((a, b) => a - b);
  return (
    <div className={cellId ? 'report-cell-claims' : 'report-paragraph'} id={cellId || `paragraph-${paragraph.paragraph}`}>
      <p>{boundaries.slice(0, -1).map((start, i) => {
        const end = boundaries[i + 1];
        const covering = ranges.filter(r => r.start <= start && r.end >= end);
        const text = paragraph.content.slice(start, end);
        if (!covering.length) return <span key={start}>{text}</span>;
        const id = covering.find(r => r.id === activeId)?.id || covering[0].id;
        const claim = claims.get(id);
        return <button key={start} className={`claim-mark status-${claim.status} ${id === activeId ? 'selected' : ''}`}
          aria-label={`View claim ${id}`} aria-pressed={id === activeId}
          title={`${id} · ${statusLabel(claim.status)}`} onClick={event => onSelect(id, event.currentTarget)}>{text}</button>;
      })}</p>
      {!!ranges.length && <div className="paragraph-claims" aria-label={cellId ? 'Claims in this cell' : `Claims in paragraph ${paragraph.paragraph}`}>
        {ranges.map(({ id }) => <button key={id} data-claim-id={id} className={id === activeId ? 'selected' : ''}
          aria-label={`Select claim ${id}`} aria-pressed={id === activeId} onClick={event => onSelect(id, event.currentTarget)}>
          {id.replace('part_', '#')}<span className={`claim-dot status-${claims.get(id).status}`} /></button>)}
      </div>}
    </div>
  );
}

function sourceLocation(location) {
  const cells = location.cells?.map(cell => cell.cell).filter(Boolean).join(', ');
  return [location.page && `Page ${location.page}`, location.sheet && `Sheet: ${location.sheet}`,
    location.row && `Row ${location.row}`, location.cell && `Cell ${location.cell}`,
    !location.cell && cells && `Cells ${cells}`,
    location.paragraph && `Paragraph ${location.paragraph}`].filter(Boolean).join(' · ');
}

function CalculationDetails({ calculation, traceIds }) {
  const { observation, comparison } = calculation;
  const pdf = observation.locator?.page ? observation.locator : null;
  const toolIds = [...new Set([observation.tool_run_id, comparison.tool_run_id, ...(traceIds || [])].filter(Boolean))];
  const references = [
    ...Object.values(observation.inputs || {}).map(({ locator, value }) => ({ locator, value })),
    ...(observation.dependencies || []),
  ];
  return (
    <section aria-label="Calculation details">
      <h2>Calculation details</h2>
      {pdf ? <>
        <p>Claimed {comparison.operator} {comparison.claim_value} × {comparison.claim_scale} {comparison.currency}</p>
        <p>Observed {observation.raw_value} × {comparison.observed_scale} {comparison.currency}</p>
        <p>Difference {comparison.difference} {comparison.currency} · Tolerance {comparison.tolerance}</p>
        <p>{pdf.row_label.text} · {pdf.period_header.text} · {pdf.scope_header.text} · {pdf.unit_header.text}</p>
        <p>Cell bounds in PDF points <code>{pdf.bbox.join(', ')}</code></p>
      </> : <>
        <p>Claimed {comparison.operator} {comparison.claim_value} · Observed {comparison.observed_value} {comparison.unit}</p>
        <p>Difference {comparison.difference} · Tolerance {comparison.tolerance}</p>
      </>}
      {observation.expression && <p>Formula <code>{observation.expression}</code></p>}
      {observation.locator && <p>{observation.locator.document_id} · {sourceLocation(observation.locator)}</p>}
      {!!references.length && <details><summary>Calculation inputs</summary><ul>
        {references.map(({ locator, value }, index) => <li key={index}>
          {locator.document_id} · {sourceLocation(locator)} · {value}
        </li>)}
      </ul></details>}
      {toolIds.length > 0 ? <details className="tool-trace"><summary>Tool trace IDs</summary>
        <ul>{toolIds.map(id => <li key={id}><code>{id}</code></li>)}</ul>
      </details> : null}
    </section>
  );
}

function ReflectionDetails({ reflection, decision, hasCalculation }) {
  const status = REFLECTION_STATUS[reflection.review_status];
  const first = reflection.first_pass?.decision;
  const relations = [reflection.initial_relation, reflection.review_relation]
    .filter(Boolean).map(relation => RELATION[relation] || relation);
  return (
    <section aria-label="Counter-evidence review">
      <h2>Counter-evidence review</h2>
      {status ? <p>{status}</p> : null}
      {reflection.trigger === 'high_materiality' ? <p>Triggered by high materiality.</p> : null}
      {reflection.trigger === 'anomaly' ? <p>Triggered by an uncertain or inconsistent finding.</p> : null}
      {first ? <p>Initial decision {statusLabel(first)} · Final decision {statusLabel(decision)}</p> : null}
      {relations.length ? <p>Evidence assessment {relations.join(' → ')}</p> : null}
      {reflection.counter_assessment ? <p>Counter-evidence assessment {reflection.counter_assessment}</p> : null}
      {hasCalculation && typeof reflection.tool_replay_matches === 'boolean' ? <p>
        {reflection.tool_replay_matches ? 'The financial check reproduced the initial result.' : 'The financial check did not reproduce the initial result.'}
      </p> : null}
    </section>
  );
}

function ClaimDetails({ claim, anchor, supplemental, evidenceById, index, count, onMove, onClose, style, dialogRef }) {
  const [expanded, setExpanded] = useState(false);
  const [focusedEvidence, setFocusedEvidence] = useState(null);
  const showEvidence = id => {
    setExpanded(true);
    setFocusedEvidence(id);
  };
  useEffect(() => {
    if (focusedEvidence) document.getElementById(`evidence-${focusedEvidence}`)?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
  }, [focusedEvidence]);
  const shown = expanded ? claim.evidence : claim.evidence.slice(0, 5);
  const anchorUrl = officialUrl(anchor?.url);
  return (
    <div className="evidence-bubble verification-details" role="dialog" aria-label="Claim verification" style={style} ref={dialogRef} tabIndex={-1}>
      <div className="bubble-head"><span className="bubble-pin" />Evidence
        <button className="bubble-close" onClick={onClose} aria-label="Close evidence">✕</button>
      </div>
      <div className="verification-bubble-scroll">
      <div className="detail-navigation">
        <span>Claim {index + 1} / {count}</span>
        <button className="tool-btn" aria-label="Previous claim" disabled={index === 0} onClick={() => onMove(-1)}>‹</button>
        <button className="tool-btn" aria-label="Next claim" disabled={index === count - 1} onClick={() => onMove(1)}>›</button>
      </div>
      <div className="detail-heading"><code>{claim.claim_id}</code><Badge status={claim.status} /></div>
      <blockquote className="bubble-quote">{claim.content}</blockquote>
      {anchor?.page ? <p className="report-anchor">{anchorUrl
        ? <a href={anchorUrl} target="_blank" rel="noreferrer">Original rating report · Page {anchor.page} ↗</a>
        : `Original rating report · Page ${anchor.page}`}</p>
        : supplemental ? <p className="report-anchor">Supplemental financial statement check</p> : null}
      <section className="review-summary">
        <h2>{claim.status in ATOMIC_STATUS ? 'Verification outcome' : 'Independent review'}</h2>
        <p>{claim.review.reason}</p>
        {claim.review.required && <p className="review-required">Human review required.</p>}
        {claim.review.next_check ? <p><strong>Next check</strong> {claim.review.next_check}</p> : null}
        {!!claim.review.disagreements?.length && <details><summary>Review disagreements</summary><ul>{claim.review.disagreements.map((text, i) => <li key={i}>{text}</li>)}</ul></details>}
      </section>
      {!!claim.question_results.length && <section className="question-results">
        <h2>Verification questions <span>{claim.question_results.length}</span></h2>
        {claim.question_results.map(question => <div className="question-card" key={question.question_id}>
          <Badge status={question.status} /><h3>{question.text}</h3><p>{question.reason}</p>
          <div className="evidence-references">{question.evidence_ids.map(id => <button key={id} onClick={() => showEvidence(id)}>{id}</button>)}</div>
        </div>)}
      </section>}
      {claim.calculation && <CalculationDetails calculation={claim.calculation} traceIds={claim.calculation_trace_ids} />}
      {claim.reflection ? <ReflectionDetails reflection={claim.reflection} decision={claim.status}
        hasCalculation={Boolean(claim.calculation)} /> : null}
      {!!claim.missing_information.length && <section><h2>Evidence gaps</h2><ul>{claim.missing_information.map((text, i) => <li key={i}>{text}</li>)}</ul></section>}
      {!!claim.conflicts.length && <section><h2>Evidence conflicts</h2>{claim.conflicts.map((conflict, i) => <div className="question-card" key={i}>
        <p>{STATUS[conflict.status] || conflict.status}</p>
        <p>Supporting evidence: {conflict.supporting_ids.join(', ') || 'None'}</p>
        <p>Refuting evidence: {conflict.refuting_ids.join(', ') || 'None'}</p>
      </div>)}</section>}
      <section className="selected-evidence">
        <div className="evidence-heading"><h2>Selected evidence</h2><span>Showing {shown.length} / {claim.evidence.length}</span></div>
        {shown.map((reference, i) => {
          const item = evidenceById[reference.evidence_id];
          const excerpt = reference.quote || item.content.slice(0, 260);
          return <article className={`evidence-card ${focusedEvidence === item.evidence_id ? 'focused' : ''}`} id={`evidence-${item.evidence_id}`} key={item.evidence_id}>
            <div className="evidence-number">{String(i + 1).padStart(2, '0')}<span>{RELATION[reference.support_relation] || reference.support_relation}</span></div>
            <a href={evidenceUrl(item.url)} target="_blank" rel="noreferrer">{item.source_file} ↗</a>
            <p className="source-location">{sourceLocation(item.location)}</p>
            {Array.isArray(item.location.bbox) && item.location.bbox.length === 4
              ? <p className="source-location">Source bounds in PDF points <code>{item.location.bbox.join(', ')}</code></p>
              : null}
            <code>{item.evidence_id}</code>
            <p className="evidence-preview">{excerpt}{!reference.quote && item.content.length > 260 ? '…' : ''}</p>
            {item.content !== excerpt && <details open={focusedEvidence === item.evidence_id}><summary>Read full source text</summary><p className="evidence-text">{item.content}</p></details>}
          </article>;
        })}
        {!shown.length && <p>No evidence selected.</p>}
        {claim.evidence.length > 5 && <button className="tool-btn expand-evidence" onClick={() => setExpanded(value => !value)}>{expanded ? 'Show Top5 only' : `Show ${claim.evidence.length - 5} more sources`}</button>}
      </section>
      </div>
      <div className="bubble-links">{claim.evidence.slice(0, 5).map(ref => {
        const item = evidenceById[ref.evidence_id];
        return <a key={ref.evidence_id} href={evidenceUrl(item.url)} target="_blank" rel="noreferrer">{item.source_file} · {sourceLocation(item.location)} ↗</a>;
      })}</div>
    </div>
  );
}

function ReplaySummary({ workflow, claims, activeId, onSelect }) {
  const { report_origin: origin, claim_selection: selection, stages, notice } = workflow;
  return (
    <section className="replay-summary" aria-labelledby="replay-title">
      <h1 id="replay-title">Credit verification replay</h1>
      {origin ? <div className="replay-origin">
        <h2>{origin.title}</h2>
        <p>{origin.kind}{origin.date ? <> · <time dateTime={origin.date}>{origin.date}</time></> : null}</p>
      </div> : null}
      {selection ? <p>{selection}</p> : null}
      {stages?.length ? <ol className="replay-stages" aria-label="Replay stages">
        {stages.map(({ label, status, detail }) => <li key={label}>
          <div className="replay-stage-title"><strong>{label}</strong><span>{status}</span></div>
          {detail ? <p>{detail}</p> : null}
        </li>)}
      </ol> : null}
      <nav className="replay-claims" aria-label="Reviewed claims">
        <h2>Reviewed claims</h2>
        <ul>{claims.map(claim => (
          <li key={claim.claim_id}>
            <button type="button" aria-pressed={claim.claim_id === activeId}
              onClick={event => onSelect(claim.claim_id, event.currentTarget)}>
              <span>{claim.content}</span>
              <Badge status={claim.status} />
            </button>
          </li>
        ))}</ul>
      </nav>
      {notice ? <p className="replay-notice">{notice}</p> : null}
    </section>
  );
}

export function ReportReader({ report }) {
  const [activeId, setActiveId] = useState(report.claims[0]?.claim_id);
  const [bubble, setBubble] = useState(null);
  const dialogRef = useRef(null);
  const triggerRef = useRef(null);
  const movingRef = useRef(false);
  const [scale, setScale] = useState(1);
  const claimMap = useMemo(() => new Map(report.claims.map(claim => [claim.claim_id, claim])), [report]);
  const paragraphMap = useMemo(() => new Map(report.paragraphs.map(p => [p.paragraph, p])), [report]);
  const index = report.claims.findIndex(claim => claim.claim_id === activeId);
  const active = report.claims[index];
  const statuses = report.schema_version === '2.0' ? ATOMIC_STATUS : STATUS;
  const workflow = report.workflow;
  const reviewedCount = workflow?.reviewed_claims ?? report.claims.length;
  const originalUrl = officialUrl(workflow?.report_origin?.issuer_url);
  const closeBubble = () => { setBubble(null); triggerRef.current?.focus({ preventScroll: true }); };
  const selectClaim = (id, element) => {
    setActiveId(id);
    if (element) {
      triggerRef.current = element;
      const rect = element.getBoundingClientRect();
      const width = Math.min(440, window.innerWidth - 24);
      const left = Math.max(12, Math.min(window.innerWidth - width - 12, rect.left + rect.width / 2 - width / 2));
      const top = Math.max(12, Math.min(window.innerHeight - Math.min(560, window.innerHeight - 24) - 12, rect.bottom + 14));
      setBubble({ position: 'fixed', width, left, top });
    }
  };
  const moveClaim = direction => {
    const claim = report.claims[index + direction];
    movingRef.current = true;
    const trigger = Array.from(document.querySelectorAll('button[data-claim-id]'))
      .find(button => button.dataset.claimId === claim.claim_id);
    trigger?.scrollIntoView?.({ block: 'center' });
    selectClaim(claim.claim_id, trigger);
    requestAnimationFrame(() => { movingRef.current = false; });
  };
  useEffect(() => {
    if (!bubble) return undefined;
    dialogRef.current?.focus({ preventScroll: true });
    const escape = event => { if (event.key === 'Escape') { setBubble(null); triggerRef.current?.focus({ preventScroll: true }); } };
    const dismiss = event => {
      if (!event.target.closest('.evidence-bubble, .claim-mark, .paragraph-claims, .replay-claims')) setBubble(null);
    };
    const resize = () => setBubble(null);
    document.addEventListener('keydown', escape);
    document.addEventListener('pointerdown', dismiss);
    window.addEventListener('resize', resize);
    return () => {
      document.removeEventListener('keydown', escape);
      document.removeEventListener('pointerdown', dismiss);
      window.removeEventListener('resize', resize);
    };
  }, [bubble]);
  return (
    <div className="viewer-shell verification-workspace">
      <header className="toolbar report-controls">
        <div className="doc-name">{workflow
          ? `${reviewedCount} reviewed ${reviewedCount === 1 ? 'claim' : 'claims'}`
          : `${report.claims.length} claims · ${report.claims.reduce((n, c) => n + c.question_results.length, 0)} verification questions`}</div>
        <div className="toolbar-right">
          <div className="zoom-group"><button className="tool-btn" aria-label="Zoom out" disabled={scale <= 0.7} onClick={() => setScale(value => +(value - 0.1).toFixed(1))}>−</button><span className="zoom-label">{Math.round(scale * 100)}%</span><button className="tool-btn" aria-label="Zoom in" disabled={scale >= 1.5} onClick={() => setScale(value => +(value + 0.1).toFixed(1))}>＋</button></div>
          <span className="divider" />
          <div className="page-group"><button className="tool-btn" aria-label="Previous claim" disabled={index <= 0} onClick={() => moveClaim(-1)}>‹</button><span className="zoom-label">{index + 1} / {report.claims.length}</span><button className="tool-btn" aria-label="Next claim" disabled={index >= report.claims.length - 1} onClick={() => moveClaim(1)}>›</button></div>
          <a className="tool-btn primary" href={originalUrl || asset(report.report.download_url)} target="_blank" rel="noreferrer">{originalUrl ? 'Open original rating report ↗' : 'Download report ↗'}</a>
        </div>
      </header>
      <div className="status-legend" aria-label="Status summary">{Object.entries(statuses).map(([status, label]) => <span key={status}><span className={`claim-dot status-${status}`} />{label}<strong>{report.claims.filter(c => c.status === status).length}</strong></span>)}</div>
        <main className="pages-scroll report-scroll" aria-label="Report text"
          onScroll={workflow ? undefined : () => { if (!movingRef.current) setBubble(null); }}
          onWheel={workflow && bubble ? () => setBubble(null) : undefined}><div className="pages-wrap">
          {workflow ? <ReplaySummary workflow={workflow} claims={report.claims} activeId={activeId}
            onSelect={selectClaim} /> : null}
          <div className="report-paper" style={{ fontSize: `${16 * scale}px` }}>
          <p className="page-caption">Click a highlight or claim number to view its evidence.</p>
          {(report.blocks || report.paragraphs.map(p => ({ type: 'paragraph', paragraph: p.paragraph }))).map((block, i) => {
            if (block.type === 'table') return <div className="report-table-scroll" key={`table-${i}`}><table><tbody>
              {block.rows.map((row, r) => <tr key={r}>{row.map((cell, c) => {
                const Tag = r === 0 ? 'th' : 'td';
                const claimIds = block.claim_ids_by_cell?.[`${r + 1}:${c + 1}`];
                return <Tag key={c}>{claimIds?.length ? <MarkedParagraph
                  paragraph={{ content: cell, claim_ids: claimIds }} cellId={`table-${i}-cell-${r}-${c}`}
                  claims={claimMap} activeId={activeId} onSelect={selectClaim}
                /> : cell}</Tag>;
              })}</tr>)}
            </tbody></table></div>;
            const paragraph = paragraphMap.get(block.paragraph);
            if (!paragraph.claim_ids.length && /^\d+\./.test(paragraph.content)) return <h2 key={i}>{paragraph.content}</h2>;
            if (paragraph.paragraph === 1 && !paragraph.claim_ids.length) return <h1 className="report-original-title" key={i}>{paragraph.content}</h1>;
            return <MarkedParagraph key={i} paragraph={paragraph} claims={claimMap} activeId={activeId} onSelect={selectClaim} />;
          })}
        </div></div></main>
        {active && bubble && <ClaimDetails key={activeId} claim={active} anchor={workflow?.claim_anchors?.[activeId]}
          supplemental={workflow?.supplemental_claims?.includes(activeId)} evidenceById={report.evidence}
          index={index} count={report.claims.length} onMove={moveClaim} onClose={closeBubble} style={bubble}
          dialogRef={dialogRef} />}
      <footer className="links-bar"><span className="links-title">Source links</span><div className="links-list">{(active ? [...new Map(active.evidence.slice(0, 5).map(ref => { const item = report.evidence[ref.evidence_id]; return [item.url, item]; })).values()] : []).map(item => <a key={item.url} href={evidenceUrl(item.url)} target="_blank" rel="noreferrer">{item.source_file} · {sourceLocation(item.location)} ↗</a>)}</div><span className="links-hint">{active ? `${active.claim_id} · ${statusLabel(active.status)}` : 'Select a highlight to view source links'}</span></footer>
    </div>
  );
}

export default function VerificationReport({ onReplayLoaded, onReportData, reportUrl = '' }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError('');
    const target = reportUrl ? asset(reportUrl) : asset('verification-report.json');
    fetch(target, { signal: controller.signal })
      .then(response => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
      .then(data => {
        if (!['1.0', '2.0'].includes(data.schema_version) || !Array.isArray(data.claims) || !Array.isArray(data.paragraphs) || !data.evidence) throw new Error('Unsupported report data format');
        if (!controller.signal.aborted) {
          setReport(data);
          onReplayLoaded?.(Boolean(data.workflow));
          onReportData?.(data);
        }
      })
      .catch(reason => { if (!controller.signal.aborted) setError(reason.message); });
    return () => controller.abort();
  }, [attempt, onReplayLoaded, onReportData, reportUrl]);
  if (error) return <div className="report-load-state" role="alert"><h1>Unable to load verification results</h1><p>{error}</p><button className="tool-btn" onClick={() => setAttempt(value => value + 1)}>Retry</button></div>;
  if (!report) return <div className="report-load-state" role="status">Loading report and verification results…</div>;
  return <ReportReader report={report} />;
}
