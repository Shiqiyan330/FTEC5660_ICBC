import pytest
from pydantic import ValidationError

from claim_verification.models import SourceScope


def test_source_scope_has_explicit_fields() -> None:
    scope = SourceScope(files=["report.pdf"], entity="VTech", period="FY2026")
    assert scope.model_dump() == {"files": ["report.pdf"], "entity": "VTech", "period": "FY2026"}


def test_source_scope_rejects_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        SourceScope.model_validate({"unknown": "value"})
