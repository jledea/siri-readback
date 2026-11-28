"""Local request broker: identity, permissions, routing, ledger, recovery.

One durable SQLite ledger row per request. State only moves forward:
received -> routed -> submitted -> answered | failed | uncertain -> delivered.
A request that reached ``submitted`` on an engine with side effects and has no
outcome (crash, timeout) becomes ``uncertain`` and is never re-run.
"""
from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from ..relay import Incoming, RelayFailure, Ticket
from .engines.base import NotSubmitted
from .metrics import Metrics
from .verify import verify

REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
# Shared with relay.py: one live Siri/Shortcuts turn per Mac session, across processes.
TURN_LOCK = '/tmp/siri-cli-current-turn.lock'
TERMINAL = ('answered', 'failed', 'uncertain', 'delivered', 'denied')
ORDER = ('received', 'routed', 'submitted', 'answered', 'failed', 'uncertain', 'denied', 'delivered')
SCHEMA = '''
create table if not exists transactions(
  request_id text primary key, principal text not null, channel text not null, query text not null,
  engine text, route_reason text, side_effects integer, state text not null, error text,
  completion text, digest text, response text, failures text,
  created_at real not null, updated_at real not null);
create table if not exists shadows(
  request_id text not null, engine text not null, digest text, agrees integer, error text,
  created_at real not null);
'''


class PermissionDenied(RelayFailure):
    pass


@dataclasses.dataclass(frozen=True)
class Principal:
    id: str
    engines: frozenset = frozenset({'foundation_models'})
    shortcuts: frozenset = frozenset()
    max_per_hour: int = 30

    @classmethod
    def from_config(cls, pid, data):
        return cls(pid, frozenset(data.get('engines', ('foundation_models',))),
                   frozenset(data.get('shortcuts', ())), int(data.get('max_per_hour', 30)))


@dataclasses.dataclass(frozen=True)
class GatewayRequest:
    principal: str
    query: str
    channel: str = 'cli'
    request_id: str = ''
    timeout_s: float = 120
    conversation_id: str = ''


class Ledger:
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self.lock = threading.Lock()
        self.recovery_lock = self.path.with_name(self.path.name + '.recovery.lock')
        self.recovery_gate = self.path.with_name(self.path.name + '.recovery.gate')
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.db.execute('pragma journal_mode=wal')
        self.db.executescript(SCHEMA)
        self.db.row_factory = sqlite3.Row

    def create(self, request):
        now = self.clock()
        with self.lock:
            try:
                self.db.execute('insert into transactions(request_id,principal,channel,query,state,created_at,updated_at)'
                                ' values(?,?,?,?,?,?,?)', (request.request_id, request.principal, request.channel,
                                                           request.query, 'received', now, now))
            except sqlite3.IntegrityError as exc:
                raise RelayFailure('duplicate_request') from exc

    def advance(self, request_id, state, **fields):
        with self.lock:
            row = self.db.execute('select state from transactions where request_id=?', (request_id,)).fetchone()
            if row is None:
                raise KeyError(request_id)
            current = row['state']
            if current in TERMINAL and not (current == 'answered' and state == 'delivered'):
                raise RelayFailure(f'ledger_terminal:{current}')
            if ORDER.index(state) < ORDER.index(current):
                raise RelayFailure(f'ledger_backwards:{current}->{state}')
            cols = ', '.join(f'{k}=?' for k in fields)
            sql = 'update transactions set state=?, updated_at=?' + (', ' + cols if cols else '') + ' where request_id=?'
            self.db.execute(sql, (state, self.clock(), *fields.values(), request_id))

    def get(self, request_id):
        row = self.db.execute('select * from transactions where request_id=?', (request_id,)).fetchone()
        return dict(row) if row else None

    def recent(self, limit=50, principal=None):
        if principal is None:
            rows = self.db.execute('select * from transactions order by created_at desc limit ?', (limit,))
        else:
            rows = self.db.execute('select * from transactions where principal=? order by created_at desc limit ?',
                                   (principal, limit))
        return [dict(r) for r in rows]

    def count_since(self, principal, since):
        return self.db.execute("select count(*) from transactions where principal=? and created_at>=? and state!='denied'",
                               (principal, since)).fetchone()[0]

    def shadow(self, request_id, engine, digest, agrees, error=None):
        with self.lock:
            self.db.execute('insert into shadows values(?,?,?,?,?,?)',
                            (request_id, engine, digest, None if agrees is None else int(agrees), error, self.clock()))

    def shadows(self, request_id=None):
        sql, args = 'select * from shadows', ()
        if request_id:
            sql, args = sql + ' where request_id=?', (request_id,)
        return [dict(r) for r in self.db.execute(sql, args)]

    @contextlib.contextmanager
    def in_flight(self):
        """Shared hold on the recovery lock, for a request from create until its row is final.

        The kernel drops it if the process dies, so a held lock always means a live request.
        New requests pass the gate first, so a draining ``recover`` is not starved by overlapping ones.
        """
        with open(self.recovery_lock, 'a+') as fh:
            with open(self.recovery_gate, 'a+') as gate:
                fcntl.flock(gate, fcntl.LOCK_SH)
                fcntl.flock(fh, fcntl.LOCK_SH)
            yield

    def recover(self, wait_s=0.0, *, drain_s=2.0, interval_s=0.5):
        """Resolve rows a crashed process left open. Never re-runs side effects.

        Retries for up to ``wait_s``. Each attempt closes the gate to new requests for at
        most ``drain_s`` while in-flight ones finish. Returns None and touches nothing if
        a request on this ledger is still in flight, however slow; otherwise every open
        row is orphaned.
        """
        deadline = time.monotonic() + wait_s
        while True:
            out = self._recover_once(min(drain_s, max(0.0, deadline - time.monotonic())))
            left = deadline - time.monotonic()
            if out is not None or left <= 0:
                return out
            time.sleep(min(interval_s, left))

    def _recover_once(self, drain_s):
        try:
            fh, gate = open(self.recovery_lock, 'a+'), open(self.recovery_gate, 'a+')
        except OSError:
            return None
        with fh, gate:
            until = time.monotonic() + drain_s
            if not (_lock_exclusive_by(gate, until) and _lock_exclusive_by(fh, until)):
                return None
            out = []
            for row in self.db.execute("select * from transactions where state in ('received','routed','submitted')"
                                       ).fetchall():
                if row['state'] == 'submitted' and row['side_effects'] != 0:
                    self.advance(row['request_id'], 'uncertain', error='recovered_after_submit')
                    out.append((row['request_id'], 'uncertain'))
                else:
                    # Nothing reached a side-effecting engine: safe to report as failed for the caller to resubmit.
                    self.advance(row['request_id'], 'failed', error='recovered_before_submit')
                    out.append((row['request_id'], 'failed'))
            return out


