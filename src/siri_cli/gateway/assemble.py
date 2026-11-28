"""Build a Broker from a JSON config. Live engines are off unless approved."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

from .broker import Broker, Ledger, Principal
from .capabilities import CapabilityRegistry, os_build, probe_all
from .engines.foundation_models import FoundationModelsEngine
from .engines.shortcuts import ShortcutsEngine
from .engines.siri import SiriEngine
from .metrics import Metrics
from .router import Router, foundation_model_classifier

DEFAULTS = {
    'state_dir': '~/.siri-gateway',
    'live_test_approved': False,
    'engines': {'siri': False, 'shortcuts': False, 'foundation_models': False},
    'principals': {},
    'intent_shortcuts': {},
    'shortcuts_allowed': [],
    'shadow': None,
    'fm_router': False,
}


def load_config(path=None):
    cfg = json.loads(json.dumps(DEFAULTS))
    if path:
        data = json.loads(Path(path).read_text())
        engines = dict(cfg['engines'], **data.get('engines', {}))
        cfg.update(data)
        cfg['engines'] = engines
    cfg['state_dir'] = str(Path(cfg['state_dir']).expanduser())
    return cfg


def _load_sdk():
    try:
        import apple_fm_sdk
    except ImportError:
        return None
    try:
        ok, _ = apple_fm_sdk.SystemLanguageModel().is_available()
    except Exception:
        return None
    return apple_fm_sdk if ok else None


def capabilities_path(state, env=os.environ, python=sys.executable):
    """One capability record per PATH and interpreter: probes and launches depend on both."""
    key = hashlib.sha256(f"{env.get('PATH', '')}\0{python}".encode()).hexdigest()[:16]
    return Path(state) / 'capabilities' / f'{key}.json'


def build(cfg, *, siri_provider=None, fm_sdk=None, probes=probe_all, current_os=os_build, which=shutil.which,
          sdk_loader=_load_sdk, env=os.environ):
    state = Path(cfg['state_dir'])
    registry = CapabilityRegistry(capabilities_path(state, env))
    # Probes are read-only; re-run them on first use and after an OS update.
    os_name = current_os()
    if not registry.data.get('engines') or registry.data.get('os') != os_name:
        registry.refresh(probes(), os_name)
    live = bool(cfg.get('live_test_approved'))
    on = cfg['engines']
    engines = {}
    if fm_sdk is None and on.get('foundation_models') and not which('fm'):
        fm_sdk = sdk_loader()
    fm = FoundationModelsEngine(enabled=bool(on.get('foundation_models')), sdk=fm_sdk)
    engines['foundation_models'] = fm
    engines['shortcuts'] = ShortcutsEngine(live_enabled=live and bool(on.get('shortcuts')),
                                           allowed=cfg.get('shortcuts_allowed', ()))
    if on.get('siri') and live:
        if siri_provider is None:
            from ..preview_provider import NativePreviewPort, SiriPreviewProvider
            siri_provider = SiriPreviewProvider(NativePreviewPort(live_enabled=True))
        engines['siri'] = SiriEngine(siri_provider)
    classifier = None
    if cfg.get('fm_router') and on.get('foundation_models'):
        classifier = foundation_model_classifier(lambda prompt, schema: fm.respond_json(prompt, schema))
    enabled = {'foundation_models'} if on.get('foundation_models') else set()
    if engines['shortcuts'].live_enabled:
        enabled.add('shortcuts')
    if 'siri' in engines:
        enabled.add('siri')
    # A cached "unavailable" may predate an install (e.g. the SDK loaded above); re-probe once.
    if any(not registry.usable(e) for e in enabled):
        registry.refresh(probes(), os_name)
    router = Router(registry, classifier=classifier, intent_shortcuts=cfg.get('intent_shortcuts'), enabled=enabled)
    principals = [Principal.from_config(pid, data) for pid, data in cfg.get('principals', {}).items()]
    shadow = engines.get(cfg['shadow']) if cfg.get('shadow') == 'foundation_models' else None
    return Broker(router, engines, Ledger(state / 'ledger.sqlite3'), principals, workdir=state / 'work',
                  metrics=Metrics(state / 'metrics.jsonl'), shadow_engine=shadow), registry
