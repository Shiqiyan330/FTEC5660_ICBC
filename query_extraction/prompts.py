from langchain_core.prompts import ChatPromptTemplate


REPORT_QUERY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是银行信贷报告的证据查询抽取器。只从输入报告中提取需要追溯的片段。"
            "每个片段只能标记为 structured 或 unstructured。structured 用于可抽取指标、数值、单位或期间；"
            "unstructured 用于风险、管理层指引、审计意见、授信建议和其他自然语言陈述。"
            "不要判断证据是否成立，不要虚构报告没有出现的数值。为每个片段生成可用于 PDF、TXT、DOCX、Excel 等原始材料检索的 query。"
            "输出 JSON，不要输出解释。",
        ),
        (
            "human",
            "报告片段：\n{report_text}\n\n"
            "请严格按照以下 JSON schema 输出 JSON，不要输出 Markdown 或其他解释：\n{json_schema}",
        ),
    ]
)
