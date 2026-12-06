# 香港上市发行人年报评测语料

`hk-annual-reports-fy2023-fy2024-v1` 收录 12 家发行人的 20 份公开年报。官方原件取自披露易或发行人投资者关系网站。[语料清单](hk_annual_report_corpus.json)记录下载地址、SHA-256、文件大小、语言、财年末、PDF 页数和财务状况表起始页。页码从 PDF 第一页开始计数。

| 数据集 | 发行人 | 报告数 | 用途 |
| --- | --- | ---: | --- |
| 开发 | 中电控股、太古股份 | 4 | 调整标注规则、检索和核验接口 |
| 校准 | 香港交易所、九龙仓集团、香港中华煤气、香港电讯、腾讯控股 | 6 | 独立标注后拟合并冻结阈值 |
| 盲测 | 港铁公司、恒生银行、友邦保险、港灯电力投资、东亚银行 | 10 | 冻结模型和参数后评测 |

同一发行人的两期报告留在同一组，股份类别、双柜台和合订证券沿用同一个发行人 ID。年报为底层证据，核验对象由审阅组另建为逐报告的信贷声明 DOCX。争议记录、系统候选和正式标签分别放在本地忽略目录。

## 原件复核

2026 年 12 月 6 日逐份复核 20 个 SHA-256、原件页数和财务状况表起始页。当前 `load_layout_file` 在 5,555 页中提取 176,333 个布局单元，其中盲测组 97,158 个。20 份原件均通过现有案件文件预检和索引前文本复核。逐文件检查结果在 `.local/hk-annual-reports/extraction-check.json`。

1. 按清单的 `source_url` 下载到 `.local/hk-annual-reports/pdf/<file_name>`，保留原始字节。逐文件核对 `sha256` 和 `size_bytes`。文件变化时更新语料版本和受影响的定位。
2. 打开年报封面、目录和 `financial_position_pdf_page`。跨页表格记录表头、目标值、币种、单位和续页，最终标签保留实际引用页及区域。整份年报保留历史比较列。原始财年和比较财年分开记录。
3. 为每份声明 DOCX 建立独立 `CaseManifest`，在同一案件中加入批准的年报和适用的表格。记录该 DOCX 的 SHA-256。财务复算样本可由审阅组另行制作 XLSX，保留每个输入的年报来源坐标、版本、口径和单位。

清单校验可在仓库根目录运行：

```powershell
$corpus = Get-Content research/hk_annual_report_corpus.json -Raw -Encoding utf8 | ConvertFrom-Json
foreach ($report in $corpus.reports) {
    $path = Join-Path .local/hk-annual-reports/pdf $report.file_name
    $file = Get-Item -LiteralPath $path -ErrorAction Stop
    $digest = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($digest -ne $report.sha256 -or $file.Length -ne $report.size_bytes) {
        throw "Corpus mismatch $($report.report_id)"
    }
}
```

## 独立标注

1. 为每份盲测年报建立一份信贷声明 DOCX，安排至少 15 条原子声明，合计至少 150 条。按六类声明安排样本，包括借款人事实、历史财务事实、衍生比率、现金流、客户集中度及预测或建议。对缺证、明确反证、冲突、公式错误、合并与公司口径，以及繁中、英文、混排、跨页表格和长附注单独记录切片。可以加入人工编写的错期、错列或错单位声明，记录变体来源。
2. 两位审阅者各持一份相同的原件清单、声明文档和空白标注表，独立记录 `atomic_claim_id`、原话和锚点、期间、实体、报告口径、重要性、可核验性、三态裁决及证据。按页码和具体区域记录支持或反驳原文。若涉及金额或公式，同时记录单元格或手工复算过程。盲测标签完成前，保持系统的排名、判定及批量候选建议对审阅者隐藏。
3. 第三位审阅者对照原件仲裁边界、证据或裁决分歧，保留原始独立标签与仲裁理由。审阅者遇到年报范围无法支持的缺证或前瞻意见可标为 `Abstain`。单人标注用于开发，单独保存在 `.local/hk-annual-reports/review-drafts/`。
4. 仲裁完成后由评测负责人冻结标签及哈希，保存在 `.local/hk-annual-reports/gold/`。检索标签按 `scripts/evaluate_retrieval_ablation.py` 格式保存 `query_id`、`report_id`、`issuer_id`、`split` 和 `relevance`，相关性分为 0（无关）、1（背景）、2（必要部分）、3（可直接核验或反驳）。建立跨版本证据 ID 映射时以原件页码和区域为准。三态标签采用 `scripts/evaluate_atomic_calibration.py` 和 `scripts/evaluate_atomic_reflection.py` 的 `independent_human_review` 格式，其中 `report_sha256` 对应声明 DOCX。系统候选和预测保存在 `.local/hk-annual-reports/runs/`。

