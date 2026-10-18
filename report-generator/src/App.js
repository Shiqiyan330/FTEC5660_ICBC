import { lazy, Suspense, useState } from 'react';
import VerificationReport from './VerificationReport';
import './App.css';

const PdfViewer = lazy(() => import('./PdfViewer'));

function App() {
  const [view, setView] = useState('verification');
  return (
    <div className="application">
      <header className="toolbar application-toolbar">
        <div className="toolbar-left"><span className="brand-dot" /><div>
          <div className="brand-title">SourceTrust · Report Reader</div>
          <div className="doc-name">VTech Holdings Limited · Credit assessment and source evidence</div>
        </div></div>
        <nav className="toolbar-right" aria-label="Reading mode">
          <button className={`tool-btn ${view === 'verification' ? 'active' : ''}`} aria-pressed={view === 'verification'} onClick={() => setView('verification')}>Verification report</button>
          <button className={`tool-btn ${view === 'pdf' ? 'active' : ''}`} aria-pressed={view === 'pdf'} onClick={() => setView('pdf')}>PDF annotations</button>
        </nav>
      </header>
      <div className="application-view" hidden={view !== 'verification'}><VerificationReport /></div>
      {view === 'pdf' && <div className="application-view"><Suspense fallback={<p role="status">Loading PDF reader…</p>}><PdfViewer /></Suspense></div>}
    </div>
  );
}

export default App;
