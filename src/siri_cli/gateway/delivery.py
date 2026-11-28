"""Delivery: render one verified GatewayResponse for a channel.

Channels get only what they can carry; nothing is invented. iMessage gets text
plus file attachments, ``card`` is a structured rich card for agents/consoles,
``voice`` is a ``say`` command for local speech, ``json`` is the full record.
"""
from __future__ import annotations

import json


def card(response):
    out = {'title': None, 'body': [], 'links': [], 'attachments': [], 'data': [],
           'engine': response.provenance.engine, 'completion': response.completion}
    for part in response.parts:
        if part.kind == 'text':
            out['body'].append(part.text)
        elif part.kind == 'link':
            out['links'].append({'url': part.url, 'text': part.text or part.url})
        elif part.kind in ('image', 'document', 'voice'):
            out['attachments'].append({'path': part.path, 'mime': part.mime, 'sha256': part.sha256})
        else:
            out['data'].append({'kind': part.kind, 'data': part.data})
    if out['body']:
        first = out['body'][0].strip().splitlines()[0]
        out['title'] = first if len(first) <= 80 else first[:77] + '...'
    return out


def imessage(response):
    texts = [p.text for p in response.parts if p.kind == 'text']
    texts += [p.url for p in response.parts if p.kind == 'link']
    files = [p.path for p in response.parts if p.kind in ('image', 'document')]
    return {'text': '\n'.join(texts) if texts else None, 'files': files}


def voice(response, out_path=None):
    text = response.text
    if not text:
        raise ValueError('nothing to speak')
    cmd = ['say']
    if out_path:
        cmd += ['-o', str(out_path)]
    return cmd + ['--', text]


def render(response, channel):
    if channel == 'imessage':
        return imessage(response)
    if channel == 'card':
        return card(response)
    if channel == 'voice':
        return voice(response)
    if channel == 'json':
        return json.loads(response.to_json())
    if channel == 'text':
        return response.text
    raise ValueError(f'unknown channel {channel!r}')