def _lock_exclusive_by(fh, until):
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= until:
                return False
            time.sleep(0.01)


class Broker:
    def __init__(self, router, engines, ledger, principals, *, workdir, metrics=None, shadow_engine=None,
                 clock=time.time, monotonic=time.monotonic, turn_lock=TURN_LOCK):
        self.router = router
        self.engines = dict(engines)
        self.ledger = ledger
        self.principals = {p.id: p for p in principals}
        self.workdir = Path(workdir)
        self.metrics = metrics or Metrics()
        self.shadow_engine = shadow_engine
        self.clock = clock
        self.monotonic = monotonic
        self.serial = threading.Lock()
        self.turn_lock = turn_lock

    def admit(self, request):
        principal = self.principals.get(request.principal)
        if principal is None:
            raise PermissionDenied('unknown_principal')
        if self.ledger.count_since(principal.id, self.clock() - 3600) > principal.max_per_hour:
            raise PermissionDenied('rate_limited')
        return principal

    def authorize(self, request, route):
        principal = self.principals[request.principal]
        if route.engine not in principal.engines:
            raise PermissionDenied(f'engine_not_permitted:{route.engine}')
        if route.engine == 'shortcuts' and route.shortcut not in principal.shortcuts:
            raise PermissionDenied('shortcut_not_permitted')
        return principal

    def handle(self, request):
        with self.ledger.in_flight():
            return self._handle(request)

    def _handle(self, request):
        if not request.request_id:
            request = dataclasses.replace(request, request_id=uuid.uuid4().hex)
        rid = request.request_id
        if not REQUEST_ID.match(rid):
            raise RelayFailure('invalid_request_id')
        self.ledger.create(request)
        submitted_at = self.clock()
        try:
            # Identity and quota before any routing work (the router may run a model).
            self.admit(request)
            with self.metrics.span(rid, 'route'):
                route = self.router.route(request.query)
            self.authorize(request, route)
        except (PermissionDenied, LookupError, ValueError) as exc:
            reason = exc.args[0] if exc.args else type(exc).__name__
            self.ledger.advance(rid, 'denied', error=str(reason))
            return {'request_id': rid, 'state': 'denied', 'error': str(reason)}
        self.ledger.advance(rid, 'routed', engine=route.engine, route_reason=route.reason,
                            side_effects=int(route.side_effects))
        engine = self.engines.get(route.engine)
        if engine is None:
            self.ledger.advance(rid, 'failed', error='engine_not_configured')
            return {'request_id': rid, 'state': 'failed', 'error': 'engine_not_configured'}
        directory = self.workdir / rid
        directory.mkdir(parents=True, exist_ok=True)
        ticket = Ticket(rid, Incoming(rid, request.conversation_id or request.principal, route.query,
                                      request.timeout_s, request.channel, request.principal),
                        directory, self.monotonic() + request.timeout_s, threading.Event())
        # One live turn at a time: Siri and Shortcuts share one user session.
        lease = _FileLease(self.turn_lock if route.side_effects else None, ticket, self.monotonic)
        try:
            lease.acquire()
        except RelayFailure as exc:
            self.ledger.advance(rid, 'failed', error=str(exc.args[0]))
            return {'request_id': rid, 'state': 'failed', 'error': str(exc.args[0])}
        with self.serial, lease:
            self.ledger.advance(rid, 'submitted')
            try:
                with self.metrics.span(rid, f'engine:{route.engine}'):
                    response = engine.run(route, ticket)
            except RelayFailure as exc:
                code = exc.args[0] if exc.args else 'failed'
                # Siri and Shortcuts may have acted even when they report deadline or a bad turn.
                state = 'uncertain' if route.side_effects and not isinstance(exc, NotSubmitted) else 'failed'
                self.ledger.advance(rid, state, error=str(code))
                self._record(route.engine, False, code)
                return {'request_id': rid, 'state': state, 'error': str(code)}
            except Exception as exc:
                state = 'uncertain' if route.side_effects else 'failed'
                self.ledger.advance(rid, state, error=type(exc).__name__)
                self._record(route.engine, False, type(exc).__name__)
                return {'request_id': rid, 'state': state, 'error': type(exc).__name__}
            with self.metrics.span(rid, 'verify'):
                failures = verify(response, request_id=rid, submitted_at=submitted_at, now=self.clock())
            state = 'failed' if failures else 'answered'
            self.ledger.advance(rid, state, completion=response.completion, digest=response.digest(),
                                response=response.to_json(), failures=json.dumps(failures),
                                error=failures[0] if failures else None)
        self._record(route.engine, not failures, failures[0] if failures else None)
        self._shadow(route, ticket, response)
        return {'request_id': rid, 'state': state, 'engine': route.engine, 'route_reason': route.reason,
                'completion': response.completion, 'failures': failures,
                'response': response.to_dict() if not failures else None}

    def _record(self, engine, ok, error):
        registry = getattr(self.router, 'registry', None)
        if registry is not None:
            registry.record(engine, 'respond', ok, error)

    def _shadow(self, route, ticket, primary):
        """Run a side-effect-free engine on the same query; record, never deliver."""
        if self.shadow_engine is None or route.engine == self.shadow_engine.name:
            return
        rid = ticket.request_id
        shadow_ticket = dataclasses.replace(ticket, directory=ticket.directory / 'shadow',
                                            deadline=self.monotonic() + 30)
        try:
            with self.metrics.span(rid, f'shadow:{self.shadow_engine.name}'):
                result = self.shadow_engine.run(dataclasses.replace(route, engine=self.shadow_engine.name,
                                                                    side_effects=False), shadow_ticket)
            agrees = _similar(primary.text, result.text)
            self.ledger.shadow(rid, self.shadow_engine.name, result.digest(), agrees)
        except Exception as exc:
            self.ledger.shadow(rid, self.shadow_engine.name, None, None, str(exc.args[0] if exc.args else exc))

    def mark_delivered(self, request_id):
        self.ledger.advance(request_id, 'delivered')


def _similar(a, b, threshold=0.5):
    wa, wb = set(a.lower().split()), set(b.lower().split())
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= threshold


class _FileLease:
    def __init__(self, path, ticket, monotonic):
        self.path, self.ticket, self.monotonic, self.fh = path, ticket, monotonic, None

    def acquire(self):
        if self.path is None:
            return self
        self.fh = open(self.path, 'a+')
        while True:
            try:
                fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if self.monotonic() >= self.ticket.deadline or self.ticket.cancel.is_set():
                    self.fh.close()
                    raise RelayFailure('engine_busy')
                time.sleep(0.02)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.fh is not None:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
            self.fh.close()
