# 搜索模块

将原始材料加载为带来源位置的证据单元，结合 Qwen embedding API 与 `rank-bm25` 检索报告片段对应的证据，输出供溯源字典和 HTML Demo 使用的 `supporting` 列表。

## 安装与配置

在仓库根目录执行：

```powershell
conda create -n FTEC5660_ICBC python=3.12 pip -y
conda activate FTEC5660_ICBC
pip install -e ".[dev]"
```

按根目录 `.env.example` 配置 `.env`：

```dotenv
QWEN_API_KEY=your_api_key
QWEN_EMBEDDING_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1/
QWEN_EMBEDDING_MODEL=text-embedding-v4
```

## 数据流

1. `load_file` 或 `load_directory` 读取 CSV、XLSX、XLS、PDF、TXT、DOCX 材料；DOCX 读取正文段落。
2. 每个表格数据行、PDF 页或文本段落生成一个 `Evidence`，保留来源文件和位置。
3. `EvidenceSearcher.add` 每批 10 条调用 embedding API 建立内存向量索引，并使用 `BM25Okapi` 建立关键词索引。
4. `search` 对查询执行向量搜索和 BM25 匹配，归一化分数后加权排序，返回前 `top_k` 条证据。

默认向量权重为 `0.65`，BM25 权重为 `0.35`；通过 `dense_weight` 调整。关键词处理保留英文单词、数字及中文单字。

`QueryPlanner` 默认使用原始查询。传入 LangChain chat model 后，使用 `QUERY_PLANNER_PROMPT` 扩展查询；同一证据在各查询中的两路分数分别取最大值，再进行融合。

## 使用示例

在仓库根目录运行以下代码。报告作为查询输入，原始材料作为检索证据。

```python
import os

from dotenv import load_dotenv
from provenance_search import EvidenceSearcher
from provenance_search.loaders import load_directory
from provenance_search.searcher import QwenEmbedder

load_dotenv()
evidence = load_directory("data")
evidence = [item for item in evidence if item.source_file != "Simulation3031_Credit_Assessment.docx"]
searcher = EvidenceSearcher(
    QwenEmbedder(
        api_key=os.environ["QWEN_API_KEY"],
        base_url=os.environ["QWEN_EMBEDDING_BASE_URL"],
        model=os.getenv("QWEN_EMBEDDING_MODEL", "text-embedding-v4"),
    )
)
searcher.add(evidence)
result = searcher.search("企业资产负债率为42%", top_k=3)
```

## 输出与位置

返回字典包含 `query`、`planned_queries` 和 `supporting`。空证据库返回 `query` 与空 `supporting`。

| 字段 | 含义 |
| --- | --- |
| `evidence_id` | 证据标识 |
| `content` | 数据行或原文片段 |
| `source_file` / `source_type` | 来源文件名及类型 |
| `location` | PDF 页码、TXT 段落序号，或表格工作表与行号 |
| `score` | 融合分数 |
| `dense_score` / `sparse_score` | 向量与 BM25 分数 |
| `rank` | 从 1 开始的排序位置 |

CSV、Excel 数据行号从 2 开始，PDF 页码与 TXT 段落序号从 1 开始。调用方将返回结果关联到报告片段标识，即可形成项目 README 中的溯源字典。

## 测试

根目录 `tests/` 和 `test/` 由 `.gitignore` 排除，以下离线测试命令使用本地保留的测试代码。

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python -m pytest -q -p no:cacheprovider
$env:PYTHONIOENCODING = "utf-8"
conda run --no-capture-output -n FTEC5660_ICBC python scripts/verify_remote_search.py
```

离线测试使用仓库中的真实 `data/0303_financials.xlsx` 与 `data/Simulation3031_Credit_Assessment.docx`，覆盖跨工作表证据 ID 唯一性、来源位置及报告段落加载。

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/verify_remote_search.py
```

`verify_remote_search.py` 使用 `data/03031.pdf` 与 `data/0303_financials.xlsx` 建立证据库，调用 Qwen embedding API 检查四个财务指标能否进入前五条结果，并使用模拟信贷报告的实际段落执行查询。运行前需要在 `.env` 设置 Qwen API 配置；结果写入 `data/results/remote_search.json`。

