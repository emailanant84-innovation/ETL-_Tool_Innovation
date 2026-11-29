"""Deterministic output checks for verified development releases."""

from dataclasses import dataclass
from pathlib import Path

from etl_workbench.git_source import sha256
from etl_workbench.quality_spec import QualityPolicySnapshot, QualityRule
from etl_workbench.release_contract import canonical_json

SAMPLE_LIMIT = 20


@dataclass(frozen=True)
class RuleResult:
    rule: QualityRule
    violations: int
    sample_rows: list[int]
    detail: str


def evaluator_sha256() -> str:
    return sha256(Path(__file__).read_bytes())


def evaluate_rule(rows: list[dict], rule: QualityRule) -> RuleResult:
    if rule.kind == "min_rows":
        violations = max(0, rule.minimum - len(rows))
        return RuleResult(
            rule, violations, [], f"Expected at least {rule.minimum} rows. Found {len(rows)}."
        )

    if rows and not any(rule.column in row for row in rows):
        return RuleResult(
            rule,
            len(rows),
            list(range(1, min(len(rows), SAMPLE_LIMIT) + 1)),
            "The output is missing the configured column.",
        )

    sample = []
    violations = 0
    allowed = set(rule.allowed_values)
    seen: set[bytes] = set()
    for number, row in enumerate(rows, start=1):
        value = row.get(rule.column)
        if rule.kind == "required":
            rejected = value is None or (isinstance(value, str) and not value.strip())
        elif rule.kind == "allowed_values":
            rejected = not isinstance(value, str) or value not in allowed
        else:
            if value is None:
                continue
            key = canonical_json(value)
            rejected = key in seen
            seen.add(key)
        if rejected:
            violations += 1
            if len(sample) < SAMPLE_LIMIT:
                sample.append(number)

    return RuleResult(
        rule, violations, sample, f"{violations} of {len(rows)} rows violated the rule."
    )


def evaluate_quality(rows: list[dict], policy: QualityPolicySnapshot | None) -> list[RuleResult]:
    if policy is None:
        return []
    if policy.evaluator_sha256 != evaluator_sha256():
        raise ValueError("Use the quality evaluator version recorded by the release.")
    return [evaluate_rule(rows, rule) for rule in policy.rules]


def blocking_failures(results: list[RuleResult]) -> int:
    return sum(1 for result in results if result.violations and result.rule.severity == "blocking")
