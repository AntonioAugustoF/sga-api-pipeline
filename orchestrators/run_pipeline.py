"""The nightly run: extract every entity into raw, then let dbt build the warehouse.

Plain Python, started once per night by the scheduler (a Cloud Run Job behind
Cloud Scheduler) as ``python -m orchestrators.run_pipeline``. It used to be a
Prefect flow; the guarantees that flow gave are kept here explicitly:

* each independent extraction runs isolated — one failing does not stop the
  others from landing — and gets its own retry after a delay;
* dbt runs only if every independent extraction landed: a fact must not be
  merged against a dimension built from yesterday's batch;
* the invoice reconciliation runs after them, is never retried, does not hold
  dbt back, and fails the run once dbt is done;
* every company in EMPRESAS is extracted in turn, in that order, never in
  parallel (the SGA API blocks a token that bursts), each with its own
  credentials and raw dataset; one dbt build then covers all of them;
* the whole run has a timeout, enforced by a watchdog thread;
* any failure exits non-zero and sends exactly one alert, with the final
  outcome. An attempt that a retry recovers alerts nobody — a false alarm
  from an intermediate failure already happened once;
* an external dead-man's switch is pinged at start, success and failure, so a
  run that never happens is reported by someone other than the run itself.
"""

import os
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Literal, Protocol

from extract.extract_cooperatives import run_cooperative_extraction
from extract.extract_customers import run_customer_extraction
from extract.extract_delinquency import run_delinquency_extraction
from extract.extract_invoice_lookups import run_invoice_lookup_extraction
from extract.extract_invoice_vehicles import run_invoice_vehicle_extraction
from extract.extract_invoices import run_invoice_extraction
from extract.extract_regionals import run_regional_extraction
from extract.extract_statuses import run_status_extraction
from extract.extract_vehicles import run_vehicle_extraction
from extract.extract_volunteers import run_volunteer_extraction
from infra.alerts import LOCAL_TZ, send_failure_alert
from infra.config import config
from infra.dbt_runner import DbtBuildError, run_dbt_build
from infra.empresa import Empresa, configured_empresas
from infra.healthcheck import HealthcheckEvent, ping
from infra.logger import get_logger

logger = get_logger(__name__)

# Independent of each other: one failing does not stop the rest from landing.
# Each receives the company it extracts and uses nothing but that company's
# credentials and raw dataset.
INDEPENDENT_EXTRACTIONS: dict[str, Callable[[Empresa], None]] = {
    "statuses": run_status_extraction,
    "volunteers": run_volunteer_extraction,
    "cooperatives": run_cooperative_extraction,
    "regionals": run_regional_extraction,
    "customers": run_customer_extraction,
    "vehicles": run_vehicle_extraction,
    "invoices": run_invoice_extraction,
    "invoice_vehicles": run_invoice_vehicle_extraction,
    "delinquency": run_delinquency_extraction,
}

# The morning run (RUN_MODE=morning, 09:30): what the cobrança spreadsheets read,
# refreshed after the SGA's 08:00 collection manager and the morning bank return.
# Invoices and their vehicles, the open list, and the vehicle and customer
# situations; volunteers for the names. Cooperatives and regionals keep the
# night's batch. No invoice lookups: the night reconciles them.
MORNING_EXTRACTIONS = (
    "statuses",
    "volunteers",
    "customers",
    "vehicles",
    "invoices",
    "delinquency",
    "invoice_vehicles",
)
# The daily delinquency photograph stays the night's: its history is a series
# of 04:00 pictures, and a 09:30 one would break the series.
MORNING_DBT_EXCLUDE = ("fact_delinquency_snapshot",)

# Step-level retry on top of the per-request retry in infra/retry.py: that one
# absorbs a dropped connection, this one a longer outage of the source. A retry
# re-runs the whole extraction, which is safe because raw is append-only and a
# batch lands whole or not at all.
EXTRACTION_RETRIES = 1
EXTRACTION_RETRY_DELAY_SECONDS = 600.0

