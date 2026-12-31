import json

import psycopg
from conftest import ADMIN, CODE

from guestbook.config import parse_networks


def test_post_and_list_newest_first(app):
    assert app.post(message="first").status_code == 201
    assert app.post(message="second").status_code == 201
    listed = app.public.get("/api/messages").json()
    assert [m["message"] for m in listed["messages"]] == ["second", "first"]


def test_wrong_or_missing_code_is_refused(make_app):
    app = make_app(posts_per_minute=100)
    for code in ("wrong", "", None, 1234, "x" * 5000, CODE[:-1], CODE + "x"):
        assert app.post(code=code).status_code == 403, code
    assert app.count() == 0


def test_posting_is_disabled_without_a_code(make_app):
    app = make_app(invite_code="")
    for code in ("", None, "anything"):
        response = app.post(code=code)
        assert (response.status_code, response.json()["error"]) == (403, "disabled")
    assert app.public.get("/api/messages").json()["posting_enabled"] is False
    assert app.count() == 0


def test_length_limits_and_bad_input(app):
    assert app.post(name="n" * 40, message="m" * 500).status_code == 201
    bad = [
        {"name": "n" * 41},
        {"message": "m" * 501},
        {"name": ""},
        {"name": "   "},
        {"name": "\u200b\u200b"},
        {"message": "nul\x00byte"},
        {"message": "right\u202eleft"},
        {"name": 7},
        {"message": None},
    ]
    for fields in bad:
        assert app.post(**fields).status_code == 422, fields
    assert app.count() == 1


def test_whitespace_is_collapsed(app):
    saved = app.post(name="  Ada \n Lovelace ", message="a\r\n\r\nb").json()
    assert (saved["name"], saved["message"]) == ("Ada Lovelace", "a b")


def test_request_body_rules(app):
    url = "/api/messages"
    form = {"name": "a", "message": "b", "invite_code": CODE}
    assert app.public.post(url, data=form).status_code == 415
    as_json = {"content-type": "application/json"}
    assert app.public.post(url, content=b"[1]", headers=as_json).status_code == 400
    assert app.public.post(url, content=b"{", headers=as_json).status_code == 400
    assert app.public.post(url, content=b"[" * 8000, headers=as_json).status_code == 400
    assert app.public.post(url, content=b" " * 9000, headers=as_json).status_code == 413


def test_rate_limit(app):
    codes = [app.post().status_code for _ in range(6)]
    assert codes == [201] * 5 + [429]
    assert int(app.post().headers["retry-after"]) > 0


def test_guessing_the_code_is_rate_limited(app):
    codes = [app.post(code="guess").status_code for _ in range(5)]
    assert codes == [403] * 5
    assert app.post(code=CODE).status_code == 429


def test_forwarded_headers_are_ignored_by_default(app):
    codes = [
        app.post(
            headers={"X-Forwarded-For": f"198.51.100.{i}", "CF-Connecting-IP": f"192.0.2.{i}"}
        ).status_code
        for i in range(6)
    ]
    assert codes[-1] == 429


def test_trusted_proxy_names_the_client(make_app):
    app = make_app(peer="10.42.0.5", trusted_proxies=parse_networks("10.42.0.0/16"))
    for i in range(6):
        assert app.post(headers={"X-Forwarded-For": f"198.51.100.{i}"}).status_code == 201
    # A visitor cannot pick an address: only the rightmost untrusted hop counts.
    spoofed = [
        app.post(headers={"X-Forwarded-For": f"192.0.2.{i}, 203.0.113.50"}).status_code
        for i in range(6)
    ]
    assert spoofed[-1] == 429


def test_single_address_header(make_app):
    app = make_app(
        peer="10.42.0.5",
        trusted_proxies=parse_networks("10.42.0.0/16"),
        client_ip_header="cf-connecting-ip",
    )
    for i in range(6):
        assert app.post(headers={"CF-Connecting-IP": f"198.51.100.{i}"}).status_code == 201


def test_public_app_has_no_metrics_or_admin(app):
    app.post()
    assert app.public.get("/metrics").status_code == 404
    bearer = {"Authorization": f"Bearer {ADMIN}"}
    for path in ("/admin/messages/1", "/api/messages/1"):
        assert app.public.delete(path, headers=bearer).status_code in (404, 405)
    assert app.count() == 1


