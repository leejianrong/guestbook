"""The rules for posting and deleting. The UI and the API both go through here.

Plain Python: no web or UI imports, so the UI can be replaced without touching this.
"""

import hmac
import ipaddress
import logging
import re
import threading
import unicodedata
from collections import Counter

from .storage import Message, RateLimited, Storage

log = logging.getLogger("guestbook")

MAX_NAME = 40
MAX_MESSAGE = 500
MAX_CODE = 200
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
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


class Guestbook:
    def __init__(
        self,
        storage: Storage,
        invite_code: str,
        posts_per_minute: int = 5,
        global_posts_per_minute: int = 30,
        window: float = 60,
    ) -> None:
        self.storage = storage
        self._invite_code = invite_code.encode()
        self.posts_per_minute = posts_per_minute
        self.global_posts_per_minute = global_posts_per_minute
        self.window = window
        # Counts for this process only. Prometheus adds the replicas up.
        self.posted = 0
        self.rejected: Counter[str] = Counter()
        self._counts_lock = threading.Lock()

    @property
    def posting_enabled(self) -> bool:
        return bool(self._invite_code)

    def post(
        self,
        name: object,
        message: object,
        invite_code: object,
        client: str,
        request_id: object = None,
    ) -> Message:
        try:
            saved, is_new = self._post(name, message, invite_code, client, request_id)
        except PostError as error:
            with self._counts_lock:
                self.rejected[error.reason] += 1
            log.info("post rejected", extra={"reason": error.reason, "client": client})
            raise
        if is_new:
            with self._counts_lock:
                self.posted += 1
            log.info("message posted", extra={"message_id": saved.id, "client": client})
        return saved

    def _post(
        self, name: object, message: object, invite_code: object, client: str, request_id: object
    ) -> tuple[Message, bool]:
        if not self.posting_enabled:
            raise PostError(403, "disabled", "Signing is closed.")
        clean_name = clean_text(name, "Name", MAX_NAME)
        clean_message = clean_text(message, "Message", MAX_MESSAGE)
        if request_id is not None and not (
            isinstance(request_id, str) and _REQUEST_ID.fullmatch(request_id)
        ):
            raise PostError(422, "invalid", "request_id must be 8 to 64 letters, digits or dashes.")
        try:
            # Counted before the code is checked, so guessing the code is rate limited too.
            self.storage.hit(f"client:{client_key(client)}", self.posts_per_minute, self.window)
            if not isinstance(invite_code, str) or len(invite_code) > MAX_CODE:
                raise PostError(403, "bad_code", "That invite code is not right.")
            given = invite_code.strip().encode("utf-8", "replace")
            if not hmac.compare_digest(given, self._invite_code):
                raise PostError(403, "bad_code", "That invite code is not right.")
            # Only good posts count here, so wrong guesses cannot use up everyone's allowance.
            return self.storage.add(
                clean_name, clean_message, request_id, self.global_posts_per_minute, self.window
            )
        except RateLimited as limited:
            raise PostError(
                429,
                "rate_limited",
                f"Too many posts. Try again in {limited.wait} seconds.",
                limited.wait,
            ) from None

    def delete(self, message_id: int) -> bool:
        deleted = self.storage.delete(message_id)
        if deleted:
            log.info("message deleted", extra={"message_id": message_id})
        return deleted
