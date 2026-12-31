"""The rules for posting and deleting. The UI and the API both go through here.

Plain Python: no web or UI imports, so the UI can be replaced without touching this.
"""

import hmac
import ipaddress
import logging
import math
import time
import unicodedata
from collections import Counter, deque
from collections.abc import Callable

from .storage import Message, Storage

log = logging.getLogger("guestbook")

MAX_NAME = 40
MAX_MESSAGE = 500
MAX_CODE = 200
_BIDI_CONTROLS = {chr(c) for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))}


class PostError(Exception):
    def __init__(self, status: int, reason: str, detail: str, retry_after: int = 0) -> None:
        super().__init__(detail)
        self.status = status
        self.reason = reason
        self.detail = detail
        self.retry_after = retry_after


def clean_text(value: object, label: str, limit: int) -> str:
    """One line of visible text, with runs of whitespace collapsed to one space."""
    if not isinstance(value, str):
        raise PostError(422, "invalid", f"{label} must be text.")
    text = " ".join(unicodedata.normalize("NFC", value).split())
    if any(unicodedata.category(c) in ("Cc", "Cs") or c in _BIDI_CONTROLS for c in text):
        raise PostError(422, "invalid", f"{label} has characters that are not allowed.")
    if not any(unicodedata.category(c)[0] not in "CZM" for c in text):
        raise PostError(422, "invalid", f"{label} is required.")
    if len(text) > limit:
        raise PostError(422, "invalid", f"{label} can be at most {limit} characters.")
    return text


def client_key(address: str) -> str:
    """What a rate limit counts. One IPv6 /64 is one client: a home gets a whole /64."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if ip.version == 6:
        if ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


class RateLimiter:
    """At most ``limit`` hits per ``window`` seconds for each key. In memory, one process."""

    def __init__(
        self,
        limit: int,
        window: float = 60.0,
        max_keys: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def take(self, key: str) -> int:
        """Record a hit. Returns 0 if allowed, else the seconds to wait."""
        now = self.clock()
        if len(self._hits) >= self.max_keys and key not in self._hits:
            self._prune(now)
        hits = self._hits.setdefault(key, deque())
        while hits and now - hits[0] >= self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(1, math.ceil(self.window - (now - hits[0])))
        hits.append(now)
        return 0

    def _prune(self, now: float) -> None:
        for key, hits in list(self._hits.items()):
            if not hits or now - hits[-1] >= self.window:
                del self._hits[key]
        while len(self._hits) >= self.max_keys:  # still full: forget the oldest
            del self._hits[next(iter(self._hits))]


class Guestbook:
    def __init__(
        self,
        storage: Storage,
        invite_code: str,
        posts_per_minute: int = 5,
        global_posts_per_minute: int = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.storage = storage
        self._invite_code = invite_code.encode()
        self._per_client = RateLimiter(posts_per_minute, clock=clock)
        self._overall = RateLimiter(global_posts_per_minute, clock=clock)
        self._listeners: list[Callable[[], None]] = []
        self.posted = 0
        self.rejected: Counter[str] = Counter()

    @property
    def posting_enabled(self) -> bool:
        return bool(self._invite_code)

    def subscribe(self, listener: Callable[[], None]) -> None:
        """Call ``listener()`` after a message is added or deleted."""
        self._listeners.append(listener)

    def recent(self, limit: int = 100) -> list[Message]:
        return self.storage.recent(limit)

    def post(self, name: object, message: object, invite_code: object, client: str) -> Message:
        try:
            saved = self._post(name, message, invite_code, client)
        except PostError as error:
            self.rejected[error.reason] += 1
            log.info("post rejected", extra={"reason": error.reason, "client": client})
            raise
        self.posted += 1
        log.info("message posted", extra={"message_id": saved.id, "client": client})
        self._changed()
        return saved

    def _post(self, name: object, message: object, invite_code: object, client: str) -> Message:
        if not self.posting_enabled:
            raise PostError(403, "disabled", "Posting is switched off.")
        clean_name = clean_text(name, "Name", MAX_NAME)
        clean_message = clean_text(message, "Message", MAX_MESSAGE)
        # Counted before the code is checked, so guessing the code is rate limited too.
        self._take(self._per_client, client_key(client))
        if not isinstance(invite_code, str) or len(invite_code) > MAX_CODE:
            raise PostError(403, "bad_code", "That invite code is not right.")
        given = invite_code.strip().encode("utf-8", "replace")
        if not hmac.compare_digest(given, self._invite_code):
            raise PostError(403, "bad_code", "That invite code is not right.")
        # Only good posts count here, so wrong guesses cannot use up everyone's allowance.
        self._take(self._overall, "all")
        return self.storage.add(clean_name, clean_message)

    @staticmethod
    def _take(limiter: RateLimiter, key: str) -> None:
        wait = limiter.take(key)
        if wait:
            raise PostError(
                429, "rate_limited", f"Too many posts. Try again in {wait} seconds.", wait
            )

    def delete(self, message_id: int) -> bool:
        deleted = self.storage.delete(message_id)
        if deleted:
            log.info("message deleted", extra={"message_id": message_id})
            self._changed()
        return deleted

    def _changed(self) -> None:
        for listener in self._listeners:
            try:
                listener()
            except Exception:  # a broken listener must not turn a saved post into an error
                log.exception("change listener failed")