# 6h: cuts a hung run; well above a legitimately slow night.
RUN_TIMEOUT_SECONDS = 21600.0

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_TIMED_OUT = 124  # same convention as coreutils' timeout

StepStatus = Literal["running", "success", "failed", "skipped", "timed-out"]


class ExtractionFailedError(RuntimeError):
    """Raised before dbt when any extraction failed, so no model builds on a stale batch."""


@dataclass
class StepResult:
    """Outcome of one step, mutated in place so the watchdog sees a step in progress."""

    name: str
    status: StepStatus = "running"
    attempts: int = 0
    duration_seconds: float = 0.0
    error: str | None = None


@dataclass(frozen=True)
class RunSettings:
    retries: int = EXTRACTION_RETRIES
    retry_delay_seconds: float = EXTRACTION_RETRY_DELAY_SECONDS
    timeout_seconds: float = RUN_TIMEOUT_SECONDS

    @classmethod
    def from_env(cls) -> "RunSettings":
        """Reads overrides from the environment; a malformed value raises instead of falling back."""

        def _read(name: str, default: float) -> float:
            raw = os.getenv(name)
            if raw is None or not raw.strip():
                return default
            value = float(raw)
            if value < 0:
                raise ValueError(f"{name} must not be negative, got {raw!r}")
            return value

        return cls(
            retries=int(_read("EXTRACTION_RETRIES", EXTRACTION_RETRIES)),
            retry_delay_seconds=_read("EXTRACTION_RETRY_DELAY_SECONDS", EXTRACTION_RETRY_DELAY_SECONDS),
            timeout_seconds=_read("RUN_TIMEOUT_SECONDS", RUN_TIMEOUT_SECONDS),
        )


@dataclass(frozen=True)
class PipelineSteps:
    """What the run executes. Injected in tests; the defaults are the real steps."""

    extractions: Mapping[str, Callable[[Empresa], None]] = field(default_factory=lambda: dict(INDEPENDENT_EXTRACTIONS))
    invoice_lookups: Callable[[Empresa], None] = run_invoice_lookup_extraction
    dbt_build: Callable[[], None] = run_dbt_build
    validate_config: Callable[[], None] = config.validate
    invoice_lookups_enabled: Callable[[], bool] = config.invoice_lookups_enabled
    # Called after validate_config, so a missing credential is reported by name first.
    empresas: Callable[[], list[Empresa]] = configured_empresas

    @classmethod
    def for_mode(cls, mode: str) -> "PipelineSteps":
        """The real steps of a nightly or a morning run."""
        if mode == "nightly":
            return cls()
        if mode == "morning":
            return cls(
                extractions={name: INDEPENDENT_EXTRACTIONS[name] for name in MORNING_EXTRACTIONS},
                dbt_build=partial(run_dbt_build, exclude=MORNING_DBT_EXCLUDE),
                invoice_lookups_enabled=lambda: False,
            )
        raise ValueError(f"Unknown run mode {mode!r}.")


def step_name(empresa: Empresa, step: str) -> str:
    """'guardian:extract-vehicles': the company leads, so logs, alert and summary all name it."""
    return f"{empresa.name}:{step}"


class Watchdog(Protocol):
    def cancel(self) -> None: ...


def _start_watchdog(timeout_seconds: float, on_timeout: Callable[[], None]) -> Watchdog:
    timer = threading.Timer(timeout_seconds, on_timeout)
    timer.daemon = True
    timer.start()
    return timer


