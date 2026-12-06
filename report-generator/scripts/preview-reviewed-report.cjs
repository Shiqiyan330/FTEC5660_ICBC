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

function reviewedPayload(filename) {
  const local = fs.realpathSync(path.join(project, '..', '.local'));
  const report = fs.realpathSync(filename);
  const relative = path.relative(local, report);
  if (path.extname(report) !== '.json' || path.isAbsolute(relative) || relative.startsWith(`..${path.sep}`)) {
    throw new Error('Select a reviewed JSON file from the repository .local directory.');
  }
  const bytes = fs.readFileSync(report);
  const payload = JSON.parse(bytes);
  if (payload?.schema_version !== '2.0' || payload.display_language !== 'en' || !payload.workflow) {
    throw new Error('Select a v2 English replay exported with --presentation.');
  }
  return bytes;
}

function start(filename) {
  if (!filename) throw new Error('Usage: npm run preview:review -- ../.local/<reviewed-report>.json');
  const payload = reviewedPayload(filename);
  const manifest = JSON.parse(fs.readFileSync(path.join(build, 'asset-manifest.json'), 'utf8'));
  const assets = new Set([
    '/index.html', '/favicon.ico', '/logo192.png', '/logo512.png', '/manifest.json',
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
      const bytes = url === '/verification-report.json'
        ? payload
        : assets.has(url) && await fs.promises.readFile(path.join(build, url.slice(1)));
      if (!bytes) {
        response.writeHead(404).end();
        return;
      }
      response.writeHead(200, {
        'Cache-Control': 'no-store',
        'Content-Type': contentTypes[path.extname(url)],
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
  server.listen(port, host, () => {
    console.log(`Reviewed report preview at http://${host}:${server.address().port}`);
  });
}

try {
  start(process.argv[2]);
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
