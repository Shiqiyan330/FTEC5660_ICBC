# 查询提取模块

`query_extraction` 使用 LangChain chat model 从 PDF、TXT 或 DOCX 信贷报告中提取第二步的 `query_manifest.json`。

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/extract_report_queries.py data/Simulation3031_Credit_Assessment.docx
```

输入文件由 loader 负责读取和定位；LangChain 模型只负责判断片段是 `structured` 或 `unstructured`、提取可读的 `claim`，并生成第四步使用的 query。程序会在本地补充 `part_id`、`query_id` 和文件定位，使用 Pydantic 校验后写出 JSON。

需要在 `.env` 设置 `DEEPSEEK_API_KEY`、`DEEPSEEK_CHAT_BASE_URL` 和 `DEEPSEEK_CHAT_MODEL`。输出文件默认写入 `data/results/query_manifest.json`，可通过 `--output` 指定路径。