def run_step(
    name: str,
    fn: Callable[[], None],
    *,
    retries: int,
    retry_delay_seconds: float,
    sleep: Callable[[float], None],
    results: list[StepResult],
) -> StepResult:
    """Runs one step, retrying it up to ``retries`` times. Never raises: the outcome is in the result.

    Catching here is what isolates the extractions from each other. The failure
    is not swallowed — the caller turns any failed result into an exception.
    """
    result = StepResult(name=name)
    results.append(result)
    started = time.monotonic()
    max_attempts = retries + 1

    logger.info(f"Step '{name}' starting.")
    for attempt in range(1, max_attempts + 1):
        result.attempts = attempt
        try:
            fn()
        except Exception as e:
            result.error = f"{type(e).__name__}: {e}"
            if attempt < max_attempts:
                logger.warning(
                    f"Step '{name}' failed on attempt {attempt}/{max_attempts}: {result.error}. "
                    f"Retrying in {retry_delay_seconds:.0f}s."
                )
                sleep(retry_delay_seconds)
                continue
            logger.error(f"Step '{name}' failed after {attempt} attempt(s).", exc_info=e)
            result.status = "failed"
        else:
            if attempt > 1:
                logger.info(f"Step '{name}' recovered on attempt {attempt}/{max_attempts}.")
            result.status = "success"
            result.error = None
        break

    result.duration_seconds = time.monotonic() - started
    return result


def _skip(names: list[str], results: list[StepResult]) -> None:
    results.extend(StepResult(name=name, status="skipped") for name in names)


def run_pipeline(
    steps: PipelineSteps,
    settings: RunSettings,
    *,
    sleep: Callable[[float], None] = time.sleep,
    results: list[StepResult] | None = None,
) -> list[StepResult]:
    """Runs every step and raises if any failed. Returns the per-step results.

    The invoice reconciliation runs last among the extractions because its
    candidate set is computed against the delinquency batch of this same run.
    It only corrects rows the listing already brought, so if it fails tonight's
    batches are still complete and the warehouse is still built from them; the
    run fails afterwards, so the alert fires anyway. It is not retried: a 403
    from the source means "stop calling".

    With several companies, every extraction of the first runs, then every
    extraction of the next, one at a time; then each company's reconciliation;
    then one dbt build over all of them. A failed extraction of any company
    keeps dbt from running: the warehouse is built from one consistent night,
    not from one company's new batches beside another's old ones.
    """
    results = [] if results is None else results
    logger.info("Starting full pipeline...")

    steps.validate_config()
    # Read before the extractions, so a malformed value fails the run up front.
    lookups_enabled = steps.invoice_lookups_enabled()
    empresas = steps.empresas()
    if not empresas:
        raise RuntimeError("No empresa to extract; EMPRESAS resolved to an empty list.")
    logger.info(f"Empresas in this run, in order: {', '.join(e.name for e in empresas)}.")

    extraction_results = [
        run_step(
            step_name(empresa, f"extract-{name}"),
            partial(fn, empresa),
            retries=settings.retries,
            retry_delay_seconds=settings.retry_delay_seconds,
            sleep=sleep,
            results=results,
        )
        for empresa in empresas
        for name, fn in steps.extractions.items()
    ]

    lookup_names = [step_name(empresa, "extract-invoice-lookups") for empresa in empresas]

    failed = [r.name for r in extraction_results if r.status != "success"]
    if failed:
        _skip([*lookup_names, "dbt-build"], results)
        raise ExtractionFailedError(
            f"{len(failed)} extraction(s) failed: {', '.join(failed)}. dbt was not run, so the warehouse "
            "still reflects the previous night; see each step's log for the cause."
        )

    lookups: list[StepResult] = []
    if lookups_enabled:
        lookups = [
            run_step(
                name,
                partial(steps.invoice_lookups, empresa),
                retries=0,
                retry_delay_seconds=0.0,
                sleep=sleep,
                results=results,
            )
            for empresa, name in zip(empresas, lookup_names, strict=True)
        ]
    else:
        _skip(lookup_names, results)
        logger.warning(
            "Invoice lookups skipped: INVOICE_LOOKUPS_ENABLED=false. Open invoices missing from "
            "the delinquency batch are not reconciled in this warehouse."
        )
    dbt = run_step("dbt-build", steps.dbt_build, retries=0, retry_delay_seconds=0.0, sleep=sleep, results=results)

    failed_lookups = [r for r in lookups if r.status != "success"]
    if dbt.status != "success":
        suffix = (
            f" The invoice reconciliation failed too: {', '.join(r.name for r in failed_lookups)}."
            if failed_lookups
            else ""
        )
        raise DbtBuildError(f"{dbt.error}{suffix}")

    if failed_lookups:
        detail = "; ".join(f"{r.name}: {r.error}" for r in failed_lookups)
        raise ExtractionFailedError(
            f"The invoice reconciliation failed ({detail}). The warehouse was built from tonight's "
            "batches, but invoices whose status changed since the listing were not corrected."
        )

    logger.info("Pipeline finished successfully.")
    return results


