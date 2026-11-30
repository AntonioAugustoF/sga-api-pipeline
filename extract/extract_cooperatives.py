from infra.api_fetcher import APIFetcher, deduplicate_by_key
from infra.authenticator import authenticate_user
from infra.config import COMPANY
from infra.empresa import Empresa, load_empresa
from infra.extraction_guard import assert_extraction_complete
from infra.logger import get_logger
from infra.raw_writer import write_raw

logger = get_logger(__name__)

TARGET_STATUSES = ["ativo", "inativo"]


def extract_cooperatives_by_status(status_name: str, fetcher: APIFetcher) -> list[dict]:
    records = fetcher.fetch_by_page(
        endpoint="/listar/cooperativa/ativo",
        base_payload={"situacao": status_name},
        page_param="pagina",
        items_key="cooperativas",
    )
    for cooperative in records:
        cooperative["situacao_origem"] = status_name
    return records


def run_cooperative_extraction(empresa: Empresa) -> None:
    logger.info(f"[{empresa.name}] Starting cooperative extraction pipeline...")

    try:
        user_token = authenticate_user(empresa.credentials)
        fetcher = APIFetcher(empresa.credentials.base_url, user_token)

        all_records: list[dict] = []
        failures: dict[str, str] = {}
        for status in TARGET_STATUSES:
            try:
                all_records.extend(extract_cooperatives_by_status(status, fetcher))
            except Exception as e:
                logger.warning(f"Error extracting cooperatives for status {status}: {e}")
                failures[status] = str(e)

        # Both statuses land every night; one missing would silently drop every
        # cooperative in it from the dimension.
        assert_extraction_complete(failures, "cooperatives")

        unique_cooperatives = deduplicate_by_key(all_records, "codigo_cooperativa")
        logger.info(f"Total extracted: {len(all_records)} | Unique: {len(unique_cooperatives)}")

        write_raw("cooperatives", "/listar/cooperativa/ativo", unique_cooperatives, empresa=empresa)

    except Exception as e:
        logger.error(f"[{empresa.name}] Critical failure in the cooperative extraction pipeline: {e}")
        raise


if __name__ == "__main__":
    run_cooperative_extraction(load_empresa(COMPANY))
