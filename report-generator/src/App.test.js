import { fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import App from './App';
import { ReportReader, STATUS } from './VerificationReport';

jest.mock('./PdfViewer', () => () => <div>PDF reader</div>);

function fixture() {
  const evidence = Object.fromEntries(Array.from({ length: 6 }, (_, i) => [`e${i}`, {
    evidence_id: `e${i}`, content: `Source text ${i}`, source_file: i === 0 ? 'annual.pdf' : 'finance.xlsx',
    location: i === 0 ? { page: 14 } : { sheet: 'Balance Sheet', row: i },
    url: i === 0 ? 'sources/annual.pdf#page=14' : 'sources/finance.xlsx',
  }]));
  const claims = Object.keys(STATUS).map((status, i) => ({
    claim_id: `p${i}`, content: i === 1 ? 'revenue' : `The revenue ${i}.`, status,
    evidence: Object.keys(evidence).map(id => ({ evidence_id: id, support_relation: 'supports' })),
    question_results: [{ question_id: `q${i}`, text: `Verification question ${i}`, status, reason: `Question reason ${i}`, evidence_ids: ['e5'] }],
    review: { reason: `Independent review ${i}`, required: status === 'needs_review', disagreements: [] }, missing_information: [], conflicts: [],
  }));
  return {
    schema_version: '1.0', report: { title: 'Credit report', download_url: 'sources/report.docx' }, claims, evidence,
    paragraphs: [{ paragraph: 1, content: 'The revenue 0.', claim_ids: ['p0', 'p1'] }, ...claims.slice(2).map((c, i) => ({ paragraph: i + 2, content: c.content, claim_ids: [c.claim_id] }))],
    blocks: [{ type: 'paragraph', paragraph: 1 }, { type: 'table', rows: [['Amount', 'Year'], ['30', '2026']] }, ...claims.slice(2).map((_, i) => ({ type: 'paragraph', paragraph: i + 2 }))],
  };
}

afterEach(() => { jest.restoreAllMocks(); delete global.fetch; });

test('renders final statuses, full report table and Top5 with precise source links', () => {
  render(<ReportReader report={fixture()} />);
  expect(screen.getByText('6 claims · 6 verification questions')).toBeInTheDocument();
  expect(screen.getByRole('cell', { name: '2026' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p0' }));
  const panel = screen.getByRole('dialog');
  expect(within(panel).getByText('Independent review 0')).toBeInTheDocument();
  expect(within(panel).getByText('Question reason 0')).toBeInTheDocument();
  expect(within(panel).getAllByRole('article')).toHaveLength(5);
  expect(within(panel).getByRole('link', { name: 'annual.pdf ↗' })).toHaveAttribute('href', '/sources/annual.pdf#page=14');
  expect(within(panel).getByText('Sheet: Balance Sheet · Row 1')).toBeInTheDocument();
  fireEvent.click(within(panel).getByRole('button', { name: 'e5' }));
  expect(within(panel).getAllByRole('article')).toHaveLength(6);
  expect(within(panel).getByText('Source text 5')).toBeInTheDocument();
  fireEvent.click(within(panel).getByRole('button', { name: 'Show Top5 only' }));
  expect(within(panel).getAllByRole('article')).toHaveLength(5);
});

test('overlapping claims remain selectable and navigation uses final review statuses', () => {
  render(<ReportReader report={fixture()} />);
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p1' }));
  let panel = screen.getByRole('dialog');
  expect(within(panel).getByText('Independent review 1')).toBeInTheDocument();
  expect(within(panel).getAllByText('Refuted')).toHaveLength(2);
  fireEvent.click(within(panel).getByRole('button', { name: 'Next claim' }));
  panel = screen.getByRole('dialog');
  expect(within(panel).getByText('Independent review 2')).toBeInTheDocument();
  Object.entries(STATUS).forEach(([status, label], i) => {
    fireEvent.click(screen.getByRole('button', { name: `Select claim p${i}` }));
    panel = screen.getByRole('dialog');
    expect(within(panel).getAllByText(label)).toHaveLength(2);
    expect(within(panel).getByText(`Independent review ${i}`)).toBeInTheDocument();
  });
  expect(within(panel).getByRole('button', { name: 'Next claim' })).toBeDisabled();
});

test('load errors can be retried and PDF mode preserves the active claim', async () => {
  global.fetch = jest.fn().mockResolvedValueOnce({ ok: false, status: 503 })
    .mockResolvedValueOnce({ ok: true, json: async () => fixture() });
  render(<App />);
  expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 503');
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await screen.findByText('6 claims · 6 verification questions');
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p1' }));
  fireEvent.click(screen.getByRole('button', { name: 'PDF annotations' }));
  await screen.findByText('PDF reader');
  fireEvent.click(screen.getByRole('button', { name: 'Verification report' }));
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p1' }));
  expect(within(screen.getByRole('dialog')).getByText('Independent review 1')).toBeInTheDocument();
  await waitFor(() => expect(global.fetch).toHaveBeenCalledTimes(2));
});


test('uses the original evidence bubble and source bar, with keyboard dismissal', () => {
  const { container } = render(<ReportReader report={fixture()} />);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  const trigger = screen.getByRole('button', { name: 'Select claim p1' });
  fireEvent.click(trigger);
  expect(screen.getByRole('dialog')).toHaveClass('evidence-bubble');
  expect(container.querySelector('.links-bar')).toHaveTextContent('Source links');
  expect(container.querySelector('.pages-scroll .pages-wrap')).toBeInTheDocument();
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});

test('opens an atomic table claim and shows the calculation and exact cell', () => {
  const report = fixture();
  report.schema_version = '2.0';
  report.claims = [
    { ...report.claims[0], status: 'Verified', question_results: [] },
    {
      ...report.claims[1], claim_id: 'table-claim', content: '30', status: 'Contradicted',
      question_results: [],
      calculation: {
        observation: { expression: '=B2+B3', locator: { document_id: 'finance.xlsx', sheet: 'Balance Sheet', cell: 'B4' } },
        comparison: { operator: '=', claim_value: '30', observed_value: '35', unit: 'HKD', difference: '5', tolerance: '0' },
      },
    },
    { ...report.claims[2], status: 'Abstain', question_results: [], review: { reason: 'Missing source', required: true } },
  ];
  report.paragraphs = [
    { paragraph: 1, content: 'The revenue 0.', claim_ids: ['p0'] },
    { paragraph: 2, content: 'The revenue 2.', claim_ids: ['p2'] },
  ];
  report.blocks = [
    { type: 'paragraph', paragraph: 1 },
    { type: 'table', rows: [['Amount'], ['30']], claim_ids_by_cell: { '2:1': ['table-claim'] } },
    { type: 'paragraph', paragraph: 2 },
  ];
  render(<ReportReader report={report} />);
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p0' }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Next claim' }));
  const calculation = within(screen.getByRole('dialog')).getByRole('region', { name: 'Calculation details' });
  expect(calculation).toHaveTextContent('Observed 35 HKD');
  expect(calculation).toHaveTextContent('Balance Sheet · Cell B4');
  expect(within(screen.getByRole('cell')).getByRole('button', { name: 'View claim table-claim' })).toHaveAttribute('aria-pressed', 'true');
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Next claim' }));
  expect(within(screen.getByRole('dialog')).getByText('Human review required.')).toBeInTheDocument();
});

test('shows a direct PDF disclosure with the original unit and cell location', () => {
  const report = fixture();
  report.claims[0].calculation = {
    observation: {
      raw_value: '1,250',
      locator: {
        document_id: 'annual.pdf', page: 8, bbox: [10, 20, 30, 40],
        row_label: { text: 'Revenue' }, period_header: { text: '2024' },
        scope_header: { text: 'Consolidated' }, unit_header: { text: 'HK$M' },
      },
    },
    comparison: {
      operator: '=', claim_value: '1249', claim_scale: '1000000', observed_scale: '1000000',
      currency: 'HKD', difference: '1000000', tolerance: '0',
    },
  };
  render(<ReportReader report={report} />);
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p0' }));
  const calculation = within(screen.getByRole('dialog')).getByRole('region', { name: 'Calculation details' });
  expect(calculation).toHaveTextContent('Observed 1,250 × 1000000 HKD');
  expect(calculation).toHaveTextContent('Difference 1000000 HKD');
  expect(calculation).toHaveTextContent('Revenue · 2024 · Consolidated · HK$M');
  expect(calculation).toHaveTextContent('Cell bounds in PDF points 10, 20, 30, 40');
  expect(calculation).toHaveTextContent('annual.pdf · Page 8');
});

test('shows the replay scope, official report page, source quote and review trail', async () => {
  const report = fixture();
  report.schema_version = '2.0';
  report.workflow = {
    report_origin: {
      kind: 'Public issuer credit rating report', title: 'Issuer Credit Rating Review',
      issuer_url: 'https://issuer.example.org/report.pdf', date: '2026-06-01',
    },
    reviewed_claims: 1,
    claim_selection: 'One selected quantitative claim.',
    stages: [
      { label: 'Source indexing', status: 'Complete', detail: 'One supporting document indexed.' },
      { label: 'Counter-evidence review', status: 'Complete', detail: 'The financial check was repeated.' },
    ],
    claim_anchors: { p0: { page: 3, url: 'https://issuer.example.org/report.pdf#page=3' } },
    notice: 'The replay covers the selected claim.',
  };
  report.evidence.e0.content = 'The source quotes revenue of 35.';
  const sourceUrl = 'https://issuer.example.org/annual.pdf#page=14';
  report.evidence.e0.url = sourceUrl;
  report.claims = [{
    ...report.claims[0], status: 'Verified', question_results: [],
    evidence: [{ evidence_id: 'e0', support_relation: 'disclosed_value', quote: 'revenue of 35' }],
    review: { reason: 'The reported value matches the source.', required: false },
    calculation: {
      observation: { tool_run_id: 'observation-1' },
      comparison: { operator: '=', claim_value: '35', observed_value: '35', unit: 'HKD', difference: '0', tolerance: '0', tool_run_id: 'comparison-1' },
    },
    calculation_trace_ids: ['comparison-1', 'recheck-1'],
    reflection: {
      review_status: 'tools_replayed', trigger: 'high_materiality', tool_replay_matches: true,
      first_pass: { decision: 'Verified' },
    },
  }];
  report.paragraphs = [{ paragraph: 1, content: 'The revenue 0.', claim_ids: ['p0'] }];
  report.blocks = [{ type: 'paragraph', paragraph: 1 }];
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => report });
  render(<App />);
  const overview = await screen.findByRole('region', { name: 'Credit verification replay' });
  expect(screen.queryByRole('button', { name: 'PDF annotations' })).not.toBeInTheDocument();
  expect(global.fetch).toHaveBeenCalledTimes(1);
  expect(within(overview).getByText('Issuer Credit Rating Review')).toBeInTheDocument();
  expect(within(overview).getByText('One selected quantitative claim.')).toBeInTheDocument();
  expect(within(overview).getByText('The replay covers the selected claim.')).toBeInTheDocument();
  expect(within(overview).getByRole('list', { name: 'Replay stages' })).toHaveTextContent('One supporting document indexed.');
  expect(screen.getByText('1 reviewed claim')).toBeInTheDocument();
  expect(screen.getByRole('link', { name: 'Open original rating report ↗' })).toHaveAttribute('href', 'https://issuer.example.org/report.pdf');
  const reviewedClaims = within(overview).getByRole('navigation', { name: 'Reviewed claims' });
  fireEvent.click(within(reviewedClaims).getByRole('button', { name: 'The revenue 0. Verified' }));
  const panel = within(screen.getByRole('dialog'));
  expect(panel.getByRole('link', { name: 'Original rating report · Page 3 ↗' })).toHaveAttribute('href', 'https://issuer.example.org/report.pdf#page=3');
  expect(panel.getByRole('link', { name: 'annual.pdf ↗' })).toHaveAttribute('href', sourceUrl);
  const sourceLinkName = { name: 'annual.pdf · Page 14 ↗' };
  expect(panel.getByRole('link', sourceLinkName)).toHaveAttribute('href', sourceUrl);
  expect(within(screen.getByRole('contentinfo')).getByRole('link', sourceLinkName)).toHaveAttribute('href', sourceUrl);
  expect(panel.getByText('revenue of 35')).toBeInTheDocument();
  const review = panel.getByRole('region', { name: 'Counter-evidence review' });
  expect(review).toHaveTextContent('Initial decision Verified · Final decision Verified');
  expect(review).toHaveTextContent('The financial check reproduced the initial result.');
  const traces = within(panel.getByText('Tool trace IDs').closest('details'));
  expect(traces.getAllByRole('listitem', { hidden: true }).map(item => item.textContent)).toEqual([
    'observation-1', 'comparison-1', 'recheck-1',
  ]);
});

test('gives an abstained claim a next check without reporting a calculation failure', () => {
  const report = fixture();
  report.schema_version = '2.0';
  report.claims[0] = {
    ...report.claims[0], status: 'Abstain', evidence: [], question_results: [],
    review: { reason: 'A replayable comparison is required.', required: true, next_check: 'Confirm the fiscal year and unit.' },
    reflection: { review_status: 'model_unavailable', tool_replay_matches: false },
  };
  render(<ReportReader report={report} />);
  fireEvent.click(screen.getByRole('button', { name: 'Select claim p0' }));
  const panel = within(screen.getByRole('dialog'));
  expect(panel.getByText('Confirm the fiscal year and unit.', { exact: false })).toBeInTheDocument();
  expect(panel.getByText('Semantic review unavailable')).toBeInTheDocument();
  expect(panel.queryByText(/financial check did not reproduce/)).not.toBeInTheDocument();
});
