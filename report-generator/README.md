# 溯信 · PDF 报告阅读器（模板）

在 CRA（React 19）前端工程中，基于 **`react-pdf` + `pdfjs-dist` + `react-pdf-highlight-viewer`**
（npm 上流行度高、维护活跃、评价好的 PDF 渲染/标注方案）实现的 PDF 阅读模板：

- 加载原始 PDF 并渲染为可交互页面
- 拖动划选文字 → 添加文字高亮；开启「区域高亮」后可拖拽框选图表/扫描页
- **点击高亮 → 弹出证据气泡**：气泡内展示被高亮原文 + 批注文字，**气泡底部展示来源链接**
- **气泡内「编辑」**：修改批注文字，插入/删除/编辑链接（label + url），保存后气泡与底部链接栏实时同步
- 顶部工具栏：高亮配色、缩放、翻页、清空高亮
- 「导出带高亮 PDF」：把高亮以原生标注烧录进 PDF 并下载
- 底部常驻来源链接栏

## 快速开始

```bash
npm install
npm start          # http://localhost:3002（端口见 package.json 的 start 脚本）
npm run build      # 产物输出到 build/
```

## 模板使用说明（三个地方可改）

### 1. 更换 PDF

把目标 PDF 放入 `public/`，然后在 `src/PdfViewer.jsx` 顶部修改：

```js
const PDF_URL = `${process.env.PUBLIC_URL || ''}/你的文件.pdf`;
const DOC_NAME = '文档标题（备注）';
```

> `public/` 下的文件由静态服务器直接提供；本地原始 PDF 复制进 `public/` 即可被前端加载。
> 文字高亮依赖 PDF 文字层（文本型 PDF 正常；纯扫描件请用「区域高亮」）。

### 2. 配置预置高亮（示例数据）

`src/PdfViewer.jsx` 的 `SEED_HIGHLIGHTS` 数组，字段含义：

| 字段 | 说明 |
| --- | --- |
| `id` | 高亮唯一标识，用于关联气泡里的来源链接 |
| `pageNumber` | 页码（从 1 开始） |
| `content` | 需要高亮的原文（与 PDF 文本层逐字一致，大小写敏感；单词间距可自动容差） |
| `color` | 高亮颜色（可选，默认取工具栏当前颜色） |
| `comment` | 气泡里展示的批注文字 |
| `links` | 气泡底部与页面底部链接栏展示的链接：`[{ label, url }]`（可选） |

清空 `SEED_HIGHLIGHTS`（`[]`）即得到“无预置高亮”的空白模板，用户可自行划选添加。

### 3. 配置气泡底部的来源链接

每条高亮记录自带的 `links: [{ label, url }]` 数组决定其气泡底部与页面底部链接栏展示的链接；
气泡内点「编辑」可随时修改批注文字、增删改链接并保存（保存仅作用于当前会话内存，刷新恢复初始配置）。
未配置 `links` 的高亮使用 `DEFAULT_LINKS`；`links: []` 时气泡显示“暂无链接 · 点‘编辑’插入”。

## 技术栈与版本

| 包 | 作用 | 版本 |
| --- | --- | --- |
| `react-pdf` | React 组件化渲染 PDF（基于 pdf.js） | ^10.5.0 |
| `pdfjs-dist` | PDF 解析与文本层（高亮匹配依赖文本层） | 5.4.296 |
| `react-pdf-highlight-viewer` | 高亮渲染、划选交互、带标注 PDF 导出 | ^1.3.1 |

> `pdf.worker.min.mjs` 已复制到 `public/`，与 `pdfjs-dist` 版本配套；`PdfViewer.jsx` 中
> `pdfjs.GlobalWorkerOptions.workerSrc` 指向该本地文件（避免依赖 unpkg CDN）。

## 目录

```
public/
  pdf.worker.min.mjs     # PDF.js worker（版本与 pdfjs-dist 配套）
  03031-1-10.pdf         # 示例原始报告（VTech 年报 2026 / 00303.HK，10 页）
src/
  PdfViewer.jsx          # 模板主组件：加载 PDF + 高亮 + 气泡 + 编辑/链接
  App.css                # 布局、证据气泡与编辑表单样式
docs-preview-evidence-bubble.png  # 交付预览：气泡视图
docs-preview-edit-form.png        # 交付预览：编辑表单
```
