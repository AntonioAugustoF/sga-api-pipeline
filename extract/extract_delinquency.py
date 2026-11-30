from extract.extract_invoices import INVOICE_ENDPOINT, build_invoice_fetcher, fetch_invoices_by_status
from infra.config import COMPANY
from infra.empresa import Empresa, load_empresa
from infra.logger import get_logger
from infra.raw_writer import write_raw

logger = get_logger(__name__)

DELINQUENCY_STATUS = 2


def run_delinquency_extraction(empresa: Empresa) -> None:
    logger.info(f"[{empresa.name}] Starting delinquency extraction (status=2, no date filter)...")

    try:
        fetcher = build_invoice_fetcher(empresa)
        records = fetch_invoices_by_status(DELINQUENCY_STATUS, fetcher, date_filters={})

        logger.info(f"Total open invoices extracted: {len(records)}")

        write_raw("delinquency", f"{INVOICE_ENDPOINT}?codigo_situacao={DELINQUENCY_STATUS}", records, empresa=empresa)

    except Exception as e:
        logger.error(f"[{empresa.name}] Critical failure in delinquency extraction: {e}")
        raise


if __name__ == "__main__":
    run_delinquency_extraction(load_empresa(COMPANY))
