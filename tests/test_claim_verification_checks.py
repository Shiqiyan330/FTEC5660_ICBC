from claim_verification.checks import check_value_consistency


def test_check_value_consistency_normalizes_financial_units() -> None:
    result = check_value_consistency(2027.5, "US$ million", "Revenue was US$2,027.5 million in FY2026.")
    assert result["status"] == "pass"


def test_check_value_consistency_rejects_wrong_value() -> None:
    result = check_value_consistency(2027.5, "US$ million", "Revenue was US$1,900 million in FY2026.")
    assert result["status"] == "fail"
