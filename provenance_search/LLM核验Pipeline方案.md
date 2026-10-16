# 第四步 LLM 核验 Pipeline 方案

## 1. 范围和职责

第二步已经生成 `claim` 和初始 query。第四步不再次拆解声明。第四步只处理以下流程：

```text
claim + review_questions
    -> 多路检索
    -> 大模型证据筛选
    -> 代码规则检查
    -> 大模型判断
    -> 独立大模型复核
    -> 核验结果
```

建议新增 `claim_verification` 包。该包负责 LangChain 编排、结构化输出、工具调用和复核。`provenance_search` 继续负责证据加载、向量检索和 BM25 检索。两者通过 `RetrieverAdapter` 对接。

## 2. 总体架构

```mermaid
flowchart TD
    A[第二步输出 claim] --> B[VerificationPipeline]
    A2[review_questions] --> B
    B --> C[QuestionSearchPipeline]
    C --> D[RetrieverAdapter]
    D --> E[20-40 个候选证据]
    E --> F[EvidenceSelectionPipeline]
    F --> G[5-10 条证据]
    G --> H[DeterministicChecks]
    H --> I[JudgementPipeline]
    I --> J[status + reasons + evidence_ids]
    J --> K[ReviewPipeline]
    K --> L[最终结果或 needs_review]
    M[MemoryStore] --> K
    N[搜索、计算、来源查询 Tools] --> C
    N --> F
    N --> K
```

每条 Pipeline 都有独立输入、输出和错误边界。`VerificationPipeline` 只负责顺序编排和合并结果。

## 3. 输入和输出契约

### 3.1 输入

```json
{
  "claim_id": "claim_001",
  "claim": "2023 年公司营业收入为 100 亿元，同比增长 20%。",
  "review_questions": [
    {"question_id": "q_subject", "type": "subject", "text": "主体是否为该公司？"},
    {"question_id": "q_period", "type": "period", "text": "数据是否属于 2023 年？"},
    {"question_id": "q_value", "type": "value", "text": "营业收入是否为 100 亿元？"},
    {"question_id": "q_relation", "type": "relation", "text": "同比增长是否为 20%？"}
  ],
  "source_scope": {"files": [], "period": "2023"}
}
```

`review_questions` 由第二步提供。第四步直接信任这些问题，不重复校验或重写问题，也不生成新的声明。

### 3.2 输出

```json
{
  "claim_id": "claim_001",
  "status": "supported",
  "confidence": 0.86,
  "question_results": [
    {
      "question_id": "q_value",
      "status": "supported",
      "evidence_ids": ["evidence_023"],
      "reason": "证据明确给出 2023 年营业收入为 100 亿元。"
    }
  ],
  "evidence": [
    {"evidence_id": "evidence_023", "support_relation": "supports", "selected": true}
  ],
  "missing_information": [],
  "conflicts": [],
  "review": {"required": false, "reason": null}
}
```

允许的 `status` 为：

```text
supported | refuted | partially_supported | insufficient_evidence
conflicting_evidence | needs_review
```

## 4. 四个独立 Pipeline

### 4.1 QuestionSearchPipeline

输入一个 `claim` 和一组 `review_questions`。对每个问题建立三类查询：

1. **支持查询**：查找直接支持声明的原文、表格或公式。
2. **反驳查询**：查找相反数值、不同期间、不同主体或否定表述。
3. **缺口查询**：查找缺少单位、期间、条件或计算口径的证据。

每个问题调用 `RetrieverAdapter.search(query, top_k=40)`。内部保留 20–40 个候选。Top5 只用于展示，不用于最终判断。

检索结果保留 `evidence_id`、来源文件、位置、分数和 query 类型。第四步直接信任第二步提供的 `review_questions`，不重复校验或重写问题。

### 4.2 EvidenceSelectionPipeline

大模型接收 claim、问题、候选证据和检索元数据。模型为每条候选证据输出：

```text
supports | refutes | relevant_but_insufficient | irrelevant | conflict
```

筛选要求：

- 选择 5–10 条证据。
- 每个问题至少保留一条候选，或明确标记缺口。
- 同一来源的重复片段合并。
- 优先保留原始材料、正式报表和可定位的表格单元格。
- 保留支持、反驳和冲突证据，不只保留相似文本。
- 证据必须带 `evidence_id`，模型不能自行创建来源或位置。

