import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { pdfjs } from 'react-pdf';
import { PdfHighlighter, downloadHighlightedPdf } from 'react-pdf-highlight-viewer';
import 'react-pdf-highlight-viewer/dist/react-pdf-highlight-viewer.css';
import 'react-pdf/dist/Page/TextLayer.css';
import 'react-pdf/dist/Page/AnnotationLayer.css';

// PDF.js worker：放在 public/ 下由静态服务器提供（CRA 推荐做法）
pdfjs.GlobalWorkerOptions.workerSrc = `${process.env.PUBLIC_URL || ''}/pdf.worker.min.mjs`;

// 原始报告：report-generator/03031-1-10.pdf 已复制到 public/ 由前端直接加载
const PDF_URL = `${process.env.PUBLIC_URL || ''}/03031-1-10.pdf`;
const DOC_NAME = 'VTech Holdings Limited Annual Report 2026 (00303.HK · 10 pages)';

// 高亮配色盘
const PALETTE = ['#ffeb3b', '#a7f3d0', '#bfdbfe', '#fecaca', '#fbcfe8'];

// 前端测试数据沿用 report_queries.json 的 report / paragraph_count / queries 结构。
// report_section 是报告章节；PDF 定位使用独立的 page_number，避免将章节误当页码。
const REPORT_QUERIES_URL = `${process.env.PUBLIC_URL || ''}/report_queries-fe.json`;
const highlightsFromQueries = (queries) => queries.map((query, index) => ({
  id: query.query_id,
  pageNumber: query.page_number,
  content: query.query,
  comment: query.report_desc || '',
  color: query.color || PALETTE[index % PALETTE.length],
  links: query.links || [],
}));

const DEFAULT_LINKS = [
  { label: 'VTech Investor Relations', url: 'https://www.vtech.com/en/investor-relations' },
  { label: '2026 Annual Report PDF', url: 'https://www.vtech.com/en/investor-relations/financial-information/annual-report' },
  { label: 'HKEXnews', url: 'https://www.hkexnews.hk/index.htm' },
];

let uid = 100;
const nextId = () => `hl-${++uid}`;

