"""Record-and-replay cassettes for any port (NativePreviewPort, engines).

Recording wraps a live port and writes each call's result (or exception) to a
JSON cassette, embedding captured files. Replay serves those results in strict
order; any divergence in the call sequence fails loudly. Only dataclasses and
exceptions from ``siri_cli`` (plus builtins) are reconstructed.
"""
from __future__ import annotations

import base64
import builtins
import dataclasses
import importlib
import json
from pathlib import Path

MAX_EMBED = 8 * 1024 * 1024


class ReplayDivergence(AssertionError):
    pass


def _qual(obj_type):
    return f'{obj_type.__module__}:{obj_type.__qualname__}'


def _resolve(name):
    module, _, qual = name.partition(':')
    if module == 'builtins':
        return getattr(builtins, qual)
    if not module.startswith('siri_cli.'):
        raise ReplayDivergence(f'refusing to load {name}')
    obj = importlib.import_module(module)
    for part in qual.split('.'):
        obj = getattr(obj, part)
    return obj


def _is_ticket(value):
    t = type(value)
    return t.__module__ == 'siri_cli.relay' and t.__name__ == 'Ticket'


def encode(value):
    if _is_ticket(value):
        # Tickets are per-request; replay binds the ticket of the replayed call.
        return {'__ticket__': value.request_id}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = {f.name: (None if f.name == 'ref' else encode(getattr(value, f.name)))
                  for f in dataclasses.fields(value)}
        return {'__dc__': _qual(type(value)), 'fields': fields}
    if isinstance(value, Path):
        if value.is_file() and value.stat().st_size <= MAX_EMBED:
            return {'__file__': value.name, 'b64': base64.b64encode(value.read_bytes()).decode()}
        return {'__path__': str(value)}
    if isinstance(value, bytes):
        return {'__bytes__': base64.b64encode(value).decode()}
    if isinstance(value, tuple):
        return {'__tuple__': [encode(v) for v in value]}
    if isinstance(value, list):
        return [encode(v) for v in value]
    if isinstance(value, dict):
        return {'__dict__': [[encode(k), encode(v)] for k, v in value.items()]}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return {'__repr__': repr(value)}


def decode(value, files_dir=None, ticket=None):
    if isinstance(value, list):
        return [decode(v, files_dir, ticket) for v in value]
    if not isinstance(value, dict):
        return value
    if '__ticket__' in value:
        if ticket is None:
            raise ReplayDivergence('cassette needs the replayed ticket')
        return ticket
    if '__dc__' in value:
        cls = _resolve(value['__dc__'])
        kwargs = {k: decode(v, files_dir, ticket) for k, v in value['fields'].items()}
        init = {f.name for f in dataclasses.fields(cls) if f.init}
        obj = cls(**{k: v for k, v in kwargs.items() if k in init})
        for k, v in kwargs.items():
            if k not in init:
                object.__setattr__(obj, k, v)
        return obj
    if '__file__' in value:
        if files_dir is None:
            raise ReplayDivergence('cassette file needs a replay directory')
        target = Path(files_dir) / value['__file__']
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(base64.b64decode(value['b64']))
        return target
    if '__path__' in value:
        return Path(value['__path__'])
    if '__bytes__' in value:
        return base64.b64decode(value['__bytes__'])
    if '__tuple__' in value:
        return tuple(decode(v, files_dir, ticket) for v in value['__tuple__'])
    if '__dict__' in value:
        return {_hashable(decode(k, files_dir, ticket)): decode(v, files_dir, ticket) for k, v in value['__dict__']}
    if '__repr__' in value:
        return value['__repr__']
    return value


def _hashable(v):
    return tuple(v) if isinstance(v, list) else v


class RecordingPort:
    def __init__(self, port, cassette, *, meta=None):
        self._port = port
        self._cassette = Path(cassette)
        self._events = []
        self._meta = dict(meta or {})

    def __getattr__(self, name):
        target = getattr(self._port, name)
        if not callable(target):
            return target

        def call(*args, **kwargs):
            try:
                result = target(*args, **kwargs)
            except Exception as exc:
                self._events.append({'call': name, 'raise': _qual(type(exc)), 'args': [encode(a) for a in exc.args]})
                self.save()
                raise
            self._events.append({'call': name, 'return': encode(result)})
            self.save()
            return result
        return call

    def save(self):
        self._cassette.parent.mkdir(parents=True, exist_ok=True)
        self._cassette.write_text(json.dumps({'version': 1, 'meta': self._meta, 'events': self._events}, indent=1))


class ReplayPort:
    def __init__(self, cassette, *, files_dir=None):
        data = json.loads(Path(cassette).read_text())
        if data.get('version') != 1:
            raise ReplayDivergence('unsupported cassette version')
        self.meta = data.get('meta', {})
        self._events = list(data['events'])
        self._files_dir = files_dir
        self.position = 0

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)

        def call(*args, **kwargs):
            if self.position >= len(self._events):
                raise ReplayDivergence(f'unexpected call {name} after cassette end')
            event = self._events[self.position]
            if event['call'] != name:
                raise ReplayDivergence(f'call {self.position}: expected {event["call"]}, got {name}')
            self.position += 1
            ticket = next((a for a in args if _is_ticket(a)), None)
            if 'raise' in event:
                exc_type = _resolve(event['raise'])
                if not (isinstance(exc_type, type) and issubclass(exc_type, BaseException)):
                    raise ReplayDivergence('cassette raise is not an exception')
                raise exc_type(*[decode(a, self._files_dir, ticket) for a in event['args']])
            return decode(event['return'], self._files_dir, ticket)
        return call

    def exhausted(self):
        return self.position == len(self._events)
