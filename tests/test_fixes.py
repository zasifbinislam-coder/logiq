"""Regression tests for the code-audit fixes (clip counters, mode changes, upload, share tokens)."""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from logiq.extract import _count_transitions, _counter_events


# ---- clip counters are cumulative: count increments, not samples ---------

def test_clip_counter_uses_increments_not_sum_of_samples():
    # counter climbs 0 -> 10 over many samples; true events = 10, not 55
    assert _counter_events({"Clip0": [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]}) == 10


def test_clip_counter_flat_means_no_events():
    assert _counter_events({"Clip0": [500, 500, 500, 500]}) == 0


def test_clip_counter_handles_reset_and_multiple_counters():
    # 0->4, reset to 2 (adds 2), 2->3 ; second counter 0->5
    assert _counter_events({"a": [0, 4, 2, 3], "b": [0, 5]}) == (4 + 2 + 1) + 5


def test_clip_counter_empty():
    assert _counter_events({}) == 0
    assert _counter_events({"a": []}) == 0


def test_mode_changes_counts_only_transitions():
    assert _count_transitions([]) == 0
    assert _count_transitions([5, 5, 5, 5]) == 0          # many HEARTBEATs, no change
    assert _count_transitions([5, 5, 6, 6, 5]) == 2
    assert _count_transitions([0, 3]) == 1


# ---- upload endpoint ------------------------------------------------------

def _new_user_client(app):
    c = TestClient(app)
    c.__enter__()
    email = f"{uuid.uuid4().hex[:10]}@example.com"
    r = c.post("/api/auth/signup", json={"email": email, "password": "pw-12345"})
    assert r.status_code == 200, r.text
    return c


def test_upload_requires_login(app):
    with TestClient(app) as anon:
        r = anon.post("/api/upload", files={"file": ("a.bin", b"x", "application/octet-stream")})
        assert r.status_code == 401


def test_upload_size_cap_and_cleanup(app, monkeypatch):
    import logiq.api as api
    monkeypatch.setattr(api, "MAX_UPLOAD_MB", 0.001)   # ~1 KB
    c = _new_user_client(app)
    before = set(api.UPLOADS_DIR.iterdir())
    r = c.post("/api/upload", files={"file": ("big.bin", b"\0" * 5000, "application/octet-stream")})
    assert r.status_code == 413
    assert set(api.UPLOADS_DIR.iterdir()) == before     # nothing left on disk


def test_upload_unparseable_file_is_removed(app):
    import logiq.api as api
    c = _new_user_client(app)
    before = set(api.UPLOADS_DIR.iterdir())
    r = c.post("/api/upload", files={"file": ("junk.bin", b"not a flight log", "application/octet-stream")})
    assert r.status_code in (400, 500)
    assert set(api.UPLOADS_DIR.iterdir()) == before


# ---- share tokens ---------------------------------------------------------

def test_share_scope_is_restricted(app):
    c = _new_user_client(app)
    assert c.post("/api/share/create", json={"scope": "fleet"}).status_code == 200
    r = c.post("/api/share/create", json={"scope": "flight", "target_id": "someone-elses-flight"})
    assert r.status_code == 400


def test_only_owner_can_revoke_share(app):
    owner = _new_user_client(app)
    other = _new_user_client(app)
    tok = owner.post("/api/share/create", json={"scope": "fleet"}).json()["token"]

    assert other.post(f"/api/share/revoke/{tok}").status_code == 404
    with TestClient(app) as anon:
        assert anon.get(f"/p/{tok}").status_code == 200   # still valid after the stranger's attempt

    assert owner.post(f"/api/share/revoke/{tok}").status_code == 200
    with TestClient(app) as anon:
        assert anon.get(f"/p/{tok}").status_code == 404


def test_public_page_escapes_name(app):
    c = TestClient(app)
    c.__enter__()
    email = f"{uuid.uuid4().hex[:10]}@example.com"
    c.post("/api/auth/signup", json={"email": email, "password": "pw-12345", "display_name": "<script>alert(1)</script>"})
    tok = c.post("/api/share/create", json={"scope": "fleet"}).json()["token"]
    html = TestClient(app).get(f"/p/{tok}").text
    assert "<script>alert(1)</script>" not in html
