import { fireEvent, render, screen } from '@testing-library/react';
import DueDiligencePdfViewer from './DueDiligencePdfViewer';

jest.mock('react-pdf', () => ({
  pdfjs: { GlobalWorkerOptions: { workerSrc: '' } },
  Document: ({ children }) => <div data-testid="mock-pdf-document">{children}</div>,
  Page: ({ pageNumber }) => <div data-testid={`mock-pdf-page-${pageNumber}`}>PDF Page {pageNumber}</div>,
}));

const samplePdfPayload = {
  schema_version: '2.0',
  case_id: 'hkmc-native-credit-pdf',
  display_language: 'en',
  workflow: { mode: 'atomic_v2' },
  report: {
    file_name: 'lianhe-hkmc-2025-10-17-confirmed.pdf',
    title: 'HKMC Credit Rating Report',
    file_type: 'pdf',
    pdf_url: 'sources/lianhe-hkmc-2025-10-17-confirmed.pdf',
    sha256: 'abc1234567890',
    page_sizes: {
      '1': { width: 595, height: 842 },
      '2': { width: 595, height: 842 },
    },
  },
  overall_conclusion: {
    verdict: 'CONDITIONAL — 3 ITEMS REQUIRE CREDIT OFFICER REVIEW',
    summary: 'Core ownership, HK$12B capital injection, and 19.9% CAR are verified against HKMC FY2024 statements, while historical baselines and absence claims abstain.',
    key_findings: ['100% HKSAR ownership via Exchange Fund verified.'],
    risk_flags: ['Revolving Credit Facility 2020 baseline not present in supplied excerpts.'],
    approval_recommendation: 'Proceed to Credit Committee with governance and RCF baseline confirmations attached.',
  },
  claims: [
    {
      claim_id: 'hkmc-car-2024',
      parent_claim_id: 'capital',
      claim_type: 'derived_ratio',
      high_materiality: true,
      content: 'HKMC recorded a healthy capital adequacy ratio of 19.9% in 2024',
      question: 'Did HKMC record a CAR of 19.9% in 2024?',
      status: 'Verified',
      reason_code: 'located_support',
      review: { reason: 'Confirmed by HKMC FY2024 Consolidated Financial Statements p.4.' },
      evidence: [{ evidence_id: 'ev-car-1', quote: 'Capital adequacy ratio stood at 19.9% at 31 December 2024.', support_relation: 'supports' }],
      calculation_trace_ids: ['trace-car'],
      calculation: {
        car_check: {
          status: 'pass',
          claim_value: '19.9',
          observed_value: '19.9',
          unit: '%',
          tool_run_id: 'trace-car-0001',
        },
      },
      reflection: {
        round: 1,
        trigger: 'high_materiality',
        review_status: 'assessed',
        counter_evidence_ids: ['ev-car-2'],
        first_pass: { decision: 'Verified' },
      },
      report_anchor: {
        page: 2,
        block: 3,
        bbox: [40, 120, 420, 155],
        rects: [[40, 120, 420, 138], [40, 139, 260, 155]],
      },
    },
    {
      claim_id: 'hkmc-rcf-80b',
      parent_claim_id: 'liquidity',
      claim_type: 'borrower_fact',
      high_materiality: true,
      content: 'increasing Revolving Credit Facility to HKD80 billion from HKD30 billion in 2020.',
      question: 'Are both HKD80B and 2020 HKD30B baseline proven?',
      status: 'Abstain',
      reason_code: 'unsupported_or_conflicting',
      review: { reason: 'HKD80 billion confirmed, but 2020 baseline of HKD30 billion absent in excerpts.' },
      evidence: [],
      calculation_trace_ids: [],
      calculation: null,
      reflection: null,
      report_anchor: {
        page: 1,
        block: 19,
        bbox: [40, 500, 460, 530],
        rects: [[40, 500, 460, 530]],
      },
    },
  ],
  evidence: {
    'ev-car-1': {
      evidence_id: 'ev-car-1',
      document: 'hkmc-fy2024-consolidated-statements.pdf',
      page: 4,
      content: 'Capital adequacy ratio stood at 19.9% at 31 December 2024.',
    },
  },
  paragraphs: [],
};

test('renders standalone overall report conclusion and PDF Word-style annotations', () => {
  render(<DueDiligencePdfViewer report={samplePdfPayload} />);

  const overallCard = screen.getByTestId('overall-conclusion-card');
  expect(overallCard).toBeInTheDocument();
  const overallPanel = screen.getByTestId('overall-conclusion-panel');
  expect(overallPanel).toHaveTextContent('Overall Report Conclusion');
  expect(overallPanel).toHaveTextContent('CONDITIONAL — 3 ITEMS REQUIRE CREDIT OFFICER REVIEW');
  expect(overallPanel).toHaveTextContent('Revolving Credit Facility 2020 baseline');

  // Word-style comment pin badges and highlight rects on native PDF pages
  expect(screen.getByTestId('mock-pdf-page-1')).toBeInTheDocument();
  expect(screen.getByTestId('mock-pdf-page-2')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '#1' })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: '#2' })).toBeInTheDocument();

  // Click comment #2 in the margin rail -> right detail pane switches to comment inspector
  fireEvent.click(screen.getByRole('button', { name: '#2' }));
  const inspector = screen.getByTestId('comment-inspector');
  expect(inspector).toHaveTextContent('hkmc-rcf-80b');
  expect(inspector).toHaveTextContent('2020 baseline of HKD30 billion absent');

  // Click standalone Overall Conclusion card -> right detail pane switches back to Overall Conclusion
  fireEvent.click(screen.getByTestId('overall-conclusion-card'));
  expect(screen.getByTestId('overall-conclusion-panel')).toBeInTheDocument();

  // Switch UI language to Chinese cleanly
  fireEvent.click(screen.getByRole('button', { name: '中文' }));
  expect(screen.getByTestId('overall-conclusion-panel')).toHaveTextContent('报告整体性结论（单列）');
});
