"""Response verification: freshness, provenance, completeness, attachments.

Returns the list of failed checks. Delivery policy decides what to do with an
``unverified`` completion; verification never upgrades it.
"""
from __future__ import annotations

import time

from .protocol import ProtocolError

REQUIRED_EVIDENCE = {
    'siri': ('fresh_turn', 'scoped', 'identity_verified'),
    'shortcuts': (),
    'foundation_models': (),
    'app_intents': (),
    'replay': (),
}


def verify(response, *, request_id, submitted_at, now=None, max_age_s=300, ocr=None):
    failures = []
    now = time.time() if now is None else now
    try:
        response.validate()
    except ProtocolError as exc:
        return [f'protocol:{exc}']
    prov = response.provenance
    if prov.request_id != request_id:
        failures.append('provenance:request_mismatch')
    if prov.started_at < submitted_at - 1:
        failures.append('freshness:started_before_request')
    if now - prov.finished_at > max_age_s:
        failures.append('freshness:stale')
    for flag in REQUIRED_EVIDENCE.get(prov.engine, ()):
        if not getattr(prov, flag):
            failures.append(f'provenance:{flag}')
    if response.completion == 'partial':
        failures.append('completeness:partial')
    if ocr is not None:
        text = response.text
        for part in response.parts:
            if part.kind == 'image' and text:
                seen = ocr(part.path) or ''
                if _norm(text)[:40] and _norm(text)[:40] not in _norm(seen):
                    failures.append('attachments:image_text_mismatch')
    return failures


def _norm(s):
    return ' '.join(s.lower().split())
