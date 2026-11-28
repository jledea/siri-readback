import io
import json
import time

from click.testing import CliRunner

from siri_cli.capture.ax import AXElement, AXNode
from siri_cli.gateway import agent_api, console, delivery, semantic
from siri_cli.gateway.broker import Broker, GatewayRequest, Ledger, Principal
from siri_cli.gateway.capabilities import CapabilityRegistry
from siri_cli.gateway.cli import main
from siri_cli.gateway.metrics import Metrics
from siri_cli.gateway.observer import Settler
from siri_cli.gateway.protocol import GatewayResponse, Part, Provenance
from siri_cli.gateway.router import Router
from siri_cli.gateway.verify import verify


def node(role, ident=None, children=(), **kw):
    return AXNode(AXElement(role, kw.pop('value', None), kw.pop('description', None), kw.pop('title', None),
                            identifier=ident, **kw), list(children))


def siri_tree(answer='Sunny'):
    return node('AXWindow', children=[
        node('AXButton', title='New Conversation', actions=('AXPress',)),
        node('AXButton', title='New Conversation'),
        node('AXGroup', 'chatSessionView', children=[
            node('AXStaticText', 'userPrompt', value='weather?'),
            node('AXGroup', 'modelResponse', children=[node('AXStaticText', 'modelResponse-richTextParagraph', value=answer),
                                                       node('AXLink', url='https://weather.example')]),
            node('AXTextArea', value='inside transcript')]),
        node('AXTextArea', value='')])


def test_semantic_lookup_is_positional_free():
    tree = siri_tree()
    assert semantic.find_one(tree, 'new_conversation').node.element.actions == ('AXPress',)
    assert semantic.find_one(tree, 'composer').path == (3,)
    assert semantic.inventory(tree) == {'attachment': 1, 'composer': 1, 'link': 1, 'new_conversation': 1, 'prompt': 1,
                                        'response': 1, 'response_fragment': 1, 'transcript': 1}
    try:
        semantic.find_one(tree, 'image')
    except LookupError as exc:
        assert 'found 0' in str(exc)
    d = semantic.diff(tree, siri_tree('Rain'))
    assert d['added'] == d['removed'] == [] and len(d['changed']) == 1


def test_settler():
    s = Settler(quiet_s=0.5, deadline=10, clock=lambda: 0)
    assert s.status(0) == 'waiting'
    s.notify('AXValueChanged', 1)
    s.notify('AXValueChanged', 1.2)
    assert s.status(1.5) == 'changing' and s.status(1.8) == 'settled' and s.status(10) == 'deadline'
    assert s.counts() == {'AXValueChanged': 2}


def response(tmp_path=None):
    parts = [Part('text', text='Sunny, 20C\nall day'), Part('link', url='https://weather.example'),
             Part('weather', data={'temp_c': 20})]
    if tmp_path:
        (tmp_path / 'a.png').write_bytes(b'png')
        parts.append(Part('image', path=str(tmp_path / 'a.png'), mime='image/png'))
    return GatewayResponse(tuple(parts), Provenance('siri', 'r', 1.0, 2.0, True, True, True), 'unverified')


def test_delivery_channels(tmp_path):
    r = response(tmp_path)
    c = delivery.render(r, 'card')
    assert c['title'] == 'Sunny, 20C' and c['links'][0]['url'] == 'https://weather.example'
    assert c['data'] == [{'kind': 'weather', 'data': {'temp_c': 20}}] and c['completion'] == 'unverified'
    assert delivery.render(r, 'imessage') == {'text': 'Sunny, 20C\nall day\nhttps://weather.example', 'files': [str(tmp_path / 'a.png')]}
    assert delivery.voice(r, 'o.aiff')[:3] == ['say', '-o', 'o.aiff']
    assert delivery.render(r, 'json')['provenance']['engine'] == 'siri'


def test_verify_freshness_and_ocr():
    r = response()
    assert verify(r, request_id='r', submitted_at=1.0, now=3.0) == []
    assert verify(r, request_id='r', submitted_at=5.0, now=1000) == ['freshness:started_before_request', 'freshness:stale']
    bad = GatewayResponse((Part('text', text=' '),), r.provenance)
    assert verify(bad, request_id='r', submitted_at=0)[0].startswith('protocol:')


class FM:
    name = 'foundation_models'

    def run(self, route, ticket):
        return GatewayResponse((Part('text', text='echo ' + route.query),),
                               Provenance('foundation_models', ticket.request_id, time.time(), time.time()), 'complete')


