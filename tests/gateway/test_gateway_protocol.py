import hashlib
import time

import pytest

from siri_cli.gateway.protocol import GatewayResponse, Part, ProtocolError, Provenance, file_part, from_preview
from siri_cli.relay import Preview

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 32


def prov(**kw):
    return Provenance(kw.pop('engine', 'foundation_models'), 'r1', 1.0, 2.0, **kw)


def test_parts_validate_by_kind():
    for bad in (Part('text', text='  '), Part('image'), Part('link', url='file:///etc/passwd'),
                Part('structured'), Part('weather'), Part('hologram', text='x')):
        with pytest.raises(ProtocolError):
            bad.validate()
    Part('link', url='https://example.com').validate()
    Part('weather', data={'temp_c': 20}).validate()


def test_response_roundtrip_and_digest(tmp_path):
    img = tmp_path / 'a.png'
    img.write_bytes(PNG)
    r = GatewayResponse((Part('text', text='Hi'), file_part('image', img, 'image/png')), prov(), 'complete').validate()
    again = GatewayResponse.from_dict(r.to_dict())
    assert again == r and again.digest() == r.digest() and r.text == 'Hi'
    assert r.parts[1].sha256 == hashlib.sha256(PNG).hexdigest()


def test_attachment_changed_after_capture_is_rejected(tmp_path):
    img = tmp_path / 'a.png'
    img.write_bytes(PNG)
    part = file_part('image', img, 'image/png')
    img.write_bytes(PNG + b'x')
    with pytest.raises(ProtocolError, match='changed'):
        part.validate()
    img.unlink()
    with pytest.raises(ProtocolError, match='missing'):
        part.validate()


def test_empty_unknown_completion_and_clock():
    with pytest.raises(ProtocolError):
        GatewayResponse((), prov()).validate()
    with pytest.raises(ProtocolError):
        GatewayResponse((Part('text', text='x'),), prov(), 'done').validate()
    with pytest.raises(ProtocolError):
        GatewayResponse((Part('text', text='x'),), Provenance('siri', 'r', 2.0, 1.0)).validate()


def test_from_preview_keeps_siri_unverified_and_evidence(ticket):
    t = ticket()
    p = Preview(t, text='Sunny', scoped=True, fresh_turn=True, identity_verified=True, readable=True)
    r = from_preview(p, time.time())
    assert r.completion == 'unverified' and r.provenance.engine == 'siri'
    assert set(r.provenance.evidence) == {'scoped', 'fresh_turn', 'identity_verified', 'readable'}
    assert r.provenance.request_id == 'r1'