第四步完整核验可运行：

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/run_verification_pipeline.py data/results/reviewed_query_manifest.json --output data/results/verification_pipeline_llm.json
```

该运行器位于 `claim_verification`，依次完成支持/反驳/缺口检索、证据筛选、确定性检查、`status` 判断和独立复核。默认每个问题检索 20 条候选，调用方可通过 `top_k` 调整；默认结果只保留最终结果和筛选证据，前端仍只展示 Top5；需要排错时使用 `--trace` 保存完整中间数据。

## LLM 核验 Pipeline 设计

第四步的 LangChain 编排方案见 [LLM核验Pipeline方案.md](LLM核验Pipeline方案.md)。该方案保留第二步生成 `claim` 和 `review_questions` 的职责，新增 `claim_verification` 模块，依次执行问题级检索、证据筛选、确定性规则检查、大模型判断和独立模型复核。默认检索 20 条候选证据，再筛选 5–10 条；Top5 仅用于前端展示。

## 按版面检索

`load_layout_file` 为 PDF 正文块、可识别的财务年份列、表格行及脚注保留页码和边界框。PDF 坐标使用未旋转页面的左上角点坐标，`display_transform` 用于映射到旋转后的页面。Excel 证据保留工作表、原行、具体单元格和表头。有公式的单元格保留公式及缓存值，检索正文标识其待重算状态。对于已经经过案件权限及上传策略检查的材料，调用方传入 `approved_bytes`，解析器使用同一份已批准字节。

`LayoutEvidenceSearcher` 按 PDF 页融合 BM25、可选文本向量及可选视觉排名，RRF 起始值为 60。候选页按文本匹配定位到证据块，同页后续候选块逐渐降权，让更多候选页进入前列。Excel 保留单独配额。只有视觉匹配的页保留页锚点和人工查看标记。`UtilityReranker` 可使用规则或经过授权的模型，分别记录效用和支持、反驳方向。候选的 `location.retrieval` 保存通道排名、降级原因和效用分，显示层按证据 ID 归并时只使用稳定的定位字段。

v2 的 `--pdf-page-bm25` 启用整页原生文字 BM25，供消融使用。页内正文与脚注一起参与父页排名，正文未命中的页可由匹配块或表行补入。候选返回带坐标的原始块、表行或待查看的页锚点。每页先提交一个证据位置，未满时补同页证据，保留非 PDF 候选配额。设计沿用先检索父文档再定位局部证据的做法，另加精确财务表行验收，覆盖原论文实验排除的表格。开发回放中该模式改善了页级指标，太古收入行仍未命中。[DHR §3.5](https://aclanthology.org/2021.findings-emnlp.19.pdf#page=5)

视觉融合消融可加 `--preserve-workbook-ranks`。使用同一组已算出的文本分数，保留 Excel 行在纯文本 Top20 的位置，其余位置按融合后的顺序填充。开发结果记录在[架构验收](../research/Agent架构验收.md)，运行此对照时关闭效用重排。

对明确询问意见类型的查询，若候选命中独立核数师报告的意见标题，系统可在同一原件、页和栏内补入紧邻标题且唯一匹配的意见正文。保留原始块坐标、候选上限和 Excel 配额。该规则覆盖可识别的原生文本结构，跨页、分段或歧义版式仍按原检索路径处理。参见[架构验收](../research/Agent架构验收.md)中的开发样本测试。

`--primary-statement-scope` 和 `--primary-statement-scope-sha256` 可一起启用合并损益表候选补位。运营方在查看系统排名之前批准本地 JSON，保存 `case_id` 及 `reports`。每份报告写入 `source_file`、`document_sha256`、`issuer_id`、`audited_name`、`issuer_aliases`、`fiscal_year`、`page`、`title_bbox` 和 `periods`，年度列分别记录 `year` 与 `bbox`。页码从 1 开始，坐标使用 PyMuPDF 原始点坐标并保留三位小数。范围清单只标记原件中的主表位置及年度列。

加载时校验案件、文件指纹、书签、核数师报告中的发行人、主表标题与年度单位框。试点限 12 月 31 日年结且主表用 `HK$M` 的损益表。查询须明确只问一个发行人、年度和四类直接披露之一，即收入、销售成本、毛利或经营溢利。唯一匹配的原表行可补入一个支持候选位置；出现歧义时沿用已有排名。货币、口径与金额继续由独立的核验规则处理。

### 本地多语文本向量

安装 `[dense]` 可选依赖后，可用 `--dense-model .local/models/multilingual-e5-small` 启用 v2 文本向量。模型目录需要 `model_quantized.onnx` 和 `tokenizer.json`。本地 ONNX CPU 会话只读取显式提供的模型目录。默认每批 24 段，每段最多 384 Token。运行 JSON 记录模型文件的 SHA-256 和编码依赖版本。

首轮对照采用 [Multilingual E5 技术报告](https://arxiv.org/abs/2402.05672)及[参考模型的编码协议](https://huggingface.co/intfloat/multilingual-e5-small)。分别给查询、文档添加 `query:` 和 `passage:`，按注意力掩码平均池化，再归一化。CPU INT8 基线采用 [Xenova ONNX 转换版](https://huggingface.co/Xenova/multilingual-e5-small/tree/761b726dd34fb83930e26aab4e9ac3899aa1fa78)。这一步用于在同一模型下比较旧索引和布局索引。金融微调需使用另经批准的训练样本，并以未见发行人验证。

视觉分支使用 `ColQwenEncoder`。部署前准备本地模型目录和锁定版本。完整的 Sentence Transformers 模型目录直接传给 `model_path`，独立 PEFT adapter 需要额外提供对应的 `base_model_path`。ViDoRe 3B 和 T-Systems 多语 3B 使用 ColPali Engine 时，按原模型卡指定 `query_prefix="Query: "`。Qwen 处理器以像素预算控制图像块数量，可设为 196、384 或 768 做对照。ColModernVBERT 的 Idefics3 处理器使用原生切片，运行 JSON 分别记录请求值、实际限制方式和页面向量形状。持久缓存必须提供案件范围，并按授权范围、原件指纹、模型配置和渲染版本定位。默认部署可仅启用 BM25，后续在具备权重、设备和授权的环境中逐路启用。

## 离线检索消融

使用同一批查询及人工证据定位，分别保存现有检索、加布局、加视觉、加重排的有序候选 ID。评估脚本读取旧 `results[].candidates[].evidence_id`，也接受内部新产物 `results[].candidates[]` 的有序字符串列表。新旧 ID 粒度变化时，用通用的人工证据 ID 对齐。同一证据首次出现后，重复位置计为零分并占原有名额。对齐文件是一份 `{"run_evidence_id": "canonical_gold_id"}` 映射，粒度须与 gold 一致。

```powershell
python scripts/evaluate_retrieval_ablation.py gold.json `
  --run baseline=data/results/retrieval_reviewed_final.json `
  --run layout=layout_candidates.json --alignment layout=layout_id_alignment.json `
  --split blind --output retrieval_metrics.json
```