def broker(tmp_path):
    reg = CapabilityRegistry(tmp_path / 'c.json')
    reg.refresh({'foundation_models': {'state': 'unproven', 'detail': 'fm CLI present'}}, '27.0')
    return Broker(Router(reg), {'foundation_models': FM()}, Ledger(tmp_path / 'l.db'),
                  [Principal('council'), Principal('pager')], workdir=tmp_path / 'w',
                  metrics=Metrics(tmp_path / 'm.jsonl'), turn_lock=str(tmp_path / 'turn.lock')), reg


def test_agent_jsonl_and_console(tmp_path):
    b, reg = broker(tmp_path)
    lines = [json.dumps({'id': 1, 'method': 'ask', 'params': {'principal': 'council', 'query': 'summarize <b>x</b>', 'request_id': 'q1'}}),
             json.dumps({'id': 2, 'method': 'status', 'params': {'request_id': 'q1'}}),
             json.dumps({'id': 3, 'method': 'recent'}), json.dumps({'id': 4, 'method': 'capabilities'}),
             json.dumps({'id': 5, 'method': 'nope'}), 'not json', '']
    out = io.StringIO()
    agent_api.serve_jsonl(b, reg, 'council', io.StringIO('\n'.join(lines)), out)
    got = [json.loads(line) for line in out.getvalue().splitlines()]
    assert got[0]['result']['state'] == 'answered' and got[1]['result']['state'] == 'answered'
    assert got[2]['result'][0]['request_id'] == 'q1' and got[3]['result']['os'] == '27.0'
    assert 'unknown method' in got[4]['error'] and got[5]['id'] is None and len(got) == 6
    out = io.StringIO()
    lines = [json.dumps({'id': 1, 'method': 'ask', 'params': {'principal': 'council', 'query': 'summarize y'}}),
             json.dumps({'id': 2, 'method': 'status', 'params': {'request_id': 'q1'}}),
             json.dumps({'id': 3, 'method': 'recent'})]
    agent_api.serve_jsonl(b, reg, 'pager', io.StringIO('\n'.join(lines)), out)
    got = [json.loads(line) for line in out.getvalue().splitlines()]
    assert 'principal is fixed' in got[0]['error'] and 'unknown request' in got[1]['error'] and got[2]['result'] == []
    page = console.render(b.ledger, reg, Metrics.load(tmp_path / 'm.jsonl'))
    assert 'summarize &lt;b&gt;x&lt;/b&gt;' in page and 'engine:foundation_models' in page and '<b>x' not in page


def test_cli_offline_paths(tmp_path, monkeypatch):
    cfg = tmp_path / 'cfg.json'
    cfg.write_text(json.dumps({'state_dir': str(tmp_path / 's'), 'principals': {'owner': {'engines': ['foundation_models']}}}))
    runner = CliRunner()
    monkeypatch.setattr('siri_cli.gateway.cli.probe_all', lambda: {'foundation_models': {'state': 'unproven'}})
    monkeypatch.setattr('siri_cli.gateway.cli.os_build', lambda: '27.0 (X)')
    res = runner.invoke(main, ['--config', str(cfg), 'capabilities'])
    assert res.exit_code == 0 and json.loads(res.output)['os'] == '27.0 (X)'
    # Engines are disabled by default: nothing is routed or run.
    res = runner.invoke(main, ['--config', str(cfg), 'ask', 'summarize hi'])
    assert res.exit_code == 1 and '"denied"' in res.output and 'no usable engine' in res.output
    res = runner.invoke(main, ['--config', str(cfg), 'console'])
    assert res.exit_code == 0 and (tmp_path / 's' / 'console.html').exists()
    assert runner.invoke(main, ['--config', str(cfg), 'recover']).output.strip() == '[]'


def test_siri_needs_live_approval(tmp_path):
    from siri_cli.gateway.assemble import build, load_config
    cfg = load_config(None)
    cfg.update(state_dir=str(tmp_path), engines={'siri': True, 'shortcuts': True, 'foundation_models': False})
    fake = dict(probes=lambda: {'siri': {'state': 'unproven'}, 'foundation_models': {'state': 'unproven'}},
                current_os=lambda: '27.0')
    b, reg = build(cfg, **fake)
    assert reg.data['os'] == '27.0' and reg.usable('siri')
    assert 'siri' not in b.engines and not b.engines['shortcuts'].live_enabled
    cfg['live_test_approved'] = True
    b, _ = build(cfg, siri_provider=lambda t: None, **fake)
    assert 'siri' in b.engines and b.engines['shortcuts'].live_enabled
    assert b.router.enabled == {'siri', 'shortcuts'}


