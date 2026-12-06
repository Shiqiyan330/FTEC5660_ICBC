const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const project = path.resolve(__dirname, '..');
const build = path.join(project, 'build');
const host = '127.0.0.1';
const port = Number(process.env.PORT || '8765');
const contentTypes = {
  '.css': 'text/css; charset=utf-8',
  '.html': 'text/html; charset=utf-8',
  '.ico': 'image/x-icon',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
};

function validateReviewedObject(payload) {
  if (
    payload?.schema_version !== '2.0'
    || !['en', 'zh'].includes(payload.display_language)
    || !payload.workflow
  ) {
    throw new Error('Select a v2 English or Chinese replay exported with --presentation.');
  }
}

function resolveLocalFile(localRoot, candidatePath, expectedExt) {
  const real = fs.realpathSync(candidatePath);
  const rel = path.relative(localRoot, real);
  if (path.extname(real).toLowerCase() !== expectedExt || path.isAbsolute(rel) || rel.startsWith(`..${path.sep}`)) {
    throw new Error(`File must reside inside .local and end with ${expectedExt}: ${candidatePath}`);
  }
  return real;
}

function collectAllowedResources(primaryFile) {
  const local = fs.realpathSync(path.join(project, '..', '.local'));
  const crypto = require('crypto');
  const queue = [resolveLocalFile(local, primaryFile, '.json')];
  const primaryBytes = fs.readFileSync(queue[0]);
  const primaryPayload = JSON.parse(primaryBytes);
  validateReviewedObject(primaryPayload);

  const jsonRoutes = new Map();
  const pdfRoutes = new Map();
  const seen = new Set();

  const findPdfBySha = (baseDir, fileName, expectedSha) => {
    const candidates = [
      path.join(baseDir, fileName),
      path.join(baseDir, '..', 'pdfs', fileName),
      path.join(baseDir, '..', 'hkmc_case', fileName),
      path.join(local, 'real-credit-demo', 'originals', fileName),
    ];
    for (const cand of candidates) {
      if (!fs.existsSync(cand)) continue;
      const real = resolveLocalFile(local, cand, '.pdf');
      const bytes = fs.readFileSync(real);
      const digest = crypto.createHash('sha256').update(bytes).digest('hex');
      if (!expectedSha || digest === expectedSha) return bytes;
    }
    return null;
  };

  while (queue.length > 0) {
    const file = queue.shift();
    if (seen.has(file)) continue;
    seen.add(file);
    const raw = fs.readFileSync(file);
    const parsed = JSON.parse(raw);
    validateReviewedObject(parsed);
    const baseDir = path.dirname(file);

    if (parsed.report?.pdf_url && parsed.report?.file_name) {
      const route = `/${String(parsed.report.pdf_url).replace(/^\/+/, '')}`;
      const srcSha = (parsed.sources || []).find(s => s.file_name === parsed.report.file_name)?.sha256;
      const expectedSha = parsed.report.sha256 || parsed.document_sha256?.[parsed.report.file_name] || srcSha;
      const pdfBytes = findPdfBySha(baseDir, parsed.report.file_name, expectedSha);
      if (pdfBytes) pdfRoutes.set(route, pdfBytes);
    }

    for (const entry of (parsed.available_cases || [])) {
      if (!entry || typeof entry.url !== 'string') continue;
      const cleanRoute = `/${entry.url.replace(/^\/+/, '')}`;
      const caseFile = path.basename(cleanRoute);
      if (!/^[a-z0-9-]+\.json$/.test(caseFile)) continue;
      const resolved = path.join(baseDir, caseFile);
      if (fs.existsSync(resolved)) {
        const realCase = resolveLocalFile(local, resolved, '.json');
        jsonRoutes.set(cleanRoute, fs.readFileSync(realCase));
        queue.push(realCase);
      }
    }
  }

  return { primaryBytes, jsonRoutes, pdfRoutes };
}

function start(filename) {
  if (!filename) throw new Error('Usage: npm run preview:review -- ../.local/<reviewed-report>.json');
  const { primaryBytes: payload, jsonRoutes, pdfRoutes } = collectAllowedResources(filename);
  const manifest = JSON.parse(fs.readFileSync(path.join(build, 'asset-manifest.json'), 'utf8'));
  const optionalStatic = ['/architecture-performance.html', '/workflow-anatomy.html', '/pdf.worker.min.mjs']
    .filter(route => fs.existsSync(path.join(build, route.slice(1))));
  const assets = new Set([
    '/index.html', '/favicon.ico', '/logo192.png', '/logo512.png', '/manifest.json',
    ...optionalStatic,
    ...Object.values(manifest.files).filter(url => /^\/static\/(?:css|js)\/[\w.-]+\.(?:css|js)$/.test(url)),
  ]);

  const server = http.createServer(async (request, response) => {
    if (request.headers.host !== `${host}:${server.address().port}`) {
      response.writeHead(421).end();
      return;
    }
    if (!['GET', 'HEAD'].includes(request.method)) {
      response.writeHead(405, { Allow: 'GET, HEAD' }).end();
      return;
    }

    const pathname = request.url.split('?')[0];
    const url = pathname === '/' ? '/index.html' : pathname;
    try {
      let bytes = null;
      if (url === '/verification-report.json') bytes = payload;
      else if (jsonRoutes.has(url)) bytes = jsonRoutes.get(url);
      else if (pdfRoutes.has(url)) bytes = pdfRoutes.get(url);
      else if (assets.has(url)) bytes = await fs.promises.readFile(path.join(build, url.slice(1)));
      if (!bytes) {
        response.writeHead(404).end();
        return;
      }
      const ext = path.extname(url).toLowerCase();
      const ctype = ext === '.pdf'
        ? 'application/pdf'
        : ext === '.mjs'
          ? 'text/javascript; charset=utf-8'
          : (contentTypes[ext] || 'application/octet-stream');
      response.writeHead(200, {
        'Cache-Control': 'no-store',
        'Content-Type': ctype,
        'Content-Length': bytes.length,
      }).end(request.method === 'HEAD' ? undefined : bytes);
    } catch (error) {
      response.writeHead(error.code === 'ENOENT' ? 404 : 500).end();
    }
  });
  server.on('error', error => {
    console.error(error.message);
    process.exitCode = 1;
  });
  const listenPort = Number(process.env.PREVIEW_PORT) || port;
  server.listen(listenPort, host, () => {
    console.log(`Reviewed report preview at http://${host}:${server.address().port}`);
  });
}

try {
  start(process.argv[2]);
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
