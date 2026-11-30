from collections.abc import Callable

import pytest

from infra.dbt_runner import DbtBuildError
from infra.empresa import Empresa
from orchestrators.run_pipeline import (
    EXIT_FAILED,
    EXIT_OK,
    EXIT_TIMED_OUT,
    ExtractionFailedError,
    PipelineSteps,
    RunSettings,
    StepResult,
    format_summary,
    main,
    run_pipeline,
)
from tests.empresas import COMPANY_CTX, GUARDIAN_CTX

SETTINGS = RunSettings(retries=1, retry_delay_seconds=600, timeout_seconds=21600)


class _Step:
    """A fake step that fails its first ``failures`` calls, then succeeds."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls = 0
        self.empresas: list[str] = []

    def __call__(self, empresa: Empresa | None = None) -> None:
        self.calls += 1
        if empresa is not None:
            self.empresas.append(empresa.name)
        if self.calls <= self.failures:
            raise RuntimeError("source unavailable")


class _Recorder:
    """Stands in for sleep, the Discord alert, the healthcheck and os._exit."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []
        self.alerts: list[tuple] = []
        self.pings: list[str] = []
        self.exits: list[int] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    def alert(self, *args: object) -> None:
        self.alerts.append(args)

    def healthcheck(self, event: str, **_: object) -> None:
        self.pings.append(event)


class _FakeWatchdog:
    def __init__(self) -> None:
        self.cancelled = False
        self.on_timeout: Callable[[], None] | None = None

    def start(self, _timeout: float, on_timeout: Callable[[], None]) -> "_FakeWatchdog":
        self.on_timeout = on_timeout
        return self

    def cancel(self) -> None:
        self.cancelled = True


def _steps(
    extractions: dict[str, Callable[[], None]] | None = None,
    lookups: Callable[[], None] | None = None,
    dbt: Callable[[], None] | None = None,
    lookups_enabled: bool = True,
    empresas: list[Empresa] | None = None,
) -> PipelineSteps:
    return PipelineSteps(
        extractions=extractions if extractions is not None else {"vehicles": _Step(), "invoices": _Step()},
        invoice_lookups=lookups or _Step(),
        dbt_build=dbt or _Step(),
        validate_config=lambda: None,
        invoice_lookups_enabled=lambda: lookups_enabled,
        empresas=lambda: empresas if empresas is not None else [COMPANY_CTX],
    )


def _main(steps: PipelineSteps, rec: _Recorder, watchdog: _FakeWatchdog | None = None) -> int:
    watchdog = watchdog or _FakeWatchdog()
    return main(
        steps=steps,
        settings=SETTINGS,
        sleep=rec.sleep,
        alert=rec.alert,
        healthcheck=rec.healthcheck,
        start_watchdog=watchdog.start,
        exit_now=rec.exits.append,
    )


def _by_name(results: list[StepResult]) -> dict[str, StepResult]:
    return {r.name: r for r in results}


def _no_sleep(_seconds: float) -> None:
    return None


# ---------------------------------------------------------------------------
# run_pipeline: isolation, retry, gating
# ---------------------------------------------------------------------------


def test_one_failing_extraction_does_not_stop_the_others():
    broken, after = _Step(failures=99), _Step()
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError, match="extract-vehicles"):
        run_pipeline(_steps({"vehicles": broken, "invoices": after}), SETTINGS, sleep=_no_sleep, results=results)

    assert after.calls == 1
    assert _by_name(results)["company:extract-invoices"].status == "success"


def test_a_failing_extraction_is_retried_once_after_the_configured_delay():
    broken = _Step(failures=99)
    sleeps: list[float] = []
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError):
        run_pipeline(_steps({"vehicles": broken}), SETTINGS, sleep=sleeps.append, results=results)

    assert broken.calls == 2
    assert sleeps == [600]
    assert _by_name(results)["company:extract-vehicles"].attempts == 2


