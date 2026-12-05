# Agent 架构验收

对应[架构升级计划](Agent架构升级计划.md)。历史复现、工程功能检查和正式盲测分别记录。运行日志、私有材料、标注工作稿和临时输出保存在 `.local/`。

## 冻结的历史基线

基准提交为 `78f7bcccbaf2bc0d86f51f2ec406752ecb08e830`。原始运行覆盖 46 条声明、55 个问题，结果标记为 `complete: true`。历史记录复用检索候选，并合并两次失败声明的补跑。现存标签是待独立复核的草案。

| 仓库路径 | SHA-256 |
| --- | --- |
| `data/Simulation3031_Credit_Assessment.docx` | `1b87ed524c99a1d8abe3a6b31c5f78eecc84544c857612afa0b1aab5f0e819bc` |
| `data/03031.pdf` | `c43e309b18b73d48d7c15de3da53fa633ac05a1e737a373a458b95f5cf3aff68` |
| `data/0303_financials.xlsx` | `27046a748930765fa293574087850cffed46898c0b950308f9dd7be44995da83` |
| `data/results/reviewed_query_manifest.json` | `45c724a9a6615c369c87ed72735b39877666f5bb69dd560b910c1ea0d547441a` |
| `data/results/retrieval_reviewed_final.json` | `ad5782b7b8affb4bf1af770e2e0f9d07490ee9f8fbde7c8dbf5e9756f2647dd4` |
| `data/results/verification_pipeline_llm_20261018.json` | `431298bb2f4f59668c60524ace9977dbe520bcc5fdcbf71d2167924d8a8c2574` |
| `data/results/ground_truth_draft.json` | `f967fa51558fe1a16ac6f189418901798b3e7951c10925eec1c5cce17d8fb969` |
| `data/results/verification_translations.en.json` | `cb3a1b37aac0375dd295c84433552131377856d2dc39f3c9add8b1ece7a4ec31` |
| `data/results/verification_web.json` | `b85cba23405cb6b686a3dc5394f68325dad04c0127aab68bd0ba6aa778b12a97` |

升级前在 `FTEC5660_ICBC` 环境运行 Python 测试，38 项通过。归档数据重建的网页 JSON 与版本中的文件字节一致。历史问题状态匹配率为 46/55，声明聚合状态匹配率为 36/46。两项比例沿用历史草案的标注口径。

## 正式实验口径

- 对照固定 Top20 候选、Top5 展示、相同判断模型、同机、相同样本和并发。先以单案件、单声明任务并发建立可重复测量，再用固定并发复验。区分冷索引、热索引、同步授权和反思路径。入场时记录锁定的依赖、模型 revision、CPU、GPU、驱动和预算。
- 样本至少 150 条原子声明、10 份报告、5 个发行人。以发行人分隔调参和盲测。两位审阅者独立标注，第三方依据原件仲裁，试验完成前隐藏裁决。使用正式盲测配置前冻结数据清单与哈希。
- 依次比较旧版 BM25 + Dense、增加布局、增加视觉和 RRF、增加效用重排。在同一候选与判断预算下测量反思开关和校准开关。报告切片样本数、发行人聚类区间、Token、单位成本、索引体积及峰值显存。

| 验收项 | 计划门槛 | 当前有效证据 |
| --- | --- | --- |
| 旧版兼容 | 46 条声明、55 个问题可回放，网页可重建 | 历史兼容回归通过 |
| 隐私和权限 | 安全测试集零越权和泄露，页面、原件、导出和记录均适用 | 待完整部署、扫描和隔离测试 |
| 金融工具 | 受支持的批准公式 100% 可复算，已核验数字具备定位和适用的工具记录 | 待端到端运行与独立样本验收 |
| 检索 | Recall@20 提升 ≥5 个百分点，nDCG@5 提升 ≥0.05，展示引用 100% 可定位 | 待真实视觉权重和金融 Dense 对照 |
| 判断和反思 | 同覆盖下无证或错误事实率相对降低 ≥30%，证据齐备声明中明确裁决 ≥80%，反思触发集净纠错 ≥5 个百分点 | 待独立标注、反思及校准消融 |
| 效率 | 授权代理 p95 增量 ≤10 ms，常规和混合 p95 ≤基线 1.25/1.75 倍，单位推理成本 ≤基线 1.5 倍 | 待同环境实测 |
