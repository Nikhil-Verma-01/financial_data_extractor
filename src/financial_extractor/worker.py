from collections.abc import Callable
from math import isfinite
from multiprocessing import get_context
from multiprocessing.connection import Connection
from pathlib import Path
from time import monotonic

from .model import InputLimits, Scope
from .reconcile import Job, run_job

DEFAULT_TIMEOUT_SECONDS = 60


class RunCancelled(Exception):
    pass


class RunTimedOut(Exception):
    pass


class WorkerFailed(Exception):
    pass


def run_isolated_job(
    statement_path: Path,
    ledger_path: Path,
    scope: Scope,
    *,
    debit_increases: bool,
    ledger_scope_confirmed: bool,
    ledger_sheet: str | None = None,
    ledger_columns: tuple[str, ...] | None = None,
    limits: InputLimits = InputLimits(),
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    cancelled: Callable[[], bool] | None = None,
) -> Job:
    if not isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("The timeout must be a positive number of seconds.")
    if cancelled is not None and cancelled():
        raise RunCancelled("Processing cancelled.")

    context = get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    process = context.Process(
        target=_parse,
        args=(writer, statement_path, ledger_path, scope),
        kwargs={
            "debit_increases": debit_increases,
            "ledger_scope_confirmed": ledger_scope_confirmed,
            "ledger_sheet": ledger_sheet,
            "ledger_columns": ledger_columns,
            "limits": limits,
        },
    )
    deadline = monotonic() + timeout_seconds
    with reader, writer:
        try:
            process.start()
        except OSError as error:
            raise WorkerFailed("The processing worker could not start.") from error
        writer.close()
        try:
            while True:
                if cancelled is not None and cancelled():
                    raise RunCancelled("Processing cancelled.")
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise RunTimedOut(
                        "Processing exceeded the time limit. Try a smaller period export."
                    )
                if reader.poll(min(remaining, 0.05)):
                    result = reader.recv()
                    if cancelled is not None and cancelled():
                        raise RunCancelled("Processing cancelled.")
                    if result is None:
                        raise WorkerFailed(
                            "The processing worker could not read the inputs."
                        )
                    return result
        except (EOFError, OSError) as error:
            raise WorkerFailed(
                "The processing worker exited before returning a result."
            ) from error
        finally:
            process.join(0.1)
            if process.is_alive():
                process.kill()
                process.join()
            process.close()


def _parse(
    writer: Connection, statement: Path, ledger: Path, scope: Scope, **options
) -> None:
    with writer:
        try:
            job = run_job(statement, ledger, scope, **options)
        except Exception:
            writer.send(None)
        else:
            writer.send(job)