def test_a_retry_that_recovers_counts_as_success():
    results = run_pipeline(_steps({"vehicles": _Step(failures=1)}), SETTINGS, sleep=_no_sleep)

    step = _by_name(results)["company:extract-vehicles"]
    assert (step.status, step.attempts, step.error) == ("success", 2, None)


def test_dbt_and_lookups_do_not_run_when_any_extraction_failed():
    dbt, lookups = _Step(), _Step()
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError, match="1 extraction"):
        run_pipeline(
            _steps({"vehicles": _Step(failures=99), "invoices": _Step()}, lookups=lookups, dbt=dbt),
            SETTINGS,
            sleep=_no_sleep,
            results=results,
        )

    assert dbt.calls == 0
    assert lookups.calls == 0
    assert _by_name(results)["dbt-build"].status == "skipped"


def test_failing_lookups_do_not_block_dbt_but_fail_the_run_after_it():
    lookups, dbt = _Step(failures=99), _Step()
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError, match="invoice reconciliation"):
        run_pipeline(_steps(lookups=lookups, dbt=dbt), SETTINGS, sleep=_no_sleep, results=results)

    assert dbt.calls == 1
    assert lookups.calls == 1, "a 403 from the source means stop calling: lookups are never retried"
    assert [r.name for r in results][-2:] == ["company:extract-invoice-lookups", "dbt-build"]


def test_a_failing_dbt_build_fails_the_run_and_is_not_retried():
    dbt = _Step(failures=99)

    with pytest.raises(DbtBuildError):
        run_pipeline(_steps(dbt=dbt), SETTINGS, sleep=_no_sleep)

    assert dbt.calls == 1


def test_summary_lists_every_step_with_status_attempts_and_duration():
    summary = format_summary([StepResult("extract-vehicles", "success", 2, 12.34), StepResult("dbt-build", "skipped")])

    assert "extract-vehicles" in summary and "success" in summary and "12.3s" in summary
    assert "dbt-build" in summary and "skipped" in summary


# ---------------------------------------------------------------------------
# main: alerting, healthcheck, exit codes, timeout
# ---------------------------------------------------------------------------


def test_success_exits_zero_and_never_alerts():
    rec = _Recorder()

    assert _main(_steps(), rec) == EXIT_OK
    assert rec.alerts == []
    assert rec.pings == ["start", "success"]


def test_no_alert_when_a_retry_recovers():
    rec = _Recorder()

    assert _main(_steps({"vehicles": _Step(failures=1)}), rec) == EXIT_OK
    assert rec.alerts == []
    assert rec.sleeps == [600]
    assert rec.pings == ["start", "success"]


def test_the_alert_is_sent_once_on_the_final_failure():
    rec = _Recorder()
    steps = _steps({"vehicles": _Step(failures=99), "invoices": _Step(failures=99)})

    assert _main(steps, rec) == EXIT_FAILED
    assert len(rec.alerts) == 1, "two failed attempts per step, but one alert per run"
    reason, run_name, _when = rec.alerts[0]
    assert "extract-vehicles" in reason and "extract-invoices" in reason
    assert run_name
    assert rec.pings == ["start", "fail"]


def test_lookup_failure_alerts_once_after_dbt_ran():
    rec, dbt = _Recorder(), _Step()

    assert _main(_steps(lookups=_Step(failures=99), dbt=dbt), rec) == EXIT_FAILED
    assert dbt.calls == 1
    assert len(rec.alerts) == 1


def test_a_config_error_alerts_and_fails():
    rec = _Recorder()

    def _missing() -> None:
        raise RuntimeError("Missing required environment variables: API_KEY")

    steps = PipelineSteps(extractions={}, invoice_lookups=_Step(), dbt_build=_Step(), validate_config=_missing)

    assert _main(steps, rec) == EXIT_FAILED
    assert len(rec.alerts) == 1
    assert "API_KEY" in rec.alerts[0][0]


