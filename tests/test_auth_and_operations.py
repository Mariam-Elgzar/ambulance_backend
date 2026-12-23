import io
from app import auth, models


def _make_png_bytes() -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )


def test_signup_login_normalization_refresh_and_malformed_token(client):
    r_weak = client.post(
        "/auth/signup",
        json={"full_name": "Ali Ahmed", "email": "Ali@Test.com", "password": "123456!"},
    )
    assert r_weak.status_code == 422

    r_ok = client.post(
        "/auth/signup",
        json={"full_name": "Ali Ahmed", "email": "Ali@Test.com", "password": "Password1"},
    )
    assert r_ok.status_code == 201
    assert r_ok.json()["email"] == "ali@test.com"

    r_dup = client.post(
        "/auth/signup",
        json={"full_name": "Ali Clone", "email": "ali@test.com", "password": "Password1"},
    )
    assert r_dup.status_code == 400

    r_login = client.post(
        "/auth/login",
        data={"username": "ALI@test.com", "password": "Password1"},
    )
    assert r_login.status_code == 200
    tokens = r_login.json()
    assert "access_token" in tokens
    assert "refresh_token" in tokens

    r_ref = client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r_ref.status_code == 200
    assert "access_token" in r_ref.json()

    bad_jwt = auth.create_access_token({"sub": "not-an-integer"})
    r_me = client.get("/auth/me", headers={"Authorization": f"Bearer {bad_jwt}"})
    assert r_me.status_code == 401


def test_reports_endpoints_removed_and_operational_history_preserved(client, db, user_token, admin_token):
    # Reports routes intentionally removed
    assert client.get("/reports/summary", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 404
    assert client.get("/reports/download/pdf", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 404
    assert client.get("/reports/download/excel", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 404

    # Regular user blocked from admin system logs
    assert client.get("/traffic/system-logs", headers={"Authorization": f"Bearer {user_token}"}).status_code == 403
    assert client.get("/traffic/system-logs", headers={"Authorization": f"Bearer {admin_token}"}).status_code == 200

    # Operational endpoints available for future dashboard
    assert client.get("/traffic/passages").status_code == 200
    assert client.get("/traffic/operations").status_code == 200
    assert client.get("/traffic/signal-logs").status_code == 200
    assert client.get("/traffic/pedestrians").status_code == 200
    assert client.get("/traffic/events").status_code == 200

    # Upload validation on /events/
    r_bad_file = client.post(
        "/events/",
        headers={"Authorization": f"Bearer {user_token}"},
        data={"location_name": "Gate 1"},
        files={"image": ("evil.png", io.BytesIO(b"not a real png"), "image/png")},
    )
    assert r_bad_file.status_code == 400

    r_good_file = client.post(
        "/events/",
        headers={"Authorization": f"Bearer {user_token}"},
        data={"location_name": "Gate 1", "latitude": "30.0", "longitude": "31.2", "confidence": "0.9"},
        files={"image": ("valid.png", io.BytesIO(_make_png_bytes()), "image/png")},
    )
    assert r_good_file.status_code == 201