def test_admin_delete(app):
    message_id = app.post().json()["id"]
    url = f"/admin/messages/{message_id}"
    assert app.internal.delete(url).status_code == 401
    assert app.internal.delete(url, headers={"Authorization": "Bearer no"}).status_code == 401
    assert app.count() == 1
    bearer = {"Authorization": f"Bearer {ADMIN}"}
    assert app.internal.delete(url, headers=bearer).status_code == 204
    assert app.internal.delete(url, headers=bearer).status_code == 404
    assert app.count() == 0


def test_admin_is_disabled_without_a_secret(make_app):
    app = make_app(admin_secret="")
    app.post()
    for header in ("Bearer ", "Bearer", ""):
        response = app.internal.delete("/admin/messages/1", headers={"Authorization": header})
        assert response.status_code == 404
    assert app.count() == 1


def test_metrics(app):
    app.post()
    app.post(code="wrong")
    app.public.get("/no-such-page-1234")
    text = app.internal.get("/metrics").text
    assert "guestbook_messages 1.0" in text
    assert "guestbook_messages_posted_total 1.0" in text
    assert 'guestbook_posts_rejected_total{reason="bad_code"} 1.0' in text
    assert 'path="/api/messages",status="201"' in text
    assert "no-such-page" not in text


def test_without_a_database_the_app_is_alive_but_not_ready(make_app_without_database):
    app = make_app_without_database()
    assert app.public.get("/health").status_code == 200
    assert app.public.get("/ready").status_code == 503
    assert app.public.get("/").status_code == 200
    for response in (app.post(), app.public.get("/api/messages")):
        assert (response.status_code, response.json()["error"]) == (503, "unavailable")
        assert response.headers["retry-after"]
    metrics = app.internal.get("/metrics")
    assert metrics.status_code == 200
    assert "guestbook_messages " not in metrics.text


def test_recovers_after_its_connections_are_killed(app, db_url):
    assert app.post().status_code == 201
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        )
    assert app.post().status_code == 201
    assert app.public.get("/ready").status_code == 200


def test_unchanged_list_is_a_304_and_names_the_replica(make_app):
    app = make_app(pod_name="pod-a", node_name="node-1")
    first = app.public.get("/api/messages")
    etag = first.headers["etag"]
    for tag in (etag, "W/" + etag):
        same = app.public.get("/api/messages", headers={"If-None-Match": tag})
        assert same.status_code == 304
        assert same.headers["x-guestbook-pod"] == "pod-a"
        assert same.headers["x-guestbook-node"] == "node-1"
    message_id = app.post().json()["id"]
    changed = app.public.get("/api/messages", headers={"If-None-Match": etag})
    assert changed.status_code == 200
    app.internal.delete(
        f"/admin/messages/{message_id}", headers={"Authorization": f"Bearer {ADMIN}"}
    )
    after = app.public.get("/api/messages", headers={"If-None-Match": changed.headers["etag"]})
    assert after.status_code == 200 and after.json()["messages"] == []


def test_admin_guessing_is_limited_across_replicas(make_app):
    replicas = [make_app(), make_app()]
    codes = [replicas[i % 2].internal.delete("/admin/messages/1").status_code for i in range(11)]
    assert codes == [401] * 10 + [429]


def test_secrets_are_never_logged(app, json_log):
    app.post()
    app.post(code=CODE + "-typo")
    app.post(name="x" * 100)
    app.public.get(f"/?invite_code={CODE}")
    app.internal.delete("/admin/messages/1", headers={"Authorization": f"Bearer {ADMIN}x"})
    app.internal.delete("/admin/messages/1", headers={"Authorization": f"Bearer {ADMIN}"})
    assert CODE not in repr(app.settings) and ADMIN not in repr(app.settings)
    lines = json_log.text.strip().splitlines()
    assert any(json.loads(line)["message"] == "message posted" for line in lines)
    # httpx is the test's own client, which logs the URL it was asked to fetch.
    ours = [line for line in lines if not json.loads(line)["logger"].startswith("httpx")]
    assert CODE not in "\n".join(ours)
    assert ADMIN not in "\n".join(ours)
