# 案件访问与出站检查

`CasePolicy` 为本地批处理提供文件范围、文本检查和模型出站许可。调用方从受信配置传入案件目录和文件白名单。读取文件时优先使用 `read_file()` 返回的同一份字节进行后续解析。OOXML 检查压缩体积、目录成员和外部关系，PDF 检查文件签名和大小。

将解析完成的文本交给 `review_text()`。默认扫描器识别常见中英文指令样式，默认脱敏器处理邮箱、明确格式或标注的香港身份证号和部分香港联系方式。可以按案件政策替换两个本地组件。扫描器与脱敏器故障会阻止对应内容通过。图像、OCR、PDF 渲染资源限制和沙箱由解析环境负责。解析器只应处理受服务管理的案件目录。

`approve_model_payload()` 仅接收同一个策略实例签发的文本，要求精确配置 HTTPS 地址，并检查用途、条数、长度和合并文本。`approve_model_data()` 检查调用方筛选出的结构化字段，逐层扫描、脱敏后再生成 JSON。默认没有远程地址。`BudgetedModel.invoke_data()` 将可信的程序指令和已审核的 JSON 分成两条消息，并在发送前预扣预算。原始文件、截图、密钥和未受控元数据不经该接口出站。应用日志只保留事件、决定和原因码。

跨案件或实验组付费时，先在本地忽略目录初始化一个共享账本。`--cap-cny` 是本轮总预留额，需计入此前试跑的花费后再确定，上限为 ¥15。

```powershell
python -m case_security.model_budget_ledger init --path .local/atomic-evaluation-budget.sqlite --cap-cny 14.90
python -m case_security.model_budget_ledger status --path .local/atomic-evaluation-budget.sqlite --cap-cny 14.90
```

对每次原子核验传入同一 `--paid-budget-ledger .local/atomic-evaluation-budget.sqlite` 和 `--paid-ledger-cap-cny 14.90`，并用 `--paid-budget-cny`、`--max-paid-calls` 限制该次运行。数据仍须属于 `public_or_synthetic`。每次使用独立的输出路径，同时核对退出码、产物完整状态和运行指纹。

