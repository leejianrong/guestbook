"""The page: one HTML document with its script and styles inline.

One response holds everything, so a browser can never mix the HTML of one version with the
script of another during a rolling update. The policy allows exactly those two blocks by hash.
"""

import base64
import hashlib
from importlib.resources import files


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'"


def build() -> tuple[str, str]:
    """``(html, content security policy)``."""
    static = files(__package__) / "static"
    html, css, js = (
        (static / name).read_text(encoding="utf-8")
        for name in ("index.html", "style.css", "app.js")
    )
    html = html.replace("/*style*/", css).replace("/*script*/", js)
    policy = (
        f"default-src 'none'; script-src {_hash(js)}; style-src {_hash(css)}; "
        "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    )
    return html, policy
