import subprocess
import sys

import pytest

from guestbook.service import Guestbook, PostError, RateLimiter
from guestbook.storage import Storage


def test_window_slides():
    now = [0.0]
    limiter = RateLimiter(2, window=60, clock=lambda: now[0])
    assert [limiter.take("a"), limiter.take("a")] == [0, 0]
    assert limiter.take("a") == 60
    assert limiter.take("b") == 0
    now[0] = 60.0
    assert limiter.take("a") == 0


def test_limiter_memory_is_bounded():
    limiter = RateLimiter(2, max_keys=100)
    for i in range(1000):
        limiter.take(str(i))
    assert len(limiter._hits) <= 100


def test_overall_limit_is_not_used_up_by_wrong_codes():
    book = Guestbook(Storage(":memory:"), "code", global_posts_per_minute=2)
    for i in range(10):
        with pytest.raises(PostError):
            book.post("a", "b", "wrong", f"192.0.2.{i}")
    book.post("a", "b", "code", "198.51.100.1")
    book.post("a", "b", "code", "198.51.100.2")
    with pytest.raises(PostError) as refused:
        book.post("a", "b", "code", "198.51.100.3")
    assert refused.value.status == 429


def test_messages_survive_a_restart(tmp_path):
    path = str(tmp_path / "g.db")
    first = Storage(path)
    first.add("Ada", "Hello")
    first.close()
    assert [m.name for m in Storage(path).recent()] == ["Ada"]


def test_storage_and_rules_do_not_import_the_ui():
    check = (
        "import sys, guestbook.storage, guestbook.service; "
        "assert not {'indah', 'fastapi', 'starlette'} & set(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", check], check=True)
