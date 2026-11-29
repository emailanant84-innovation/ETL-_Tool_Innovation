from etl_workbench.quality_engine import SAMPLE_LIMIT, evaluate_rule
from etl_workbench.quality_spec import QualityRule


def test_uniqueness_uses_json_identity_and_limits_evidence_rows():
    rule = QualityRule(key="distinct-code", title="Distinct code", kind="unique", column="code")
    rows = [{"code": None}, {"code": False}, {"code": 0}, {}] + [{"code": 0}] * 30
    result = evaluate_rule(rows, rule)
    assert result.violations == 30
    assert result.sample_rows == list(range(5, 5 + SAMPLE_LIMIT))
