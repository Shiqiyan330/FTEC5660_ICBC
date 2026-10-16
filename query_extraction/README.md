# 查询提取模块

`query_extraction` 使用 LangChain chat model 从 PDF、TXT 或 DOCX 信贷报告中提取第二步的 `query_manifest.json`。

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/extract_report_queries.py data/Simulation3031_Credit_Assessment.docx
```

输入文件由 loader 负责读取和定位；LangChain 模型只负责判断片段是 `structured` 或 `unstructured`、提取可读的 `claim`，并生成第四步使用的 query。程序会在本地补充 `part_id`、`query_id` 和文件定位，使用 Pydantic 校验后写出 JSON。

需要在 `.env` 设置 `DEEPSEEK_API_KEY`、`DEEPSEEK_CHAT_BASE_URL` 和 `DEEPSEEK_CHAT_MODEL`。输出文件默认写入 `data/results/query_manifest.json`，可通过 `--output` 指定路径。

## 第四步前的 query review

第二步输出后，使用确定性 review 脚本删除纯标题片段，补充少数缺少主体或期间上下文的 query，并将默认内部检索参数设为 `top_k=20`：

```powershell
conda run --no-capture-output -n FTEC5660_ICBC python scripts/review_query_manifest.py data/results/query_manifest_raw_run.json data/results/reviewed_query_manifest.json
```

该脚本不重新生成 claim，也不修改第二步的 `review_questions`。reviewed JSON 供第四步使用，Top5 仍由展示层截取。
