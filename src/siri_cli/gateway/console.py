"""Local diagnostic console: a static HTML snapshot of ledger, shadows, metrics."""
from __future__ import annotations

import html
import time

from .metrics import Metrics


def render(ledger, registry, metrics_rows, *, limit=100):
    rows = ledger.recent(limit)
    shadows = {}
    for s in ledger.shadows():
        shadows.setdefault(s['request_id'], []).append(s)
    esc = lambda v: html.escape('' if v is None else str(v))
    body = ['<!doctype html><meta charset="utf-8"><title>Siri gateway console</title>',
            '<style>body{font:13px -apple-system,sans-serif;margin:24px}td,th{padding:4px 8px;border-bottom:1px solid #ddd;'
            'text-align:left;vertical-align:top}.uncertain{background:#fff3cd}.failed,.denied{background:#f8d7da}'
            '.answered,.delivered{background:#e8f5e9}</style>',
            f'<h1>Siri gateway</h1><p>OS: {esc(registry.data.get("os"))} &middot; generated {esc(time.ctime())}</p>',
            '<h2>Engines</h2><table><tr><th>engine</th><th>state</th><th>detail</th><th>failure rate</th></tr>']
    for name, info in sorted(registry.data.get('engines', {}).items()):
        rate = registry.failure_rate(name)
        body.append(f'<tr><td>{esc(name)}</td><td>{esc(registry.state(name))}</td><td>{esc(info.get("detail"))}</td>'
                    f'<td>{"" if rate is None else f"{rate:.0%}"}</td></tr>')
    body.append('</table><h2>Latency</h2><table><tr><th>span</th><th>n</th><th>p50 ms</th><th>p95 ms</th><th>max ms</th></tr>')
    for name, s in Metrics.summary(metrics_rows).items():
        body.append(f'<tr><td>{esc(name)}</td><td>{s["n"]}</td><td>{s["p50_ms"]}</td><td>{s["p95_ms"]}</td><td>{s["max_ms"]}</td></tr>')
    body.append('</table><h2>Transactions</h2><table><tr><th>time</th><th>request</th><th>principal</th><th>engine</th>'
                '<th>state</th><th>error</th><th>query</th><th>shadow</th></tr>')
    for r in rows:
        sh = ', '.join(f'{s["engine"]}:{"agree" if s["agrees"] else "differ" if s["agrees"] == 0 else s["error"]}'
                       for s in shadows.get(r['request_id'], []))
        body.append(f'<tr class="{esc(r["state"])}"><td>{esc(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_at"])))}</td>'
                    f'<td>{esc(r["request_id"][:12])}</td><td>{esc(r["principal"])}</td><td>{esc(r["engine"])}</td>'
                    f'<td>{esc(r["state"])}</td><td>{esc(r["error"])}</td><td>{esc(r["query"][:120])}</td><td>{esc(sh)}</td></tr>')
    body.append('</table>')
    return '\n'.join(body)
