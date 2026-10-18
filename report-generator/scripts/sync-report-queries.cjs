const fs = require('node:fs');
const path = require('node:path');

const project = path.resolve(__dirname, '..');
const root = path.resolve(project, '..');
const source = path.join(root, 'data', 'results', 'verification_web.json');
if (!fs.existsSync(source)) {
  throw new Error('缺少 verification_web.json。请先运行 scripts/export_verification_web.py。');
}
const payload = JSON.parse(fs.readFileSync(source, 'utf8'));
if (payload.display_language !== 'en') {
  throw new Error('请使用 --translations data/results/verification_translations.en.json 导出英文网页数据。');
}
const publicDir = path.join(project, 'public');
fs.copyFileSync(source, path.join(publicDir, 'verification-report.json'));
fs.mkdirSync(path.join(publicDir, 'sources'), { recursive: true });
for (const item of payload.sources) {
  if (path.basename(item.file_name) !== item.file_name) throw new Error('材料文件名不能包含路径');
  fs.copyFileSync(path.join(root, 'data', item.file_name), path.join(publicDir, 'sources', item.file_name));
}
console.log(`已同步 ${payload.claims.length} 条核验结果和 ${payload.sources.length} 份原始材料。`);
