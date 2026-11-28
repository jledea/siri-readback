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


def make(tmp_path, engines, principals=None, shadow=None, classifier=None):
    reg = CapabilityRegistry(tmp_path / 'caps.json')
    reg.refresh({e: {'state': 'unproven'} for e in ('siri', 'foundation_models', 'shortcuts')}, 'test')
    principals = principals or [Principal('jose', frozenset({'siri', 'foundation_models', 'shortcuts'}), frozenset({'Brief'}))]
    return Broker(Router(reg, classifier=classifier), engines, Ledger(tmp_path / 'l.db'), principals,
                  workdir=tmp_path / 'w', shadow_engine=shadow, turn_lock=str(tmp_path / 'turn.lock')), reg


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
    # No request holds the recovery lock, so every open row is orphaned, at any age.
    assert sorted(Ledger(tmp_path / 'l.db').recover()) == [('a', 'uncertain'), ('b', 'failed'), ('c', 'failed'), ('d', 'failed')]
    assert led.get('done')['state'] == 'answered' and Ledger(tmp_path / 'l.db').recover() == []


def test_recovery_skips_while_any_request_is_in_flight(tmp_path):
    led = Ledger(tmp_path / 'l.db')
    for rid, side, state in (('siri', 1, 'submitted'), ('fm', 0, 'submitted'), ('queued', 1, 'routed')):
        led.create(GatewayRequest('jose', 'q', request_id=rid))
        led.advance(rid, state, side_effects=side)
    with led.in_flight():
        # However slow, and whatever engine or state: a held lock means a live request owns the rows.
        assert Ledger(tmp_path / 'l.db').recover() is None
        assert {r['state'] for r in led.recent()} == {'submitted', 'routed'}
    assert sorted(Ledger(tmp_path / 'l.db').recover()) == [('fm', 'failed'), ('queued', 'failed'), ('siri', 'uncertain')]


CHILD = """
import sys
from siri_cli.gateway.broker import GatewayRequest, Ledger
led = Ledger(sys.argv[1])
with led.in_flight():
    led.create(GatewayRequest('jose', 'q', request_id='x'))
    led.advance('x', 'routed', side_effects=1)
    led.advance('x', 'submitted')
    print('ready', flush=True)
    sys.stdin.readline()
"""


