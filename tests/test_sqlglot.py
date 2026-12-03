import pytest
from sqlglot import exp, parse_one


@pytest.mark.parametrize(
    ("sql", "expression_type"),
    [
        ("IF(status >= 400, 1, 0)", exp.If),
        ("POSITION('err' IN message)", exp.StrPosition),
        (
            "quantileExactWeighted(0.95)(duration, _sample_interval)",
            exp.ParameterizedAgg,
        ),
    ],
)
def test_expression_round_trip(sql: str, expression_type: type[exp.Expression]) -> None:
    expression = parse_one(sql, read="cfwae")
    assert isinstance(expression, expression_type)
    assert expression.sql(dialect="cfwae") == sql


def test_limit_precedes_output_format() -> None:
    query = parse_one("SELECT status FROM events FORMAT JSON", read="cfwae")
    assert query.limit(10).sql(dialect="cfwae") == (
        "SELECT status FROM events LIMIT 10 FORMAT JSON"
    )
