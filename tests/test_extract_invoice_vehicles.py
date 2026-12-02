from datetime import date
from itertools import pairwise

import pytest

from extract.extract_invoice_vehicles import (
    DAYS_AHEAD,
    DAYS_BACK,
    DROPPED_INVOICE_FIELDS,
    DROPPED_VEHICLE_FIELDS,
    due_date_slices,
    extract_invoice_vehicles,
    merge_by_nosso_numero,
)


class _FakeFetcher:
    """Answers each window by a predicate on its filters; records the filters seen."""

    def __init__(self, answer) -> None:
        self._answer = answer
        self.calls: list[dict] = []

    def fetch_by_page_number(self, endpoint, base_payload, page_param, page_size_param, items_key, total_key):
        self.calls.append(base_payload)
        result = self._answer(base_payload)
        if isinstance(result, Exception):
            raise result
        return result


def test_slices_cover_the_window_without_gaps_or_overlap():
    today = date(2026, 12, 1)
    slices = due_date_slices(today)

    assert slices[0][0] == date(2026, 6, 4)  # today - 180
    assert slices[-1][1] == date(2027, 1, 15)  # today + 45
    for (_, stop), (start, _) in pairwise(slices):
        assert (start - stop).days == 1
    assert all((stop - start).days <= 30 for start, stop in slices)
    assert sum((stop - start).days + 1 for start, stop in slices) == DAYS_BACK + DAYS_AHEAD + 1


def test_a_later_window_wins_and_an_invoice_without_nosso_numero_is_refused():
    merged = merge_by_nosso_numero([{"nosso_numero": "1", "v": "old"}], [{"nosso_numero": "1", "v": "paid"}])
    assert merged == [{"nosso_numero": "1", "v": "paid"}]

    with pytest.raises(ValueError):
        merge_by_nosso_numero([{"nosso_numero": None}])


def test_contact_and_vehicle_identifiers_are_not_landed():
    invoice = {
        "nosso_numero": "1",
        "nome_associado": "kept",
        "celular": "kept",
        **dict.fromkeys(DROPPED_INVOICE_FIELDS, "x"),
        "veiculos": [
            {"codigo_veiculo": "7", "total_taxas_produtos": "10,00", **dict.fromkeys(DROPPED_VEHICLE_FIELDS, "x")}
        ],
    }
    fetcher = _FakeFetcher(lambda f: [invoice])

    records, failures = extract_invoice_vehicles(fetcher, date(2026, 12, 1))

    assert failures == {}
    assert records == [{
        "nosso_numero": "1",
        "nome_associado": "kept",
        "celular": "kept",
        "veiculos": [{"codigo_veiculo": "7", "total_taxas_produtos": "10,00"}],
    }]


def test_an_empty_due_date_slice_is_a_failure_but_an_empty_payment_window_is_not():
    def answer(filters):
        if "data_pagamento_inicial" in filters:
            return []
        if filters["data_vencimento_original_inicial"] == "04/06/2026":
            return []
        return [{"nosso_numero": filters["data_vencimento_original_inicial"]}]

    records, failures = extract_invoice_vehicles(_FakeFetcher(answer), date(2026, 12, 1))

    assert list(failures) == ["vencimento 04/06/2026..04/07/2026"]
    assert len(records) == len(due_date_slices(date(2026, 12, 1))) - 1


def test_payment_window_ends_today():
    fetcher = _FakeFetcher(lambda f: [{"nosso_numero": "1"}])
    extract_invoice_vehicles(fetcher, date(2026, 12, 1))

    paid = [c for c in fetcher.calls if "data_pagamento_inicial" in c]
    assert paid == [{"data_pagamento_inicial": "24/11/2026", "data_pagamento_final": "01/12/2026"}]
