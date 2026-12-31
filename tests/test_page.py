import base64
import hashlib
import re

from guestbook import page


def test_policy_allows_exactly_the_inline_script_and_style(make_app_without_database):
    response = make_app_without_database().public.get("/")
    policy = response.headers["content-security-policy"]
    for tag, directive in (("script", "script-src"), ("style", "style-src")):
        [block] = re.findall(rf"<{tag}>(.*?)</{tag}>", response.text, re.S)
        digest = base64.b64encode(hashlib.sha256(block.encode()).digest()).decode()
        assert f"{directive} 'sha256-{digest}';" in policy
    assert "default-src 'none'" in policy
    assert "unsafe" not in policy and "http" not in policy


def test_page_loads_nothing_from_elsewhere_and_never_parses_messages_as_html():
    html, _ = page.build()
    assert not re.search(r"""(src|href)=["']?(https?:)?//""", html)
    for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert unsafe not in html
