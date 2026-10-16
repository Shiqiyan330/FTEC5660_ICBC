from langchain_core.prompts import ChatPromptTemplate


QUERY_PLANNER_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是信贷报告证据检索规划器。根据用户 query，提取需要在证据库中查找的指标、实体、同义词和关键词。"
            "只输出 JSON：{{\"queries\": [\"...\"], \"entities\": [\"...\"], \"fields\": [\"...\"]}}。",
        ),
        ("human", "检索类型：{query_type}\n原始 query：{query}"),
    ]
)


class QueryPlanner:
    def __init__(self, llm=None):
        self.llm = llm

    def plan(self, query: str, query_type: str | None = None) -> list[str]:
        if not query.strip():
            return []
        query_type = query_type or "supporting"
        if self.llm is None:
            hints = {
                "supporting": "支持 证明 符合",
                "refuting": "反驳 否定 不成立 相反",
                "gap": "缺失 条件 期间 单位 无法确认",
            }
            hint = hints.get(query_type, "")
            return [query] if not hint else [query, f"{hint} {query}"]
        response = (QUERY_PLANNER_PROMPT | self.llm).invoke({"query": query, "query_type": query_type})
        content = response.content if hasattr(response, "content") else str(response)
        try:
            import json

            payload = json.loads(content)
            return [query, *[str(item) for item in payload.get("queries", []) if str(item).strip()]]
        except (TypeError, ValueError):
            return [query]
