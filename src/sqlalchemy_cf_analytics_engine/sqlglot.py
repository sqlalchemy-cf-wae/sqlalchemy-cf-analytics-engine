"""SQLGlot dialect for Workers Analytics Engine."""

from functools import partial
from typing import ClassVar

from sqlglot import exp
from sqlglot.dialects.clickhouse import ClickHouse
from sqlglot.dialects.dialect import if_sql, strposition_sql
from sqlglot.generators.clickhouse import ClickHouseGenerator


class WorkersAnalyticsEngine(ClickHouse):
    """Use ClickHouse's grammar for FORMAT JSON and parameterized aggregates."""

    class Generator(ClickHouseGenerator):
        """WAE accepts IF(condition, yes, no) and POSITION(needle IN haystack)."""

        TRANSFORMS: ClassVar = {
            **ClickHouseGenerator.TRANSFORMS,
            exp.If: if_sql(),
            exp.StrPosition: partial(strposition_sql, func_name="POSITION"),
        }