export default function PdfViewer() {
  const [numPages, setNumPages] = useState(0);
  const [pageNumber, setPageNumber] = useState(1);
  const [scale, setScale] = useState(1.0);
  const [highlights, setHighlights] = useState([]);
  const [color, setColor] = useState(PALETTE[0]);
  const [areaMode, setAreaMode] = useState(false);
  const [active, setActive] = useState(null); // { id, content, comment, links, rect }
  const [editing, setEditing] = useState(null); // 正在编辑的高亮 id
  const [draft, setDraft] = useState(null); // 编辑草稿 { comment, links }
  const [exporting, setExporting] = useState(false);
  const [loadError, setLoadError] = useState(null);

  const scrollRef = useRef(null);
  const highlightsRef = useRef(highlights);
  useEffect(() => {
    highlightsRef.current = highlights;
  }, [highlights]);

  // prestart / prebuild 将 data/results 中的前端 JSON 同步到 public。
  useEffect(() => {
    const controller = new AbortController();
    (async () => {
      try {
        const response = await fetch(REPORT_QUERIES_URL, { signal: controller.signal });
        if (!response.ok) throw new Error(`Unable to load highlights (${response.status})`);
        const data = await response.json();
        if (!Array.isArray(data.queries)) throw new Error('Highlight data is missing the queries array');
        setHighlights(highlightsFromQueries(data.queries));
      } catch (err) {
        if (err.name !== 'AbortError') setLoadError(String(err.message || err));
      }
    })();
    return () => controller.abort();
  }, []);

  // 单独解析一次文档获取总页数。
  // 注意：不要向 PdfHighlighter 传 onLoadSuccess —— 库会用透传的 DocumentProps 覆盖其内部
  // 用于生成页面的 onLoadSuccess，导致所有页面都不渲染。
  useEffect(() => {
    let cancelled = false;
    let task = null;
    (async () => {
      try {
        task = pdfjs.getDocument(PDF_URL);
        const doc = await task.promise;
        if (!cancelled) setNumPages(doc.numPages);
        doc.destroy();
      } catch (err) {
        if (!cancelled) setLoadError(String((err && err.message) || err));
      }
    })();
    return () => {
      cancelled = true;
      if (task) task.destroy();
    };
  }, []);

  // 取高亮记录的链接：记录里有 links 字段（可为空数组）就用它；没有则退回默认链接
  const linksFor = (hl) =>
    hl && Array.isArray(hl.links) ? hl.links : DEFAULT_LINKS;

  // —— 划选文字/区域保存后触发：给新高亮补 id / 颜色 / 链接 ——
  const handleHighlightAdd = useCallback(
    (hl) => {
      setHighlights((prev) => [
        ...prev,
        {
          ...hl,
          id: hl.id || nextId(),
          color: hl.color || color,
          links: hl.links || [],
        },
      ]);
    },
    [color]
  );

  // —— 点击高亮 → 气泡 ——
  // 库渲染结构：文本高亮 = <mark>（内嵌于文字层 <span>，首段带 id）；
  // 区域高亮 = 带内联背景色的 <div>（id + data-comment）。
  const handlePageClick = useCallback((e) => {
    // 排除库自带的“添加批注”浮层、气泡自身及控件
    if (e.target.closest('#pdf-highlight-popover')) return;
    if (e.target.closest('.evidence-bubble')) return;
    if (e.target.closest('button, input, textarea, a')) return;
    // 正在划选文字时不做气泡
    if (window.getSelection && window.getSelection().toString().length > 0) return;

    let el = null;
    let kind = null; // 'text' | 'area'

    const mark = e.target.closest('mark');
    if (mark) {
      el = mark;
      kind = 'text';
    } else {
      const area = e.target.closest('div[data-comment], div[style*="background-color"]');
      if (area && area.style && area.style.backgroundColor &&
          area.style.backgroundColor !== '' && area.style.backgroundColor !== 'transparent') {
        el = area;
        kind = 'area';
      }
    }
    if (!el) {
      // 兼容旧结构：span 直接带内联背景色
      const span = e.target.closest('span');
      if (span) {
        const bg = span.style.backgroundColor;
        if (bg && bg !== '' && bg !== 'transparent') {
          el = span;
          kind = 'text';
        }
      }
    }
    if (!el) return;

    const id = el.id || null;
    const rawText = (el.textContent || '').trim();
    // 优先按 id 关联；区域高亮无正文，用记录里的 comment 展示
    const matched =
      (id && highlightsRef.current.find((h) => h.id === id)) ||
      highlightsRef.current.find((h) => h.content === rawText) ||
      null;
    const content = kind === 'area'
      ? matched?.content || matched?.comment || 'Area highlight'
      : rawText;
    const comment = matched?.comment || el.getAttribute('data-comment') || null;
    const hlId = id || (matched && matched.id) || null;

    const r = el.getBoundingClientRect();

    setActive({
      id: hlId,
      content,
      comment,
      links: linksFor(matched),
      // 直接记录高亮元素在视口中的真实位置，气泡按它绝对定位
      rect: { top: r.top, left: r.left, width: r.width, height: r.height, bottom: r.bottom },
    });
  }, []);

  const closeBubble = useCallback(() => {
    setActive(null);
    setEditing(null);
    setDraft(null);
  }, []);

  // 点击页面空白处关闭气泡
  useEffect(() => {
    if (!active) return;
    const onDown = (e) => {
      if (e.target.closest('.evidence-bubble')) return;
      if (e.target.closest('mark, div[data-comment], div[style*="background-color"]')) return;
      closeBubble();
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [active, closeBubble]);

  // 滚动 / 缩放时关闭气泡，避免错位
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const onScroll = closeBubble;
    el.addEventListener('scroll', onScroll, { passive: true });
    return () => el.removeEventListener('scroll', onScroll);
  }, [scale, numPages, closeBubble]);

  // 缩放变化 / 窗口尺寸变化时关闭气泡，防止按旧位置显示
  useEffect(() => {
    closeBubble();
  }, [scale, closeBubble]);

  useEffect(() => {
    const onResize = closeBubble;
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [closeBubble]);

  // —— Edit highlight：批注文字 + 底部链接 ——
  const startEdit = useCallback(() => {
    if (!active) return;
    const rec =
      highlightsRef.current.find((h) => h.id === active.id) ||
      highlightsRef.current.find((h) => h.content === active.content) ||
      null;
    if (!rec) return;
    setDraft({
      comment: rec.comment || '',
      links: (rec.links && rec.links.length ? rec.links : []).map((l) => ({ ...l })),
    });
    setEditing({ id: rec.id });
  }, [active]);

  const setDraftComment = useCallback((value) => {
    setDraft((d) => (d ? { ...d, comment: value } : d));
  }, []);

  const setDraftLink = useCallback((index, field, value) => {
    setDraft((d) =>
      d ? { ...d, links: d.links.map((l, i) => (i === index ? { ...l, [field]: value } : l)) } : d
    );
  }, []);

  const addDraftLink = useCallback(() => {
    setDraft((d) => (d ? { ...d, links: [...d.links, { label: '', url: '' }] } : d));
  }, []);

  const removeDraftLink = useCallback((index) => {
    setDraft((d) => (d ? { ...d, links: d.links.filter((_, i) => i !== index) } : d));
  }, []);

  const saveEdit = useCallback(() => {
    if (!editing || !draft) return;
    const links = draft.links.filter((l) => l.url && l.url.trim());
    setHighlights((prev) =>
      prev.map((h) =>
        h.id === editing.id ? { ...h, comment: draft.comment, links } : h
      )
    );
    setActive((a) =>
      a && a.id === editing.id ? { ...a, comment: draft.comment, links } : a
    );
    setEditing(null);
    setDraft(null);
  }, [editing, draft]);

  const cancelEdit = useCallback(() => {
    setEditing(null);
    setDraft(null);
  }, []);

  const zoomIn = () => setScale((s) => Math.min(2.5, +(s + 0.2).toFixed(2)));
  const zoomOut = () => setScale((s) => Math.max(0.5, +(s - 0.2).toFixed(2)));

  const goPrev = () => setPageNumber((p) => Math.max(1, p - 1));
  const goNext = () => setPageNumber((p) => Math.min(numPages, p + 1));

  const clearHighlights = () => setHighlights([]);

  const exportPdf = async () => {
    setExporting(true);
    try {
      await downloadHighlightedPdf({
        file: PDF_URL,
        highlights,
        fileName: 'annotated-report.pdf',
        highlightOpacity: 0.35,
        renderScale: 2,
      });
    } catch (err) {
      console.error('Export failed:', err);
      alert('Export failed. Check the browser console for details.');
    } finally {
      setExporting(false);
    }
  };

  // 气泡定位：以高亮元素在视口中的真实矩形为锚点，position: fixed 绝对定位。
  // 高亮上/下空间不足时自动换边，箭头始终指向高亮文字。
  const bubbleStyle = useMemo(() => {
    if (!active) return {};
    const { rect } = active;
    const bubbleW = 340;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    let left = rect.left + rect.width / 2 - bubbleW / 2;
    left = Math.max(12, Math.min(vw - bubbleW - 12, left));
    // 上方空间不足时放下方；下方也放不下时退回上方
    const wantBelow = rect.top < 190;
    const belowFits = rect.bottom + 14 + 240 <= vh;
    const placeBelow = wantBelow && belowFits;
    return {
      position: 'fixed',
      left,
      top: placeBelow ? rect.bottom + 14 : rect.top - 12,
      transform: placeBelow ? 'translateY(0)' : 'translateY(-100%)',
      className: placeBelow ? 'below' : '',
      zIndex: 10000,
    };
  }, [active]);

  return (
    <div className="viewer-shell">
      {/* 顶部工具栏 */}
      <header className="toolbar">
        <div className="toolbar-left">
          <span className="brand-dot" />
          <div>
            <div className="brand-title">SourceTrust · PDF Report Reader</div>
            <div className="doc-name">{DOC_NAME}</div>
          </div>
        </div>

        <div className="toolbar-right">
          {/* Highlight color */}
          <div className="color-group" title="Highlight color">
            {PALETTE.map((c) => (
              <button
                key={c}
                className={`swatch ${color === c ? 'active' : ''}`}
                style={{ background: c }}
                onClick={() => setColor(c)}
                aria-label={`Color ${c}`}
              />
            ))}
          </div>

          <span className="divider" />

          {/* 划选模式提示 / 区域模式 */}
          <button
            className={`tool-btn ${areaMode ? 'active' : ''}`}
            onClick={() => setAreaMode((v) => !v)}
            title="Drag to highlight a chart or scanned area"
          >
            {areaMode ? 'Area highlight: on' : 'Area highlight: off'}
          </button>

          <span className="divider" />

          {/* 缩放 */}
          <div className="zoom-group">
            <button className="tool-btn" onClick={zoomOut} title="Zoom out">−</button>
            <span className="zoom-label">{Math.round(scale * 100)}%</span>
            <button className="tool-btn" onClick={zoomIn} title="Zoom in">＋</button>
          </div>

          <span className="divider" />

          {/* 翻页 */}
          <div className="page-group">
            <button className="tool-btn" onClick={goPrev} disabled={pageNumber <= 1} title="Previous page">‹</button>
            <span className="zoom-label">{numPages ? `${pageNumber} / ${numPages}` : '—'}</span>
            <button className="tool-btn" onClick={goNext} disabled={pageNumber >= numPages} title="Next page">›</button>
          </div>

          <span className="divider" />

          <button className="tool-btn" onClick={clearHighlights} title="Clear all highlights">
            Clear highlights
          </button>
          <button className="tool-btn primary" onClick={exportPdf} disabled={exporting} title="Download the PDF with highlights">
            {exporting ? 'Exporting…' : 'Export highlighted PDF'}
          </button>
        </div>
      </header>

      {/* 页面区 */}
      <div
        className="pages-scroll"
        ref={scrollRef}
        onClick={handlePageClick}
      >
        <div className="pages-wrap">
          <PdfHighlighter
            file={PDF_URL}
            highlights={highlights}
            defaultHighlightColor={color}
            enableAreaSelection={areaMode}
            onHighlightAdd={handleHighlightAdd}
            pageProps={{ scale }}
            onLoadError={(e) => setLoadError(String((e && e.message) || e))}
            loading={<div className="loading">Loading report…</div>}
          />
          {loadError && (
            <div className="load-error">Unable to load: {loadError}</div>
          )}
          <div className="page-caption">Click a highlight to view evidence. Select text or an area to add a highlight.</div>
        </div>

        {/* 点击高亮后弹出的Evidence：正文在上，链接在底部；可点“编辑”修改文字并插入链接 */}
        {active && (
          <div className={`evidence-bubble ${bubbleStyle.className || ''}`} style={bubbleStyle}>
            <div className="bubble-head">
              <span className="bubble-pin" />
              {editing && editing.id === active.id ? 'Edit highlight' : 'Evidence'}
              <button
                className="bubble-edit-btn"
                onClick={startEdit}
                title="Edit comment and links"
              >
                Edit
              </button>
              <button className="bubble-close" onClick={closeBubble} aria-label="Close">✕</button>
            </div>

            {editing && editing.id === active.id && draft ? (
              <div className="bubble-edit">
                <textarea
                  className="edit-text"
                  value={draft.comment}
                  onChange={(e) => setDraftComment(e.target.value)}
                  placeholder="Comment shown with this highlight…"
                  rows={3}
                />
                <div className="edit-links-title">Source links</div>
                {draft.links.map((l, i) => (
                  <div className="edit-link-row" key={i}>
                    <input
                      className="edit-link-label"
                      value={l.label}
                      placeholder="Link label"
                      onChange={(e) => setDraftLink(i, 'label', e.target.value)}
                    />
                    <input
                      className="edit-link-url"
                      value={l.url}
                      placeholder="https://…"
                      onChange={(e) => setDraftLink(i, 'url', e.target.value)}
                    />
                    <button className="edit-link-del" onClick={() => removeDraftLink(i)} aria-label="Delete link">✕</button>
                  </div>
                ))}
                <button className="edit-link-add" onClick={addDraftLink}>+ Add link</button>
                <div className="edit-actions">
                  <button className="tool-btn" onClick={cancelEdit}>Cancel</button>
                  <button className="tool-btn primary" onClick={saveEdit}>Save</button>
                </div>
              </div>
            ) : (
              <>
                <div className="bubble-quote">“{active.content}”</div>
                {active.comment && <div className="bubble-text">{active.comment}</div>}
                <div className="bubble-links">
                  {(active.links || []).map((l) => (
                    <a key={l.url} href={l.url} target="_blank" rel="noreferrer">
                      {l.label} ↗
                    </a>
                  ))}
                  {(!active.links || active.links.length === 0) && (
                    <span className="bubble-links-empty">No links. Select Edit to add one.</span>
                  )}
                </div>
              </>
            )}
          </div>
        )}
      </div>

      {/* 底部链接栏 */}
      <footer className="links-bar">
        <span className="links-title">Source links</span>
        <div className="links-list">
          {(active ? active.links || [] : DEFAULT_LINKS).map((l) => (
            <a key={l.url} href={l.url} target="_blank" rel="noreferrer">
              {l.label} ↗
            </a>
          ))}
        </div>
        <span className="links-hint">
          {active
            ? active.links && active.links.length
              ? `Selected highlight: ${active.content.slice(0, 22)}…`
              : 'No links for this highlight. Select Edit to add one.'
            : 'Select a highlight to view its source links'}
        </span>
      </footer>
    </div>
  );
}
