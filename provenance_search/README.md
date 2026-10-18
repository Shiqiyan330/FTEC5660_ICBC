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
