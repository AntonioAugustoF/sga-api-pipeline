from collections.abc import Callable

import pytest

from infra.dbt_runner import DbtBuildError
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

SETTINGS = RunSettings(retries=1, retry_delay_seconds=600, timeout_seconds=21600)


class _Step:
    """A fake step that fails its first ``failures`` calls, then succeeds."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1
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
) -> PipelineSteps:
    return PipelineSteps(
        extractions=extractions if extractions is not None else {"vehicles": _Step(), "invoices": _Step()},
        invoice_lookups=lookups or _Step(),
        dbt_build=dbt or _Step(),
        validate_config=lambda: None,
        invoice_lookups_enabled=lambda: lookups_enabled,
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
    assert _by_name(results)["extract-invoices"].status == "success"


def test_a_failing_extraction_is_retried_once_after_the_configured_delay():
    broken = _Step(failures=99)
    sleeps: list[float] = []
    results: list[StepResult] = []

    with pytest.raises(ExtractionFailedError):
        run_pipeline(_steps({"vehicles": broken}), SETTINGS, sleep=sleeps.append, results=results)

    assert broken.calls == 2
    assert sleeps == [600]
    assert _by_name(results)["extract-vehicles"].attempts == 2


def test_a_retry_that_recovers_counts_as_success():
    results = run_pipeline(_steps({"vehicles": _Step(failures=1)}), SETTINGS, sleep=_no_sleep)

    step = _by_name(results)["extract-vehicles"]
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
    assert [r.name for r in results][-2:] == ["extract-invoice-lookups", "dbt-build"]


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

    def _hangs_past_the_deadline() -> None:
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
    assert _by_name(results)["extract-invoice-lookups"].status == "skipped"
