import { useEffect, useMemo, useRef, useState } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
import 'react-pdf/dist/Page/TextLayer.css';
import 'react-pdf/dist/Page/AnnotationLayer.css';
import './DueDiligencePdfViewer.css';

function asset(path) {
  const base = (process.env.PUBLIC_URL || '').replace(/\/$/, '');
  return `${base}/${path.replace(/^\//, '')}`;
}

pdfjs.GlobalWorkerOptions.workerSrc = asset('pdf.worker.min.mjs');

const COPY = {
  en: {
    all: 'All',
    verified: 'Verified',
    contradicted: 'Contradicted',
    abstain: 'Abstain',
    railTitle: 'Inline Document Comments',
    overallKicker: 'Overall Report Conclusion',
    overallHint: 'Click to view executive summary, risk flags & IC recommendation',
    findingsLabel: 'Key Audit Findings',
    risksLabel: 'Material Risk Flags',
    recLabel: 'Credit / Underwriting Recommendation',
    totalLbl: 'Claims',
    detLbl: 'Det. Tools',
    inspectorKicker: 'Selected Word Comment Audit',
    noSelection: 'Click any highlighted region in the PDF or a comment card to inspect its evidence chain.',
    questionLbl: 'Verification Question',
    reasonLbl: 'Verifier Judgement',
    calcLbl: 'Deterministic Financial Tool Trace',
    criticLbl: 'Adversarial Critic & Reflection',
    evidenceLbl: 'Source Evidence & Citations',
    pagePrefix: 'Page',
    archLink: 'Architecture Performance',
    loadingPdf: 'Rendering native PDF pages…',
    pdfError: 'Unable to render PDF document',
    highMat: 'High Materiality',
    firstPass: 'Pass 1',
    reflectionStatus: 'Critic Status',
    counterIds: 'Counter candidates reviewed',
  },
  zh: {
    all: '全部',
    verified: '已核实',
    contradicted: '存在矛盾',
    abstain: '存疑待核',
    railTitle: '正文批注栏（Word 批注模式）',
    overallKicker: '报告整体性结论（单列）',
    overallHint: '点击在右侧查看整体判定、关键发现、风险提示与审批建议',
    findingsLabel: '关键核查发现',
    risksLabel: '重大风险提示',
    recLabel: '授信/尽调审批建议',
    totalLbl: '核查结论',
    detLbl: '确定性工具',
    inspectorKicker: '批注详情与溯源链路',
    noSelection: '点击 PDF 文中高亮区域或左侧批注卡片，查看完整证据与工具演算过程。',
    questionLbl: '核查问题',
    reasonLbl: '判别理由',
    calcLbl: '确定性财务工具演算轨迹',
    criticLbl: '对抗式 Critic 反思复核',
    evidenceLbl: '底层源文件与逐字引文',
    pagePrefix: '第',
    archLink: '架构性能说明页',
    loadingPdf: '正在渲染原始尽调 PDF…',
    pdfError: 'PDF 渲染失败',
    highMat: '高重要性',
    firstPass: '初判',
    reflectionStatus: '复核状态',
    counterIds: '反证检索候选',
  },
};

function claimStatus(claim) {
  return claim?.status || claim?.decision || 'Abstain';
}

function claimQuote(claim) {
  return claim?.content || claim?.quote || '';
}

function claimReason(claim) {
  return claim?.review?.reason || claim?.reason || '';
}

function claimEvidenceList(claim) {
  if (Array.isArray(claim?.evidence)) {
    return claim.evidence.map((item) => ({
      evidence_id: item.evidence_id,
      quote: item.quote || '',
      support_relation: item.support_relation || '',
    }));
  }
  return (claim?.evidence_ids || []).map((eid) => ({
    evidence_id: eid,
    quote: claim?.citation_quotes?.[eid] || '',
    support_relation: '',
  }));
}

