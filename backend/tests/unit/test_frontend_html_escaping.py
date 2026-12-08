"""HTML rendered with unsafe_allow_html never carries markup from data."""

from unittest.mock import MagicMock, patch

import pytest

from frontend.components import anomaly_badge, workflow_status
from frontend.utils.formatters import escape_html

PAYLOAD = '<img src=x onerror="alert(document.cookie)">'


def _rendered_html(module, render, *args, **kwargs):
    with patch.object(module.st, "markdown") as markdown, patch.object(module.st, "info"):
        render(*args, **kwargs)
    return [c.args[0] for c in markdown.call_args_list if c.kwargs.get("unsafe_allow_html")]


def test_escape_html_neutralises_markup_and_blank_lines():
    out = escape_html('a "b" <script>\n\n<img onerror=x>\r\rend')
    assert "<" not in out.replace("<br>", "")
    assert "&quot;b&quot;" in out
    assert "\n" not in out
    assert "\r" not in out
    assert out.endswith("<br><br>end")


@pytest.mark.parametrize("text", ["[x](https://evil)", "![](http://p)", "<https://evil>"])
def test_escape_html_neutralises_markdown_links_and_images(text):
    out = escape_html(text)
    for char in "[]()!<>:":
        assert char not in out.replace("&#", "").replace(";", "")
    assert "](" not in out
    assert "http" in out


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("field", ["type", "severity", "message"])
def test_anomaly_badge_escapes_every_field(field, compact):
    anomaly = {"type": "price_spike", "severity": "high", "message": "ok", field: PAYLOAD}
    rendered = "".join(
        _rendered_html(anomaly_badge, anomaly_badge.render_anomaly_badge, anomaly, compact=compact)
    )
    assert "<img" not in rendered.lower()
    if field == "type" or not compact:
        assert "&lt;img" in rendered.lower()


def test_anomaly_badge_handles_non_string_values():
    html = _rendered_html(
        anomaly_badge, anomaly_badge.render_anomaly_badge, {"type": None, "severity": None, "message": 42}
    )
    assert "42" in html[0]


def test_workflow_status_escapes_status():
    html = _rendered_html(
        workflow_status,
        workflow_status.render_workflow_status,
        {"status": PAYLOAD, "document_id": "d1"},
        show_timeline=False,
    )
    assert html and all("<img" not in h.lower() for h in html)
    assert any("&lt;img" in h.lower() for h in html)


def test_missing_status_and_severity_do_not_crash():
    assert _rendered_html(
        workflow_status, workflow_status.render_workflow_status, {"status": None}, show_timeline=False
    )
    with patch.object(anomaly_badge.st, "columns", return_value=[MagicMock()] * 4), patch.object(
        anomaly_badge.st, "metric"
    ):
        anomaly_badge.render_anomaly_summary([{"severity": None}])
