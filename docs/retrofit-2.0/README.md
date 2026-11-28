# Siri Retrofit 2.0: local Apple intelligence gateway

`src/siri_cli/gateway/` adds a gateway that sits in front of the existing strict
Siri path. Nothing in the existing relay, capture, or Messages code changed. The
gateway turns the Siri scraper into one engine among several native ones and
gives agents a stable, typed interface to all of them.

```
iMessage / Shortcuts / CLI / agents (JSON-lines, MCP)
        |
   Broker  -- principals (engines, shortcut allow-list, rate) + SQLite ledger + recovery
        |
   Router  -- deterministic rules, explicit @siri/@fm/@shortcut, intent->shortcut map,
        |     optional on-device Foundation Model classifier (constrained to rule candidates)
        |
   Engines: siri (existing SiriPreviewProvider) | shortcuts (`shortcuts run`, App Intents)
        |   | foundation_models (`fm respond` / apple_fm_sdk)
        |
   Verify -- freshness, provenance, completeness, attachment hashes (+ optional OCR)
        |
   Delivery -- text, rich card, iMessage text+files, voice (`say`), JSON
```

## Modules

| Module | What it does |
| --- | --- |
| `protocol.py` | Typed parts (text, image, link, weather, document, structured, voice), provenance, completion. Attachments are SHA-256 bound at capture. Siri results stay `unverified`. |
| `capabilities.py` | Probes `shortcuts`, `fm`/`apple_fm_sdk`, Siri.app. Persists per-OS-build proof in one record per PATH and Python interpreter (`capabilities/<hash>.json`); an engine is only `available` after a real success on this build. |
| `router.py` | Replaces agent (Codex) classification in routine runs. Rules alone are a complete router; a classifier may only pick among rule candidates. |
| `engines/` | `ShortcutsEngine` (allow-listed, file I/O, no UI), `FoundationModelsEngine` (no side effects), `SiriEngine` (wraps the strict provider unchanged). |
| `broker.py` | Identity and permissions per principal, one-at-a-time live turns, forward-only ledger, crash recovery, shadow execution on a side-effect-free engine. |
| `verify.py` | Response checks before anything is delivered. |
| `semantic.py` | Finds Siri UI elements by role, identifier, actions, hierarchy; semantic diff between snapshots. |
| `observer.py` | `Settler` (pure) plus `AXEventSource` (AXObserver run loop) to replace fixed polling. |
| `replay.py` | Record a live port to a JSON cassette (files embedded), replay it offline in strict call order. |
| `metrics.py`, `console.py` | Per-request spans to JSONL; static HTML console of engines, latency, ledger, shadows. |
| `agent_api.py`, `cli.py` | `siri-gateway capabilities | ask | recover | console | serve --principal ID [--mcp]`; a server runs as one principal and sees only its rows. |

## Safety

- Every live engine is off by default. Siri and Shortcuts need both the engine
  flag and `live_test_approved: true`; the Foundation Models engine needs its flag.
- One provider call per request. A side-effecting engine that times out or
  crashes after submit is `uncertain` and is never re-run, including by `recover`. Every request holds `<ledger>.recovery.lock` shared until its row is final; `recover` takes it exclusive and non-blocking and does nothing while any request is in flight, so a slow request is never read as crashed. New requests pass `<ledger>.recovery.gate`, which `recover` closes for at most 2 s per attempt so overlapping requests can't starve it; `recover --wait` retries (exit 75 if still busy) and `serve` logs the skip and retries in the background.
- Shortcuts run only if both the gateway and the principal allow-list name them.
- Shadow runs only on the Foundation Models engine, are recorded, never delivered.
- Unknown principals are denied; denied requests never reach an engine.

## Configuration (`siri-gateway --config gateway.json`)

```json
{
  "state_dir": "~/.siri-gateway",
  "live_test_approved": false,
  "engines": {"siri": false, "shortcuts": false, "foundation_models": true},
  "principals": {
    "jose": {"engines": ["siri", "shortcuts", "foundation_models"], "shortcuts": ["Daily Brief"]},
    "council": {"engines": ["foundation_models"], "max_per_hour": 60}
  },
  "shortcuts_allowed": ["Daily Brief"],
  "intent_shortcuts": {"\\bdaily brief\\b": "Daily Brief"},
  "shadow": "foundation_models",
  "fm_router": true
}
```

## Verified offline (Linux)

All gateway logic has offline tests in `tests/gateway/`, including replay of the
existing `SiriPreviewProvider` through recorded cassettes for every failure mode.

## Needs a Mac to verify (not run; needs Jose's approval for anything live)

1. `siri-gateway capabilities` on macOS 27: probe output for `shortcuts list`, `fm`, `apple_fm_sdk`.
2. `fm respond` flags used here (`--instructions`, `--schema <file>`) against the installed CLI.
3. `apple_fm_sdk` `LanguageModelSession.respond` on Apple silicon.
4. `shortcuts run NAME --input-path --output-path` output types (text, PNG, PDF) for a real shortcut.
5. `AXEventSource`: AXObserver notifications from the Siri process and run-loop pumping.
6. `semantic.labels` against a real Siri AX tree (identifiers `userPrompt`, `modelResponse`).
7. Recording a live `NativePreviewPort` cassette (requires a live Siri turn: approval needed).
8. `say -o` voice delivery and iMessage attachment delivery through the existing sender.

## Sources

- Pasithea siri-cli upstream: https://github.com/Pasithea0/siri-cli
- Shortcuts-based Apple Intelligence CLI: https://github.com/stephengolub/siri-cli
- AXUIElement / AXObserver: https://developer.apple.com/documentation/applicationservices/axuielement_h
- Foundation Models (WWDC26 334) and `fm` CLI: https://developer.apple.com/videos/play/wwdc2026/334/
- apple_fm_sdk: https://github.com/apple/python-apple-fm-sdk
- App Intents: https://developer.apple.com/documentation/appintents
- Shortcuts CLI: https://support.apple.com/guide/shortcuts-mac/apd455c82f02/mac
- ScreenCaptureKit (follow-up for window capture): https://developer.apple.com/documentation/screencapturekit/capturing-screen-content-in-macos
- Vision text recognition: https://developer.apple.com/documentation/vision/recognizetextrequest