独立双人标注、仲裁及盲测成绩待完成。盲测的 150 条原子声明是样本量门槛，校准评估还须满足独立的最低已答样本数和覆盖率条件。见[架构验收](Agent架构验收.md)。

协调人可在两份独立回执收齐后，用原空白审阅表及发放包内冻结的指纹做预检。`--pending-output` 将待裁决的声明 ID 写入本地文件，`--adjudication` 与 `--adjudicator-id` 可在第三人交回结果后成对加入。完成后加 `--gold-output` 才生成三态裁决金标和 SHA-256。

```powershell
python scripts/prepare_atomic_review_gold.py `
  --frozen-slots PATH_TO_ORIGINAL_REVIEW_SLOTS --frozen-slots-sha256 FROZEN_SLOTS_SHA256 `
  --review-a PATH_TO_REVIEW_A --reviewer-a-id REVIEWER_A_ID `
  --review-b PATH_TO_REVIEW_B --reviewer-b-id REVIEWER_B_ID
```

协调人用各角色的代号，保留原始回执和证据页。脚本核对回执覆盖、原文及锚点，裁决或严重性分歧须经第三人仲裁。脚本装配供反思和校准评测使用的裁决金标。证据的充分性、原件位置和检索效用等级须经人工核实并另行封存。输入和输出保存在本地评测目录。

精确位置金标使用 `exact_relevance`，同一页里的错期、错口径表行分别记为各自的证据 ID。正式位置验收读取 `exact_recall_at_20` 和 `exact_ndcg_at_5`。多项披露共同构成佐证时，在 `required_evidence_groups` 中列出完整组。确有可定位反证并应进入高重要性复核的声明，填写 `mandatory_counter_evidence`。在评测前冻结这些位置和分母。运行器的 `--retrieval-output` 保存支持候选、定向检索的反证候选、检索状态及运行指纹。反证候选显式为空时计为未命中，可按状态区分已检索、未运行和通道降级。任何已标注必查反证的查询缺少反证列表时，该运行的汇总反证召回指标为缺测。

检索文件的 `counter_audit` 按声明 ID 记录反证检索状态和 `assessed_counter_ids`。仅计入已送进反证复核请求且该请求通过响应校验的候选。已列入候选、初判已采用，或重算原绑定成功，均不增加反证复核计数。对独立审阅者标注为必查且进入反证 Top20 的原文，检查 `mandatory_counter_unassessed_at_20` 是否为零并一并查看反证召回；旧运行缺少复核审计时，该汇总统计为缺测。

已封存的审阅表可先完成原任务。复算、完整证据组和必查反证的增补按[配对金标审阅补充表](配对金标审阅补充表.md)填写，并分别记录原回执及冻结队列的指纹。

## 两版在同等答题量下的事实核验

1. 评测负责人先根据空白声明清单和语料清单冻结 `cohort.json`。运行 `prepare_atomic_paired_cohort.py`，提供 `--frozen-slots`、`--frozen-slots-sha256`、`--corpus`、`--corpus-sha256`、`--split blind` 和 `--output`。每条包含报告 SHA-256、声明 ID、原句 SHA-256、报告内的精确位置、发行人和批准来源的 SHA-256。原句指纹保留大小写和标点，只合并空白。当前语料使用 DOCX 段落或单元格，配对接口也支持原生 PDF 的物理页、块号和坐标。给两版执行器相同的声明原文和批准的支撑原件。用于评测的 `policy.json` 冻结同一队列、两版执行指纹、共同执行策略及目标答题数。
2. 每份报告以 `project_legacy_queries_for_paired.py` 从获准案件生成一条声明对应一个旧版问题的 `query-manifest.json` 和 `query-mapping.json`。命令接收 `--case-manifest`、`--case-manifest-sha256`、`--cohort`、`--cohort-sha256`、`--source-root` 和新建的 `--output-dir`。新版使用同一案件的冻结声明。正式输入由评测负责人检查，人工标签、证据位置和含答案的数值绑定均留在审阅侧。若测试人工预登记数字以后能否可靠复算，单独记录为有人工协助的工具验收。
3. 冻结每份运行结果后再归一化。`adapt_legacy_review_for_paired.py` 接收 `--policy POLICY --policy-sha256 SHA256 --cohort COHORT --output V1`，每份报告追加 `--case MANIFEST RAW_RUN RAW_SHA256 MAPPING MAPPING_SHA256`。`adapt_atomic_review_for_paired.py` 接收 `--cohort COHORT --cohort-sha256 SHA256 --execution-policy-sha256 SHA256 --output V2`，每份报告追加 `--run RAW_RUN RAW_SHA256`。旧版的页级、行级引文保持原有精度。新版将最终引文和工具用到的单元格分别记录。两版都保留裁决及无法解析的引文计数，并拒收未完成的运行。
4. 双审及仲裁冻结 `gold.json`。每条裁决同时保留是否客观、证据是否充分、是否为数值和是否需要复算，以及证明裁决所需的精确证据组。即使两人的裁决一致，只要这些字段或所需证据有分歧，也交仲裁。三态裁决金标只供反思及校准评测，配对评分使用包含精确证据的独立记录。
5. 两版结果以随机代号交给输出审阅者。审阅者逐条对照原件，记录引文实际定位、证据能否支持输出、数字是否吻合，以及使用原参数重放工具的结果。评测负责人维护代号映射，给 `audit.json` 绑定两版结果指纹，并签发 `signoff.json`，确认金标在查看系统输出前已冻结，输出审阅者未获知版本对应关系。签核绑定七份输入中的其余六份。评分时由负责人另行提供政策和签核指纹。

```powershell
python scripts/evaluate_atomic_paired.py `
  --cohort COHORT --policy POLICY --policy-sha256 POLICY_SHA256 --gold GOLD `
  --v1 V1 --v2 V2 --audit AUDIT --signoff SIGNOFF --signoff-sha256 SIGNOFF_SHA256 `
  --output RESULT
```