def test_build_reprobes_on_os_change_and_uses_sdk_without_cli(tmp_path):
    from siri_cli.gateway.assemble import build, load_config
    cfg = load_config(None)
    cfg.update(state_dir=str(tmp_path), engines={'siri': False, 'shortcuts': False, 'foundation_models': True})
    probes = []
    probe = lambda: probes.append(1) or {'foundation_models': {'state': 'unproven'}}
    sdk = object()
    b, _ = build(cfg, probes=probe, current_os=lambda: '27.0', which=lambda n: None, sdk_loader=lambda: sdk)
    assert b.engines['foundation_models'].sdk is sdk and b.router.enabled == {'foundation_models'}
    build(cfg, probes=probe, current_os=lambda: '27.0', which=lambda n: '/usr/bin/fm')
    assert len(probes) == 1
    b, reg = build(cfg, probes=probe, current_os=lambda: '27.1', which=lambda n: '/usr/bin/fm')
    assert len(probes) == 2 and reg.data['os'] == '27.1' and b.engines['foundation_models'].sdk is None
    # A cached "unavailable" result is re-probed when the engine is enabled here.
    results = iter([{'foundation_models': {'state': 'unavailable'}}, {'foundation_models': {'state': 'unproven'}}])
    _, reg = build(dict(cfg, state_dir=str(tmp_path / 'b')), probes=lambda: next(results), current_os=lambda: '27.1',
                   which=lambda n: '/usr/bin/fm')
    assert reg.usable('foundation_models')


def test_serve_logs_skipped_recovery_and_retries_in_background(tmp_path, monkeypatch):
    import contextlib
    cfg = tmp_path / 'cfg.json'
    cfg.write_text(json.dumps({'state_dir': str(tmp_path / 's'), 'principals': {'owner': {'engines': ['foundation_models']}}}))
    monkeypatch.setattr('siri_cli.gateway.assemble.probe_all', lambda: {'foundation_models': {'state': 'unproven'}})
    monkeypatch.setattr('siri_cli.gateway.assemble.os_build', lambda: '27.0 (X)')
    monkeypatch.setattr('siri_cli.gateway.cli.RETRY_INTERVAL_S', 0.05)
    led = Ledger(tmp_path / 's' / 'ledger.sqlite3')
    led.create(GatewayRequest('owner', 'q', request_id='orphan'))
    live = contextlib.ExitStack()
    live.enter_context(led.in_flight())
    runner = CliRunner()
    res = runner.invoke(main, ['--config', str(cfg), 'recover', '--wait', '0.2'])
    assert res.exit_code == 75 and 'recovery skipped' in res.stderr
    seen = []

    def serve_jsonl(broker, *a):
        assert broker.ledger.get('orphan')['state'] == 'received'
        live.close()  # the live request finishes; the background retry should now recover
        deadline = time.monotonic() + 5
        while broker.ledger.get('orphan')['state'] == 'received' and time.monotonic() < deadline:
            time.sleep(0.02)
        seen.append(broker.ledger.get('orphan')['state'])
    monkeypatch.setattr(agent_api, 'serve_jsonl', serve_jsonl)
    res = runner.invoke(main, ['--config', str(cfg), 'serve', '--principal', 'owner'])
    assert res.exit_code == 0 and 'recovery skipped' in res.stderr and seen == ['failed']
    monkeypatch.setattr(agent_api, 'serve_jsonl', lambda *a: None)
    res = runner.invoke(main, ['--config', str(cfg), 'serve', '--principal', 'owner'])
    assert res.exit_code == 0 and 'recovery skipped' not in res.stderr


def test_capability_record_is_per_path(tmp_path):
    from siri_cli.gateway.assemble import build, capabilities_path, load_config
    cfg = load_config(None)
    cfg.update(state_dir=str(tmp_path), engines={'siri': False, 'shortcuts': False, 'foundation_models': True})
    probe = lambda: {'foundation_models': {'state': 'unproven'}}
    kw = dict(probes=probe, current_os=lambda: '27.0', which=lambda n: '/usr/bin/fm')
    _, server = build(cfg, env={'PATH': '/opt/fm/bin:/usr/bin'}, **kw)
    _, shell = build(cfg, env={'PATH': '/usr/bin'}, **kw)
    assert server.path != shell.path and server.path == capabilities_path(tmp_path, {'PATH': '/opt/fm/bin:/usr/bin'})
    server.record('foundation_models', 'respond', True)
    # A shell whose PATH lacks fm fails to launch it; the server's proof is untouched.
    shell.record('foundation_models', 'respond', False, 'engine_unavailable')
    _, again = build(cfg, env={'PATH': '/opt/fm/bin:/usr/bin'}, **kw)
    assert again.state('foundation_models') == 'available'
    assert again.data['operations']['foundation_models:respond']['last_ok'] is True
