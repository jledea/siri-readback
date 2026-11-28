import asyncio
import subprocess
import types

import pytest

from siri_cli.gateway.engines.base import run_process
from siri_cli.gateway.engines.foundation_models import FoundationModelsEngine
from siri_cli.gateway.engines.shortcuts import ShortcutsEngine
from siri_cli.gateway.engines.siri import SiriEngine
from siri_cli.gateway.router import Route
from siri_cli.relay import Preview, RelayFailure

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 16


def proc(code=0, out=''):
    return subprocess.CompletedProcess([], code, out, '')


def sc_route(name='Brief', q='today'):
    return Route('shortcuts', q, 'explicit', shortcut=name)


def test_shortcuts_disabled_and_allow_list(ticket):
    with pytest.raises(RelayFailure, match='disabled'):
        ShortcutsEngine().run(sc_route(), ticket())
    with pytest.raises(RelayFailure, match='not_allowed'):
        ShortcutsEngine(live_enabled=True, allowed={'Other'}).run(sc_route(), ticket())


def test_shortcuts_text_image_and_command(ticket):
    calls = []

    def runner(cmd, timeout):
        calls.append(cmd)
        out = cmd[cmd.index('--output-path') + 1]
        open(out, 'wb').write(payload)
        return proc()
    eng = ShortcutsEngine(live_enabled=True, allowed={'Brief'}, runner=runner)
    payload = 'Sunny, 20C\n'.encode()
    t = ticket()
    r = eng.run(sc_route(), t)
    assert r.text == 'Sunny, 20C' and r.completion == 'complete' and r.provenance.engine == 'shortcuts'
    assert calls[0][:3] == ['shortcuts', 'run', 'Brief'] and (t.directory / 'shortcut-input.txt').read_text() == 'today'
    payload = PNG
    r = eng.run(sc_route(), ticket(rid='r2'))
    assert r.parts[0].kind == 'image' and r.parts[0].mime == 'image/png'


def test_shortcuts_failure_modes(ticket):
    eng = lambda runner: ShortcutsEngine(live_enabled=True, allowed={'Brief'}, runner=runner)
    with pytest.raises(RelayFailure, match='shortcut_failed'):
        eng(lambda c, timeout: proc(1)).run(sc_route(), ticket())
    with pytest.raises(RelayFailure, match='empty_response'):
        eng(lambda c, timeout: proc(0, '  ')).run(sc_route(), ticket())
    assert eng(lambda c, timeout: proc(0, 'from stdout')).run(sc_route(), ticket()).text == 'from stdout'
    with pytest.raises(RelayFailure, match='deadline'):
        eng(lambda c, timeout: proc()).run(sc_route(), ticket(timeout=0))


def test_run_process_timeout_is_uncertain_and_missing_binary():
    with pytest.raises(RelayFailure, match='submission_uncertain'):
        run_process(['sleep', '2'], timeout=0.05)
    with pytest.raises(RelayFailure, match='engine_unavailable'):
        run_process(['definitely-not-a-binary-xyz'], timeout=1)


def test_foundation_models_cli_and_schema(ticket):
    calls = []

    def runner(cmd, timeout):
        calls.append(list(cmd))
        if '--schema' in cmd:
            assert open(cmd[cmd.index('--schema') + 1]).read().startswith('{')
            return proc(0, '{"engine": "siri"}')
        return proc(0, 'Bonjour\n')
    eng = FoundationModelsEngine(enabled=True, runner=runner)
    r = eng.run(Route('foundation_models', 'say hi in French', 'explicit', side_effects=False), ticket())
    assert r.text == 'Bonjour' and r.completion == 'complete' and calls[0][:3] == ['fm', 'respond', 'say hi in French']
    assert eng.respond_json('x', {'type': 'object'}) == {'engine': 'siri'}
    with pytest.raises(RelayFailure, match='disabled'):
        FoundationModelsEngine().run(Route('foundation_models', 'x', 'e'), ticket())
    with pytest.raises(RelayFailure, match='fm_failed'):
        FoundationModelsEngine(enabled=True, runner=lambda c, timeout: proc(2)).run(Route('foundation_models', 'x', 'e'), ticket())


def test_foundation_models_sdk(ticket):
    class Session:
        def __init__(self, instructions):
            self.instructions = instructions

        async def respond(self, prompt):
            return 'sdk says ' + prompt
    sdk = types.SimpleNamespace(LanguageModelSession=Session)
    r = FoundationModelsEngine(enabled=True, sdk=sdk).run(Route('foundation_models', 'hi', 'e'), ticket())
    assert r.text == 'sdk says hi' and 'fm:sdk' in r.provenance.evidence

    class Slow(Session):
        async def respond(self, prompt):
            await asyncio.sleep(5)
    with pytest.raises(RelayFailure, match='deadline'):
        FoundationModelsEngine(enabled=True, sdk=types.SimpleNamespace(LanguageModelSession=Slow)).run(
            Route('foundation_models', 'hi', 'e'), ticket(timeout=0.3))


def test_siri_engine_lifts_preview(ticket):
    t = ticket()
    eng = SiriEngine(lambda tk: Preview(tk, text='It is 5pm', scoped=True, fresh_turn=True, identity_verified=True))
    r = eng.run(Route('siri', 'time', 'rule'), t)
    assert r.text == 'It is 5pm' and r.completion == 'unverified' and r.provenance.identity_verified


def test_siri_engine_marks_failures_before_submit(ticket):
    from siri_cli.gateway.engines.base import NotSubmitted
    from siri_cli.gateway.engines.siri import SiriEngine

    class Port:
        def __init__(self, fail_at):
            self.fail_at = fail_at

        def prepare(self, t):
            raise RelayFailure('siri_not_running')

        def submit(self, t, before):
            raise RelayFailure('write_failed')

    class Provider:
        def __init__(self, port, submit_first):
            self.port, self.submit_first = port, submit_first

        def __call__(self, t):
            if self.submit_first:
                self.port.submit(t, None)
            self.port.prepare(t)
    port = Port(None)
    with pytest.raises(NotSubmitted, match='siri_not_running'):
        SiriEngine(Provider(port, False)).run(None, ticket)
    assert 'submit' not in vars(port)
    with pytest.raises(RelayFailure) as info:
        SiriEngine(Provider(port, True)).run(None, ticket)
    assert not isinstance(info.value, NotSubmitted) and 'submit' not in vars(port)


def test_shortcut_pre_launch_failures_are_not_submitted(tmp_path, ticket):
    from siri_cli.gateway.engines.base import NotSubmitted, run_process
    from siri_cli.gateway.router import Route
    eng = ShortcutsEngine(live_enabled=True, allowed={'A'})
    with pytest.raises(NotSubmitted):
        eng.run(Route('shortcuts', 'q', 'explicit', shortcut='B'), ticket)
    with pytest.raises(NotSubmitted, match='engine_unavailable'):
        run_process(['/nonexistent/shortcuts'], timeout=1)


def test_fm_sdk_answers_structured_prompts(ticket):
    seen = []

    class Session:
        def __init__(self, instructions):
            pass

        async def respond(self, prompt):
            seen.append(prompt)
            return '{"engine": "foundation_models"}'

    class SDK:
        LanguageModelSession = Session
    eng = FoundationModelsEngine(enabled=True, sdk=SDK, runner=lambda *a, **k: pytest.fail('CLI used'))
    assert eng.respond_json('pick', {'type': 'object'}) == {'engine': 'foundation_models'}
    assert 'JSON Schema' in seen[0]