def test_recovery_across_processes_waits_for_live_request_then_resolves_crash(tmp_path):
    import os
    import signal
    import subprocess
    import sys
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    child = subprocess.Popen([sys.executable, '-c', CHILD, str(tmp_path / 'l.db')], env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == 'ready'
        led = Ledger(tmp_path / 'l.db')
        assert led.recover() is None and led.get('x')['state'] == 'submitted'
        child.send_signal(signal.SIGKILL)
        child.wait(10)
        assert led.recover() == [('x', 'uncertain')]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(10)


def test_recovery_with_unopenable_lock_skips(tmp_path):
    led = Ledger(tmp_path / 'l.db')
    led.create(GatewayRequest('jose', 'q', request_id='x'))
    led.recovery_lock.mkdir()
    assert led.recover() is None and led.get('x')['state'] == 'received'


@pytest.mark.parametrize('engine,query', [('siri', 'weather today'), ('foundation_models', 'summarize x')])
def test_recover_during_live_broker_turn_keeps_its_answer(tmp_path, engine, query):
    seen = []

    class Slow(Engine):
        def run(self, route, ticket):
            seen.append(Ledger(tmp_path / 'l.db').recover())
            return super().run(route, ticket)
    engines = {'siri': Engine('siri', **SIRI_OK), 'foundation_models': Engine('foundation_models')}
    engines[engine] = Slow(engine, **(SIRI_OK if engine == 'siri' else {}))
    broker, _ = make(tmp_path, engines)
    out = broker.handle(GatewayRequest('jose', query))
    assert seen == [None] and out['state'] == 'answered' and out['engine'] == engine
    assert broker.ledger.get(out['request_id'])['state'] == 'answered'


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


def test_request_ids_cannot_escape_workdir(tmp_path):
    broker, _ = make(tmp_path, {'foundation_models': Engine('foundation_models')})
    for bad in ('../../etc', 'a/b', '.', 'x' * 65):
        with pytest.raises(RelayFailure, match='invalid_request_id'):
            broker.handle(GatewayRequest('jose', 'summarize x', request_id=bad))
    assert broker.ledger.recent() == []


def test_engine_gets_existing_directory(tmp_path):
    seen = []

    class Dir(Engine):
        def run(self, route, ticket):
            seen.append(ticket.directory.is_dir())
            return super().run(route, ticket)
    broker, _ = make(tmp_path, {'foundation_models': Dir('foundation_models')})
    broker.handle(GatewayRequest('jose', 'summarize x'))
    assert seen == [True]


def test_identity_and_quota_checked_before_classifier(tmp_path):
    calls = []
    p = [Principal('pager', frozenset({'foundation_models', 'siri'}), max_per_hour=0)]
    broker, _ = make(tmp_path, {}, principals=p, classifier=lambda q, c: calls.append(q) or 'siri')
    assert broker.handle(GatewayRequest('stranger', 'who wrote hamlet'))['error'] == 'unknown_principal'
    assert broker.handle(GatewayRequest('pager', 'who wrote hamlet'))['error'] == 'rate_limited'
    assert calls == []


def test_siri_failure_after_submit_is_uncertain(tmp_path):
    for code in ('deadline', 'wrong_turn', 'capture_failed'):
        broker, _ = make(tmp_path / code, {'siri': Engine('siri', exc=RelayFailure(code))})
        assert broker.handle(GatewayRequest('jose', 'weather today'))['state'] == 'uncertain'
    from siri_cli.gateway.engines.base import NotSubmitted
    broker, _ = make(tmp_path / 'off', {'siri': Engine('siri', exc=NotSubmitted('siri_not_running'))})
    assert broker.handle(GatewayRequest('jose', 'weather today'))['state'] == 'failed'


def test_live_turn_lock_is_shared_across_processes(tmp_path):
    import fcntl
    siri = Engine('siri', **SIRI_OK)
    broker, _ = make(tmp_path, {'siri': siri, 'foundation_models': Engine('foundation_models')})
    with open(tmp_path / 'turn.lock', 'a+') as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        out = broker.handle(GatewayRequest('jose', 'weather today', timeout_s=0.1))
        assert out == {'request_id': out['request_id'], 'state': 'failed', 'error': 'engine_busy'} and siri.calls == []
        # Side-effect-free engines do not take the live turn lock.
        assert broker.handle(GatewayRequest('jose', 'summarize x'))['state'] == 'answered'
    assert broker.handle(GatewayRequest('jose', 'weather now'))['state'] == 'answered'


def test_recover_after_engine_before_ledger_write_keeps_answer(tmp_path, monkeypatch):
    from siri_cli.gateway import broker as broker_mod
    real, seen = broker_mod.verify, []

    def verify(*a, **k):
        seen.append(Ledger(tmp_path / 'l.db').recover())
        return real(*a, **k)
    monkeypatch.setattr(broker_mod, 'verify', verify)
    broker, _ = make(tmp_path, {'siri': Engine('siri', **SIRI_OK)})
    out = broker.handle(GatewayRequest('jose', 'weather today'))
    assert seen == [None] and out['state'] == 'answered'



@pytest.mark.parametrize('case', ['answered', 'uncertain', 'denied', 'verify_failed'])
def test_final_state_is_saved_before_shared_lock_release(tmp_path, case):
    import contextlib
    engines = {'siri': Engine('siri', **SIRI_OK)}
    if case == 'uncertain':
        engines['siri'] = Engine('siri', exc=RelayFailure('deadline'), **SIRI_OK)
    if case == 'verify_failed':
        engines['siri'] = Engine('siri', completion='partial', **SIRI_OK)
    broker, _ = make(tmp_path, engines)
    led, real, at_release = broker.ledger, broker.ledger.in_flight, []

    @contextlib.contextmanager
    def in_flight():
        with real():
            yield
            at_release.extend(r['state'] for r in led.recent())
    led.in_flight = in_flight
    out = broker.handle(GatewayRequest('stranger' if case == 'denied' else 'jose', 'weather today'))
    expected = {'answered': 'answered', 'uncertain': 'uncertain', 'denied': 'denied', 'verify_failed': 'failed'}[case]
    assert out['state'] == expected and at_release == [expected]


def test_recover_retries_until_in_flight_request_finishes(tmp_path):
    import threading
    led = Ledger(tmp_path / 'l.db')
    led.create(GatewayRequest('jose', 'q', request_id='orphan'))
    held, release = threading.Event(), threading.Event()

    def live():
        with Ledger(tmp_path / 'l.db').in_flight():
            held.set()
            release.wait(5)
    t = threading.Thread(target=live)
    t.start()
    held.wait(5)
    assert led.recover() is None
    threading.Timer(0.3, release.set).start()
    assert led.recover(5, drain_s=0.05, interval_s=0.05) == [('orphan', 'failed')]
    t.join(5)


def test_recover_is_not_starved_by_overlapping_requests(tmp_path):
    import threading
    led = Ledger(tmp_path / 'l.db')
    led.create(GatewayRequest('jose', 'q', request_id='orphan'))
    stop, started = threading.Event(), threading.Barrier(3)

    def traffic(offset):
        other = Ledger(tmp_path / 'l.db')
        started.wait(5)
        time.sleep(offset)
        while not stop.is_set():
            with other.in_flight():
                time.sleep(0.05)
    workers = [threading.Thread(target=traffic, args=(o,)) for o in (0, 0.025)]
    for w in workers:
        w.start()
    started.wait(5)
    try:
        time.sleep(0.1)  # requests now overlap: some request is always in flight
        assert led.recover(5, drain_s=1) == [('orphan', 'failed')]
    finally:
        stop.set()
        for w in workers:
            w.join(5)


def test_recover_wait_limit_covers_a_gate_held_by_another_recovery(tmp_path):
    import fcntl
    led = Ledger(tmp_path / 'l.db')
    led.create(GatewayRequest('jose', 'q', request_id='orphan'))
    with open(led.recovery_gate, 'a+') as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        start = time.monotonic()
        assert Ledger(tmp_path / 'l.db').recover() is None
        assert Ledger(tmp_path / 'l.db').recover(0.2, drain_s=0.05, interval_s=0.05) is None
        assert time.monotonic() - start < 1
    assert led.get('orphan')['state'] == 'received'
    assert led.recover() == [('orphan', 'failed')]


def test_in_flight_releases_the_gate_once_the_recovery_lock_is_held(tmp_path):
    import fcntl
    led = Ledger(tmp_path / 'l.db')
    with led.in_flight():
        with open(led.recovery_gate, 'a+') as gate:
            fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(led.recovery_lock, 'a+') as fh, pytest.raises(BlockingIOError):
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