选择器可以使用 LangChain `with_structured_output(EvidenceSelection)`。候选过长时先按分数、来源类型和 MMR 做代码预筛，再交给模型。

### 4.3 JudgementPipeline

判断模型只接收：claim、review_questions、筛选后的证据、代码检查结果和冲突信息。模型输出每个问题的判断，再聚合总体 `status`。

聚合规则：

- 所有必要问题支持，且没有冲突：`supported`。
- 任一必要问题被可靠证据反驳：`refuted`。
- 部分必要问题支持，部分问题缺证据或被反驳：`partially_supported`。
- 没有足够证据完成必要问题：`insufficient_evidence`。
- 支持证据和反驳证据同时成立，且无法按期间、主体或口径消解：`conflicting_evidence`。
- 证据足够但模型输出、规则检查或来源可信度存在异常：`needs_review`。

模型负责解释和填写 `status`。数值、期间、单位和公式检查由代码完成，并作为不可修改的输入传给模型。

### 4.4 ReviewPipeline

复核模型使用独立模型配置。它不能直接复用判断模型的隐藏推理。它接收完整的结构化中间结果，并可调用：

- `MemoryStore`：已确认的来源、公司别名、会计口径和历史核验结果。
- `SourceLookupTool`：按 `source_file` 和 `location` 读取原文。
- `ArithmeticTool`：重新计算同比、比率和单位换算。
- `ConflictSearchTool`：搜索支持和反驳证据的遗漏来源。

复核模型需要回答：证据是否真的支持结论、是否存在遗漏的必要问题、冲突是否可解释、最终标签是否需要降级。复核失败或两个模型结论不一致时，输出 `needs_review`，并保留分歧原因。

## 5. LangChain 编排骨架

```python
from langchain_core.runnables import RunnableLambda


class VerificationPipeline:
    def __init__(self, search_pipeline, selector, checks, judge, reviewer):
        self.search_pipeline = search_pipeline
        self.selector = selector
        self.checks = checks
        self.judge = judge
        self.reviewer = reviewer

    def invoke(self, request: VerificationRequest) -> VerificationResult:
        search_result = self.search_pipeline.invoke(request)
        selected = self.selector.invoke({**request.model_dump(), **search_result})
        checks = self.checks.run(request.claim, selected["evidence"])
        judgement = self.judge.invoke({
            **request.model_dump(),
            "evidence": selected["evidence"],
            "checks": checks,
        })
        return self.reviewer.invoke({
            **request.model_dump(),
            "search": search_result,
            "selected": selected,
            "checks": checks,
            "judgement": judgement,
        })
```

生产实现可以把每个 `invoke` 替换为 `RunnableSequence` 或 `RunnableParallel`。问题级检索适合并行；证据筛选、规则检查、判断和复核必须按顺序执行。

推荐的目录结构：

```text
claim_verification/
  __init__.py
  models.py                 # Pydantic 输入、输出和中间结果
  pipeline.py               # VerificationPipeline
  search_pipeline.py        # QuestionSearchPipeline
  selection_pipeline.py     # EvidenceSelectionPipeline
  judgement_pipeline.py     # JudgementPipeline
  review_pipeline.py        # ReviewPipeline
  retriever.py              # RetrieverAdapter
  checks.py                 # 数值、期间、单位和公式检查
  tools.py                  # LangChain tools
  memory.py                 # 可选 MemoryStore
  prompts.py                # 各 Pipeline 的 system prompt
```

## 6. RetrieverAdapter 设计

现有 `EvidenceSearcher.search(query, top_k=5)` 需要增加内部候选参数和查询类型。建议包装为：

```python
class RetrieverAdapter:
    def __init__(self, searcher):
        self.searcher = searcher

    def search(self, query: str, *, query_type: str, top_k: int = 40) -> list[dict]:
        result = self.searcher.search(query, top_k=top_k)
        return [
            {**item, "query_type": query_type}
            for item in result["supporting"]
        ]
```

后续可在此处加入结构化数据检索、来源过滤、MMR 和重复证据合并。`EvidenceSearcher` 保留底层检索职责，不承担最终 `status` 判断。

## 7. Tools 使用边界

