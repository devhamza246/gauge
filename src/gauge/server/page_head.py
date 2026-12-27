"""Title, description and author link in the HTML that Streamlit sends.

Streamlit sends every app the same page, titled "Streamlit", and fills in the rest with JavaScript. Search engines and link
previews often read only that first page. It has no setting for this, so the Dockerfile runs this module once to edit
Streamlit's own ``index.html``: ``python -m gauge.server.page_head``.
"""
from __future__ import annotations

import re
from html import escape
from pathlib import Path

TITLE = "Gauge: regression tests for LLM apps"
DESCRIPTION = ("Gauge runs an AI app against a fixed set of test cases on every code change and records the pass rate, cost and "
               "speed of each run.")
AUTHOR_URL = "https://hamzacodes.dev"

_HEAD = f"""<title>{escape(TITLE)}</title>
    <meta name="description" content="{escape(DESCRIPTION)}" />
    <meta property="og:title" content="{escape(TITLE)}" />
    <meta property="og:description" content="{escape(DESCRIPTION)}" />
    <meta property="og:type" content="website" />"""
_NOSCRIPT = f"""<noscript>
      <h1>{escape(TITLE)}</h1>
      <p>{escape(DESCRIPTION)}</p>
      <p>Built by <a href="{AUTHOR_URL}">Hamza Hameed</a>.</p>"""


def rewrite(page: str) -> str:
    """Streamlit's page with our title, description and link. Fails if Streamlit changed the parts this replaces."""
    if _HEAD in page and _NOSCRIPT in page:
        return page
    for pattern, new in ((r"<title>Streamlit</title>", _HEAD), (r"<noscript>", _NOSCRIPT)):
        page, count = re.subn(pattern, lambda _: new, page)
        if count != 1:
            raise ValueError(f"expected {pattern} once in Streamlit's index.html, found it {count} times")
    return page


def main() -> None:
    import streamlit

    index = Path(streamlit.__file__).parent / "static" / "index.html"
    index.write_text(rewrite(index.read_text(encoding="utf-8")), encoding="utf-8")
    print(f"Wrote the title and description to {index}")


if __name__ == "__main__":
    main()
