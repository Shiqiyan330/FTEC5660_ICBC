# 第五步网页对接记录

第四步本轮结果已提交为 `ae1102a test(verification): record completed status evaluation`。第五步读取 `verification_pipeline_llm_20261018.json`，使用最终复核后的声明状态及问题判断。界面以 `d94ae29e21c3b0e7d7e14aecd6411a0a4d81e6e8` 为设计基础，直接复用 `App.css` 的白色工具栏、居中报告页、证据气泡与底部来源链接栏。UI 及核验解释使用英文。

本次网页数据包含 26 段正文、5 张 DOCX 表格、46 条声明、55 个问题、92 条去重证据。状态分布为：已支持 24 条、已反驳 2 条、部分支持 8 条、证据不足 12 条、证据冲突 0 条、需复核 0 条。

## 逐文件改动

| 文件 | 改动与作用 |
| --- | --- |
| `scripts/export_verification_web.py` | 连接第二步 manifest、第四步最终结果与原报告。校验声明和问题覆盖、正文位置、证据引用及证据 ID 一致性。保留 DOCX 表格与段落的原始顺序。生成证据文件链接及 PDF 页码。 |
| `data/results/verification_web.json` | 保存本轮网页数据。证据正文按 ID 去重；每条声明单独保留证据顺序和支持或反驳关系。 |
| `tests/test_verification_web_export.py` | 增加 11 项导出测试，覆盖错配拒绝、证据去重、来源链接及 DOCX 表格顺序。 |
| `report-generator/src/App.js` | 默认打开核验报告；增加 PDF 模式切换。PDF 模块按需加载，核验页面保留当前选择。 |
| `report-generator/src/VerificationReport.jsx` | 增加正文与原版证据气泡的结果对接。支持六种状态、重叠声明选择、前后导航、逐问题判断、独立复核解释、证据缺口和冲突。默认展示 Top5；证据引用可展开并定位卡片。 |
| `report-generator/src/VerificationReport.css` | 扩展原版样式，增加状态颜色、表格、证据卡片与气泡内部滚动。窄屏限制气泡尺寸；Escape 关闭并返回触发按钮焦点。 |
| `report-generator/src/App.test.js` | 替换 CRA 默认测试。验证六种状态、重叠声明、Top5 展开、来源定位、加载重试及模式切换后的选择保留。 |
| `report-generator/scripts/sync-report-queries.cjs` | 在启动和构建前，将网页 JSON 和三份原始材料复制到 `public/`。材料文件名不能包含路径。 |
| `report-generator/scripts/start.cjs` | 使用 Node 设置 `PORT` 和 `BROWSER`，支持 Windows 启动，默认端口 3002。 |
| `report-generator/package.json` | 启动命令改为 Node 脚本，沿用 `prestart`、`prebuild` 同步入口。 |
| `report-generator/.gitignore` | 排除自动同步的 `public/verification-report.json` 与 `public/sources/`。 |
| `report-generator/public/index.html` | 页面语言改为英文，更新 SourceTrust 标题和说明。 |
| `report-generator/public/manifest.json` | 应用名称更新为 SourceTrust。 |
| `report-generator/public/report_queries-fe.json` | 将原 PDF 模板的 7 条批注与来源链接名称改为英文。 |
| `report-generator/src/PdfViewer.jsx` | 保留原版阅读、高亮和批注交互；将按钮、提示、错误和无障碍标签改为英文。 |
| `scripts/translate_verification_web.py` | 分批翻译缓存解释，按原始字符串保存译文；不重新生成核验结论。 |
| `data/results/verification_translations.en.json` | 本轮 127 条中文解释的英文译文，供导出时替换展示文字。 |
| `report-generator/README.md` | 写明导出、启动、构建、交互、数据接口及文件职责。说明 Excel 通过位置文字与原件下载提供定位。 |
| `README.md` | 同步第四步核验流程、第五步数据接口与交互，更新已完成任务及后续表格声明抽取任务。 |
| `data/results/web_integration_20261018.md` | 保存本次逐文件说明与验证记录。 |

