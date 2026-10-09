from langchain_core.prompts import ChatPromptTemplate


QUERY_PLANNER_PROMPT = ChatPromptTemplate.from_messages(
    [
        (
            "system",
            "你是信贷报告证据检索规划器。根据用户 query，提取需要在证据库中查找的指标、实体、同义词和关键词。"
            "只输出 JSON：{{\"queries\": [\"...\"], \"entities\": [\"...\"], \"fields\": [\"...\"]}}。",
        ),
        ("human", "原始 query：{query}"),
    ]
)


class QueryPlanner:
    def __init__(self, llm=None):
        self.llm = llm

    def plan(self, query: str) -> list[str]:
        if not query.strip():
            return []
        if self.llm is None:
            return [query]
        response = (QUERY_PLANNER_PROMPT | self.llm).invoke({"query": query})
        content = response.content if hasattr(response, "content") else str(response)
        try:
            import json

            payload = json.loads(content)
            return [query, *[str(item) for item in payload.get("queries", []) if str(item).strip()]]
        except (TypeError, ValueError):
            return [query]
