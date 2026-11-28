from __future__ import annotations

import subprocess
import time

from ...relay import RelayFailure


class NotSubmitted(RelayFailure):
    """The engine failed before the request reached it; nothing can have run."""


class EngineDisabled(NotSubmitted):
    pass


def remaining(ticket, floor=0.05):
    ticket.check()
    left = ticket.deadline - time.monotonic()
    if left <= floor:
        raise RelayFailure('deadline')
    return left


def run_process(cmd, *, timeout, input_text=None):
    """Single attempt. A timeout after launch is uncertain, never retried."""
    try:
        return subprocess.run(cmd, input=input_text, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RelayFailure('submission_uncertain') from exc
    except OSError as exc:
        raise NotSubmitted('engine_unavailable') from exc
