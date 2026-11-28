"""Siri engine: the existing strict preview provider, lifted into the protocol.

Every invariant of SiriPreviewProvider (fresh turn, single submit, identity,
placeholder handoff, stable capture) is unchanged; this only types the result.
"""
from __future__ import annotations

import time

from ..protocol import from_preview
from .base import NotSubmitted
from ...relay import RelayFailure


class SiriEngine:
    name = 'siri'

    def __init__(self, provider, *, clock=time.time):
        self.provider = provider
        self.clock = clock

    def run(self, route, ticket):
        started = self.clock()
        port = getattr(self.provider, 'port', None)
        # Without a port we cannot see when submit starts, so every failure stays uncertain.
        reached = [port is None]
        if port is not None:
            submit = port.submit

            def tracked(*args, **kwargs):
                reached[0] = True
                return submit(*args, **kwargs)
            port.submit = tracked
        try:
            preview = self.provider(ticket)
        except RelayFailure as exc:
            if not reached[0]:
                raise NotSubmitted(*exc.args) from exc
            raise
        finally:
            if port is not None:
                del port.submit
        return from_preview(preview, started, self.clock())
