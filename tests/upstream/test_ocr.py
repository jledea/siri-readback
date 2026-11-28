"""Tests for siri_cli.capture.ocr — OCR result model + fallback wiring.

The real Vision OCR needs a live screen + TCC grant, so we test the pure
pieces (OCRResult model, screen_size fallback, extract_text_from_region
join logic) by mocking the capture/OCR primitives.
"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from siri_cli.capture import ocr


@pytest.fixture
def quartz(monkeypatch):
    api = SimpleNamespace(
        CGDisplayBounds=lambda display: None,
        CGMainDisplayID=lambda: 1,
        CGRectMake=lambda *args: args,
        CGWindowListCreateImage=lambda *args: None,
        kCGWindowListOptionOnScreenOnly=1,
        kCGNullWindowID=0,
        kCGWindowImageDefault=0,
    )
    monkeypatch.setitem(sys.modules, "Quartz", api)
    return api


def test_ocr_result_defaults():
    r = ocr.OCRResult(text="hello")
    assert r.confidence == 0.0
    assert r.bounding_box is None


def test_screen_size_returns_tuple(monkeypatch, quartz):
    class _Frame:
        size = type("S", (), {"width": 1512.0, "height": 982.0})()

    monkeypatch.setattr(quartz, "CGDisplayBounds", lambda *a: _Frame())
    monkeypatch.setattr(quartz, "CGMainDisplayID", lambda: 1)
    assert ocr.screen_size() == (1512, 982)


def test_extract_text_from_region_joins_lines(monkeypatch):
    monkeypatch.setattr(
        ocr,
        "ocr_region",
        lambda *a, **k: [ocr.OCRResult("line one"), ocr.OCRResult("line two")],
    )
    assert ocr.extract_text_from_region(0, 0, 100, 100) == "line one\nline two"


def test_extract_text_from_region_none_on_empty(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_region", lambda *a, **k: [])
    assert ocr.extract_text_from_region(0, 0, 100, 100) is None


def test_capture_region_returns_none_on_error(monkeypatch, quartz):
    capture = Mock(side_effect=RuntimeError("capture failed"))
    monkeypatch.setattr(quartz, "CGWindowListCreateImage", capture)
    assert ocr.capture_region(0, 0, 10, 10) is None
    capture.assert_called_once()


def test_ocr_region_returns_empty_on_capture_failure(monkeypatch):
    monkeypatch.setattr(ocr, "capture_region", lambda *a, **k: None)
    assert ocr.ocr_region(0, 0, 10, 10) == []
