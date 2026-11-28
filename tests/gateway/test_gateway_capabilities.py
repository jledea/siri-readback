import types

from siri_cli.gateway.capabilities import (CapabilityRegistry, os_build, probe_all, probe_foundation_models,
                                           probe_shortcuts, probe_siri)


def test_shortcuts_probe():
    assert probe_shortcuts(which=lambda n: None)['state'] == 'unavailable'
    assert probe_shortcuts(run=lambda c, timeout=0: None, which=lambda n: '/usr/bin/shortcuts')['state'] == 'unavailable'
    got = probe_shortcuts(run=lambda c, timeout=0: 'B\nA\n\nA\n', which=lambda n: '/usr/bin/shortcuts')
    assert got['state'] == 'unproven' and got['shortcuts'] == ['A', 'B']


def test_foundation_models_probe_cli_and_sdk():
    assert probe_foundation_models(which=lambda n: None, sdk_import=lambda: (_ for _ in ()).throw(ImportError()))['state'] == 'unavailable'
    sdk = types.SimpleNamespace(SystemLanguageModel=lambda: types.SimpleNamespace(is_available=lambda: (True, None)))
    got = probe_foundation_models(which=lambda n: None, sdk_import=lambda: sdk)
    assert got['state'] == 'unproven' and got['sdk'] and not got['cli']
    got = probe_foundation_models(which=lambda n: '/usr/bin/fm', sdk_import=lambda: (_ for _ in ()).throw(ImportError()))
    assert got['cli'] and got['state'] == 'unproven'


def test_siri_probe_and_os_build():
    assert probe_siri(exists=lambda p: False)['state'] == 'unavailable'
    assert probe_siri(exists=lambda p: True, pid_finder=lambda: 42)['running'] is True
    answers = {'-productVersion': '27.0\n', '-buildVersion': '27A1\n'}
    assert os_build(run=lambda c: answers[c[1]]) == '27.0 (27A1)'
    assert os_build(run=lambda c: None) == 'unknown'


def test_registry_proves_operations_and_resets_on_os_change(tmp_path):
    reg = CapabilityRegistry(tmp_path / 'c.json', clock=lambda: 5.0)
    probes = {'shortcuts': {'state': 'unproven', 'shortcuts': ['Ask']}, 'siri': {'state': 'unavailable'}}
    reg.refresh(probes, '27.0')
    assert reg.state('shortcuts') == 'unproven' and not reg.usable('siri')
    reg.record('shortcuts', 'respond', True)
    reg.record('shortcuts', 'respond', False, 'timeout')
    assert reg.state('shortcuts') == 'available' and reg.failure_rate('shortcuts') == 0.5
    reloaded = CapabilityRegistry(tmp_path / 'c.json')
    assert reloaded.state('shortcuts', 'respond') == 'available' and reloaded.shortcuts() == ['Ask']
    reloaded.refresh(probes, '27.1')
    assert reloaded.state('shortcuts') == 'unproven'
    assert reg.state('siri') == 'unavailable'
    # A real success on this OS build is stronger evidence than the probe.
    reg.record('siri', 'respond', True)
    assert reg.state('siri') == 'available'


def test_probe_all_uses_overrides():
    got = probe_all(shortcuts=lambda: {'state': 'a'}, foundation_models=lambda: {'state': 'b'}, siri=lambda: {'state': 'c'})
    assert {k: v['state'] for k, v in got.items()} == {'shortcuts': 'a', 'foundation_models': 'b', 'siri': 'c'}


def test_refresh_keeps_proof_recorded_by_another_process(tmp_path):
    path = tmp_path / 'caps.json'
    stale = CapabilityRegistry(path)
    stale.refresh({'foundation_models': {'state': 'unproven'}}, '27.0')
    server = CapabilityRegistry(path)
    server.record('foundation_models', 'respond', True)
    stale.refresh({'siri': {'state': 'unproven'}}, '27.0')
    assert CapabilityRegistry(path).state('foundation_models') == 'available'
    stale.record('siri', 'ask', False, 'x')
    assert CapabilityRegistry(path).data['operations']['foundation_models:respond']['ok'] == 1


def test_probe_from_another_shell_does_not_disable_proven_engine(tmp_path):
    path = tmp_path / 'caps.json'
    server = CapabilityRegistry(path)
    server.refresh({'foundation_models': {'state': 'unproven'}}, '27.0')
    server.record('foundation_models', 'respond', True)
    CapabilityRegistry(path).refresh({'foundation_models': {'state': 'unavailable'}}, '27.0')
    server.record('foundation_models', 'respond', True)
    assert server.usable('foundation_models') and server.state('foundation_models') == 'available'
    CapabilityRegistry(path).refresh({'foundation_models': {'state': 'unavailable'}}, '27.1')
    assert CapabilityRegistry(path).state('foundation_models') == 'unavailable'


def test_launch_failure_after_success_hands_back_to_probe(tmp_path):
    reg = CapabilityRegistry(tmp_path / 'caps.json')
    reg.refresh({'foundation_models': {'state': 'unavailable'}}, '27.0')
    reg.record('foundation_models', 'respond', True)
    reg.record('foundation_models', 'respond', False, 'fm_failed')
    assert reg.state('foundation_models') == 'available'
    reg.record('foundation_models', 'respond', False, 'engine_unavailable')
    assert not reg.usable('foundation_models')
    reg.record('foundation_models', 'respond', True)
    assert reg.usable('foundation_models')
