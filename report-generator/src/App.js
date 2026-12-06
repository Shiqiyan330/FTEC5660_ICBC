import { lazy, Suspense, useCallback, useState } from 'react';
import VerificationReport from './VerificationReport';
import './App.css';

const PdfViewer = lazy(() => import('./PdfViewer'));
const DueDiligencePdfViewer = lazy(() => import('./DueDiligencePdfViewer'));

function initialReportUrl() {
  if (typeof window === 'undefined') return '';
  const caseParam = new URLSearchParams(window.location.search).get('case') || '';
  if (/^[a-z0-9-]+$/.test(caseParam)) {
    return `dd-cases/${caseParam}-dd-report.json`;
  }
  return '';
}

function App() {
  const [view, setView] = useState('verification');
  const [isReplay, setIsReplay] = useState(false);
  const [pdfReport, setPdfReport] = useState(null);
  const [reportUrl, setReportUrl] = useState(initialReportUrl);
  const handleReportData = useCallback((data) => {
    setIsReplay(Boolean(data?.workflow));
    setPdfReport(data?.report?.file_type === 'pdf' ? data : null);
  }, []);
  const showPdf = !isReplay && view === 'pdf';
  const perfHref = `${(process.env.PUBLIC_URL || '').replace(/\/$/, '')}/architecture-performance.html`;
  return (
    <div className="application">
      <header className="toolbar application-toolbar">
        <div className="toolbar-left"><span className="brand-dot" /><div>
          <div className="brand-title">SourceTrust · Report Reader</div>
          <div className="doc-name">Credit reports and source evidence</div>
        </div></div>
        <nav className="toolbar-right" aria-label="Reading mode">
          <a className="tool-btn" style={{ textDecoration: 'none' }} href={perfHref} target="_blank" rel="noreferrer">Architecture &amp; Benchmarks</a>
          {!isReplay ? <>
            <button className={`tool-btn ${view === 'verification' ? 'active' : ''}`} aria-pressed={view === 'verification'} onClick={() => setView('verification')}>Verification report</button>
            <button className={`tool-btn ${view === 'pdf' ? 'active' : ''}`} aria-pressed={view === 'pdf'} onClick={() => setView('pdf')}>PDF annotations</button>
          </> : null}
        </nav>
      </header>
      <div className="application-view" hidden={showPdf || Boolean(pdfReport)}>
        <VerificationReport onReplayLoaded={setIsReplay} onReportData={handleReportData} reportUrl={reportUrl} />
      </div>
      {pdfReport && !showPdf ? (
        <div className="application-view">
          <Suspense fallback={<p role="status">Loading annotated PDF viewer…</p>}>
            <DueDiligencePdfViewer report={pdfReport} onSwitchCase={setReportUrl} />
          </Suspense>
        </div>
      ) : null}
      {showPdf ? <div className="application-view"><Suspense fallback={<p role="status">Loading PDF reader…</p>}><PdfViewer /></Suspense></div> : null}
    </div>
  );
}

export default App;
