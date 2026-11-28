"""Native Shortcuts engine (and App Intents, which Shortcuts exposes as actions).

Uses ``shortcuts run NAME --input-path IN --output-path OUT`` so input and
output never pass through UI automation. A shortcut can have side effects, so a
launched run that times out is ``submission_uncertain`` and is not retried.
"""
from __future__ import annotations

import time
from pathlib import Path

from ..protocol import GatewayResponse, Part, Provenance, file_part
from .base import EngineDisabled, NotSubmitted, remaining, run_process
from ...relay import RelayFailure

IMAGE_MAGIC = {b'\x89PNG\r\n\x1a\n': ('image', 'image/png'), b'\xff\xd8\xff': ('image', 'image/jpeg'),
               b'%PDF-': ('document', 'application/pdf')}


def classify_output(path):
    head = Path(path).read_bytes()[:8]
    for magic, kind in IMAGE_MAGIC.items():
        if head.startswith(magic):
            return kind
    return None


class ShortcutsEngine:
    name = 'shortcuts'

    def __init__(self, *, live_enabled=False, runner=run_process, allowed=None, clock=time.time):
        self.live_enabled = live_enabled
        self.runner = runner
        # Only shortcuts the owner allow-listed may run from a request.
        self.allowed = frozenset(allowed or ())
        self.clock = clock

    def run(self, route, ticket):
        if not self.live_enabled:
            raise EngineDisabled('live_shortcuts_disabled')
        name = route.shortcut
        if not name or name not in self.allowed:
            raise NotSubmitted('shortcut_not_allowed')
        started = self.clock()
        work = Path(ticket.directory)
        work.mkdir(parents=True, exist_ok=True)
        inp, out = work / 'shortcut-input.txt', work / 'shortcut-output'
        inp.write_text(route.query, encoding='utf-8')
        if out.exists():
            out.unlink()
        try:
            timeout = remaining(ticket)
        except RelayFailure as exc:
            raise NotSubmitted(*exc.args) from exc
        proc = self.runner(['shortcuts', 'run', name, '--input-path', str(inp), '--output-path', str(out)],
                           timeout=timeout)
        if proc.returncode != 0:
            raise RelayFailure('shortcut_failed')
        parts = []
        if out.exists() and out.stat().st_size:
            kind = classify_output(out)
            if kind:
                parts.append(file_part(kind[0], out, kind[1], source=f'shortcut:{name}'))
            else:
                text = out.read_text(encoding='utf-8', errors='strict').strip()
                if text:
                    parts.append(Part('text', text=text, source=f'shortcut:{name}'))
        elif (proc.stdout or '').strip():
            parts.append(Part('text', text=proc.stdout.strip(), source=f'shortcut:{name}:stdout'))
        if not parts:
            raise RelayFailure('empty_response')
        prov = Provenance('shortcuts', ticket.request_id, started, self.clock(), fresh_turn=True,
                          scoped=True, identity_verified=True, evidence=('exit:0', f'shortcut:{name}'))
        # Process exit is a real completion signal, unlike the Siri app UI.
        return GatewayResponse(tuple(parts), prov, 'complete').validate()
