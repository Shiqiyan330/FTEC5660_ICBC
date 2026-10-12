# 查询提取模块

`query_extraction` 使用 LangChain chat model 从 PDF、TXT 或 DOCX 信贷报告中提取第二步的 `query_manifest.json`。

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/extract_report_queries.py data/Simulation3031_Credit_Assessment.docx
```

输入文件由 loader 负责读取和定位。模型读取当前段落及相邻上下文，只从当前段落抽取原文片段、`claim` 和查询；普通标题跳过。程序精确核对片段是否属于目标段落，再补充 `part_id`、`query_id` 与 `location`。无法定位时会报错，供协作者检查原文或提示词。

需要在 `.env` 设置 `DEEPSEEK_API_KEY`、`DEEPSEEK_CHAT_BASE_URL` 和 `DEEPSEEK_CHAT_MODEL`。输出文件默认写入 `data/results/query_manifest.json`，可通过 `--output` 指定路径。