评分器按预设数量比较两版明确裁决。现阶段两版均没有可用于比较排序的原子置信度，按冻结报告指纹和声明 ID 排序打破并列。任一版达不到目标条数时，输出 `insufficient_explicit_answers`，同时保留自然答题覆盖率及正确拒答率。错误裁决、错误定位、缺失引文、证据不足和数值错配按声明计错，多种错误可同时记录。确定性复算失败计错。对新版，缺少必需的数值复读或复算记录也计错。旧版没有同格式工具日志时，由审阅者独立复算并另计日志缺失。评分器报告发行人聚类的区间。精确检索、反证使用、延迟、成本和隐私边界沿用各自的独立验收。

开发验证中，合成的两份报告从旧版及新版原始结果接入评分器。两版各有一条裁决虽正确仍被计错，分别因为旧版引文无法定位、新版复算回放失败。提高目标答题数后，评分器报告答题量不足。另读取 HKMC 四条与太古工作簿五条公开材料开发结果，归一化后共保留六处最终引文、五处复算单元格和十一条工具轨迹。这些检查用于验证接口及计分，未用独立金标评分。

从原发放包的空白模板实际生成队列，确认 5 家发行人的 10 份报告各含 15 条声明，队列共 150 条。队列留在本地，未载入双审回执，也未运行正式评分。

旧版另提供离线检索回放。用 `replay_legacy_lexical_for_paired.py` 传入 `--manifest`、`--mapping`、`--mapping-sha256`、`--source-root`、`--report`、每份支撑文件的 `--source` 及新建的 `--output`。该入口用 BM25 和旧版回退，原件按批准的指纹从本地重读。输出保留 PDF 物理页、Excel 行和运行模式。合成案例已跑通回放及适配。正式语义对照还需在同一预算和出站限制下运行旧版的筛选、判断和复核模型。
