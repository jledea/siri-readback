"""Agent-facing interface: JSON-lines over stdio, plus an optional MCP server.

Agents (Council, Pager, others) call the gateway the same way; neither is a
dependency. Methods: ask, status, recent, capabilities.
"""
from __future__ import annotations

import json
import sys

from .broker import GatewayRequest


def dispatch(broker, registry, message):
    method = message.get('method')
    params = message.get('params') or {}
    if method == 'ask':
        req = GatewayRequest(principal=str(params['principal']), query=str(params['query']),
                             channel=str(params.get('channel', 'agent')),
                             request_id=str(params.get('request_id', '')),
                             timeout_s=float(params.get('timeout_s', 120)))
        return broker.handle(req)
    if method == 'status':
        row = broker.ledger.get(str(params['request_id']))
        if row is None:
            raise KeyError('unknown request')
        return {k: row[k] for k in ('request_id', 'state', 'engine', 'error', 'completion')}
    if method == 'recent':
        return [{k: r[k] for k in ('request_id', 'principal', 'state', 'engine', 'error', 'created_at')}
                for r in broker.ledger.recent(int(params.get('limit', 20)))]
    if method == 'capabilities':
        return registry.data
    raise ValueError(f'unknown method {method!r}')


def serve_jsonl(broker, registry, stdin=sys.stdin, stdout=sys.stdout):
    for line in stdin:
        if not line.strip():
            continue
        msg_id = None
        try:
            msg = json.loads(line)
            msg_id = msg.get('id')
            out = {'id': msg_id, 'result': dispatch(broker, registry, msg)}
        except Exception as exc:
            out = {'id': msg_id, 'error': f'{type(exc).__name__}: {exc}'}
        stdout.write(json.dumps(out, default=str) + '\n')
        stdout.flush()


def serve_mcp(broker, registry):
    from mcp.server.mcpserver import MCPServer  # mcp>=2

    server = MCPServer('siri-gateway')

    @server.tool(description='Ask the local Apple intelligence gateway. Returns a typed, verified response.')
    def ask(principal: str, query: str, timeout_s: float = 120) -> dict:
        return dispatch(broker, registry, {'method': 'ask', 'params':
                        {'principal': principal, 'query': query, 'timeout_s': timeout_s, 'channel': 'mcp'}})

    @server.tool(description='Ledger state of a request.')
    def status(request_id: str) -> dict:
        return dispatch(broker, registry, {'method': 'status', 'params': {'request_id': request_id}})

    @server.tool(description='Engines and operations proven on this Mac.')
    def capabilities() -> dict:
        return registry.data

    server.run('stdio')
