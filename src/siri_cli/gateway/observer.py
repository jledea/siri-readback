"""Event-driven accessibility observation (AXObserver) instead of fixed polling.

``Settler`` is the pure decision logic: a surface is settled after at least one
relevant notification followed by a quiet period, or never before the
deadline. ``AXEventSource`` binds it to a live AXObserver on macOS.
"""
from __future__ import annotations

import time

NOTIFICATIONS = ('AXValueChanged', 'AXCreated', 'AXUIElementDestroyed', 'AXLayoutChanged',
                 'AXFocusedUIElementChanged', 'AXTitleChanged')


class Settler:
    def __init__(self, *, quiet_s=0.6, deadline, clock=time.monotonic):
        self.quiet_s = quiet_s
        self.deadline = deadline
        self.clock = clock
        self.events = []
        self.last = None

    def notify(self, name, at=None):
        at = self.clock() if at is None else at
        self.events.append((at, name))
        self.last = at

    def status(self, now=None):
        now = self.clock() if now is None else now
        if now >= self.deadline:
            return 'deadline'
        if self.last is None:
            return 'waiting'
        return 'settled' if now - self.last >= self.quiet_s else 'changing'

    def counts(self):
        out = {}
        for _, name in self.events:
            out[name] = out.get(name, 0) + 1
        return out


class AXEventSource:
    """macOS-only: subscribe to the Siri process and pump the run loop."""

    def __init__(self, pid, settler, notifications=NOTIFICATIONS):
        import ApplicationServices as ax
        from CoreFoundation import CFRunLoopAddSource, CFRunLoopGetCurrent, kCFRunLoopDefaultMode
        self.ax = ax
        self.settler = settler
        app = ax.AXUIElementCreateApplication(pid)

        def callback(observer, element, notification, refcon):
            settler.notify(str(notification))
        self._callback = callback
        err, observer = ax.AXObserverCreate(pid, callback, None)
        if err != 0:
            raise RuntimeError(f'AXObserverCreate failed: {err}')
        self.observer = observer
        for name in notifications:
            ax.AXObserverAddNotification(observer, app, name, None)
        CFRunLoopAddSource(CFRunLoopGetCurrent(), ax.AXObserverGetRunLoopSource(observer), kCFRunLoopDefaultMode)

    def wait(self, slice_s=0.05):
        from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode
        while True:
            state = self.settler.status()
            if state in ('settled', 'deadline'):
                return state
            CFRunLoopRunInMode(kCFRunLoopDefaultMode, slice_s, False)
