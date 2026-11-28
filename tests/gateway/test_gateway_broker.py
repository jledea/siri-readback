import json
import time

import pytest

from siri_cli.gateway.broker import Broker, GatewayRequest, Ledger, Principal
from siri_cli.gateway.capabilities import CapabilityRegistry
from siri_cli.gateway.protocol import GatewayResponse, Part, Provenance
from siri_cli.gateway.router import Router
from siri_cli.relay import RelayFailure


class Engine:
    def __init__(self, name, text='answer', exc=None, engine=None, rid=None, completion='complete', **prov):
        self.name, self.text, self.exc, self.calls = name, text, exc, []
        self.engine, self.rid, self.completion, self.prov = engine or name, rid, completion, prov

    def run(self, route, ticket):
        self.calls.append(route.query)
        if self.exc:
            raise self.exc
        p = Provenance(self.engine, self.rid or ticket.request_id, time.time(), time.time(), **self.prov)
        return GatewayResponse((Part('text', text=self.text),), p, self.completion)


SIRI_OK = dict(fresh_turn=True, scoped=True, identity_verified=True)


def make(tmp_path, engines, principals=None, shadow=None):
    reg = CapabilityRegistry(tmp_path / 'caps.json')
    reg.refresh({e: {'state': 'unproven'} for e in ('siri', 'foundation_models', 'shortcuts')}, 'test')
    principals = principals or [Principal('jose', frozenset({'siri', 'foundation_models', 'shortcuts'}), frozenset({'Brief'}))]
    return Broker(Router(reg), engines, Ledger(tmp_path / 'l.db'), principals, workdir=tmp_path / 'w',
                  shadow_engine=shadow), reg


def test_answer_is_recorded_and_proves_capability(tmp_path):
    fm = Engine('foundation_models', 'Bonjour')
    broker, reg = make(tmp_path, {'foundation_models': fm})
    out = broker.handle(GatewayRequest('jose', 'translate hello to French', request_id='a'))
    assert out['state'] == 'answered' and out['engine'] == 'foundation_models'
    assert GatewayResponse.from_dict(out['response']).text == 'Bonjour'
    row = broker.ledger.get('a')
    assert row['state'] == 'answered' and json.loads(row['response'])['parts'][0]['text'] == 'Bonjour'
    assert reg.state('foundation_models') == 'available'
    broker.mark_delivered('a')
    assert broker.ledger.get('a')['state'] == 'delivered'
    with pytest.raises(RelayFailure, match='duplicate'):
        broker.handle(GatewayRequest('jose', 'translate hello', request_id='a'))


def test_permissions(tmp_path):
    p = [Principal('pager', frozenset({'foundation_models'}), max_per_hour=1), Principal('council', frozenset({'shortcuts'}))]
    fm, siri = Engine('foundation_models'), Engine('siri', **SIRI_OK)
    broker, _ = make(tmp_path, {'foundation_models': fm, 'siri': siri}, principals=p)
    assert broker.handle(GatewayRequest('stranger', 'summarize x'))['error'] == 'unknown_principal'
    assert broker.handle(GatewayRequest('pager', 'weather today'))['error'] == 'engine_not_permitted:siri'
    assert broker.handle(GatewayRequest('council', '@shortcut:Delete All: x'))['error'] == 'shortcut_not_permitted'
    assert broker.handle(GatewayRequest('pager', 'summarize this'))['state'] == 'answered'
    assert broker.handle(GatewayRequest('pager', 'summarize that'))['error'] == 'rate_limited'
    assert siri.calls == [] and fm.calls == ['summarize this']


def test_uncertain_vs_failed_and_no_retry(tmp_path):
    siri = Engine('siri', exc=RelayFailure('submission_uncertain'))
    fm = Engine('foundation_models', exc=RelayFailure('submission_uncertain'))
    broker, _ = make(tmp_path, {'siri': siri, 'foundation_models': fm})
    assert broker.handle(GatewayRequest('jose', 'weather today', request_id='s'))['state'] == 'uncertain'
    assert broker.handle(GatewayRequest('jose', 'summarize x', request_id='f'))['state'] == 'failed'
    crash = Engine('siri', exc=TimeoutError())
    broker.engines['siri'] = crash
    assert broker.handle(GatewayRequest('jose', 'weather now'))['state'] == 'uncertain'
    assert siri.calls == ['weather today'] and len(crash.calls) == 1
    assert broker.handle(GatewayRequest('jose', '@shortcut:Brief: x'))['error'] == 'engine_not_configured'


def test_verification_failures_block_answer(tmp_path):
    broker, _ = make(tmp_path, {'siri': Engine('siri')})
    out = broker.handle(GatewayRequest('jose', 'weather today'))
    assert out['state'] == 'failed' and 'provenance:fresh_turn' in out['failures'] and out['response'] is None
    broker.engines['siri'] = Engine('siri', rid='someone-else', **SIRI_OK)
    assert 'provenance:request_mismatch' in broker.handle(GatewayRequest('jose', 'weather now'))['failures']
    broker.engines['siri'] = Engine('siri', completion='partial', **SIRI_OK)
    assert 'completeness:partial' in broker.handle(GatewayRequest('jose', 'weather later'))['failures']


def test_ledger_never_moves_backwards_or_reopens(tmp_path):
    led = Ledger(tmp_path / 'l.db')
    led.create(GatewayRequest('jose', 'q', request_id='x'))
    led.advance('x', 'submitted')
    with pytest.raises(RelayFailure, match='backwards'):
        led.advance('x', 'routed')
    led.advance('x', 'failed')
    with pytest.raises(RelayFailure, match='terminal'):
        led.advance('x', 'delivered')
    with pytest.raises(KeyError):
        led.advance('nope', 'failed')


def test_recovery_after_crash(tmp_path):
    led = Ledger(tmp_path / 'l.db')
    for rid, side, state in (('a', 1, 'submitted'), ('b', 0, 'submitted'), ('c', None, 'received'), ('d', 1, 'routed')):
        led.create(GatewayRequest('jose', 'q', request_id=rid))
        if state != 'received':
            led.advance(rid, state, side_effects=side)
    led.create(GatewayRequest('jose', 'q', request_id='done'))
    led.advance('done', 'answered')
    assert sorted(Ledger(tmp_path / 'l.db').recover()) == [('a', 'uncertain'), ('b', 'failed'), ('c', 'failed'), ('d', 'failed')]
    assert led.get('done')['state'] == 'answered' and Ledger(tmp_path / 'l.db').recover() == []


def test_shadow_execution_records_but_never_delivers(tmp_path):
    shadow = Engine('foundation_models', 'sunny and warm today')
    broker, _ = make(tmp_path, {'siri': Engine('siri', 'sunny and warm today', **SIRI_OK)}, shadow=shadow)
    out = broker.handle(GatewayRequest('jose', 'weather today', request_id='w'))
    assert out['state'] == 'answered' and GatewayResponse.from_dict(out['response']).provenance.engine == 'siri'
    assert [(s['engine'], s['agrees']) for s in broker.ledger.shadows('w')] == [('foundation_models', 1)]
    shadow.exc = RelayFailure('deadline')
    broker.handle(GatewayRequest('jose', 'weather now', request_id='w2'))
    assert broker.ledger.shadows('w2')[0]['error'] == 'deadline'
    broker.handle(GatewayRequest('jose', 'summarize x', request_id='w3'))
    assert broker.ledger.shadows('w3') == []
    spans = {s['span'] for s in broker.metrics.spans}
    assert {'route', 'engine:siri', 'verify', 'shadow:foundation_models'} <= spans
