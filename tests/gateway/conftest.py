import threading
import time
from pathlib import Path

import pytest

from siri_cli.relay import Incoming, Ticket


@pytest.fixture
def ticket(tmp_path):
    def make(query='hello', rid='r1', timeout=30):
        return Ticket(rid, Incoming(rid, 'c', query), tmp_path / rid, time.monotonic() + timeout, threading.Event())
    return make