function decisionClass(claimOrDecision) {
  const raw = typeof claimOrDecision === 'string' ? claimOrDecision : claimStatus(claimOrDecision);
  const key = String(raw || 'Abstain').toLowerCase();
  if (key === 'verified') return 'verified';
  if (key === 'contradicted') return 'contradicted';
  return 'abstain';
}

function decisionLabel(claimOrDecision, t) {
  const key = decisionClass(claimOrDecision);
  return t[key] || claimStatus(claimOrDecision);
}

export default function DueDiligencePdfViewer({ report, onSwitchCase }) {
  const defaultLang = report.display_language === 'zh' ? 'zh' : 'en';
  const [lang, setLang] = useState(defaultLang);
  const [filter, setFilter] = useState('all');
  const [scale, setScale] = useState(1.0);
  const [numPages, setNumPages] = useState(
    Object.keys(report.report?.page_sizes || {}).length || 1
  );
  const [pdfError, setPdfError] = useState('');
  const [selectedId, setSelectedId] = useState(
    () => (report.overall_conclusion ? '__overall__' : report.claims?.[0]?.claim_id || '')
  );
  const pageRefs = useRef({});

  useEffect(() => {
    setLang(report.display_language === 'zh' ? 'zh' : 'en');
    setFilter('all');
    setPdfError('');
    setSelectedId(report.overall_conclusion ? '__overall__' : report.claims?.[0]?.claim_id || '');
    setNumPages(Object.keys(report.report?.page_sizes || {}).length || 1);
  }, [report]);

  const t = COPY[lang] || COPY.en;
  const claims = useMemo(() => report.claims || [], [report.claims]);

  const counts = useMemo(() => {
    const c = { all: claims.length, verified: 0, contradicted: 0, abstain: 0, det: 0 };
    for (const item of claims) {
      c[decisionClass(item)] += 1;
      if (item.calculation_trace_ids && item.calculation_trace_ids.length > 0) c.det += 1;
    }
    return c;
  }, [claims]);

  const visibleClaims = useMemo(() => {
    if (filter === 'all') return claims;
    return claims.filter((item) => decisionClass(item) === filter);
  }, [claims, filter]);

  const claimIndexById = useMemo(() => {
    const map = {};
    claims.forEach((c, idx) => {
      map[c.claim_id] = idx + 1;
    });
    return map;
  }, [claims]);

  const claimsByPage = useMemo(() => {
    const grouped = {};
    for (const item of visibleClaims) {
      const pageNo = Number(item.report_anchor?.page || 1);
      if (!grouped[pageNo]) grouped[pageNo] = [];
      grouped[pageNo].push(item);
    }
    return grouped;
  }, [visibleClaims]);

  const selectedClaim = useMemo(
    () => (selectedId === '__overall__' ? null : claims.find((item) => item.claim_id === selectedId) || visibleClaims[0] || null),
    [claims, selectedId, visibleClaims]
  );

  const isOverallSelected = Boolean(report.overall_conclusion) && selectedId === '__overall__';

  const selectClaim = (claim) => {
    if (!claim) return;
    setSelectedId(claim.claim_id);
    const pageNo = Number(claim.report_anchor?.page || 1);
    const node = pageRefs.current[pageNo];
    if (node && typeof node.scrollIntoView === 'function') {
      node.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  };

  const pdfUrl = report.report?.pdf_url ? asset(report.report.pdf_url) : '';
  const pageSizes = report.report?.page_sizes || {};
  const availableCases = report.available_cases || [];
  const overall = report.overall_conclusion || null;
  const baseWidth = Math.round(560 * scale);

  const reportSha =
    report.report?.sha256 ||
    (report.sources || []).find((s) => s.file_name === report.report?.file_name)?.sha256 ||
    '';

  return (
    <div className="dd-shell" data-testid="dd-pdf-viewer">
      <div className="dd-subbar">
        <div className="dd-subbar-group">
          <strong>
            {report.workflow?.report_origin?.title || report.report?.title || report.report?.file_name}
          </strong>
          <span className="dd-badge neutral">
            SHA-256 {(reportSha || 'local').slice(0, 10)}
          </span>
          {availableCases.length > 1 && onSwitchCase ? (
            <div className="dd-subbar-group" role="group" aria-label="Case switcher">
              {availableCases.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  className={`dd-filter-btn ${entry.id === report.case_id ? 'active' : ''}`}
                  onClick={() => onSwitchCase(entry.url)}
                >
                  {entry.label}
                </button>
              ))}
            </div>
          ) : null}
        </div>

        <div className="dd-subbar-group">
          {['all', 'verified', 'contradicted', 'abstain'].map((key) => (
            <button
              key={key}
              type="button"
              className={`dd-filter-btn ${filter === key ? 'active' : ''}`}
              onClick={() => setFilter(key)}
            >
              {t[key]} ({counts[key]})
            </button>
          ))}
        </div>

        <div className="dd-subbar-group">
          <button
            type="button"
            className="tool-btn"
            onClick={() => setScale((s) => Math.max(0.75, +(s - 0.1).toFixed(2)))}
          >
            -
          </button>
          <span className="zoom-label">{Math.round(scale * 100)}%</span>
          <button
            type="button"
            className="tool-btn"
            onClick={() => setScale((s) => Math.min(1.5, +(s + 0.1).toFixed(2)))}
          >
            +
          </button>
          <button
            type="button"
            className="tool-btn"
            onClick={() => setLang((prev) => (prev === 'en' ? 'zh' : 'en'))}
          >
            {lang === 'en' ? '中文' : 'EN'}
          </button>
          <a
            className="dd-perf-link"
            href={asset('architecture-performance.html')}
            target="_blank"
            rel="noreferrer"
          >
            {t.archLink}
          </a>
        </div>
      </div>

      <div className="dd-workspace">
        {/* Left/Center: Real PDF Pages + Word-style Inline Comment Overlays */}
        <section className="dd-pdf-pane" aria-label="Annotated PDF pages">
          {pdfError ? (
            <div className="dd-notice-banner" role="alert">
              {t.pdfError}: {pdfError}
            </div>
          ) : null}
          {pdfUrl ? (
            <Document
              file={pdfUrl}
              loading={<p role="status">{t.loadingPdf}</p>}
              onLoadSuccess={({ numPages: loaded }) => setNumPages(loaded)}
              onLoadError={(err) => setPdfError(String(err?.message || err))}
            >
              {Array.from({ length: numPages }, (_, i) => i + 1).map((pageNo) => {
                const dims = pageSizes[String(pageNo)] || { width: 595, height: 842 };
                const pageHeight = Math.round((baseWidth * dims.height) / dims.width);
                const pageClaims = claimsByPage[pageNo] || [];
                return (
                  <div
                    key={pageNo}
                    ref={(el) => {
                      pageRefs.current[pageNo] = el;
                    }}
                    className="dd-pdf-page-card"
                    data-page={pageNo}
                  >
                    <div className="dd-pdf-page-header">
                      <span>
                        {lang === 'zh' ? `第 ${pageNo} / ${numPages} 页` : `Page ${pageNo} / ${numPages}`}
                      </span>
                      <span>
                        {pageClaims.length > 0
                          ? lang === 'zh'
                            ? `${pageClaims.length} 处批注`
                            : `${pageClaims.length} comment(s)`
                          : ''}
                      </span>
                    </div>
                    <div
                      className="dd-page-stage"
                      style={{ width: `${baseWidth}px`, height: `${pageHeight}px` }}
                    >
                      <Page
                        pageNumber={pageNo}
                        width={baseWidth}
                        renderTextLayer={true}
                        renderAnnotationLayer={false}
                      />
                      <div className="dd-annotation-layer">
                        {pageClaims.map((claim) => {
                          const cls = decisionClass(claim);
                          const isSel = selectedClaim?.claim_id === claim.claim_id;
                          const anchor = claim.report_anchor || {};
                          const rects =
                            anchor.rects && anchor.rects.length > 0
                              ? anchor.rects
                              : anchor.bbox
                                ? [anchor.bbox]
                                : [];
                          const firstRect = rects[0];
                          return (
                            <div key={claim.claim_id}>
                              {rects.map((rect, rIdx) => {
                                const leftPct = (rect[0] / dims.width) * 100;
                                const topPct = (rect[1] / dims.height) * 100;
                                const widthPct = ((rect[2] - rect[0]) / dims.width) * 100;
                                const heightPct = ((rect[3] - rect[1]) / dims.height) * 100;
                                return (
                                  <div
                                    key={`${claim.claim_id}-r${rIdx}`}
                                    role="button"
                                    tabIndex={0}
                                    aria-label={`Comment #${claimIndexById[claim.claim_id]} ${claimQuote(claim)}`}
                                    className={`dd-rect-highlight ${cls} ${isSel ? 'selected' : ''}`}
                                    style={{
                                      left: `${leftPct}%`,
                                      top: `${topPct}%`,
                                      width: `${Math.max(widthPct, 0.8)}%`,
                                      height: `${Math.max(heightPct, 0.8)}%`,
                                    }}
                                    onClick={() => selectClaim(claim)}
                                    onKeyDown={(e) => {
                                      if (e.key === 'Enter' || e.key === ' ') selectClaim(claim);
                                    }}
                                  />
                                );
                              })}
                              {firstRect ? (
                                <button
                                  type="button"
                                  className={`dd-pin-badge ${cls} ${isSel ? 'selected' : ''}`}
                                  style={{
                                    left: '6px',
                                    top: `${(firstRect[1] / dims.height) * 100}%`,
                                  }}
                                  onClick={() => selectClaim(claim)}
                                >
                                  #{claimIndexById[claim.claim_id]}
                                </button>
                              ) : null}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  </div>
                );
              })}
            </Document>
          ) : (
            <div className="dd-notice-banner">No PDF URL configured in report payload.</div>
          )}
        </section>

        {/* Middle Column: Overall Conclusion Card alongside #1, #2... Comment Cards */}
        <aside className="dd-master-rail" aria-label={t.railTitle}>
          <div className="dd-rail-title">{t.railTitle}</div>
          {report.workflow?.notice ? (
            <div className="dd-notice-banner">{report.workflow.notice}</div>
          ) : null}

          {overall ? (
            <button
              type="button"
              data-testid="overall-conclusion-card"
              className={`dd-comment-card dd-overall-nav-card ${isOverallSelected ? 'selected' : ''}`}
              onClick={() => setSelectedId('__overall__')}
            >
              <div className="dd-comment-head">
                <span className="dd-comment-num">{t.overallKicker}</span>
                <span className="dd-badge neutral">
                  {counts.verified}/{counts.all}
                </span>
              </div>
              <div className="dd-comment-quote">{overall.verdict}</div>
              <div className="dd-comment-meta">
                <span>{t.overallHint}</span>
              </div>
            </button>
          ) : null}

          {visibleClaims.map((claim) => {
            const cls = decisionClass(claim);
            const isSel = !isOverallSelected && selectedClaim?.claim_id === claim.claim_id;
            const evList = claimEvidenceList(claim);
            return (
              <button
                key={claim.claim_id}
                type="button"
                className={`dd-comment-card ${cls} ${isSel ? 'selected' : ''}`}
                onClick={() => selectClaim(claim)}
              >
                <div className="dd-comment-head">
                  <span className="dd-comment-num">
                    #{claimIndexById[claim.claim_id]} · p.{claim.report_anchor?.page || '?'}
                  </span>
                  <span className={`dd-badge ${cls}`}>{decisionLabel(claim, t)}</span>
                </div>
                <div className="dd-comment-quote">{claimQuote(claim)}</div>
                <div className="dd-comment-meta">
                  <span>{claim.parent_claim_id || claim.claim_type || 'claim'}</span>
                  <span>
                    {evList.length} src
                    {claim.calculation ? ' · tool' : ''}
                  </span>
                </div>
              </button>
            );
          })}
        </aside>

        {/* Right Column: Detail Pane for whichever card (Overall or #N) is selected */}
        <section className="dd-detail-column" aria-label={isOverallSelected ? t.overallKicker : t.inspectorKicker}>
          {isOverallSelected && overall ? (
            <div className="dd-peer-card dd-overall-panel" data-testid="overall-conclusion-panel">
              <div className="dd-section-kicker">{t.overallKicker}</div>
              <div className="dd-overall-verdict">{overall.verdict}</div>
              <p className="dd-overall-summary">{overall.summary}</p>
              <div className="dd-kpi-strip">
                <div className="dd-kpi-cell">
                  <div className="dd-kpi-val">{counts.all}</div>
                  <div className="dd-kpi-lbl">{t.totalLbl}</div>
                </div>
                <div className="dd-kpi-cell">
                  <div className="dd-kpi-val" style={{ color: '#047857' }}>{counts.verified}</div>
                  <div className="dd-kpi-lbl">{t.verified}</div>
                </div>
                <div className="dd-kpi-cell">
                  <div className="dd-kpi-val" style={{ color: '#b45309' }}>
                    {counts.abstain + counts.contradicted}
                  </div>
                  <div className="dd-kpi-lbl">{lang === 'zh' ? '存疑/矛盾' : 'Flagged'}</div>
                </div>
                <div className="dd-kpi-cell">
                  <div className="dd-kpi-val" style={{ color: '#1d4ed8' }}>{counts.det}</div>
                  <div className="dd-kpi-lbl">{t.detLbl}</div>
                </div>
              </div>
              {overall.key_findings && overall.key_findings.length > 0 ? (
                <>
                  <div className="dd-detail-heading" style={{ marginTop: 12 }}>{t.findingsLabel}</div>
                  <ul className="dd-overall-list">
                    {overall.key_findings.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                </>
              ) : null}
              {overall.risk_flags && overall.risk_flags.length > 0 ? (
                <>
                  <div className="dd-detail-heading">{t.risksLabel}</div>
                  <ul className="dd-overall-list">
                    {overall.risk_flags.map((item, idx) => (
                      <li key={idx}>{item}</li>
                    ))}
                  </ul>
                </>
              ) : null}
              {overall.approval_recommendation ? (
                <div className="dd-recommendation-box">
                  <strong>{t.recLabel}: </strong>
                  {overall.approval_recommendation}
                </div>
              ) : null}
            </div>
          ) : (
            <div className="dd-peer-card dd-inspector-panel" data-testid="comment-inspector">
              <div className="dd-section-kicker">{t.inspectorKicker}</div>
              {!selectedClaim ? (
                <p>{t.noSelection}</p>
              ) : (
                <>
                  <div className="dd-comment-head">
                    <strong>
                      #{claimIndexById[selectedClaim.claim_id]} · {selectedClaim.claim_id}
                    </strong>
                    <div className="dd-subbar-group">
                      {selectedClaim.parent_claim_id ? (
                        <span className="dd-badge neutral">{selectedClaim.parent_claim_id}</span>
                      ) : null}
                      <span className={`dd-badge ${decisionClass(selectedClaim)}`}>
                        {decisionLabel(selectedClaim, t)}
                      </span>
                    </div>
                  </div>
                  <div className="dd-quote-box">{claimQuote(selectedClaim)}</div>

                  {selectedClaim.question ? (
                    <div className="dd-detail-block">
                      <div className="dd-detail-heading">{t.questionLbl}</div>
                      <div>{selectedClaim.question}</div>
                    </div>
                  ) : null}

                  <div className="dd-detail-block">
                    <div className="dd-detail-heading">
                      {t.reasonLbl} ({selectedClaim.reason_code})
                    </div>
                    <div>{claimReason(selectedClaim)}</div>
                  </div>

                  {selectedClaim.calculation ? (
                    <div className="dd-detail-block">
                      <div className="dd-detail-heading">{t.calcLbl}</div>
                      {Object.entries(selectedClaim.calculation).map(([stage, val]) => {
                        if (!val || typeof val !== 'object') return null;
                        return (
                          <table key={stage} className="dd-calc-table">
                            <tbody>
                              <tr>
                                <th>Stage / Status</th>
                                <td>
                                  {stage}: {val.status || val.origin || 'recorded'}
                                </td>
                              </tr>
                              {val.claim_value !== undefined ? (
                                <tr>
                                  <th>Claim vs Observed</th>
                                  <td>
                                    {val.claim_value} vs {val.observed_value ?? val.value}{' '}
                                    {val.currency || val.unit || ''}
                                  </td>
                                </tr>
                              ) : null}
                              {val.value !== undefined && val.claim_value === undefined ? (
                                <tr>
                                  <th>Value / Formula</th>
                                  <td>
                                    {val.value} {val.formula ? `(${val.formula})` : ''}
                                  </td>
                                </tr>
                              ) : null}
                              {val.locator ? (
                                <tr>
                                  <th>Locator</th>
                                  <td>
                                    {val.locator.document_id} p.{val.locator.page} · raw:{' '}
                                    {val.locator.raw_value}
                                  </td>
                                </tr>
                              ) : null}
                              {val.tool_run_id ? (
                                <tr>
                                  <th>Trace SHA</th>
                                  <td>{val.tool_run_id.slice(0, 16)}…</td>
                                </tr>
                              ) : null}
                            </tbody>
                          </table>
                        );
                      })}
                    </div>
                  ) : null}

                  {selectedClaim.reflection ? (
                    <div className="dd-detail-block">
                      <div className="dd-detail-heading">{t.criticLbl}</div>
                      <div>
                        {t.firstPass}:{' '}
                        <strong>
                          {selectedClaim.reflection.first_pass?.decision || claimStatus(selectedClaim)}
                        </strong>{' '}
                        · {t.reflectionStatus}:{' '}
                        <code>{selectedClaim.reflection.review_status || selectedClaim.reflection.trigger}</code>
                        {' · '}
                        {t.counterIds}: {(selectedClaim.reflection.counter_evidence_ids || []).length}
                      </div>
                    </div>
                  ) : null}

                  <div className="dd-detail-block">
                    <div className="dd-detail-heading">
                      {t.evidenceLbl} ({claimEvidenceList(selectedClaim).length})
                    </div>
                    {claimEvidenceList(selectedClaim).length === 0 ? (
                      <div style={{ color: '#64748b' }}>
                        {lang === 'zh' ? '无充分直接证据引用' : 'No verified source citation'}
                      </div>
                    ) : (
                      claimEvidenceList(selectedClaim).map((ref) => {
                        const ev = report.evidence?.[ref.evidence_id];
                        return (
                          <div key={ref.evidence_id} className="dd-evidence-card">
                            <div className="dd-evidence-src">
                              {ev?.source_file || ev?.document || ref.evidence_id}
                              {ev?.location?.page || ev?.page ? ` · p.${ev?.location?.page || ev?.page}` : ''}
                              {ev?.location?.sheet || ev?.sheet ? ` · ${ev?.location?.sheet || ev?.sheet} r.${ev?.location?.row || ev?.row}` : ''}
                            </div>
                            {ref.quote ? (
                              <div className="dd-evidence-snippet">
                                <strong>Quote:</strong> {ref.quote}
                              </div>
                            ) : null}
                            {ev?.content ? (
                              <div className="dd-evidence-snippet" style={{ marginTop: 4, color: '#475569' }}>
                                {ev.content.slice(0, 320)}
                                {ev.content.length > 320 ? '…' : ''}
                              </div>
                            ) : null}
                          </div>
                        );
                      })
                    )}
                  </div>
                </>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
