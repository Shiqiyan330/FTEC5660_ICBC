# 案件访问与出站检查

`CasePolicy` 为本地批处理提供文件范围、文本检查和模型出站许可。调用方从受信配置传入案件目录和文件白名单。读取文件时优先使用 `read_file()` 返回的同一份字节进行后续解析。OOXML 检查压缩体积、目录成员和外部关系，PDF 检查文件签名和大小。

将解析完成的文本交给 `review_text()`。默认扫描器识别常见中英文指令样式，默认脱敏器处理邮箱、明确格式或标注的香港身份证号和部分香港联系方式。可以按案件政策替换两个本地组件。扫描器与脱敏器故障会阻止对应内容通过。图像、OCR、PDF 渲染资源限制和沙箱由解析环境负责。解析器只应处理受服务管理的案件目录。

`approve_model_payload()` 仅接收同一个策略实例签发的文本，要求精确配置 HTTPS 地址，并检查用途、条数、长度和合并文本。`approve_model_data()` 检查调用方筛选出的结构化字段，逐层扫描、脱敏后再生成 JSON。默认没有远程地址。`BudgetedModel.invoke_data()` 将可信的程序指令和已审核的 JSON 分成两条消息，并在发送前预扣预算。原始文件、截图、密钥和未受控元数据不经该接口出站。应用日志只保留事件、决定和原因码。

```powershell
python -m unittest -v case_security.test_policy case_security.test_budgeted_model
```

## Go 影子网关

`gateway/` 使用 Go 标准库，监听 `127.0.0.1`，检查带案件权限的结构化请求。运行要求 Go 1.22 或以上。在 `case_security/gateway/` 执行 `go test ./...` 和 `go vet ./...`。

| 路由 | 请求与行为 |
| --- | --- |
| `GET /healthz` | 返回影子服务可用。 |
| `POST /v1/cases/{case}/ingest/check` | 带案件 Bearer token 和 `{"file_type":"pdf","size_bytes":12345}`。检查格式与大小，返回本地完整预检要求。 |
| `POST /v1/cases/{case}/model/check` | 带案件 Bearer token 和 `{"provider":"approved-model","purpose":"verification"}`。检查服务标识与用途，返回禁止转发。 |

启动前由部署环境设置 `TRACECRED_GATEWAY_CASE`、`TRACECRED_GATEWAY_TOKEN`（至少 32 个字符的随机令牌）和可选 `TRACECRED_GATEWAY_PORT`（默认 `8087`）。设置 `TRACECRED_GATEWAY_PROVIDER_ALIASES` 可对逗号分隔的服务标识启用模型路由检查。运行 `go run .`。所有响应的 `forwarded` 都是 `false`，路由只接收元数据，凭据名称对应本地应用授权。Go 网关的检查结果不替代 Python 文档预检、内容扫描或出站许可。
