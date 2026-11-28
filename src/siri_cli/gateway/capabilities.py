"""Capability registry: what actually works on this Mac, measured not assumed.

Probes are injectable so the registry is testable on Linux. Observed outcomes
update per-operation success/failure counts; a capability that has never
succeeded on the installed OS build is ``unproven``, never ``available``;
one that has succeeded is ``available`` even if a later probe disagrees.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import shutil
import subprocess
import time
from pathlib import Path

STATES = ('available', 'unproven', 'unavailable')


def _run(cmd, timeout=5):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def os_build(run=_run):
    version = (run(['sw_vers', '-productVersion']) or '').strip()
    build = (run(['sw_vers', '-buildVersion']) or '').strip()
    return f'{version} ({build})' if version else 'unknown'


def probe_shortcuts(run=_run, which=shutil.which):
    if not which('shortcuts'):
        return {'state': 'unavailable', 'detail': 'shortcuts CLI not found', 'shortcuts': []}
    listing = run(['shortcuts', 'list'], timeout=15)
    if listing is None:
        return {'state': 'unavailable', 'detail': 'shortcuts list failed', 'shortcuts': []}
    names = sorted({line.strip() for line in listing.splitlines() if line.strip()})
    return {'state': 'unproven', 'detail': f'{len(names)} shortcuts', 'shortcuts': names}


def probe_foundation_models(which=shutil.which, sdk_import=None):
    detail = []
    cli = bool(which('fm'))
    if cli:
        detail.append('fm CLI present')
    sdk = False
    try:
        fm = sdk_import() if sdk_import else __import__('apple_fm_sdk')
        ok, reason = fm.SystemLanguageModel().is_available()
        sdk = bool(ok)
        detail.append('SDK model available' if ok else f'SDK model unavailable: {reason}')
    except Exception as exc:  # ImportError on Linux / non-Apple-silicon
        detail.append(f'SDK not usable: {type(exc).__name__}')
    state = 'unproven' if (cli or sdk) else 'unavailable'
    return {'state': state, 'detail': '; '.join(detail), 'cli': cli, 'sdk': sdk}


def probe_siri(exists=lambda p: Path(p).exists(), pid_finder=None):
    present = exists('/System/Library/CoreServices/Siri.app')
    running = None
    if pid_finder is not None:
        try:
            running = pid_finder() is not None
        except Exception:
            running = False
    if not present:
        return {'state': 'unavailable', 'detail': 'Siri.app missing'}
    return {'state': 'unproven', 'detail': 'Siri AI app running' if running else 'Siri present', 'running': running}


def _launch_lost(op):
    return op.get('last_ok') is False and op.get('last_error') == 'engine_unavailable'


class CapabilityRegistry:
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.data = {'os': None, 'engines': {}, 'operations': {}}
        self.reload()

    def reload(self):
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
        return self.data

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True))
        tmp.replace(self.path)

    @contextlib.contextmanager
    def _update(self):
        # Other processes (serve, console, ask) share this file: lock, re-read, then write.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix('.lock'), 'a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.reload()
            yield self.data
            self.save()

    def refresh(self, probes, os_name):
        """Record probe results; an OS change resets proven operations."""
        with self._update() as data:
            if data.get('os') != os_name:
                data['operations'] = {}
            data['os'] = os_name
            for engine, result in probes.items():
                data['engines'][engine] = dict(result, probed_at=self.clock())
        return self.data

    def record(self, engine, operation, ok, error=None):
        key = f'{engine}:{operation}'
        with self._update() as data:
            op = data['operations'].setdefault(key, {'ok': 0, 'failed': 0, 'last_error': None})
            op['ok' if ok else 'failed'] += 1
            op['last_ok'] = ok
            if not ok:
                op['last_error'] = error
            op['last_at'] = self.clock()

    def engine_state(self, engine):
        return self.data['engines'].get(engine, {}).get('state', 'unavailable')

    def state(self, engine, operation=None):
        if operation is None:
            ops = [v for k, v in self.data['operations'].items() if k.startswith(engine + ':')]
        else:
            ops = [self.data['operations'].get(f'{engine}:{operation}', {})]
        # A success on this OS build outranks a probe, which may come from a shell with a different PATH,
        # until the engine fails to launch at all (e.g. uninstalled); then the probe decides again.
        if any(o.get('ok') and not _launch_lost(o) for o in ops):
            return 'available'
        return 'unavailable' if self.engine_state(engine) == 'unavailable' else 'unproven'

    def usable(self, engine):
        return self.state(engine) != 'unavailable'

    def shortcuts(self):
        return self.data['engines'].get('shortcuts', {}).get('shortcuts', [])

    def failure_rate(self, engine):
        ops = [v for k, v in self.data['operations'].items() if k.startswith(engine + ':')]
        ok = sum(o.get('ok', 0) for o in ops)
        failed = sum(o.get('failed', 0) for o in ops)
        return failed / (ok + failed) if ok + failed else None


def probe_all(**overrides):
    return {
        'shortcuts': overrides.get('shortcuts', probe_shortcuts)(),
        'foundation_models': overrides.get('foundation_models', probe_foundation_models)(),
        'siri': overrides.get('siri', probe_siri)(),
    }