## 验证结果

| 检查 | 结果 |
| --- | --- |
| `python -m pytest tests/test_verification_web_export.py -q -p no:cacheprovider` | 11 项通过 |
| `npm test -- --watchAll=false --runInBand` | 4 项通过 |
| `npm run build` | 生产构建成功 |
| 上一版中文布局的真实浏览器逐条核对 | 46/46 条声明的状态、问题文本和默认展示证据数与 JSON 一致；此记录不代表最终英文气泡的浏览器复测 |
| 三份来源文件的 HTTP HEAD 请求 | PDF、Excel、DOCX 均为 200 |
| 原有 PDF 模板 | 年报页面及预置高亮正常加载 |
| 最终英文页面桌面复测 | 页面、英文核验解释和证据气泡已加载；1280 × 900 预览已保存，用户确认设计一致 |
| 浏览器运行错误 | 未记录错误 |
| 上一版中文布局的 390 × 844 检查 | 页面无横向溢出；最终英文气泡的窄屏复测待完成 |
| `git diff --check` | 无空白格式错误 |

前一版浏览器检查确认页面与数据一致。英文气泡改版已通过自动交互测试与生产构建。自动审批服务恢复后，已打开本地英文页面并保存展开气泡的桌面预览；用户确认设计一致并要求提交。最终英文版的逐条浏览器核对和窄屏复测未继续执行。核验准确率沿用本轮评估：问题级 46/55，83.64%；声明级代理指标 36/46，78.26%。本次对接未重新运行核验 pipeline；DeepSeek 仅用于翻译缓存解释。英文数据中的状态、声明 ID、问题 ID、证据引用及原始证据保持一致。

## 预览与当前入口

- 本地页面：`http://localhost:3002`。
- 英文桌面预览：`data/results/verification-web-en-desktop.png`。
- 此前中文桌面预览：`data/results/verification-web-desktop.png`。
- 手机预览：`data/results/verification-web-mobile.png`。

`verification-web-desktop.png` 和 `verification-web-mobile.png` 记录此前中文侧栏布局；英文桌面图记录本次气泡布局。浏览器看到的证据链接使用 `public/sources/` 下的完整原件。DOCX 表格已有正文展示；表格单元格的声明抽取留在第二步后续任务中。

## 本次一并保存的本地运行文件

用户要求提交本地全部更改，因此保留以下尚未入库的运行材料：

- `retrieval_reviewed_final.json`、`retrieval_reviewed_final2.json`、`retrieval_reviewed_run.json`、`retrieval_reviewed_run2.json`：各次检索候选，供回溯筛选输入。
- `verification_pipeline_fallback.json`、`verification_pipeline_llm.json`、`verification_pipeline_llm_smoke.json`、`verification_pipeline_llm_top20.json`、`verification_pipeline_structural_smoke.json`：此前完整运行、回退及 smoke 检查输出。
- `verification_pipeline_llm_20261017.json`、`verification_pipeline_llm_20261017.partial.json`、`verification_pipeline_llm_20261017_fixed.json`、`verification_pipeline_llm_20261017_fixed_smoke.json`、`verification_pipeline_llm_20261018_retry.json`：协议修复前后及失败请求补跑结果。
- `ground_truth_eval_llm_20261017.json`、`ground_truth_eval_llm_20261017_fixed.json`、`status_report_20261017.md`：对应阶段的评估记录。
- `run_status_20261017.py`、`evaluate_status_20261017.py`、`retry_failed_status_20261018.py`、`finalize_status_20261018.py`、`retry_failed_manifest_20261018.json`：运行、评估、补跑及合并脚本和输入。
- 根目录 `.gitignore`：排除 `.pytest-tmp/` 与 `pytest-cache-files-*/` 测试缓存。

提交信息：`feat(report): integrate verification using original reader design`。用户已确认本地提交。
