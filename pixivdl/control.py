"""Stop flag, logging and progress hooks shared by the CLI, the GUI and the workers."""

import threading

STOP = threading.Event()
LOG_HOOK = None          # set by the GUI to receive log lines
PROGRESS_HOOK = None     # set by the GUI to receive progress updates


class StopRequested(Exception):
    """The user pressed Stop."""


class FatalError(Exception):
    """Error that should not be retried (404, deleted work, no permission...)."""


def check_stop() -> None:
    if STOP.is_set():
        raise StopRequested()


def sleep(sec: float) -> None:
    if STOP.wait(sec):
        raise StopRequested()


def log(msg: str) -> None:
    if LOG_HOOK:
        LOG_HOOK(msg)
        return
    try:
        print(msg, flush=True)
    except Exception:
        pass


def progress(**info) -> None:
    if PROGRESS_HOOK:
        PROGRESS_HOOK(info)
