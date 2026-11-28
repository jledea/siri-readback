"""``siri-gateway``: capabilities, ask, recover, console, serve."""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import click

from . import agent_api, console as console_mod
from .assemble import build, load_config
from .broker import GatewayRequest
from .capabilities import os_build, probe_all
from .metrics import Metrics

RECOVERY_SKIPPED = 'siri-gateway: recovery skipped: requests are in flight on this ledger'


@click.group()
@click.option('--config', type=click.Path(dir_okay=False), default=None)
@click.pass_context
def main(ctx, config):
    ctx.obj = load_config(config)


@main.command()
@click.pass_obj
def capabilities(cfg):
    """Probe this Mac (read-only: no Siri turn, no shortcut run)."""
    _, registry = build(cfg)
    click.echo(json.dumps(registry.refresh(probe_all(), os_build()), indent=2, sort_keys=True))


@main.command()
@click.argument('query')
@click.option('--principal', default='owner')
@click.option('--channel', type=click.Choice(['text', 'card', 'json', 'imessage']), default='text')
@click.option('--timeout', type=float, default=120)
@click.pass_obj
def ask(cfg, query, principal, channel, timeout):
    from .delivery import render
    from .protocol import GatewayResponse
    broker, _ = build(cfg)
    result = broker.handle(GatewayRequest(principal, query, 'cli', timeout_s=timeout))
    if result['state'] != 'answered':
        click.echo(json.dumps(result), err=True)
        sys.exit(1)
    out = render(GatewayResponse.from_dict(result['response']), channel)
    click.echo(out if isinstance(out, str) else json.dumps(out, indent=2))


@main.command()
@click.option('--wait', 'wait_s', type=float, default=30, show_default=True,
              help='Seconds to keep retrying while requests are in flight.')
@click.pass_obj
def recover(cfg, wait_s):
    """Resolve transactions left open by a crash. Never re-runs a submitted request."""
    broker, _ = build(cfg)
    result = broker.ledger.recover(wait_s)
    if result is None:
        click.echo(RECOVERY_SKIPPED, err=True)
        sys.exit(75)
    click.echo(json.dumps(result))


@main.command()
@click.option('--out', type=click.Path(dir_okay=False), default=None)
@click.pass_obj
def console(cfg, out):
    broker, registry = build(cfg)
    page = console_mod.render(broker.ledger, registry, Metrics.load(Path(cfg['state_dir']) / 'metrics.jsonl'))
    path = Path(out or Path(cfg['state_dir']) / 'console.html')
    path.write_text(page)
    click.echo(str(path))


RETRY_INTERVAL_S = 10


def _recover_until_done(ledger):
    # Sparse attempts: each one holds new requests at the gate for up to its drain time.
    while (result := ledger.recover(60, interval_s=RETRY_INTERVAL_S)) is None:
        pass
    click.echo(f'siri-gateway: recovery done: {len(result)} rows resolved', err=True)


@main.command()
@click.option('--principal', required=True, help='Principal every request on this server runs as.')
@click.option('--mcp', is_flag=True, help='Serve MCP over stdio instead of JSON lines.')
@click.pass_obj
def serve(cfg, principal, mcp):
    broker, registry = build(cfg)
    if principal not in broker.principals:
        raise click.UsageError(f'unknown principal {principal!r}')
    if broker.ledger.recover() is None:
        click.echo(RECOVERY_SKIPPED + '; retrying in the background', err=True)
        threading.Thread(target=_recover_until_done, args=(broker.ledger,), daemon=True).start()
    (agent_api.serve_mcp if mcp else agent_api.serve_jsonl)(broker, registry, principal)
