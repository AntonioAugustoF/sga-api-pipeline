"""Invoices with their vehicles, from /listar/boleto-associado/periodo, into raw.invoice_vehicles.

Why a second invoice extraction: /listar/boleto returns only the codes of the
vehicles an invoice bills. This endpoint returns, per vehicle, the values the
SGA's own invoice report shows: total_taxas_produtos ("Valor por Veículo"),
total_taxas, and the vehicle's situation as the invoice sees it. The cobrança
spreadsheets need those, and the warehouse otherwise splits an invoice evenly.

Window, agreed for the cobrança spreadsheets (2026-12-01):
  * original due date from today-180 to today+45, in 31-day slices. 180 back
    covers every open invoice of a vehicle still in the collection queue (the
    oldest on 2026-12-01 was 91-180 days); 45 ahead keeps the invoices the
    hub's faturamento panel forecasts from.
  * payment date in the last 7 days, today included: an invoice older than the
    window leaves the queue when it is paid.

A slice that comes back empty is a failure, not a quiet month: every 31-day
slice of either company holds hundreds of invoices, and this endpoint answers
406 both for "nothing found" and for an internal SGA timeout. The payment
window may legitimately be empty and is exempt.

Contact and payment-link fields are dropped before landing (data
minimisation, as in extract_invoice_lookups): nothing downstream reads them.
The associate's name and mobile stay, because the spreadsheets print them.
"""

import argparse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from infra.api_fetcher import APIFetcher
from infra.authenticator import authenticate_user
from infra.config import COMPANY, KNOWN_EMPRESAS
from infra.empresa import Empresa, load_empresa
from infra.extraction_guard import PartialExtractionError, assert_extraction_complete
from infra.logger import get_logger
from infra.raw_writer import write_raw

logger = get_logger(__name__)

ENDPOINT = "/listar/boleto-associado/periodo"
PAGE_SIZE = 500
# The hub has seen single pages take 80-90 s on this endpoint in business hours.
TIMEOUT_SECONDS = 300

DAYS_BACK = 180
DAYS_AHEAD = 45
SLICE_DAYS = 31
PAID_DAYS_BACK = 7

FMT = "%d/%m/%Y"
LOCAL_TZ = ZoneInfo("America/Sao_Paulo")

DROPPED_INVOICE_FIELDS = (
    "cpf", "email", "email_auxiliar", "telefone_fixo", "telefone_comercial",
    "telefone_celular_auxiliar", "linha_digitavel",
)
DROPPED_VEHICLE_FIELDS = ("chassi", "renavam")


class EmptySliceError(PartialExtractionError):
    """A due-date slice returned no invoice at all."""


def local_today() -> date:
    """Today in São Paulo: the job runs in UTC, the windows are business days."""
    return datetime.now(LOCAL_TZ).date()


def due_date_slices(today: date) -> list[tuple[date, date]]:
    """[today-180, today+45] cut into consecutive slices of at most 31 days."""
    slices: list[tuple[date, date]] = []
    start, end = today - timedelta(days=DAYS_BACK), today + timedelta(days=DAYS_AHEAD)
    while start <= end:
        stop = min(start + timedelta(days=SLICE_DAYS - 1), end)
        slices.append((start, stop))
        start = stop + timedelta(days=1)
    return slices


def _minimise(invoice: dict) -> dict:
    kept = {k: v for k, v in invoice.items() if k not in DROPPED_INVOICE_FIELDS}
    vehicles = kept.get("veiculos")
    if isinstance(vehicles, list):
        kept["veiculos"] = [
            {k: v for k, v in vehicle.items() if k not in DROPPED_VEHICLE_FIELDS}
            if isinstance(vehicle, dict) else vehicle
            for vehicle in vehicles
        ]
    return kept


def fetch_window(fetcher: APIFetcher, filters: dict[str, str]) -> list[dict]:
    return fetcher.fetch_by_page_number(
        endpoint=ENDPOINT,
        base_payload=filters,
        page_param="inicio_paginacao",
        page_size_param="quantidade_por_pagina",
        items_key="boletos",
        total_key="total_registros",
    )


def merge_by_nosso_numero(*batches: list[dict]) -> list[dict]:
    """One record per invoice; a later window wins. This endpoint has no codigo_boleto."""
    merged: dict[str, dict] = {}
    for batch in batches:
        for record in batch:
            key = record.get("nosso_numero")
            if key is None or str(key).strip() == "":
                raise ValueError("An invoice arrived without nosso_numero; refusing to merge the batch.")
            merged[str(key)] = record
    return list(merged.values())


def extract_invoice_vehicles(fetcher: APIFetcher, today: date) -> tuple[list[dict], dict[str, str]]:
    """Every slice of the due-date window, then the payment window. Returns (records, failures)."""
    windows: list[list[dict]] = []
    failures: dict[str, str] = {}

    for start, stop in due_date_slices(today):
        label = f"vencimento {start:%d/%m/%Y}..{stop:%d/%m/%Y}"
        try:
            records = fetch_window(fetcher, {
                "data_vencimento_original_inicial": start.strftime(FMT),
                "data_vencimento_original_final": stop.strftime(FMT),
            })
            if not records:
                raise EmptySliceError(f"{label}: no invoice returned")
            logger.info(f"[invoice_vehicles] {label}: {len(records)} invoices.")
            windows.append(records)
        except Exception as e:
            logger.warning(f"[invoice_vehicles] {label} failed: {e}")
            failures[label] = str(e)

    paid_from = today - timedelta(days=PAID_DAYS_BACK)
    label = f"pagamento {paid_from:%d/%m/%Y}..{today:%d/%m/%Y}"
    try:
        paid = fetch_window(fetcher, {
            "data_pagamento_inicial": paid_from.strftime(FMT),
            "data_pagamento_final": today.strftime(FMT),
        })
        logger.info(f"[invoice_vehicles] {label}: {len(paid)} invoices.")
        windows.append(paid)
    except Exception as e:
        logger.warning(f"[invoice_vehicles] {label} failed: {e}")
        failures[label] = str(e)

    return [_minimise(r) for r in merge_by_nosso_numero(*windows)], failures


def run_invoice_vehicle_extraction(empresa: Empresa) -> None:
    logger.info(f"[{empresa.name}] Starting invoice-vehicle extraction...")
    try:
        fetcher = APIFetcher(
            empresa.credentials.base_url,
            authenticate_user(empresa.credentials),
            page_size=PAGE_SIZE,
            timeout=TIMEOUT_SECONDS,
        )
        records, failures = extract_invoice_vehicles(fetcher, local_today())
        assert_extraction_complete(failures, "invoice_vehicles")
        logger.info(f"[{empresa.name}] invoice_vehicles: {len(records)} unique invoices.")
        write_raw("invoice_vehicles", ENDPOINT, records, empresa=empresa)
    except Exception as e:
        logger.error(f"[{empresa.name}] Critical failure in the invoice-vehicle extraction: {e}")
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Extract invoices with their vehicles into raw.invoice_vehicles.")
    parser.add_argument("--empresa", choices=KNOWN_EMPRESAS, default=COMPANY,
                        help="which company's SGA to extract and whose raw dataset to land in")
    run_invoice_vehicle_extraction(load_empresa(parser.parse_args().empresa))
