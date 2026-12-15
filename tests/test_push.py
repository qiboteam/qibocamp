"""Reports sent from server to server, with a ticket the destination hands."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from test_bundle import SESSION, make_session

from qibocamp import auth
from qibocamp.models import UserRole
from qibocamp.reports import push, scanner
from qibocamp.web import api


@pytest.fixture
def root(tmp_path, monkeypatch):
    """One server, source and destination at once: the session is under
    `sessions/`, and what is sent lands at the top."""
    monkeypatch.delenv("QIBOCAMP_AUTH_ENABLED", raising=False)
    reports = tmp_path / "reports"
    make_session(reports)
    api.set_report_root(reports, is_original=True)
    scanner.invalidate_report_cache()
    yield reports
    auth.set_auth_enabled(None)


@pytest.fixture
def client(root, monkeypatch):
    client = TestClient(api.app)
    real = push.push_report
    # The destination, reached through the test client rather than the network.
    monkeypatch.setattr(api, "push_report", lambda *args, **kwargs: real(*args, **kwargs, transport=client._transport))
    return client


def signed_in(name, role, monkeypatch):
    monkeypatch.setenv("QIBOCAMP_AUTH_ENABLED", "1")
    auth.set_auth_enabled(True)
    user = auth.create_user(name, "password123", role)
    return {"Authorization": f"Bearer {auth.create_access_token(user)}"}


def test_a_ticket_opens_one_upload_and_nothing_else(root, monkeypatch):
    client = TestClient(api.app)
    alice = signed_in("alice", UserRole.ADMIN.value, monkeypatch)
    bob = auth.create_access_token(auth.create_user("bob", "password123", UserRole.VIEWER.value))
    assert client.post("/api/uploads/tickets").status_code == 401
    assert client.post("/api/uploads/tickets", headers={"Authorization": f"Bearer {bob}"}).status_code == 403
    answer = client.post("/api/uploads/tickets", headers=alice)
    assert answer.status_code == 200 and answer.json()["expires_in"] == 300
    ticket = answer.json()["ticket"]
    # No access token: it signs nobody in.
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {ticket}"}).status_code == 401
    archive = client.get(f"/api/reports/sessions/{SESSION}/download/full", headers=alice, params={"protocols": "twpa_snr-0"}).content
    sent = client.post("/api/uploads", content=archive, headers={"X-Upload-Ticket": ticket})
    assert sent.status_code == 200 and (root / SESSION / "data" / "twpa_snr-0").is_dir()
    # Spent, and an access token is no ticket.
    again = client.post("/api/uploads", content=archive, headers={"X-Upload-Ticket": ticket})
    assert again.status_code == 401 and "not valid" in again.json()["detail"]
    token = alice["Authorization"].split()[1]
    assert client.post("/api/uploads", content=archive, headers={"X-Upload-Ticket": token}).status_code == 401


def test_an_expired_ticket_or_one_of_a_user_gone_is_refused(root, monkeypatch):
    client = TestClient(api.app)
    alice = signed_in("alice", UserRole.ADMIN.value, monkeypatch)
    monkeypatch.setattr(auth, "TICKET_TTL", timedelta(seconds=-10))
    expired = client.post("/api/uploads/tickets", headers=alice).json()["ticket"]
    assert client.post("/api/uploads", content=b"x", headers={"X-Upload-Ticket": expired}).status_code == 401
    monkeypatch.setattr(auth, "TICKET_TTL", timedelta(minutes=5))
    ticket = client.post("/api/uploads/tickets", headers=alice).json()["ticket"]
    auth.create_user("ada", "password123", UserRole.ADMIN.value)  # not the last administrator
    auth.delete_user(auth.get_user_by_username("alice")["id"])
    assert client.post("/api/uploads", content=b"x", headers={"X-Upload-Ticket": ticket}).status_code == 401


def test_a_report_goes_from_server_to_server_cut_and_lean(client, root):
    ticket = client.post("/api/uploads/tickets").json()["ticket"]
    answer = client.post(
        f"/api/reports/sessions/{SESSION}/send",
        json={"url": "http://testserver", "ticket": ticket, "protocols": ["twpa_snr-0"], "lean": True},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"id": SESSION, "name": SESSION}
    landed = root / SESSION
    assert [p.name for p in (landed / "data").iterdir()] == ["twpa_snr-0"]
    assert not list(landed.rglob("report-*.html")) and (landed / "data/twpa_snr-0/report-0-0.json").is_file()
    # The destination refusing — the ticket spent — is told with its status.
    refused = client.post(f"/api/reports/sessions/{SESSION}/send", json={"url": "http://testserver", "ticket": ticket})
    assert refused.status_code == 502
    assert refused.json()["detail"]["status"] == 401


def test_a_destination_unreachable_or_not_plain_http_is_told_apart(client):
    ticket = client.post("/api/uploads/tickets").json()["ticket"]
    for url in ("file:///etc/passwd", "ftp://example.org", "http://user:pw@example.org", "http://example.org/?x=1"):
        assert client.post(f"/api/reports/sessions/{SESSION}/send", json={"url": url, "ticket": ticket}).status_code == 400, url
    assert client.post(f"/api/reports/sessions/{SESSION}/send", json={"url": "http://testserver", "ticket": ticket, "protocols": ["nope-0"]}).status_code == 400


def test_an_unreachable_destination_is_a_504_for_the_dashboard_to_relay(root):
    client = TestClient(api.app)
    ticket = client.post("/api/uploads/tickets").json()["ticket"]
    answer = client.post(f"/api/reports/sessions/{SESSION}/send", json={"url": "http://127.0.0.1:9", "ticket": ticket})
    assert answer.status_code == 504


def test_only_an_editor_sends_from_a_server(client, monkeypatch):
    viewer = signed_in("vera", UserRole.VIEWER.value, monkeypatch)
    answer = client.post(f"/api/reports/sessions/{SESSION}/send", headers=viewer, json={"url": "http://testserver", "ticket": "t"})
    assert answer.status_code == 403