def test_the_watchdog_is_cancelled_when_the_run_ends():
    rec, watchdog = _Recorder(), _FakeWatchdog()

    _main(_steps(), rec, watchdog)

    assert watchdog.cancelled
    assert rec.exits == []


def test_timeout_alerts_once_and_exits_with_the_timeout_code():
    rec, watchdog = _Recorder(), _FakeWatchdog()

    def _hangs_past_the_deadline(_empresa: Empresa) -> None:
        # The watchdog fires while this step is still running.
        assert watchdog.on_timeout is not None
        watchdog.on_timeout()

    code = _main(_steps({"vehicles": _hangs_past_the_deadline}), rec, watchdog)

    assert rec.exits == [EXIT_TIMED_OUT]
    assert code == EXIT_TIMED_OUT
    assert len(rec.alerts) == 1, "the main thread must not report a second outcome after the watchdog"
    assert "timeout" in rec.alerts[0][0] and "extract-vehicles" in rec.alerts[0][0]
    assert rec.pings == ["start", "fail"]


def test_settings_reject_a_malformed_override(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EXTRACTION_RETRY_DELAY_SECONDS", "ten minutes")

    with pytest.raises(ValueError):
        RunSettings.from_env()


def test_settings_default_to_one_retry_after_ten_minutes_within_six_hours(monkeypatch: pytest.MonkeyPatch):
    for name in ("EXTRACTION_RETRIES", "EXTRACTION_RETRY_DELAY_SECONDS", "RUN_TIMEOUT_SECONDS"):
        monkeypatch.delenv(name, raising=False)

    assert RunSettings.from_env() == RunSettings(retries=1, retry_delay_seconds=600, timeout_seconds=21600)


def test_disabled_lookups_are_skipped_and_dbt_still_runs():
    lookups, dbt = _Step(), _Step()
    results: list[StepResult] = []

    run_pipeline(_steps(lookups=lookups, dbt=dbt, lookups_enabled=False), SETTINGS, sleep=_no_sleep, results=results)

    assert lookups.calls == 0
    assert dbt.calls == 1
    assert _by_name(results)["company:extract-invoice-lookups"].status == "skipped"


# ---------------------------------------------------------------------------
# Several companies in one run
# ---------------------------------------------------------------------------

BOTH = [COMPANY_CTX, GUARDIAN_CTX]


def test_each_company_runs_all_its_extractions_in_turn_then_lookups_then_one_dbt():
    vehicles, invoices, lookups, dbt = _Step(), _Step(), _Step(), _Step()

    results = run_pipeline(
        _steps({"vehicles": vehicles, "invoices": invoices}, lookups=lookups, dbt=dbt, empresas=BOTH),
        SETTINGS,
        sleep=_no_sleep,
    )

    assert [r.name for r in results] == [
        "company:extract-vehicles",
        "company:extract-invoices",
        "guardian:extract-vehicles",
        "guardian:extract-invoices",
        "company:extract-invoice-lookups",
        "guardian:extract-invoice-lookups",
        "dbt-build",
    ]
    assert vehicles.empresas == ["company", "guardian"]
    assert invoices.empresas == ["company", "guardian"]
    assert lookups.empresas == ["company", "guardian"]
    assert dbt.calls == 1


def test_the_order_follows_empresas():
    step = _Step()
    results = run_pipeline(_steps({"vehicles": step}, empresas=[GUARDIAN_CTX, COMPANY_CTX]), SETTINGS, sleep=_no_sleep)

    assert step.empresas == ["guardian", "company"]
    assert results[0].name == "guardian:extract-vehicles"


def test_a_guardian_extraction_failure_keeps_dbt_and_every_lookup_from_running():
    company_vehicles_ran: list[str] = []

    def vehicles(empresa: Empresa) -> None:
        company_vehicles_ran.append(empresa.name)
        if empresa.name == "guardian":
            raise RuntimeError("guardian source down")

    lookups, dbt = _Step(), _Step()
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError, match="guardian:extract-vehicles") as excinfo:
        run_pipeline(
            _steps({"vehicles": vehicles, "invoices": _Step()}, lookups=lookups, dbt=dbt, empresas=BOTH),
            SETTINGS,
            sleep=_no_sleep,
            results=results,
        )

    assert "company:" not in str(excinfo.value)
    assert company_vehicles_ran == ["company", "guardian", "guardian"], "guardian's step is retried once"
    by_name = _by_name(results)
    assert by_name["company:extract-vehicles"].status == "success"
    assert by_name["guardian:extract-invoices"].status == "success", "the other steps still land"
    assert by_name["company:extract-invoice-lookups"].status == "skipped"
    assert by_name["guardian:extract-invoice-lookups"].status == "skipped"
    assert by_name["dbt-build"].status == "skipped"
    assert lookups.calls == 0 and dbt.calls == 0