参考 FinRobot、FinGPT 和 OpenBB 的工具化设计，Tool 只提供可验证动作，不把最终结论隐藏在 Tool 内。首期采用以下工具清单：

| Tool | 输入 | 输出 | 使用阶段 |
| --- | --- | --- | --- |
| `search_evidence` | query、query_type、source_scope | 候选证据列表 | 检索 |
| `read_source_location` | evidence_id | 原文和位置 | 筛选、复核 |
| `check_numeric_relation` | 数值、期间、单位、公式 | pass/fail、差值 | 判断 |
| `search_conflicts` | claim、已选证据 | 反驳或冲突候选 | 判断、复核 |
| `lookup_memory` | entity、metric、period | 已确认事实和来源 | 复核 |

首期实际落地的 `ToolRegistry` 分为四组：

```text
retrieval_tools:
  search_supporting_evidence
  search_refuting_evidence
  search_evidence_gaps
  retrieve_document
  retrieve_adjacent_context
  rerank_evidence
  get_source_metadata

deterministic_tools:
  parse_financial_number
  normalize_units
  check_numeric_consistency
  check_period_consistency
  check_entity_consistency
  detect_conflicting_evidence
  recalculate_claim

review_tools:
  lookup_memory
  reopen_primary_source
  search_counterexample
  check_citation_entailment
  compare_evidence_sets
  request_human_review

external_finance_tools:
  search_sec_filings
  get_sec_filing
  get_financial_statement
  get_company_fundamentals
  search_financial_news
```

第一版实现 `retrieval_tools`、`deterministic_tools` 和 `review_tools`。`external_finance_tools` 先保留接口，不在本地证据库之外自动访问第三方数据源；接入 OpenBB、SEC 或其他授权 Provider 时，再实现对应 Adapter。

Tool 返回值必须带来源标识。Tool 错误、超时或空结果进入 `tool_errors`，不能被模型当作证据缺失之外的事实。

## 8. 记忆模块设计

记忆模块只保存已确认事实和复核结果，不保存模型的自由文本推理。推荐字段：

```json
{
  "memory_id": "mem_001",
  "key": {"entity": "公司A", "metric": "营业收入", "period": "2023"},
  "value": "100亿元",
  "source_evidence_ids": ["evidence_023"],
  "confirmed_by": "human",
  "rule_version": "2026-10-16"
}
```

复核模型可以读取记忆，但必须把记忆与当前证据分开列出。当前证据和记忆冲突时，输出 `conflicting_evidence` 或 `needs_review`，不自动覆盖记忆。

## 9. 评测和验收

先建立每个 claim 的人工标注集，至少包含支持、反驳、部分支持、证据不足和冲突案例。分阶段记录：

1. 问题级召回率：每个必要问题是否检索到可用候选。
2. 证据选择准确率：选中的证据是否真的支持、反驳或解释缺口。
3. 数值检查准确率：期间、单位、公式和数值是否正确。
4. 最终 `status` 宏 F1：按六个状态分别统计。
5. 复核发现率：初判错误中有多少被独立复核捕获。
6. 展示 Top5 覆盖率：Top5 仅作为前端展示指标，不作为系统判断指标。

首个可行版本建议固定使用：候选 40 条、证据 5–10 条、问题级并行检索、代码规则检查、独立复核模型和完整中间结果落盘。

## 10. 实施顺序

1. 增加 `claim_verification` 数据模型、`RetrieverAdapter` 和 `ToolRegistry`。
2. 实现问题级支持、反驳、缺口三路检索，内部 `top_k=40`。
3. 实现结构化证据筛选和 5–10 条证据输出。
4. 增加数值、期间、单位和公式的确定性检查。
5. 实现判断 Pipeline 和六状态聚合规则。
6. 接入独立复核模型、MemoryStore 和冲突工具。
7. 更新 `data/results` 结果格式，保留所有中间结果，前端只展示 Top5。

成熟方案参考：[FinRobot](https://github.com/AI4Finance-Foundation/FinRobot) 将金融数据、量化计算和 Agent 编排分开；[FinGPT](https://github.com/AI4Finance-Foundation/FinGPT) 覆盖金融新闻、问答和 RAG；[OpenBB](https://docs.openbb.co/) 将金融数据 Provider、分析工具和 MCP Server 组合成可调用能力。

\r\n