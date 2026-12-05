# 溯信 · 第五步报告核验网页

页面以 `d94ae29e21c3b0e7d7e14aecd6411a0a4d81e6e8` 的前端设计为基础，复用白色工具栏、居中报告页、点击高亮后的证据气泡和底部来源链接栏。UI 使用英文。页面读取第二步的声明位置和第四步的最终结果，保留模拟信贷报告的 26 段正文及 5 张表格，点击声明后展示状态、复核解释、核验问题和证据。当前数据为 46 条声明、55 个核验问题，来源为 DOCX、PDF 和 Excel。

## 启动

在仓库根目录先导出网页数据：

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/export_verification_web.py data/results/reviewed_query_manifest.json data/results/verification_pipeline_llm_20261018.json --translations data/results/verification_translations.en.json
cd report-generator
npm install
npm start
```

打开 `http://localhost:3002`。`npm start` 和 `npm run build` 会先同步网页 JSON 与原始材料；启动脚本支持 Windows。可以通过环境变量 `PORT` 更换端口。

v2 阅读器支持 `Verified`、`Contradicted`、`Abstain`，可打开表格单元格中的声明和展开重算明细。核验运行器会输出结果文件的 SHA-256。审阅者确认该版本后，用 `python scripts/export_atomic_verification_web.py CASE_MANIFEST ATOMIC_RESULT --prediction-sha256 APPROVED_PREDICTION_SHA256 --source-root APPROVED_SOURCE_DIR` 导出公开或合成案件至 `.local/atomic-verification-report.json`。导出核对结果字节、案件清单、文档指纹、报告位置和证据原文。证据卡区分复算输入与供审阅的引文。默认网站使用历史 Demo。v2 导出用于本地验收，公开原件需完成单独的页图、元数据和分发审阅。

更新第四步结果后，先运行 `python scripts/translate_verification_web.py --input data/results/verification_web.json` 补齐新增中文解释的英文翻译，再使用 `--translations` 重新导出并启动或构建网页。翻译脚本按批次调用 DeepSeek，缓存已完成翻译；导出脚本本身不调用模型。新一轮结果需先不带 `--translations` 导出一次，供翻译脚本读取。原始核验结果保留原文，网页数据只替换解释文字。

```powershell
npm test -- --watchAll=false --runInBand
npm run build
```

生产构建输出到 `build/`。将整个目录交给静态服务器提供，包括 `sources/` 下的材料文件。

## 阅读与核验

- 点击正文的标记文字或段落下方的声明编号，打开证据气泡。相互重叠的声明各自保留编号。
- 状态颜色对应六种 `status`。气泡显示最终结论及独立复核原因，随后展示每个核验问题的结论和引用。
- 默认显示前 5 条已筛选证据。点击“Show more sources”展示剩余证据，点击问题下的证据编号会展开并定位该证据。
- PDF 来源链接使用 `#page=N` 打开文件的对应页。Excel 卡片显示工作表、行号和已有的单元格信息，链接下载原件；浏览器不直接定位 Excel 单元格。
- 工具栏及气泡中的箭头切换声明，同时定位正文。气泡位置随触发文字确定，窄屏限制气泡尺寸并在内部滚动；按 Escape、点击关闭或正文空白处关闭气泡。工具栏支持缩放和报告下载。
- DOCX 表格按原文顺序显示。当前第二步仅抽取正文段落，表格单元格没有单独的声明状态。
- “PDF annotations”保留原有 10 页年报示例、文字或区域高亮、证据气泡、批注编辑和带标注 PDF 导出。切换模式会保留当前选中的核验声明。

## 数据流与接口

```text
reviewed_query_manifest.json + verification_pipeline_llm_20261018.json + 原报告
    → scripts/export_verification_web.py
    → data/results/verification_web.json
    → npm prestart / prebuild
    → public/verification-report.json + public/sources/*
    → VerificationReport.jsx
```

`verification_web.json` 使用 `schema_version: "1.0"`：

| 字段 | 内容与连接方式 |
| --- | --- |
| `report` | 报告标题、文件名、下载链接 |
| `paragraphs` | 原始 `paragraph`、正文及所属 `claim_ids` |
| `blocks` | 段落与表格的原始顺序；表格保留二维 `rows` |
| `display_language` | 英文展示数据标记 `en` |
| `claims` | `claim_id`、原文、最终 `status`、`confidence`、`question_results`、`review`、缺口与冲突 |
| `claims[].evidence` | 已筛选证据的顺序及该声明下的 `support_relation` |
| `evidence` | 按 `evidence_id` 去重的原文、文件、`location`、`url` |
| `sources` | 同步到网页的原始文件列表 |

导出要求第四步标记 `complete: true`，且结果完整覆盖 manifest。重复声明、缺少问题、未知证据引用、正文位置不匹配或同一证据 ID 对应不同原文都会阻止导出。网页使用结果中已完成复核的 `status` 和 `question_results`，不在浏览器重新判断。

`confidence` 保留在数据中。页面通过状态、解释和证据呈现判断依据。完整检索候选和模型调用 trace 留在第四步产物中。英文翻译仅应用于 `claims` 的文字说明；状态、ID、证据正文和原始评估文件不变。

## 文件职责

| 文件 | 职责 |
| --- | --- |
| `../scripts/export_verification_web.py` | 校验连接关系，读取 DOCX 段落及表格，生成网页数据 |
| `../data/results/verification_web.json` | 本轮可重建的网页数据样例 |
| `../scripts/translate_verification_web.py` | 翻译中文解释，按批次缓存，保留 ID、数值和结论 |
| `../data/results/verification_translations.en.json` | 本轮 127 条中文解释的英文翻译缓存 |
| `scripts/sync-report-queries.cjs` | 将数据与三份来源材料复制到 `public/` |
| `scripts/start.cjs` | 设置端口与浏览器选项，启动 CRA |
| `src/App.js` | 核验页面与 PDF 模板之间切换，按需加载 PDF 模块 |
| `src/VerificationReport.jsx` | 报告正文、重叠声明、气泡定位、问题判断、证据与复核详情 |
| `src/VerificationReport.css` | 对原版样式的扩展：状态颜色、报告表格、可滚动气泡和窄屏适配 |
| `src/App.test.js` | 验证状态呈现、证据数量、来源链接、切换和错误重试 |
| 本地 `../tests/test_verification_web_export.py` | 验证导出连接关系、证据去重和 DOCX 表格顺序；`tests/` 已取消 Git 跟踪 |
| `src/PdfViewer.jsx` / `src/App.css` | 沿用 d94ae29 的 PDF 标注模板及样式；UI 文案改为英文 |

`public/verification-report.json` 与 `public/sources/` 为同步产物，通过 `.gitignore` 排除。原始材料仍保存在仓库 `data/`。

## 调整 PDF 标注模板

在 `src/PdfViewer.jsx` 修改 `PDF_URL` 和 `DOC_NAME`。预置高亮使用现有 `public/report_queries-fe.json`。每条高亮可保存原文、页码、批注及 `links: [{label, url}]`。手动编辑仅保留在当前页面会话，刷新后恢复初始配置。

PDF 模板使用 `react-pdf`、`pdfjs-dist`、`react-pdf-highlight-viewer`。`public/pdf.worker.min.mjs` 与当前 `pdfjs-dist` 版本配套。
