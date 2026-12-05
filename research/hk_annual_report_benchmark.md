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

精确位置金标使用 `exact_relevance`，同一页里的错期、错口径表行分别记为各自的证据 ID。正式位置验收读取 `exact_recall_at_20` 和 `exact_ndcg_at_5`。多项披露共同构成佐证时，在 `required_evidence_groups` 中列出完整组。确有可定位反证并应进入高重要性复核的声明，填写 `mandatory_counter_evidence`。在评测前冻结这些位置和分母。运行器的 `--retrieval-output` 保存支持候选、定向检索的反证候选以及运行指纹。反证候选显式为空时计为未命中。任何已标注必查反证的查询缺少反证列表时，该运行的汇总反证指标为缺测。核验结果另行记录实际复核证据和状态，以及从批准单元格直接读取的数值。
