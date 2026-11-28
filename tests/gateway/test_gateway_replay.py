from unittest.mock import patch

import pytest

from siri_cli.gateway.replay import RecordingPort, ReplayDivergence, ReplayPort, decode, encode
from siri_cli.preview_provider import SiriPreviewProvider
from siri_cli.relay import RelayFailure
from test_live_adapters_offline import Port


def same(a, b):
    return a is b or (isinstance(a, str) and a == b)


def run(provider, t):
    try:
        return provider(t)
    except RelayFailure as exc:
        return exc.args[0]


@pytest.mark.parametrize('mode', ['ok', 'old', 'wrong', 'replaced', 'mutated', 'capture_failure'])
def test_preview_provider_replays_identically(tmp_path, ticket, mode):
    cassette = tmp_path / f'{mode}.json'
    with patch('siri_cli.capture.transaction._same_ref', same):
        live = run(SiriPreviewProvider(RecordingPort(Port(mode), cassette, meta={'mode': mode})), ticket('what time'))
        port = ReplayPort(cassette, files_dir=tmp_path / 'files')
        replayed = run(SiriPreviewProvider(port), ticket('what time', rid='replay'))
    assert port.exhausted() and port.meta == {'mode': mode}
    if isinstance(live, str):
        assert replayed == live
    else:
        assert replayed.text == live.text and replayed.ticket.request_id == 'replay'


def test_divergence_and_unsafe_types(tmp_path):
    class P:
        def a(self):
            return 1
    rec = RecordingPort(P(), tmp_path / 'c.json')
    rec.a()
    port = ReplayPort(tmp_path / 'c.json')
    with pytest.raises(ReplayDivergence, match='expected a'):
        port.b()
    port = ReplayPort(tmp_path / 'c.json')
    port.a()
    with pytest.raises(ReplayDivergence, match='after cassette end'):
        port.a()
    with pytest.raises(ReplayDivergence, match='refusing'):
        decode({'__dc__': 'os:system', 'fields': {}})


def test_codec_roundtrip_and_embedded_files(tmp_path):
    f = tmp_path / 'shot.png'
    f.write_bytes(b'\x89PNG data')
    value = {'t': (1, 'x', None), 'b': b'\x00\x01', 'p': f, 'missing': tmp_path / 'nope', 'l': [1.5, True]}
    out = decode(encode(value), files_dir=tmp_path / 'replay')
    assert out['t'] == (1, 'x', None) and out['b'] == b'\x00\x01' and out['l'] == [1.5, True]
    assert out['p'].read_bytes() == b'\x89PNG data' and out['p'].parent == tmp_path / 'replay'
    assert out['missing'] == tmp_path / 'nope'
    with pytest.raises(ReplayDivergence):
        decode(encode(f))
