"""The web page, built with indah. This is the only module that knows about indah.

To replace it (for example with plain HTML and JavaScript on ``/api/messages``), provide the same
three things: ``app`` (an ASGI app mounted at ``/``), ``draining`` and ``await drain()``.
"""

from datetime import datetime

import indah

from . import __version__
from .clientip import current_client
from .config import Settings
from .service import MAX_MESSAGE, MAX_NAME, Guestbook, PostError

# indah shows its own name in the header unless it is given a logo.
_LOGO = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="#b02a6b">'
    b'<path d="M5 3h12a2 2 0 0 1 2 2v16H7a2 2 0 0 1-2-2zm3 4v2h8V7z"/></svg>'
)

_ENTRY = {
    "tag": "div",
    "children": [
        {
            "tag": "p",
            "children": [
                {"tag": "strong", "text": "name"},
                {"tag": "span", "literal": " · "},
                {"tag": "small", "text": "when"},
            ],
        },
        {"tag": "p", "text": "message"},
    ],
}


class UI:
    def __init__(self, book: Guestbook, settings: Settings) -> None:
        self.book = book
        self.settings = settings
        self.topic: indah.Topic[list[dict[str, str]]] = indah.Topic("messages")
        book.subscribe(lambda: self.topic.publish(self._rows()))
        self.app = indah.create_app(
            session_factory=self._session,
            title="Guestbook",
            title_suffix="",
            logo=_LOGO,
            proxy_flush=False,
            csp="strict",
            drain_seconds=settings.drain_seconds,
            limits=indah.Limits(
                rate={
                    # Roomy: a refused event silently loses what was typed. Posting has
                    # its own, much lower limit.
                    "/api/event": indah.Rate(per_second=20, burst=200),
                    "/api/stream": indah.Rate(per_second=2, burst=30),
                },
                max_streams_per_ip=settings.streams_per_client,
                max_event_bytes=16_000,
                max_upload_mb=0.001,  # there is no upload control
                max_sessions=500,
                session_idle_seconds=30 * 60,
            ),
            # Passed explicitly so no INDAH_* variable can switch these on. The parent app has
            # already worked out the client address, so indah must not read forwarded headers.
            trusted_proxies=[],
            warn_untrusted_forwarding=False,
            doctor=None,
            metrics=None,
            state_store="memory",
        )

    @property
    def draining(self) -> bool:
        return self.app.state.drain.draining

    async def drain(self) -> None:
        # A mounted app does not run its own lifespan, so the parent calls this on SIGTERM.
        await self.app.state.drain.run()

    def _rows(self) -> list[dict[str, str]]:
        return [
            {
                "name": m.name,
                "message": m.message,
                "when": datetime.fromisoformat(m.created_at).strftime("%d %b %Y, %H:%M UTC"),
            }
            for m in self.book.recent()
        ]

    def _session(self, ctx: indah.Context) -> indah.Session:
        rows = ctx.latest(self.topic, initial=self._rows())
        name = indah.Signal("")
        message = indah.Signal("")
        code = indah.Signal("")
        status = indah.Signal("")

        def submit() -> None:
            try:
                self.book.post(name.value, message.value, code.value, current_client.get())
            except PostError as error:
                status.set(error.detail)
                return
            message.set("")
            status.set("Thank you. Your message is posted.")

        if self.book.posting_enabled:
            form = [
                indah.TextInput(name, label=f"Your name (up to {MAX_NAME} characters)"),
                # TextArea waits for a pause in typing; TextInput sends a request per key.
                indah.TextArea(message, label=f"Message (up to {MAX_MESSAGE} characters)", rows=3),
                indah.TextInput(code, label="Invite code", password=True, on_submit=submit),
                indah.Button("Post message", submit),
                indah.Text(status),
            ]
        else:
            form = [indah.Text("Posting is switched off.")]

        footer = (
            f"Version {__version__} · pod {self.settings.pod_name} · node {self.settings.node_name}"
        )
        return indah.Session(
            indah.Column(
                children=[
                    indah.Card(title="Sign the guestbook", children=form),
                    indah.Card(
                        title="Messages",
                        children=[indah.List(rows, item=_ENTRY, empty="No messages yet.")],
                    ),
                    indah.Text(footer, variant="caption"),
                ]
            )
        )