`gold.json` 顶层为 `queries`，每项包含 `query_id`、`report_id`、`issuer_id`、`split` 及 `relevance`。`relevance` 按通用证据 ID 标注效用等级 0–3。脚本拒绝报告或发行人跨开发、校准与盲测集，并要求每个运行覆盖指定分割中的全部问题。Recall@20 和 nDCG@5 对有正相关金标的问题取平均，另报告全部问题、报告、发行人和用于计分的问题数量。旧样例可用于回归，独立盲测另需不同发行人的人工金标。

在 `exact_relevance` 中用块、表行或单元格 ID 标出精确证据，生成 `exact_recall_at_20` 和 `exact_ndcg_at_5`。效用等级 2 和 3 进入可核验证据召回。`required_evidence_groups` 列出可替代的充分证据组，Top20 集齐任意一组算命中。`mandatory_counter_evidence` 列出标注员确认的应查反证，使用运行器 `--retrieval-output` 记录的 `counter_candidates` 计算召回与全齐备率。显式空列表计为未命中。有标注但缺列表时，汇总值为缺测，同时报告有列表的查询数。`--exact-alignment` 只允许经过核对的同一物理位置一对一映射。评测沿用独立标注支持事实及推导证据的做法，并增加错期、错口径和反证标注。[FinQA §4.2 和 §5.1](https://aclanthology.org/2021.emnlp-main.300.pdf#page=5)