def test_a_guardian_lookup_failure_does_not_block_dbt_and_fails_the_run_naming_guardian():
    def lookups(empresa: Empresa) -> None:
        if empresa.name == "guardian":
            raise RuntimeError("403")

    dbt = _Step()
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError, match="guardian:extract-invoice-lookups") as excinfo:
        run_pipeline(_steps(lookups=lookups, dbt=dbt, empresas=BOTH), SETTINGS, sleep=_no_sleep, results=results)

    assert "company:extract-invoice-lookups" not in str(excinfo.value)
    assert dbt.calls == 1
    assert _by_name(results)["company:extract-invoice-lookups"].status == "success"


def test_dbt_failure_mentions_which_company_lookups_failed_too():
    def lookups(empresa: Empresa) -> None:
        if empresa.name == "company":
            raise RuntimeError("403")

    with pytest.raises(DbtBuildError, match=r"failed too: company:extract-invoice-lookups\.$"):
        run_pipeline(_steps(lookups=lookups, dbt=_Step(failures=99), empresas=BOTH), SETTINGS, sleep=_no_sleep)


def test_disabled_lookups_skip_every_company():
    results = run_pipeline(_steps(lookups_enabled=False, empresas=BOTH), SETTINGS, sleep=_no_sleep)

    by_name = _by_name(results)
    assert by_name["company:extract-invoice-lookups"].status == "skipped"
    assert by_name["guardian:extract-invoice-lookups"].status == "skipped"
    assert by_name["dbt-build"].status == "success"


def test_the_alert_and_the_healthcheck_name_the_failing_company():
    rec = _Recorder()
    bodies: list[str | None] = []

    def healthcheck(event: str, body: str | None = None, **_: object) -> None:
        rec.pings.append(event)
        bodies.append(body)

    def vehicles(empresa: Empresa) -> None:
        if empresa.name == "guardian":
            raise RuntimeError("down")

    code = main(
        steps=_steps({"vehicles": vehicles}, empresas=BOTH),
        settings=SETTINGS,
        sleep=rec.sleep,
        alert=rec.alert,
        healthcheck=healthcheck,
        start_watchdog=_FakeWatchdog().start,
        exit_now=rec.exits.append,
    )

    assert code == EXIT_FAILED
    assert len(rec.alerts) == 1
    assert "guardian:extract-vehicles" in rec.alerts[0][0]
    assert bodies[-1] is not None and "guardian:extract-vehicles" in bodies[-1]


def test_an_invalid_empresa_configuration_fails_before_any_extraction():
    rec, step = _Recorder(), _Step()

    def _bad() -> list[Empresa]:
        raise RuntimeError("Empresa 'guardian' is missing required environment variables: GUARDIAN_API_KEY.")

    steps = PipelineSteps(
        extractions={"vehicles": step},
        invoice_lookups=_Step(),
        dbt_build=_Step(),
        validate_config=lambda: None,
        invoice_lookups_enabled=lambda: True,
        empresas=_bad,
    )

    assert _main(steps, rec) == EXIT_FAILED
    assert step.calls == 0
    assert "GUARDIAN_API_KEY" in rec.alerts[0][0]
