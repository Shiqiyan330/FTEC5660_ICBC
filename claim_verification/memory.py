from typing import Any


class MemoryStore:
    """Small explicit memory interface for confirmed facts and review traces."""

    def __init__(self, records: list[dict[str, Any]] | None = None):
        self.records = records or []

    def lookup(self, *, entity: str | None = None, metric: str | None = None,
               period: str | None = None) -> list[dict[str, Any]]:
        def matches(record: dict[str, Any]) -> bool:
            key = record.get("key", {})
            return all(value in (None, "", key.get(name)) for name, value in (
                ("entity", entity), ("metric", metric), ("period", period)
            ))

        return [record for record in self.records if matches(record)]
