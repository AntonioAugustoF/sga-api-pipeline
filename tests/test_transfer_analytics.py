from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from google.cloud import bigquery

from scripts.transfer_analytics_to_bigquery import (
    AnalyticsTransferError,
    _select_expression,
    check_same_columns,
    converters_for,
)

SAO_PAULO = timezone(timedelta(hours=-3))


def _schema(**types: str) -> list[bigquery.SchemaField]:
    return [bigquery.SchemaField(name, field_type) for name, field_type in types.items()]


def test_a_local_wall_clock_timestamp_is_selected_as_the_instant_it_denotes():
    expression = _select_expression("dbt_valid_from", "timestamp without time zone")
    assert expression == "(\"dbt_valid_from\" at time zone 'America/Sao_Paulo') as \"dbt_valid_from\""


def test_other_columns_are_selected_as_they_are():
    assert _select_expression("criado_em", "timestamp with time zone") == '"criado_em"'


def test_timestamps_are_sent_in_utc():
    convert = converters_for(_schema(dbt_valid_from="TIMESTAMP"))["dbt_valid_from"]
    # 22:30 in Sao Paulo is already the next day in UTC; the instant is kept.
    assert convert(datetime(2026, 11, 27, 22, 30, tzinfo=SAO_PAULO)) == "2026-11-28T01:30:00+00:00"


def test_a_naive_timestamp_never_reaches_a_timestamp_column():
    convert = converters_for(_schema(t="TIMESTAMP"))["t"]
    with pytest.raises(AnalyticsTransferError):
        convert(datetime(2026, 11, 27, 22, 30))


def test_numeric_keeps_every_digit_and_float_refuses_nan():
    convert = converters_for(_schema(valor="NUMERIC", taxa="FLOAT64"))
    assert convert["valor"](Decimal("1234.5678")) == "1234.5678"
    with pytest.raises(AnalyticsTransferError):
        convert["taxa"](float("nan"))


def test_dates_are_iso():
    convert = converters_for(_schema(d="DATE"))["d"]
    assert convert(date(2026, 1, 2)) == "2026-01-02"
    assert convert(datetime(2026, 1, 2, 5, tzinfo=UTC)) == "2026-01-02"


def test_an_unsupported_type_is_refused_up_front():
    with pytest.raises(AnalyticsTransferError, match="payload JSON"):
        converters_for(_schema(payload="JSON"))


def test_a_column_on_one_side_only_is_an_error():
    with pytest.raises(AnalyticsTransferError, match="PostgreSQL only: \\['extra'\\]"):
        check_same_columns("t", {"a": "text", "extra": "text"}, _schema(a="STRING"))


def test_numeric_beyond_nine_decimals_is_rounded_like_a_bigquery_cast():
    convert = converters_for(_schema(diferenca="NUMERIC"))["diferenca"]
    assert convert(Decimal("7.57999999999998")) == "7.580000000"
    assert convert(Decimal("-0.0000000005")) == "-1E-9"
