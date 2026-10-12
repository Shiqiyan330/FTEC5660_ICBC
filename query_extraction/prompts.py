from langchain_core.prompts import ChatPromptTemplate


REPORT_QUERY_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是银行信贷报告的证据查询抽取器。上下文只用于理解主体、期间和指代；只从目标段落提取需要追溯的原文片段。"
            "每个片段只能标记为 structured 或 unstructured。structured 用于可抽取指标、数值、单位或期间；"
            "unstructured 用于风险、管理层指引、审计意见、授信建议和其他自然语言陈述。"
            "普通标题和没有可追溯主张的目标段落输出空 parts。将独立事实拆开，content 必须是目标段落中连续出现的原文。"
            "query 应写明报告中已有的主体、指标、期间、集团或分部口径与比较对象；不能凭上下文虚构信息。"
            "不要判断证据是否成立，不要虚构报告没有出现的数值。为每个片段生成可用于 PDF、TXT、DOCX、Excel 等原始材料检索的 query。"
            "输出 JSON，不要输出解释。",
        ),
        (
            "human",
            "所属标题：{heading}\n前一段：{previous}\n目标段落：{report_text}\n后一段：{following}\n\n"
            "请严格按照以下 JSON schema 输出 JSON，不要输出 Markdown 或其他解释：\n{json_schema}",
        ),
    ]
)
