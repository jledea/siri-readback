"""Siri engine: the existing strict preview provider, lifted into the protocol.

Every invariant of SiriPreviewProvider (fresh turn, single submit, identity,
placeholder handoff, stable capture) is unchanged; this only types the result.
"""
from __future__ import annotations

import time

from ..protocol import from_preview


class SiriEngine:
    name = 'siri'

    def __init__(self, provider, *, clock=time.time):
        self.provider = provider
        self.clock = clock

    def run(self, route, ticket):
        started = self.clock()
        preview = self.provider(ticket)
        return from_preview(preview, started, self.clock())
