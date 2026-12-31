import subprocess
import sys
import threading
import time

import pytest

from guestbook.service import Guestbook, PostError, clean_text
from guestbook.storage import RateLimited, Storage


def test_clean_text():
    assert clean_text("  a \n b ", "Name", 40) == "a b"
    for bad in ("", "\u200b", "x\x00y", "a\u202eb", "n" * 41, 7):
        with pytest.raises(PostError):
            clean_text(bad, "Name", 40)


def test_storage_and_rules_do_not_import_the_web():
    check = (
        "import sys, guestbook.storage, guestbook.service; "
        "assert not {'fastapi', 'starlette'} & set(sys.modules)"
    )
    subprocess.run([sys.executable, "-c", check], check=True)


@pytest.fixture
def replicas(db_url):
    storages = []

    def make(count=2, **limits):
        storages.extend(Storage(db_url) for _ in range(count))
        return [Guestbook(storage, "code", **limits) for storage in storages[-count:]]

    yield make
    for storage in storages:
        storage.close()


def outcome(book, client="192.0.2.1", code="code", **extra):
    try:
        book.post("a", "b", code, client, **extra)
    except PostError as error:
        return error.status
    return 201


def at_once(calls):
    """Run the calls in threads that all start together."""
    start = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def run(i):
        start.wait()
        results[i] = calls[i]()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_one_allowance_per_visitor_across_replicas(replicas):
    a, b = replicas()
    assert [outcome(book) for book in (a, b, a, b, a, b)] == [201] * 5 + [429]
    assert outcome(a, client="192.0.2.2") == 201


def test_guessing_the_code_is_limited_across_replicas(replicas):
    a, b = replicas()
    assert [outcome(book, code="no") for book in (a, b, a, b, a)] == [403] * 5
    assert outcome(b) == 429


def test_the_limit_holds_when_requests_arrive_together(replicas):
    books = replicas()
    for book in books:
        book.storage.recent()  # connect first, so the race is a real one
    results = at_once([lambda i=i: outcome(books[i % 2]) for i in range(16)])
    assert sorted(results) == [201] * 5 + [429] * 11


def test_overall_limit_is_shared_and_not_used_up_by_wrong_codes(replicas):
    a, b = replicas(global_posts_per_minute=2)
    for i in range(10):
        assert outcome(a, client=f"192.0.2.{i}", code="no") == 403
    assert outcome(a, client="198.51.100.1") == 201
    assert outcome(b, client="198.51.100.2") == 201
    assert outcome(a, client="198.51.100.3") == 429


def test_sending_again_posts_once(replicas):
    a, b = replicas()
    first = a.post("a", "b", "code", "192.0.2.1", request_id="abcdefgh1234")
    second = b.post("a", "b", "code", "192.0.2.1", request_id="abcdefgh1234")
    assert first == second
    assert len(a.storage.recent()) == 1
    assert outcome(a, request_id="no spaces allowed") == 422


def test_window_slides(replicas):
    [book] = replicas(1)
    book.storage.hit("k", 1, window=1)
    with pytest.raises(RateLimited) as limited:
        book.storage.hit("k", 1, window=1)
    assert limited.value.wait == 1
    time.sleep(1.05)
    book.storage.hit("k", 1, window=1)


def test_replicas_can_create_the_tables_at_the_same_moment(db_url):
    storages = [Storage(db_url) for _ in range(8)]
    try:
        assert at_once([storage.ready for storage in storages]) == [True] * 8
    finally:
        for storage in storages:
            storage.close()