def format_summary(results: list[StepResult]) -> str:
    """Renders the per-step table logged at the end of every run."""
    width = max([len("step"), *(len(r.name) for r in results)])
    lines = [f"{'step':<{width}}  {'status':<9}  attempts  duration"]
    lines += [
        f"{r.name:<{width}}  {r.status:<9}  {r.attempts:>8}  {r.duration_seconds:>7.1f}s" for r in results
    ]
    return "\n".join(lines)


def _run_name() -> str:
    # Set by Cloud Run Jobs on every execution; it is what the console and the
    # logs are filtered by, so the alert names the same thing.
    return os.getenv("CLOUD_RUN_EXECUTION") or "execução local"


class _Outcome:
    """Lets exactly one of the main thread and the watchdog report the run's end."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._claimed = False

    def claim(self) -> bool:
        with self._lock:
            if self._claimed:
                return False
            self._claimed = True
            return True


def main(
    *,
    steps: PipelineSteps | None = None,
    settings: RunSettings | None = None,
    sleep: Callable[[float], None] = time.sleep,
    alert: Callable[..., None] = send_failure_alert,
    healthcheck: Callable[..., None] = ping,
    start_watchdog: Callable[[float, Callable[[], None]], Watchdog] = _start_watchdog,
    exit_now: Callable[[int], None] = os._exit,
) -> int:
    """Runs the pipeline once and returns the process exit code."""
    run_id = str(uuid.uuid4())
    run_name = _run_name()
    results: list[StepResult] = []
    outcome = _Outcome()

    def _ping(event: HealthcheckEvent, body: str | None = None) -> None:
        healthcheck(event, run_id=run_id, body=body)

    def _fail(reason: str) -> None:
        logger.error(f"Pipeline failed: {reason}")
        alert(reason, run_name, datetime.now(LOCAL_TZ))
        _ping("fail", f"{reason}\n\n{format_summary(results)}")

    _ping("start")

    try:
        settings = settings or RunSettings.from_env()
        steps = steps or PipelineSteps.for_mode(config.run_mode())
    except Exception as e:
        _fail(f"Invalid run configuration: {type(e).__name__}: {e}")
        return EXIT_FAILED

    def _on_timeout() -> None:
        # Runs on the watchdog thread while the main thread is still stuck in a
        # step. It cannot interrupt that step, so it reports and ends the process.
        if not outcome.claim():
            return
        running = [r.name for r in results if r.status == "running"]
        for r in results:
            if r.status == "running":
                r.status = "timed-out"
        where = f" while running {', '.join(running)}" if running else ""
        logger.error("Run summary:\n" + format_summary(results))
        _fail(f"The run exceeded its {settings.timeout_seconds:.0f}s timeout{where}.")
        sys.stdout.flush()
        sys.stderr.flush()
        exit_now(EXIT_TIMED_OUT)

    watchdog = start_watchdog(settings.timeout_seconds, _on_timeout)
    error: Exception | None = None
    try:
        run_pipeline(steps, settings, sleep=sleep, results=results)
    except Exception as e:
        error = e
    finally:
        watchdog.cancel()

    if not outcome.claim():
        # The watchdog already reported this run as timed out.
        return EXIT_TIMED_OUT

    summary = format_summary(results)
    if error is not None:
        logger.error("Run summary:\n" + summary)
        _fail(f"{type(error).__name__}: {error}")
        return EXIT_FAILED

    logger.info("Run summary:\n" + summary)
    _ping("success", summary)
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