账本只保存总额与已预留金额，精度为百万分之一元。`status` 只读显示总额、已预留额与剩余可预留额度。文本通过案件出站审核后，SQLite 串行提交预留，提交成功才发请求。供应商超时、返回错误或进程退出时保留已提交的预留。共享额度不足时，CLI 保留带 `complete: false` 的诊断并返回 `3`。账本缺失、不可用或总额不匹配时停止核验并返回 `2`。正式评测的所有组使用同一个本地账本文件。调用次数按单次核验计算。事务行为参见 [SQLite 事务](https://www.sqlite.org/lang_transaction.html)及[同步设置](https://www.sqlite.org/pragma.html#pragma_synchronous)。

并发策略进程内，为使用同一账本的 `BudgetedModel` 传入同一个 `ModelBudgetLedger` 实例。预留调用依次进入 SQLite，应用等待和数据库锁等待共用五秒等待预算，超时返回 `budget_ledger_unavailable` 并停止发送。预留提交后即可释放顺序等待。独立实例和进程仍由 SQLite 检查和更新共同限额。

```powershell
python -m pytest case_security/test_policy.py case_security/test_budgeted_model.py case_security/test_model_budget_ledger.py
```

## 受限原生 PDF 的本地复核

案件人员确认处理权限后，登记原生文字 PDF 的声明锚点、证据来源和清单指纹。把审阅后的清单、报告和支持文件挂载到隔离 Linux 工作进程，代码与案件只读。用 `--network none`、非 root 用户、`--cap-drop ALL` 和 `--security-opt no-new-privileges` 启动容器。准备独立于代码及案件的私有结果目录，由工作进程持有，权限为 `0700`。用工作进程内的绝对路径执行：

```sh
python /app-safe/scripts/run_atomic_verification.py /case/case.json \
  --source-root /case \
  --approved-pdf-manifest-sha256 APPROVED_MANIFEST_SHA256 \
  --restricted-pdf-source-sha256 evidence.pdf APPROVED_EVIDENCE_SHA256 \
  --restricted-pdf-output-root /private \
  --output /private/result.json \
  --retrieval-output /private/ranking.json \
  --review-handoff-output /private/handoff.json
```

每个支持文件各传一次 `--restricted-pdf-source-sha256`。运行器检查清单与锚点、全部支持文件指纹、隔离进程状态和输出目录权限。受限路径执行本地词法检索及已登记的确定性工具。裁决、候选和人工交接仅以 `0600` 新文件写入批准目录。静态导出器拒绝受限案件。容器和挂载由受信运行方配置，运行方应避免挂载额外案件、凭据、套接字或其他写入目录。扫描件交人工。依据[Docker 无网络模式](https://docs.docker.com/engine/network/drivers/none/)保留回环接口并隔离外部网络，部署时同时应用[资源限制](https://docs.docker.com/engine/containers/resource_constraints/)。合成复验见[架构验收](../research/Agent架构验收.md#工程试跑记录)。

## Go 影子网关

`gateway/` 使用 Go 标准库，监听 `127.0.0.1`，检查带案件权限的结构化请求。运行要求 Go 1.22 或以上。在 `case_security/gateway/` 执行 `go test ./...` 和 `go vet ./...`。

| 路由 | 请求与行为 |
| --- | --- |
| `GET /healthz` | 返回影子服务可用。 |
| `POST /v1/cases/{case}/ingest/check` | 带案件 Bearer token 和 `{"file_type":"pdf","size_bytes":12345}`。检查格式与大小，返回本地完整预检要求。 |
| `POST /v1/cases/{case}/model/check` | 带案件 Bearer token 和 `{"provider":"approved-model","purpose":"verification"}`。检查服务标识与用途，返回禁止转发。 |

启动前由部署环境设置 `TRACECRED_GATEWAY_CASE`、`TRACECRED_GATEWAY_TOKEN`（至少 32 个字符的随机令牌）和可选 `TRACECRED_GATEWAY_PORT`（默认 `8087`）。设置 `TRACECRED_GATEWAY_PROVIDER_ALIASES` 可对逗号分隔的服务标识启用模型路由检查。运行 `go run .`。所有响应的 `forwarded` 都是 `false`，路由只接收元数据，凭据名称对应本地应用授权。Go 网关的检查结果不替代 Python 文档预检、内容扫描或出站许可。

`gateway/forward.go` 提供独立的 `forwardHandler`。它验证策略工作进程的专用凭据，再按固定消息结构、固定模型和体积上限重建请求。上游 HTTPS 地址和供应商凭据由运行环境配置。客户端验证证书、拒绝重定向、限制响应大小和等待时间。组件依赖 Python 工作进程先完成案件策略检查、脱敏和共享账本预留。

本地组件测试用真实 Python 策略、SDK 和 SQLite 账本调用该 handler。模拟上游收到一条脱敏请求，未授权用途和额度不足在发送前拦截。正式接入时，服务须为策略工作进程提供独立受控的入口，约束该入口和模型供应商之间的网络、凭据及并发，并按配置的转发时限设置服务器超时。当前 `main.go` 启动影子入口。

## 本地计量

先从 `case_security/gateway/` 编译影子网关，再回到仓库根目录运行以下命令。将路径换成该次构建的本地程序。

```powershell
python -m case_security.benchmark_local --gateway .local/gateway.exe --iterations 500 --workers 1 4 8
```

计量分开报告 Go 回环 HTTP、Python 标准库线程 HTTP 参考、Python 进程内元数据检查，以及三份样例文件的预检。两个 HTTP 目标复用连接，使用同一个 38 字节请求，执行凭据、案件、格式和大小检查。2026 年 12 月 6 日在本机 Windows、32 逻辑核心、Python 3.12.15 与 Go 1.25.5 的两轮结果如下。

| 并发 | Go HTTP p95 | Python HTTP 参考 p95 | 进程内检查 p95 |
| --- | --- | --- | --- |
| 1 | 0.27–0.36 ms | 0.43–0.63 ms | 约 0.003 ms |
| 4 | 1.05–1.08 ms | 2.18–2.22 ms | 约 0.003 ms |
| 8 | 2.41–2.46 ms | 4.35–4.96 ms | 0.005–0.006 ms |

热缓存文件预检 p95 为 DOCX 4.23–5.05 ms，15.13 MB PDF 6.12–7.64 ms，XLSX 3.91–4.59 ms。回环测试只覆盖影子入口授权，正式代理须另测 TLS、上游转发、外部队列、实际存储和生产并发。文件预检只测文件访问和结构检查。页面渲染、OCR 和模型处理应分别采样。

## 图像隐私审阅

`page_review.review_page_image()` 可为本地审阅生成临时位图。传入由隔离进程渲染的单页 PNG 和部署方配置的 Tesseract 可执行文件绝对路径。默认使用 `eng+chi_tra`，部署方可用 `tesseract --list-langs` 检查语言数据。工具把识别到应脱敏的整行覆盖为不透明像素。文字缺失、置信度低、跨行脱敏或任一语言模型加载失败时转人工。审阅副本始终带 `requires_human_review`。

2026 年 12 月 6 日使用 Tesseract 5.5.3.20260724，在 1600×485 的英繁混排合成页识别四行并遮蔽两行虚构联络信息。二次 OCR 和位图审阅确认繁中标注的电话号码与英文邮箱已遮蔽，保留双语表头和 `HK$ 19,821 million`。同一文件六次热运行耗时约 528–588 ms。独立的 1600×500 英文样例十次热运行约 204–256 ms。缺失 `chi_tra` 的原安装目录已验证拒绝处理。

英繁烟测通过 `TESSDATA_PREFIX` 指向本地隔离测试目录，使用 [Tesseract `tessdata_fast` 4.1.0](https://github.com/tesseract-ocr/tessdata_fast/releases/tag/4.1.0) 的固定提交 `65727574dfcd264acbb0c3e07860e4e9e9b22185`。以下为从官方仓库下载后的 SHA-256。

| 语言文件 | SHA-256 |
| --- | --- |
| `chi_tra.traineddata` | `529c5b5797d64b126065cd55f2bb4c7fd7b15790798091b1ff259941a829330b` |
| `eng.traineddata` | `7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2` |
| `osd.traineddata` | `9cf5d576fcc47564f11265841e5ca839001e7e6f38ff7f7aacf46d15a96b00ff` |

正式验收仍需以独立标注的双语财报、低质扫描和混排表格统计误拦、漏检与处理延迟。

在正式环境中，为解析和渲染工作进程禁用网络、撤销写入权限和额外能力、限制进程及内存。可以在受管容器运行 `--network none`、只读根文件系统及受限的只读案件挂载，并使用有限临时目录。本地 Tesseract 进程继承宿主权限，部署前需要用真实隔离配置完成文件访问、网络和资源验收。受控原件和审核后展示副本分开放置。单页 OCR 结果交人工检查，实际出站仍受应用配置与外部网络策略双重限制。

参考 [Go HTTP 资源和超时控制](https://pkg.go.dev/net/http)、[Docker 运行资源限制](https://docs.docker.com/engine/containers/run/)、[Docker 无网络模式](https://docs.docker.com/engine/network/drivers/none/)、[Tesseract TSV 和语言参数](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html)、[OWASP 多模态间接注入](https://genai.owasp.org/llmrisk/llm01-prompt-injection/)。
