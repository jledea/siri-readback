"""Lightweight performance instrumentation: named spans per request."""
from __future__ import annotations

import contextlib
import json
import statistics
import time
from pathlib import Path


class Metrics:
    def __init__(self, path=None, *, clock=time.perf_counter):
        self.path = Path(path) if path else None
        self.clock = clock
        self.spans = []

    @contextlib.contextmanager
    def span(self, request_id, name, **tags):
        start = self.clock()
        status = 'ok'
        try:
            yield
        except BaseException as exc:
            status = getattr(exc, 'args', [type(exc).__name__])[0] if getattr(exc, 'args', None) else type(exc).__name__
            raise
        finally:
            row = {'request_id': request_id, 'span': name, 'ms': round((self.clock() - start) * 1000, 3),
                   'status': str(status), **tags}
            self.spans.append(row)
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open('a') as fh:
                    fh.write(json.dumps(row, sort_keys=True) + '\n')

    @staticmethod
    def load(path):
        p = Path(path)
        return [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []

    @staticmethod
    def summary(rows):
        out = {}
        for row in rows:
            out.setdefault(row['span'], []).append(row['ms'])
        return {name: {'n': len(v), 'p50_ms': statistics.median(v),
                       'p95_ms': sorted(v)[max(0, int(round(0.95 * len(v))) - 1)], 'max_ms': max(v)}
                for name, v in sorted(out.items())}
