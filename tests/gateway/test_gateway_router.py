import pytest

from siri_cli.gateway.router import Router, foundation_model_classifier


class Reg:
    def __init__(self, *usable):
        self.ok = set(usable)

    def usable(self, e):
        return e in self.ok


def test_deterministic_rules():
    r = Router(Reg('siri', 'foundation_models', 'shortcuts'))
    assert r.route('What is the weather tomorrow?').engine == 'siri'
    assert r.route('Remind me to call mom at 5').engine == 'siri'
    got = r.route('Summarize this paragraph: the cat sat on the mat.')
    assert got.engine == 'foundation_models' and not got.side_effects
    assert r.route('Who wrote Hamlet').engine == 'siri'


def test_explicit_prefixes():
    r = Router(Reg('siri', 'foundation_models', 'shortcuts'))
    got = r.route('@fm: weather words in French')
    assert (got.engine, got.query, got.reason) == ('foundation_models', 'weather words in French', 'explicit')
    got = r.route('@shortcut:Daily Brief: today')
    assert (got.engine, got.shortcut, got.query) == ('shortcuts', 'Daily Brief', 'today')
    with pytest.raises(ValueError):
        r.route('@shortcut: missing name')
    with pytest.raises(LookupError):
        Router(Reg('foundation_models')).route('@siri: hi')
    with pytest.raises(ValueError):
        r.route('   ')


def test_intent_shortcuts_and_fallback_when_unavailable():
    r = Router(Reg('shortcuts', 'foundation_models'), intent_shortcuts={r'\bpackage\b': 'Track Package'})
    got = r.route('where is my package')
    assert (got.engine, got.shortcut) == ('shortcuts', 'Track Package')
    assert r.route('Who wrote Hamlet').engine == 'foundation_models'
    with pytest.raises(LookupError):
        Router(Reg('foundation_models')).route('set a timer for 5 minutes')


def test_classifier_is_constrained_and_failure_safe():
    reg = Reg('siri', 'foundation_models')
    assert Router(reg, classifier=lambda q, c: 'foundation_models').route('Who wrote Hamlet').reason == 'classifier'
    assert Router(reg, classifier=lambda q, c: 'codex').route('Who wrote Hamlet').engine == 'siri'
    boom = lambda q, c: 1 / 0
    assert Router(reg, classifier=boom).route('Who wrote Hamlet').reason == 'rule:default'
    # Rules win over the classifier for personal context.
    assert Router(reg, classifier=lambda q, c: 'foundation_models').route('weather today').engine == 'siri'


def test_foundation_model_classifier_wrapper():
    seen = {}

    def respond(prompt, schema):
        seen['prompt'], seen['schema'] = prompt, schema
        return {'engine': 'siri'}
    assert foundation_model_classifier(respond)('q', ('siri', 'foundation_models')) == 'siri'
    assert 'siri, foundation_models' in seen['prompt'] and seen['schema']['required'] == ['engine']
    assert foundation_model_classifier(lambda p, s: 'nope')('q', ('siri',)) is None


def test_router_skips_engines_not_enabled_here():
    r = Router(Reg('siri', 'foundation_models'), enabled={'foundation_models'})
    assert r.route('Who wrote Hamlet').engine == 'foundation_models'
    with pytest.raises(LookupError):
        r.route('@siri: hi')
