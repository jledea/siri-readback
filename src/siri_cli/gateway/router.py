"""Capability router: deterministic rules first, optional local model second.

Replaces agent-based (Codex) classification in routine execution. The
deterministic rules alone are a complete router; a classifier (for example the
on-device Foundation Model) may only choose among engines the rules left open
and the registry says are usable. Any classifier failure falls back to rules.
"""
from __future__ import annotations

import dataclasses
import re

# Personal context and system actions only Siri can reach today.
SIRI_PATTERNS = (
    r'\b(remind|reminder|reminders|alarm|timer|calendar|meeting|event|schedule)\b',
    r'\b(weather|forecast|temperature)\b',
    r'\b(my|me|i)\b.*\b(photos?|notes?|messages?|contacts?|email|mail)\b',
    r'\b(call|text|message|facetime)\b\s+\w+',
    r'\b(turn (on|off)|set|open|play|pause)\b',
)
# Self-contained language tasks: no personal context, no side effects.
LANGUAGE_PATTERNS = (
    r'^(summari[sz]e|rewrite|rephrase|translate|classify|extract|proofread|explain)\b',
    r'\b(tl;?dr|in one sentence|bullet points?)\b',
)
EXPLICIT = re.compile(r'^\s*(?:@(?P<engine>siri|fm|shortcut)(?::(?P<name>[^\s]+(?: [^:]+)?))?:\s*)', re.I)
ENGINE_ALIASES = {'siri': 'siri', 'fm': 'foundation_models', 'shortcut': 'shortcuts'}


@dataclasses.dataclass(frozen=True)
class Route:
    engine: str
    query: str
    reason: str
    shortcut: str | None = None
    side_effects: bool = True
    candidates: tuple = ()


class Router:
    def __init__(self, registry=None, *, classifier=None, intent_shortcuts=None, enabled=None):
        self.registry = registry
        # Engines configured to run here; None means all. Hardware support alone is not enough.
        self.enabled = None if enabled is None else frozenset(enabled)
        self.classifier = classifier
        # App Intents are reached through Shortcuts actions: intent -> shortcut.
        self.intent_shortcuts = dict(intent_shortcuts or {})

    def _usable(self, engine):
        if self.enabled is not None and engine not in self.enabled:
            return False
        return self.registry is None or self.registry.usable(engine)

    def route(self, query):
        if not isinstance(query, str) or not query.strip():
            raise ValueError('empty query')
        m = EXPLICIT.match(query)
        if m:
            engine = ENGINE_ALIASES[m.group('engine').lower()]
            body = query[m.end():].strip()
            name = m.group('name')
            if engine == 'shortcuts' and not name:
                raise ValueError('@shortcut needs a name: @shortcut:Name: input')
            if not self._usable(engine):
                raise LookupError(f'{engine} unavailable on this Mac')
            return Route(engine, body, 'explicit', shortcut=name,
                         side_effects=engine != 'foundation_models', candidates=(engine,))
        text = query.strip().lower()
        for intent, shortcut in self.intent_shortcuts.items():
            if re.search(intent, text):
                if self._usable('shortcuts'):
                    return Route('shortcuts', query.strip(), f'intent:{intent}', shortcut=shortcut,
                                 candidates=('shortcuts',))
        siri = any(re.search(p, text) for p in SIRI_PATTERNS)
        language = any(re.search(p, text) for p in LANGUAGE_PATTERNS)
        if siri and not language:
            return self._pick(query, ('siri',), 'rule:personal_or_system')
        if language and not siri:
            return self._pick(query, ('foundation_models', 'siri'), 'rule:language_task')
        candidates = tuple(e for e in ('siri', 'foundation_models') if self._usable(e))
        if self.classifier and len(candidates) > 1:
            try:
                choice = self.classifier(query, candidates)
            except Exception:
                choice = None
            if choice in candidates:
                return self._pick(query, (choice,), 'classifier')
        return self._pick(query, ('siri', 'foundation_models'), 'rule:default')

    def _pick(self, query, preference, reason):
        usable = tuple(e for e in preference if self._usable(e))
        if not usable:
            raise LookupError('no usable engine for ' + reason)
        engine = usable[0]
        return Route(engine, query.strip(), reason, side_effects=engine != 'foundation_models',
                     candidates=usable)


def foundation_model_classifier(respond):
    """Wrap an `fm respond`-style callable into a constrained classifier.

    ``respond(prompt, schema)`` returns a dict; only an exact candidate name is
    accepted, anything else is ignored by the router.
    """
    schema = {'type': 'object', 'properties': {'engine': {'type': 'string'}}, 'required': ['engine']}

    def classify(query, candidates):
        prompt = ('Choose the engine for this request. siri: needs the user\'s personal data, '
                  'device actions or live information. foundation_models: a self-contained '
                  'language task. Answer with one of: ' + ', '.join(candidates) + '.\nRequest: ' + query)
        result = respond(prompt, schema)
        return result.get('engine') if isinstance(result, dict) else None
    return classify
