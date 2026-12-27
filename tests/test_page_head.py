"""What search engines and link previews read: the HTML that the server sends, before any JavaScript runs."""
import re
from pathlib import Path

import pytest

streamlit = pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

import gauge.server
from gauge.server import page_head

SHELL = (Path(streamlit.__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
PAGE = Path(gauge.server.__file__).with_name("dashboard.py")


def test_streamlit_page_gets_title_description_and_portfolio_link():
    out = page_head.rewrite(SHELL)
    assert re.findall(r"<title>(.*?)</title>", out) == [page_head.TITLE]
    assert out.count('<meta name="description"') == 1 and page_head.DESCRIPTION in out
    body = out.split("<body>")[1]
    assert '<a href="https://hamzacodes.dev">' in body and page_head.DESCRIPTION in body


def test_parts_that_nginx_and_streamlit_rely_on_are_kept():
    out = page_head.rewrite(SHELL)
    assert out.count("</title>") == 1 and out.count('<div id="root"></div>') == 1
    assert re.findall(r"<script.*?>", out) == re.findall(r"<script.*?>", SHELL)


def test_rewriting_twice_changes_nothing():
    once = page_head.rewrite(SHELL)
    assert page_head.rewrite(once) == once


def test_a_changed_streamlit_page_stops_the_build():
    with pytest.raises(ValueError):
        page_head.rewrite("<html><head></head><body></body></html>")


def test_title_and_description_fit_a_search_result():
    assert "Gauge" in page_head.TITLE and len(page_head.TITLE) <= 60
    assert 70 <= len(page_head.DESCRIPTION) <= 160


def test_page_shows_the_portfolio_link_and_keeps_the_title(tmp_path, monkeypatch):
    streamlit.cache_resource.clear()
    monkeypatch.setenv("GAUGE_DB", f"sqlite:///{tmp_path / 'd.db'}")
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, at.exception
    assert any('href="https://hamzacodes.dev"' in m.value for m in at.markdown)
    # Streamlit replaces the title in the browser, so it must set the same one.
    assert "page_title=page_head.TITLE" in PAGE.read_text(encoding="utf-8")
    streamlit.cache_resource.clear()
