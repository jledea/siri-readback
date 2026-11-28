"""Semantic UI inspection over AX snapshots: roles, identifiers, actions, hierarchy.

Elements are found by what they are and what they can do, never by screen
position. Bounds are only used later, for capture geometry.
"""
from __future__ import annotations

import dataclasses
import re

NEW_CONVERSATION = re.compile(r'^new (conversation|chat)$', re.I)


@dataclasses.dataclass(frozen=True)
class Located:
    label: str
    path: tuple
    node: object


def labels(node, parent_labels=()):
    el = node.element
    ident = el.identifier or ''
    names = ' '.join(x for x in (el.title, el.description) if x).strip()
    out = set()
    if ident == 'chatSessionView':
        out.add('transcript')
    if ident == 'modelResponse':
        out.add('response')
    if ident.startswith('modelResponse-'):
        out.add('response_fragment')
    if ident in ('userPrompt', 'userQuery') or ident.startswith('userPrompt'):
        out.add('prompt')
    if el.role in ('AXTextArea', 'AXTextField') and 'transcript' not in parent_labels:
        out.add('composer')
    if el.role == 'AXButton' and 'AXPress' in el.actions and NEW_CONVERSATION.match(names):
        out.add('new_conversation')
    if el.role == 'AXImage':
        out.add('image')
    if el.url or el.filename or el.document:
        out.add('attachment')
    if el.url and el.role == 'AXLink':
        out.add('link')
    return frozenset(out)


def walk(node, path=(), parent_labels=frozenset()):
    mine = labels(node, parent_labels)
    yield path, node, mine
    inherited = parent_labels | mine
    for i, child in enumerate(node.children):
        yield from walk(child, path + (i,), inherited)


def find(tree, label):
    return [Located(label, path, node) for path, node, ls in walk(tree) if label in ls]


def find_one(tree, label):
    hits = find(tree, label)
    if len(hits) != 1:
        raise LookupError(f'{label}: expected 1, found {len(hits)}')
    return hits[0]


def inventory(tree):
    """Label -> count, a compact semantic fingerprint of the surface."""
    counts = {}
    for _, _, ls in walk(tree):
        for label in ls:
            counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items()))


def _key(path, node):
    el = node.element
    return (el.role, el.identifier, path)


def diff(before, after):
    """Semantic change set between two snapshots, keyed by role+identifier+path."""
    a = {_key(p, n): n for p, n, _ in walk(before)}
    b = {_key(p, n): n for p, n, _ in walk(after)}
    added = sorted((k for k in b if k not in a), key=str)
    removed = sorted((k for k in a if k not in b), key=str)
    changed = sorted((k for k in a if k in b and _text(a[k]) != _text(b[k])), key=str)
    return {'added': added, 'removed': removed, 'changed': changed}


def _text(node):
    el = node.element
    return (el.value, el.title, el.description, el.url, el.filename, el.document)
