const fs = require('node:fs');
const path = require('node:path');

const project = path.resolve(__dirname, '..');
const root = path.resolve(project, '..');
const publicDir = path.join(project, 'public');
const sourcesOut = path.join(publicDir, 'sources');
const casesOut = path.join(publicDir, 'dd-cases');

fs.mkdirSync(sourcesOut, { recursive: true });
fs.mkdirSync(casesOut, { recursive: true });

const demoCasesDir = path.join(root, 'data', 'demo-cases');
const defaultV2 = path.join(demoCasesDir, 'credit-memo-dd-report.json');

if (fs.existsSync(defaultV2)) {
  fs.copyFileSync(defaultV2, path.join(publicDir, 'verification-report.json'));

  const jsonFiles = fs.readdirSync(demoCasesDir).filter(name => name.endsWith('.json'));
  for (const name of jsonFiles) {
    fs.copyFileSync(path.join(demoCasesDir, name), path.join(casesOut, name));
  }

  const demoSourcesDir = path.join(demoCasesDir, 'sources');
  if (fs.existsSync(demoSourcesDir)) {
    for (const pdfName of fs.readdirSync(demoSourcesDir)) {
      if (pdfName.endsWith('.pdf')) {
        fs.copyFileSync(path.join(demoSourcesDir, pdfName), path.join(sourcesOut, pdfName));
      }
    }
  }
  console.log(`Synced v2 default case (credit-memo-dd-report.json) and ${jsonFiles.length} demo cases.`);
} else {
  const source = path.join(root, 'data', 'results', 'verification_web.json');
  if (!fs.existsSync(source)) {
    throw new Error('Missing verification_web.json or data/demo-cases/credit-memo-dd-report.json');
  }
  const payload = JSON.parse(fs.readFileSync(source, 'utf8'));
  if (payload.display_language !== 'en') {
    throw new Error('Expected English display_language in verification_web.json');
  }
  fs.copyFileSync(source, path.join(publicDir, 'verification-report.json'));
  for (const item of payload.sources) {
    if (path.basename(item.file_name) !== item.file_name) throw new Error('Invalid source filename');
    fs.copyFileSync(path.join(root, 'data', item.file_name), path.join(sourcesOut, item.file_name));
  }
  console.log(`Synced v1 report with ${payload.claims.length} claims and ${payload.sources.length} sources.`);
}
