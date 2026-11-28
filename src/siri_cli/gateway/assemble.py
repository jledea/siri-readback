"""Build a Broker from a JSON config. Live engines are off unless approved."""
from __future__ import annotations

import json
from pathlib import Path

from .broker import Broker, Ledger, Principal
from .capabilities import CapabilityRegistry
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


def build(cfg, *, siri_provider=None, fm_sdk=None):
    state = Path(cfg['state_dir'])
    registry = CapabilityRegistry(state / 'capabilities.json')
    live = bool(cfg.get('live_test_approved'))
    on = cfg['engines']
    engines = {}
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
    router = Router(registry, classifier=classifier, intent_shortcuts=cfg.get('intent_shortcuts'))
    principals = [Principal.from_config(pid, data) for pid, data in cfg.get('principals', {}).items()]
    shadow = engines.get(cfg['shadow']) if cfg.get('shadow') == 'foundation_models' else None
    return Broker(router, engines, Ledger(state / 'ledger.sqlite3'), principals, workdir=state / 'work',
                  metrics=Metrics(state / 'metrics.jsonl'), shadow_engine=shadow), registry
