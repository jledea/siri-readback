"""Typed multimodal response protocol with provenance.

A response is a list of typed parts plus evidence about where it came from.
Completion is a separate field: an engine that cannot prove a finished answer
reports ``unverified`` and no consumer may upgrade it.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import time
from pathlib import Path
from typing import Any

PART_KINDS = ('text', 'image', 'link', 'weather', 'document', 'structured', 'voice')
COMPLETION = ('complete', 'unverified', 'partial')
ENGINES = ('siri', 'shortcuts', 'foundation_models', 'app_intents', 'replay')


class ProtocolError(ValueError):
    pass


@dataclasses.dataclass(frozen=True)
class Part:
    kind: str
    text: str | None = None
    path: str | None = None
    url: str | None = None
    mime: str | None = None
    data: Any = None
    sha256: str | None = None
    source: str = ''

    def validate(self):
        if self.kind not in PART_KINDS:
            raise ProtocolError(f'unknown part kind {self.kind!r}')
        if self.kind == 'text' and not (isinstance(self.text, str) and self.text.strip()):
            raise ProtocolError('text part needs non-empty text')
        if self.kind in ('image', 'document', 'voice') and not self.path:
            raise ProtocolError(f'{self.kind} part needs a path')
        if self.kind == 'link' and not (self.url or '').startswith(('http://', 'https://')):
            raise ProtocolError('link part needs an http(s) url')
        if self.kind in ('structured', 'weather') and self.data is None:
            raise ProtocolError(f'{self.kind} part needs data')
        if self.path and self.sha256:
            try:
                actual = hashlib.sha256(Path(self.path).read_bytes()).hexdigest()
            except OSError as exc:
                raise ProtocolError('attachment missing') from exc
            if actual != self.sha256:
                raise ProtocolError('attachment changed after capture')
        return self


def file_part(kind, path, mime, source=''):
    data = Path(path).read_bytes()
    return Part(kind, path=str(path), mime=mime, sha256=hashlib.sha256(data).hexdigest(), source=source)


@dataclasses.dataclass(frozen=True)
class Provenance:
    engine: str
    request_id: str
    started_at: float
    finished_at: float
    fresh_turn: bool = False
    scoped: bool = False
    identity_verified: bool = False
    evidence: tuple = ()

    def validate(self):
        if self.engine not in ENGINES:
            raise ProtocolError(f'unknown engine {self.engine!r}')
        if not self.request_id:
            raise ProtocolError('request id required')
        if self.finished_at < self.started_at:
            raise ProtocolError('provenance clock went backwards')
        return self


@dataclasses.dataclass(frozen=True)
class GatewayResponse:
    parts: tuple
    provenance: Provenance
    completion: str = 'unverified'
    shadow: bool = False

    def validate(self):
        if self.completion not in COMPLETION:
            raise ProtocolError(f'unknown completion {self.completion!r}')
        if not self.parts:
            raise ProtocolError('empty response')
        for part in self.parts:
            part.validate()
        self.provenance.validate()
        return self

    @property
    def text(self):
        return '\n'.join(p.text for p in self.parts if p.kind == 'text')

    def to_dict(self):
        return dataclasses.asdict(self)

    def to_json(self):
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data):
        parts = tuple(Part(**p) for p in data['parts'])
        prov = dict(data['provenance'])
        prov['evidence'] = tuple(prov.get('evidence', ()))
        return cls(parts, Provenance(**prov), data.get('completion', 'unverified'),
                   data.get('shadow', False)).validate()

    def digest(self):
        """Stable content hash used for shadow comparison and ledger rows."""
        content = [(p.kind, p.text, p.url, p.sha256, json.dumps(p.data, sort_keys=True, default=str)) for p in self.parts]
        return hashlib.sha256(json.dumps(content).encode()).hexdigest()


def from_preview(preview, started_at, finished_at=None):
    """Lift an existing relay Preview into the protocol without loosening it."""
    parts = []
    if preview.text:
        parts.append(Part('text', text=preview.text, source='ax:modelResponse'))
    if preview.image is not None:
        parts.append(file_part('image', preview.image, 'image/png', source='window-capture'))
    evidence = tuple(name for name in ('scoped', 'fresh_turn', 'identity_verified', 'readable')
                     if getattr(preview, name))
    prov = Provenance('siri', preview.ticket.request_id, started_at,
                      finished_at if finished_at is not None else time.time(),
                      fresh_turn=preview.fresh_turn, scoped=preview.scoped,
                      identity_verified=preview.identity_verified, evidence=evidence)
    # The live Siri app has no verified completion signal yet.
    return GatewayResponse(tuple(parts), prov, 'unverified').validate()
