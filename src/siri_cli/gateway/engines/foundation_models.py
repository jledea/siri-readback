"""On-device Foundation Models engine (macOS 27 ``fm`` CLI or apple_fm_sdk).

No personal context and no side effects, so it is the safe engine for
self-contained language tasks and for routing classification.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
from pathlib import Path

from ..protocol import GatewayResponse, Part, Provenance
from .base import EngineDisabled, remaining, run_process
from ...relay import RelayFailure

INSTRUCTIONS = 'Answer concisely and accurately. If you do not know, say so.'


class FoundationModelsEngine:
    name = 'foundation_models'

    def __init__(self, *, enabled=False, runner=run_process, sdk=None, instructions=INSTRUCTIONS,
                 clock=time.time):
        self.enabled = enabled
        self.runner = runner
        self.sdk = sdk
        self.instructions = instructions
        self.clock = clock

    def respond_text(self, prompt, *, timeout, schema=None):
        if self.sdk is not None:
            if schema is not None:
                prompt = f'{prompt}\n\nReply with only JSON matching this JSON Schema:\n{json.dumps(schema)}'

            async def go():
                session = self.sdk.LanguageModelSession(instructions=self.instructions)
                return await asyncio.wait_for(session.respond(prompt), timeout)
            try:
                return asyncio.run(go()), 'sdk'
            except asyncio.TimeoutError as exc:
                raise RelayFailure('deadline') from exc
        cmd = ['fm', 'respond', prompt, '--instructions', self.instructions]
        with tempfile.TemporaryDirectory() as tmp:
            if schema is not None:
                path = Path(tmp) / 'schema.json'
                path.write_text(json.dumps(schema))
                cmd += ['--schema', str(path)]
            proc = self.runner(cmd, timeout=timeout)
        if proc.returncode != 0:
            raise RelayFailure('fm_failed')
        return proc.stdout.strip(), 'cli'

    def respond_json(self, prompt, schema, timeout=10):
        text, _ = self.respond_text(prompt, timeout=timeout, schema=schema)
        return json.loads(text)

    def run(self, route, ticket):
        if not self.enabled:
            raise EngineDisabled('foundation_models_disabled')
        started = self.clock()
        text, via = self.respond_text(route.query, timeout=remaining(ticket))
        if not text:
            raise RelayFailure('empty_response')
        prov = Provenance('foundation_models', ticket.request_id, started, self.clock(), fresh_turn=True,
                          scoped=True, identity_verified=True, evidence=(f'fm:{via}',))
        return GatewayResponse((Part('text', text=text, source=f'fm:{via}'),), prov, 'complete').validate()
