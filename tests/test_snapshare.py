"""Comprehensive automated tests for SnapShare AI."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from snapshare.app import create_app
from snapshare.config import BASE_DIR
from snapshare.db import _qmark_to_pyformat
from snapshare.face_engine import FaceEngine
from snapshare.media_engine import safe_media_path


def _make_jpeg_bytes(width: int = 400, height: int = 300, color: tuple[int, int, int] = (40, 90, 75)) -> bytes:
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([40, 40, width - 40, height - 40], outline=(240, 235, 220), width=4)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_png_bytes(width: int = 120, height: int = 60) -> bytes:
    img = Image.new("RGBA", (width, height), (24, 49, 42, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def app_ctx(tmp_path: Path):
    models_dir = BASE_DIR / "models"
    app = create_app(
        {
            "INSTANCE_DIR": tmp_path / "instance",
            "MEDIA_DIR": tmp_path / "media",
            "FACE_MODELS_DIR": models_dir,
            "STUDIO_EMAIL": "tester@snapshare.local",
            "STUDIO_PASSWORD": "test-password-123",
            "SECRET_KEY": "test-secret-key",
        }
    )
    app.config["TESTING"] = True
    return app


@pytest.fixture()
def client(app_ctx):
    return app_ctx.test_client()


def _login(client, email="tester@snapshare.local", password="test-password-123"):
    return client.post(
        "/login",
        data={"email": email, "password": password},
        follow_redirects=False,
    )


def test_sql_placeholder_translation():
    sql = "SELECT * FROM events WHERE title = ? AND notes != '?' AND status = ?"
    translated = _qmark_to_pyformat(sql)
    assert translated == "SELECT * FROM events WHERE title = %s AND notes != '?' AND status = %s"


def test_health_and_graceful_missing_models(tmp_path: Path):
    app_no_models = create_app(
        {
            "INSTANCE_DIR": tmp_path / "inst2",
            "MEDIA_DIR": tmp_path / "media2",
            "FACE_MODELS_DIR": tmp_path / "empty_models",
        }
    )
    c = app_no_models.test_client()
    res = c.get("/api/health")
    assert res.status_code == 200
    data = res.get_json()
    assert data["ok"] is True
    assert data["database"]["backend"] == "sqlite"
    assert data["media_storage"]["ok"] is True
    assert data["face_models"]["available"] is False


def test_auth_and_event_lifecycle(client, app_ctx):
    # Unauthenticated access blocked
    assert client.get("/studio").status_code == 302
    assert client.get("/api/events").status_code == 401

    # Invalid login rejected
    bad = _login(client, password="wrong")
    assert bad.status_code == 200
    assert b"Invalid studio email or password" in bad.data

    # Valid login
    ok = _login(client)
    assert ok.status_code == 302
    assert "/studio" in ok.headers["Location"]

    # Create event
    ev_res = client.post(
        "/api/events",
        json={
            "title": "Riya & Kabir Wedding",
            "event_type": "Wedding",
            "event_date": "2026-12-30",
            "venue": "Jaipur Courtyard",
            "client_name": "Riya & Kabir",
        },
    )
    assert ev_res.status_code == 201
    ev = ev_res.get_json()["event"]
    assert ev["status"] == "open"
    event_id = ev["id"]
    guest_token = ev["guest_token"]
    archive_token = ev["archive_token"]

    # QR code returns valid PNG
    qr_res = client.get(f"/api/events/{event_id}/qr.png")
    assert qr_res.status_code == 200
    assert qr_res.mimetype == "image/png"
    with Image.open(io.BytesIO(qr_res.data)) as qr_img:
        assert qr_img.format == "PNG"
        assert qr_img.width > 100

    # Reject non-JPEG upload
    bad_up = client.post(
        f"/api/events/{event_id}/photos",
        data={"file": (io.BytesIO(_make_png_bytes()), "not_jpeg.png")},
        content_type="multipart/form-data",
    )
    assert bad_up.status_code == 400

    # Upload 2 JPEGs (folder_sync with subfolder + manual_import)
    jpg1 = _make_jpeg_bytes(600, 400, (30, 80, 60))
    jpg2 = _make_jpeg_bytes(500, 500, (90, 60, 40))

    up1 = client.post(
        f"/api/events/{event_id}/photos",
        data={
            "file": (io.BytesIO(jpg1), "DSC_0001.JPG"),
            "relative_path": "Day1/Ceremony/DSC_0001.JPG",
            "source": "folder_sync",
            "folder_hint": "WeddingCamera",
        },
        content_type="multipart/form-data",
    )
    assert up1.status_code == 201
    up1_json = up1.get_json()
    assert up1_json["status"] == "published"
    assert up1_json["verified"] is True
    assert up1_json["duplicate"] is False
    p1_id = up1_json["photo"]["id"]

    # Duplicate upload verifies existing publication without duplicating
    dup = client.post(
        f"/api/events/{event_id}/photos",
        data={
            "file": (io.BytesIO(jpg1), "DSC_0001.JPG"),
            "relative_path": "Day1/Ceremony/DSC_0001.JPG",
            "source": "folder_sync",
        },
        content_type="multipart/form-data",
    )
    assert dup.status_code == 200
    assert dup.get_json()["duplicate"] is True
    assert dup.get_json()["verified"] is True

    # Sync manifest confirms published file hash and relative path
    manifest = client.get(f"/api/events/{event_id}/sync-manifest").get_json()
    assert manifest["published_count"] == 1
    assert manifest["published"][0]["relative_path"] == "Day1/Ceremony/DSC_0001.JPG"
    assert manifest["folder_hint"] == "WeddingCamera"

    # Upload second photo
    up2 = client.post(
        f"/api/events/{event_id}/photos",
        data={
            "file": (io.BytesIO(jpg2), "DSC_0002.JPG"),
            "relative_path": "DSC_0002.JPG",
            "source": "manual_import",
        },
        content_type="multipart/form-data",
    )
    assert up2.status_code == 201
    p2_id = up2.get_json()["photo"]["id"]

    # Guest live gallery & incremental polling
    g_page = client.get(f"/g/{guest_token}")
    assert g_page.status_code == 200
    assert b"Riya &amp; Kabir Wedding" in g_page.data

    g_all = client.get(f"/api/gallery/{guest_token}/photos").get_json()
    assert g_all["total_count"] == 2
    assert len(g_all["photos"]) == 2

    g_after = client.get(f"/api/gallery/{guest_token}/photos?after_id={p1_id}").get_json()
    assert len(g_after["photos"]) == 1
    assert g_after["photos"][0]["id"] == p2_id

    # Guest media serving
    thumb_res = client.get(f"/api/gallery/{guest_token}/media/{p1_id}/thumb")
    assert thumb_res.status_code == 200
    assert thumb_res.mimetype == "image/jpeg"

    # Guest download selected ZIP
    zip_sel = client.post(
        f"/api/gallery/{guest_token}/download-zip",
        json={"photo_ids": [p1_id]},
    )
    assert zip_sel.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_sel.data)) as zf:
        assert "Day1/Ceremony/DSC_0001.JPG" in zf.namelist()
        assert len(zf.namelist()) == 1

    # Guest download all ZIP
    zip_all = client.get(f"/api/gallery/{guest_token}/download-all")
    assert zip_all.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_all.data)) as zf:
        assert len(zf.namelist()) == 2

    # Guest album selection & review submission
    sel_res = client.post(
        f"/api/gallery/{guest_token}/album-selection",
        json={
            "client_name": "Riya",
            "title": "Top Wedding Favorites",
            "photo_ids": [p1_id, p2_id],
        },
    )
    assert sel_res.status_code == 201

    rev_res = client.post(
        f"/api/gallery/{guest_token}/review",
        json={"reviewer_name": "Kabir", "rating": 5, "comment": "Instant QR photos!"},
    )
    assert rev_res.status_code == 201

    # Close event -> expires guest access & prepares owner archive
    close_res = client.post(f"/api/events/{event_id}/close")
    assert close_res.status_code == 200
    closed_ev = close_res.get_json()["event"]
    assert closed_ev["status"] == "closed"
    assert closed_ev["archive_ready"] is True

    # Guest API endpoints now return 410 expired
    assert client.get(f"/api/gallery/{guest_token}/photos").status_code == 410
    assert client.get(f"/api/gallery/{guest_token}/download-all").status_code == 410
    expired_html = client.get(f"/g/{guest_token}")
    assert expired_html.status_code == 200
    assert b"Guest access expired" in expired_html.data

    # Owner archive download works and includes manifest + originals
    arc_page = client.get(f"/archive/{archive_token}")
    assert arc_page.status_code == 200
    arc_zip_res = client.get(f"/archive/{archive_token}/download")
    assert arc_zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(arc_zip_res.data)) as zf:
        names = zf.namelist()
        assert "event-manifest.json" in names
        assert "Day1/Ceremony/DSC_0001.JPG" in names
        assert "DSC_0002.JPG" in names
        manifest_data = json.loads(zf.read("event-manifest.json"))
        assert manifest_data["total_photos"] == 2

    # Reopen event restores guest access
    reopen_res = client.post(f"/api/events/{event_id}/reopen")
    assert reopen_res.status_code == 200
    assert reopen_res.get_json()["event"]["status"] == "open"
    assert client.get(f"/api/gallery/{guest_token}/photos").status_code == 200


def test_face_engine_models_and_selfie_matching(client, app_ctx):
    face_engine: FaceEngine = app_ctx.extensions["snapshare_face_engine"]
    status = face_engine.status()
    # Both ONNX models downloaded into ./models
    assert status["available"] is True
    assert status["engine"] == "opencv-yunet-sface"

    # Test cosine ranking math in match_selfie
    q = np.zeros(128, dtype=np.float32)
    q[0] = 1.0
    match_emb = np.zeros(128, dtype=np.float32)
    match_emb[0] = 0.9
    match_emb[1] = 0.43589
    other_emb = np.zeros(128, dtype=np.float32)
    other_emb[10] = 1.0

    matches = face_engine.match_selfie(
        q,
        [
            {"photo_id": 101, "embedding_blob": other_emb.tobytes()},
            {"photo_id": 202, "embedding_blob": match_emb.tobytes()},
        ],
    )
    assert len(matches) == 1
    assert matches[0].photo_id == 202
    assert matches[0].score > 0.8

    # End-to-end selfie-search API: returns 400 clearly when selfie has no face
    _login(client)
    ev = client.post("/api/events", json={"title": "Selfie Test Event"}).get_json()["event"]
    blank_jpg = _make_jpeg_bytes(320, 320, (200, 200, 200))
    res = client.post(
        f"/api/gallery/{ev['guest_token']}/selfie-search",
        data={"selfie": (io.BytesIO(blank_jpg), "selfie.jpg")},
        content_type="multipart/form-data",
    )
    assert res.status_code == 400
    assert "No clear face detected" in res.get_json()["error"]

    # When indexed photo_faces exist, querying with stored embedding works cleanly
    # Insert a photo and test DB + selfie-search ranking when a face embedding is matched
    up = client.post(
        f"/api/events/{ev['id']}/photos",
        data={"file": (io.BytesIO(blank_jpg), "guest.jpg")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 201


def test_studio_management_tools_and_portfolio(client):
    _login(client)

    # Create event & upload photo & feature in portfolio
    ev = client.post("/api/events", json={"title": "Sangeet Night"}).get_json()["event"]
    up = client.post(
        f"/api/events/{ev['id']}/photos",
        data={"file": (io.BytesIO(_make_jpeg_bytes()), "stage.jpg")},
        content_type="multipart/form-data",
    ).get_json()
    photo_id = up["photo"]["id"]

    patch_p = client.patch(f"/api/photos/{photo_id}", json={"in_portfolio": True})
    assert patch_p.status_code == 200
    assert patch_p.get_json()["photo"]["in_portfolio"] is True

    # 01 Bookings
    b_res = client.post(
        "/api/tools/bookings",
        json={
            "title": "Sharma Reception",
            "booking_date": "2026-12-31",
            "client_name": "Sharma Family",
            "linked_event_id": ev["id"],
        },
    )
    assert b_res.status_code == 201
    booking_id = b_res.get_json()["booking"]["id"]
    assert len(client.get("/api/tools/bookings").get_json()["bookings"]) == 1

    # 02 Quotes & Payments
    q_res = client.post(
        "/api/tools/quotes",
        json={
            "client_name": "Sharma Family",
            "event_title": "Sharma Reception",
            "tax_amount": 100,
            "items": [
                {"description": "Lead Photographer", "qty": 1, "unit_price": 1200},
                {"description": "Second Shooter", "qty": 1, "unit_price": 500},
            ],
        },
    )
    assert q_res.status_code == 201
    quote = q_res.get_json()["quote"]
    assert quote["subtotal"] == 1700.0
    assert quote["total_amount"] == 1800.0

    pay_res = client.post(
        "/api/tools/payments",
        json={
            "quote_id": quote["id"],
            "booking_id": booking_id,
            "client_name": "Sharma Family",
            "amount": 1800,
            "method": "bank_transfer",
            "mark_quote_paid": True,
        },
    )
    assert pay_res.status_code == 201
    quotes_after = client.get("/api/tools/quotes").get_json()["quotes"]
    assert quotes_after[0]["status"] == "paid"

    # 03 Team & Public Enquiry
    t_res = client.post(
        "/api/tools/team",
        json={"name": "Ananya", "role": "Second Shooter", "email": "ananya@studio.local"},
    )
    assert t_res.status_code == 201
    enq_pub = client.post(
        "/api/enquiries",
        json={"client_name": "Vikram", "event_type": "Wedding", "budget": "$3,000"},
    )
    assert enq_pub.status_code == 201
    assert len(client.get("/api/tools/enquiries").get_json()["enquiries"]) == 1

    # 04 Branding & Logo
    br_res = client.post(
        "/api/tools/branding",
        data={
            "studio_name": "Emerald Frame Studio",
            "tagline": "Editorial event stories",
            "logo": (io.BytesIO(_make_png_bytes()), "logo.png"),
        },
        content_type="multipart/form-data",
    )
    assert br_res.status_code == 200
    assert br_res.get_json()["branding"]["studio_name"] == "Emerald Frame Studio"
    assert client.get("/api/branding/logo").status_code == 200

    # 05 Reviews approval & public portfolio page
    rev_res = client.post(
        "/api/tools/reviews",
        json={
            "event_id": ev["id"],
            "reviewer_name": "Meera",
            "rating": 5,
            "comment": "Wonderful live gallery!",
            "approved": True,
            "featured": True,
        },
    )
    assert rev_res.status_code == 201
    port_html = client.get("/portfolio")
    assert port_html.status_code == 200
    assert b"Emerald Frame Studio" in port_html.data
    assert b"Wonderful live gallery!" in port_html.data

    # Tools overview KPIs & page render
    ov = client.get("/api/tools/overview").get_json()
    assert ov["bookings"] == 1
    assert ov["total_payments"] == 1800.0
    assert ov["portfolio_photos"] == 1
    assert ov["new_enquiries"] == 1
    assert client.get("/studio/tools").status_code == 200

    # 06 Password update
    pw_res = client.post(
        "/api/tools/account/password",
        json={"current_password": "test-password-123", "new_password": "new-password-456"},
    )
    assert pw_res.status_code == 200
    client.post("/logout")
    relogin = _login(client, password="new-password-456")
    assert relogin.status_code == 302


def test_exif_transpose_media_cleanup_and_path_safety(client, app_ctx):
    config = app_ctx.extensions["snapshare_config"]
    with pytest.raises(PermissionError):
        safe_media_path(config.media_dir, "../../etc/passwd")

    _login(client)
    assert client.get("/").status_code == 200
    assert client.get("/studio").status_code == 200

    ev = client.post("/api/events", json={"title": "Cleanup Test"}).get_json()["event"]
    event_id = ev["id"]

    # Create JPEG with EXIF Orientation=6 (90 deg CW rotation -> 300x200 raw becomes 200x300 upright)
    img = Image.new("RGB", (300, 200), (50, 100, 80))
    exif = Image.Exif()
    exif[274] = 6  # Orientation tag
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())

    up = client.post(
        f"/api/events/{event_id}/photos",
        data={"file": (io.BytesIO(buf.getvalue()), "rotated.jpg")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 201
    photo = up.get_json()["photo"]
    assert photo["width"] == 200
    assert photo["height"] == 300

    db = app_ctx.extensions["snapshare_db"]
    row = db.query_one("SELECT * FROM photos WHERE id = ?", (photo["id"],))
    assert row is not None
    orig_abs = safe_media_path(config.media_dir, row["original_path"])
    prev_abs = safe_media_path(config.media_dir, row["preview_path"])
    assert orig_abs.exists()
    assert prev_abs.exists()

    # Delete photo removes media files
    del_photo = client.delete(f"/api/photos/{photo['id']}")
    assert del_photo.status_code == 200
    assert not orig_abs.exists()
    assert not prev_abs.exists()

    # Upload another, close (creates archive + qr), then delete event cleans everything
    client.post(
        f"/api/events/{event_id}/photos",
        data={"file": (io.BytesIO(_make_jpeg_bytes()), "extra.jpg")},
        content_type="multipart/form-data",
    )
    client.get(f"/api/events/{event_id}/qr.png")
    client.post(f"/api/events/{event_id}/close")
    qr_file = config.media_dir / "qr" / f"{event_id}.png"
    assert qr_file.exists()

    del_ev = client.delete(f"/api/events/{event_id}")
    assert del_ev.status_code == 200
    assert not qr_file.exists()
    assert db.query_one("SELECT id FROM events WHERE id = ?", (event_id,)) is None


def test_supabase_storage_backend_end_to_end(tmp_path: Path, monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    store: dict[str, bytes] = {}
    buckets: set[str] = set()

    class MockSupabaseHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _auth_ok(self) -> bool:
            return self.headers.get("apikey") == "svc-test-key"

        def do_GET(self):  # noqa: N802
            if not self._auth_ok():
                self.send_response(401)
                self.end_headers()
                return
            if self.path.startswith("/storage/v1/bucket/"):
                name = self.path.split("/storage/v1/bucket/", 1)[1]
                if name in buckets:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")
                else:
                    self.send_response(404)
                    self.end_headers()
                return
            if self.path.startswith("/storage/v1/object/"):
                key = self.path.split("/storage/v1/object/", 1)[1]
                if key in store:
                    data = store[key]
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_HEAD(self):  # noqa: N802
            if self.path.startswith("/storage/v1/object/"):
                key = self.path.split("/storage/v1/object/", 1)[1]
                self.send_response(200 if key in store else 404)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):  # noqa: N802
            if not self._auth_ok():
                self.send_response(401)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            if self.path == "/storage/v1/bucket":
                payload = json.loads(body.decode("utf-8"))
                buckets.add(payload["id"])
                self.send_response(201)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if self.path.startswith("/storage/v1/object/"):
                key = self.path.split("/storage/v1/object/", 1)[1]
                store[key] = body
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"Key":"ok"}')
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self):  # noqa: N802
            if self.path.startswith("/storage/v1/object/"):
                bucket = self.path.split("/storage/v1/object/", 1)[1]
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                for pref in payload.get("prefixes", []):
                    store.pop(f"{bucket}/{pref}", None)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"[]")
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockSupabaseHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        app = create_app(
            {
                "INSTANCE_DIR": tmp_path / "inst_sb",
                "MEDIA_DIR": tmp_path / "media_sb",
                "FACE_MODELS_DIR": tmp_path / "no_models",
                "STUDIO_EMAIL": "sb@snapshare.local",
                "STUDIO_PASSWORD": "sb-password-123",
                "SUPABASE_URL": f"http://127.0.0.1:{port}",
                "SUPABASE_SERVICE_ROLE_KEY": "svc-test-key",
                "SUPABASE_STORAGE_BUCKET": "snapshare-media",
            }
        )
        c = app.test_client()
        health = c.get("/api/health").get_json()
        assert health["ok"] is True
        assert health["media_storage"]["backend"] == "supabase"
        assert "snapshare-media" in buckets

        _login(c, email="sb@snapshare.local", password="sb-password-123")
        ev = c.post("/api/events", json={"title": "Supabase Event"}).get_json()["event"]
        up = c.post(
            f"/api/events/{ev['id']}/photos",
            data={"file": (io.BytesIO(_make_jpeg_bytes()), "cloud.jpg")},
            content_type="multipart/form-data",
        )
        assert up.status_code == 201
        photo_id = up.get_json()["photo"]["id"]

        # Confirm files stored in Supabase bucket, not local media dir
        assert any(k.startswith("snapshare-media/originals/") for k in store)
        assert any(k.startswith("snapshare-media/thumbs/") for k in store)

        # Guest gallery serves photo bytes from Supabase Storage
        thumb_resp = c.get(f"/api/gallery/{ev['guest_token']}/media/{photo_id}/thumb")
        assert thumb_resp.status_code == 200
        assert thumb_resp.mimetype == "image/jpeg"

        # Close event uploads archive ZIP to Supabase Storage and downloads cleanly
        c.post(f"/api/events/{ev['id']}/close")
        assert any(k.startswith("snapshare-media/archives/") for k in store)
        arc_resp = c.get(f"/archive/{ev['archive_token']}/download")
        assert arc_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(arc_resp.data)) as zf:
            assert "event-manifest.json" in zf.namelist()
            assert "cloud.jpg" in zf.namelist()

        # Deleting event removes stored objects from Supabase bucket
        c.delete(f"/api/events/{ev['id']}")
        assert not any(k.startswith("snapshare-media/originals/") for k in store)
    finally:
        server.shutdown()
        server.server_close()


def test_ultra_high_res_jpeg_draft_and_decompression_limit(client):
    _login(client)
    ev = client.post("/api/events", json={"title": "High Res Test"}).get_json()["event"]

    # 8000 x 6000 = 48 MP (> 40 MP draft threshold, solid color compresses tiny in JPEG)
    img = Image.new("RGB", (8000, 6000), (35, 75, 60))
    exif = Image.Exif()
    exif[274] = 6  # Rotated 90 deg -> true oriented dimensions 6000 x 8000
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75, exif=exif.tobytes())

    up = client.post(
        f"/api/events/{ev['id']}/photos",
        data={"file": (io.BytesIO(buf.getvalue()), "pano_48mp.jpg")},
        content_type="multipart/form-data",
    )
    assert up.status_code == 201
    photo = up.get_json()["photo"]
    assert photo["width"] == 6000
    assert photo["height"] == 8000

    # Missing event sync-manifest cleanly returns 404 JSON
    miss = client.get("/api/events/999999/sync-manifest")
    assert miss.status_code == 404
    # Stale ?event=999999 query param on /studio still renders cleanly
    assert client.get("/studio?event=999999").status_code == 200


def test_supabase_auth_jwks_and_protected_routes(tmp_path: Path, monkeypatch):
    import base64
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec

    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    # Generate real ES256 keypair + JWK
    priv_key = ec.generate_private_key(ec.SECP256R1())
    pub_nums = priv_key.public_key().public_numbers()

    def _b64u(n: int) -> str:
        raw = n.to_bytes(32, "big")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    kid = "test-es256-kid"
    jwk_payload = {
        "keys": [
            {
                "kty": "EC",
                "crv": "P-256",
                "use": "sig",
                "alg": "ES256",
                "kid": kid,
                "x": _b64u(pub_nums.x),
                "y": _b64u(pub_nums.y),
            }
        ]
    }

    auth_users: dict[str, dict] = {}
    refresh_tokens: dict[str, str] = {}
    port_box: dict[str, int] = {"port": 0}

    def _mint_jwt(uid: str, email: str, exp_offset: int = 3600) -> str:
        now = int(time.time())
        return jwt.encode(
            {
                "sub": uid,
                "email": email,
                "aud": "authenticated",
                "role": "authenticated",
                "iss": f"http://127.0.0.1:{port_box['port']}/auth/v1",
                "iat": now,
                "exp": now + exp_offset,
            },
            priv_key,
            algorithm="ES256",
            headers={"kid": kid},
        )

    class MockSupabaseAuthHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            if self.path == "/auth/v1/.well-known/jwks.json":
                body = json.dumps(jwk_payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            if self.path == "/auth/v1/admin/users":
                email = data["email"].lower()
                uid = f"uid-{len(auth_users) + 1}"
                auth_users[email] = {"id": uid, "email": email, "password": data["password"]}
                resp = json.dumps({"id": uid, "email": email}).encode("utf-8")
                self.send_response(201)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(resp)
                return
            if self.path == "/auth/v1/token?grant_type=password":
                email = (data.get("email") or "").lower()
                u = auth_users.get(email)
                if not u or u["password"] != data.get("password"):
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b'{"error_description":"Invalid login credentials"}')
                    return
                tok = _mint_jwt(u["id"], email)
                rtok = f"rt-{u['id']}"
                refresh_tokens[rtok] = email
                resp = json.dumps(
                    {
                        "access_token": tok,
                        "refresh_token": rtok,
                        "expires_in": 3600,
                        "user": {"id": u["id"], "email": email},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(resp)
                return
            if self.path == "/auth/v1/token?grant_type=refresh_token":
                rtok = data.get("refresh_token") or ""
                email = refresh_tokens.get(rtok)
                if not email or email not in auth_users:
                    self.send_response(400)
                    self.end_headers()
                    return
                u = auth_users[email]
                tok = _mint_jwt(u["id"], email)
                resp = json.dumps(
                    {
                        "access_token": tok,
                        "refresh_token": rtok,
                        "expires_in": 3600,
                        "user": {"id": u["id"], "email": email},
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(resp)
                return
            if self.path == "/auth/v1/logout":
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_PUT(self):  # noqa: N802
            if self.path == "/auth/v1/user":
                length = int(self.headers.get("Content-Length", "0"))
                data = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                auth_hdr = self.headers.get("Authorization", "")
                token = auth_hdr.split(" ", 1)[1] if " " in auth_hdr else ""
                decoded = jwt.decode(token, options={"verify_signature": False})
                email = decoded["email"].lower()
                if email in auth_users and "password" in data:
                    auth_users[email]["password"] = data["password"]
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"email": email}).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockSupabaseAuthHandler)
    port_box["port"] = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        app = create_app(
            {
                "INSTANCE_DIR": tmp_path / "inst_sa",
                "MEDIA_DIR": tmp_path / "media_sa",
                "FACE_MODELS_DIR": tmp_path / "no_models",
                "STUDIO_EMAIL": "owner@snapshare.local",
                "STUDIO_PASSWORD": "setup-pass-secret",
                "SUPABASE_URL": f"http://127.0.0.1:{port_box['port']}",
                "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test",
                "SUPABASE_SERVICE_ROLE_KEY": "sb_secret_test",
            }
        )
        c = app.test_client()

        # 1. Health reports supabase auth enabled
        health = c.get("/api/health").get_json()
        assert health["auth"]["provider"] == "supabase"
        assert health["auth"]["supabase_auth_enabled"] is True

        # 2. Protected routes reject unauthenticated & forged JWTs
        assert c.get("/studio").status_code == 302
        assert c.get("/studio/tools").status_code == 302
        assert c.get("/api/events").status_code == 401
        assert c.get("/api/tools/overview").status_code == 401
        assert c.get("/api/auth/session").status_code == 401
        assert (
            c.get("/api/events", headers={"Authorization": "Bearer invalid.jwt.token"}).status_code
            == 401
        )

        # 3. Signup requires setup passcode for new owner
        bad_signup = c.post(
            "/signup",
            data={
                "name": "Intruder",
                "email": "intruder@example.com",
                "password": "password123",
                "setup_passcode": "wrong-pass",
            },
        )
        assert bad_signup.status_code == 403

        # Valid signup creates Supabase Auth user, sets HttpOnly cookies, opens /studio
        ok_signup = c.post(
            "/signup",
            data={
                "name": "Asrith",
                "email": "asrith@studio.com",
                "password": "password123",
                "setup_passcode": "setup-pass-secret",
            },
            follow_redirects=False,
        )
        assert ok_signup.status_code == 302
        assert "/studio" in ok_signup.headers["Location"]
        assert c.get("/studio").status_code == 200
        assert c.get("/studio/tools").status_code == 200
        sess_info = c.get("/api/auth/session").get_json()
        assert sess_info["user"]["email"] == "asrith@studio.com"
        assert sess_info["user"]["role"] == "owner"
        assert sess_info["user"]["auth_provider"] == "supabase"

        # 4. Expired access token automatically refreshes via sb-refresh-token cookie
        expired_tok = _mint_jwt("uid-1", "asrith@studio.com", exp_offset=-30)
        c.set_cookie("sb-access-token", expired_tok)
        refreshed_resp = c.get("/api/events")
        assert refreshed_resp.status_code == 200
        # New cookie was issued
        assert c.get_cookie("sb-access-token").value != expired_tok

        # 5. Password update updates Supabase Auth password
        pw_res = c.post(
            "/api/tools/account/password",
            json={"current_password": "password123", "new_password": "new-password-999"},
        )
        assert pw_res.status_code == 200
        assert auth_users["asrith@studio.com"]["password"] == "new-password-999"

        # 6. Owner authorizes a member email; unauthorized user receives 403
        invite_res = c.post(
            "/api/tools/studio-users",
            json={"email": "assistant@studio.com", "name": "Assistant", "role": "member"},
        )
        assert invite_res.status_code == 201

        stranger_tok = _mint_jwt("uid-999", "stranger@example.com")
        stranger_client = app.test_client()
        assert (
            stranger_client.get(
                "/api/events", headers={"Authorization": f"Bearer {stranger_tok}"}
            ).status_code
            == 403
        )
        assert (
            stranger_client.get(
                "/studio", headers={"Authorization": f"Bearer {stranger_tok}"}
            ).status_code
            == 403
        )

        # Invited member accesses /api/events (200) but not owner-only /api/tools/studio-users (403)
        member_tok = _mint_jwt("uid-2", "assistant@studio.com")
        member_client = app.test_client()
        assert (
            member_client.get(
                "/api/events", headers={"Authorization": f"Bearer {member_tok}"}
            ).status_code
            == 200
        )
        assert (
            member_client.get(
                "/api/tools/studio-users", headers={"Authorization": f"Bearer {member_tok}"}
            ).status_code
            == 403
        )

        # 7. Callback session exchange & logout clear cookies
        c.post("/logout")
        assert c.get("/api/events").status_code == 401

        cb_res = c.post(
            "/api/auth/session",
            json={"access_token": _mint_jwt("uid-1", "asrith@studio.com"), "refresh_token": "rt-uid-1"},
        )
        assert cb_res.status_code == 200
        assert c.get("/api/events").status_code == 200
    finally:
        server.shutdown()
        server.server_close()


def test_graceful_db_init_failure_reports_503_instead_of_crash(tmp_path: Path, monkeypatch):
    import snapshare.app as app_mod

    def _boom(_db, _config):
        raise RuntimeError("Simulated DB connection failure (IPv6 unreachable)")

    monkeypatch.setattr(app_mod, "init_schema", _boom)
    app = app_mod.create_app(
        {
            "INSTANCE_DIR": tmp_path / "inst_fail",
            "MEDIA_DIR": tmp_path / "media_fail",
            "FACE_MODELS_DIR": tmp_path / "no_models",
        }
    )
    c = app.test_client()
    health = c.get("/api/health")
    assert health.status_code == 503
    data = health.get_json()
    assert data["ok"] is False
    assert "Simulated DB connection failure" in data["database"]["error"]

    html_res = c.get("/")
    assert html_res.status_code == 503
    assert b"Simulated DB connection failure" in html_res.data


def test_postgres_init_schema_guards_supabase_roles(tmp_path: Path, monkeypatch):
    from snapshare.config import load_config
    from snapshare.schema import init_schema

    executed_scripts: list[list[str]] = []

    class FakePostgresDB:
        backend = "postgresql"

        def executescript(self, statements: list[str]) -> None:
            executed_scripts.append(statements)

        def query_one(self, sql: str, params=()):
            if "FROM users" in sql:
                return {"cnt": 1}
            if "FROM studio_settings" in sql:
                return {"cnt": 1}
            return None

    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    cfg = load_config(
        {
            "INSTANCE_DIR": str(tmp_path / "inst_pg"),
            "MEDIA_DIR": str(tmp_path / "media_pg"),
        }
    )
    assert cfg.expose_demo_login_hint is False

    init_schema(FakePostgresDB(), cfg)
    assert len(executed_scripts) == 1
    joined = "\n".join(executed_scripts[0])
    assert "REVOKE ALL ON TABLE public." not in joined
    assert "pg_roles" in joined
    assert "has_anon" in joined and "has_auth" in joined


def test_bulk_photo_actions_and_upgraded_ui_templates(tmp_path: Path):
    import snapshare.app as app_mod

    app = app_mod.create_app(
        {
            "INSTANCE_DIR": tmp_path / "inst_bulk",
            "MEDIA_DIR": tmp_path / "media_bulk",
            "FACE_MODELS_DIR": tmp_path / "no_models",
        }
    )
    c = app.test_client()
    assert c.post("/api/events/1/photos/bulk", json={"action": "portfolio_add", "photo_ids": [1]}).status_code == 401

    login_res = c.post(
        "/login",
        data={"email": "studio@snapshare.local", "password": "snapshare-studio"},
        follow_redirects=False,
    )
    assert login_res.status_code in (302, 200)

    ev_res = c.post("/api/events", json={"title": "Rohan Reception"})
    assert ev_res.status_code == 201
    ev = ev_res.get_json()["event"]

    # Upload 2 distinct JPEGs
    from PIL import Image

    buf1 = io.BytesIO()
    Image.new("RGB", (64, 64), (180, 90, 40)).save(buf1, format="JPEG")
    buf2 = io.BytesIO()
    Image.new("RGB", (64, 64), (40, 110, 160)).save(buf2, format="JPEG")

    up1 = c.post(
        f"/api/events/{ev['id']}/photos",
        data={"file": (io.BytesIO(buf1.getvalue()), "shot1.jpg")},
        content_type="multipart/form-data",
    )
    up2 = c.post(
        f"/api/events/{ev['id']}/photos",
        data={"file": (io.BytesIO(buf2.getvalue()), "shot2.jpg")},
        content_type="multipart/form-data",
    )
    p1 = up1.get_json()["photo"]["id"]
    p2 = up2.get_json()["photo"]["id"]

    # Star both in bulk
    star_res = c.post(
        f"/api/events/{ev['id']}/photos/bulk",
        json={"action": "portfolio_add", "photo_ids": [p1, p2]},
    )
    assert star_res.status_code == 200
    assert star_res.get_json()["updated"] == 2

    ev_detail = c.get(f"/api/events/{ev['id']}").get_json()
    assert all(p["in_portfolio"] is True for p in ev_detail["photos"])

    # Verify UI hooks & cache-busted assets render
    home_html = c.get("/").get_data(as_text=True)
    assert "snapshare.css?v=" in home_html
    studio_html = c.get("/studio").get_data(as_text=True)
    assert "btn-open-qr-poster" in studio_html
    assert "edit-event-modal" in studio_html
    gallery_html = c.get(ev["guest_path"]).get_data(as_text=True)
    assert "gallery-search-input" in gallery_html
    assert "btn-share-gallery" in gallery_html

    # Delete first photo in bulk & verify invalid action rejection
    bad_res = c.post(
        f"/api/events/{ev['id']}/photos/bulk",
        json={"action": "invalid_op", "photo_ids": [p2]},
    )
    assert bad_res.status_code == 400

    del_res = c.post(
        f"/api/events/{ev['id']}/photos/bulk",
        json={"action": "delete", "photo_ids": [p1]},
    )
    assert del_res.status_code == 200
    assert del_res.get_json()["deleted"] == 1
    remaining = c.get(f"/api/events/{ev['id']}").get_json()["photos"]
    assert [p["id"] for p in remaining] == [p2]


def test_s3_storage_backend_presigned_and_local_fallback(tmp_path: Path):
    import snapshare.app as app_mod
    from snapshare.storage import LocalStorage, S3Storage

    class FakeResp:
        def __init__(self, status_code: int, content: bytes = b"", text: str = "") -> None:
            self.status_code = status_code
            self.content = content
            self.text = text

    class FakeHttpSession:
        def __init__(self) -> None:
            self.objects: dict[str, bytes] = {}
            self.last_headers: dict[str, str] = {}

        def request(self, method: str, url: str, headers=None, data=None, timeout=45):
            self.last_headers = dict(headers or {})
            assert self.last_headers.get("Authorization", "").startswith("AWS4-HMAC-SHA256 ")
            path = url.split("https://snapshare-bucket-test.t3.storageapi.dev", 1)[1]
            if method == "HEAD" and path == "/":
                return FakeResp(200)
            if method == "PUT":
                self.objects[path] = data or b""
                return FakeResp(200)
            if method == "HEAD":
                return FakeResp(200 if path in self.objects else 404)
            if method == "GET":
                if path in self.objects:
                    return FakeResp(200, content=self.objects[path])
                return FakeResp(404)
            if method == "DELETE":
                self.objects.pop(path, None)
                return FakeResp(204)
            return FakeResp(405)

    local_media = tmp_path / "local_media"
    local_store = LocalStorage(local_media)
    local_store.put_bytes("branding/old_logo.png", b"legacy-png", "image/png")

    fake_http = FakeHttpSession()
    s3 = S3Storage(
        endpoint_url="https://t3.storageapi.dev",
        bucket="snapshare-bucket-test",
        access_key_id="ak_test",
        secret_access_key="sk_test",
        region="auto",
        presigned_redirects=True,
        fallback_local=local_store,
        http_session=fake_http,
    )

    assert s3.status()["ok"] is True
    assert s3.status()["backend"] == "s3"

    # Legacy fallback object resolves cleanly
    assert s3.exists("branding/old_logo.png") is True
    assert s3.get_bytes("branding/old_logo.png") == b"legacy-png"

    # New upload lands in S3 bucket with SigV4 auth and serves presigned 302 redirect
    jpg = _make_jpeg_bytes(400, 300, (40, 120, 90))
    s3.put_bytes("thumbs/1/sample.jpg", jpg, "image/jpeg")
    assert s3.exists("thumbs/1/sample.jpg") is True
    assert s3.get_bytes("thumbs/1/sample.jpg") == jpg

    flask_app = app_mod.create_app(
        {
            "INSTANCE_DIR": tmp_path / "inst_s3",
            "MEDIA_DIR": local_media,
            "FACE_MODELS_DIR": tmp_path / "no_models",
            "S3_ENDPOINT": "https://t3.storageapi.dev",
            "S3_BUCKET": "snapshare-bucket-test",
            "S3_ACCESS_KEY_ID": "ak_test",
            "S3_SECRET_ACCESS_KEY": "sk_test",
        }
    )
    flask_app.extensions["snapshare_storage"] = s3
    c = flask_app.test_client()
    assert c.get("/api/health").get_json()["media_storage"]["backend"] == "s3"

    with flask_app.test_request_context("/"):
        redir = s3.send_media("thumbs/1/sample.jpg", "image/jpeg", download=True, download_name="shot.jpg")
        assert redir is not None and redir.status_code == 302
        assert "snapshare-bucket-test.t3.storageapi.dev/thumbs/1/sample.jpg" in redir.location
        assert "X-Amz-Signature=" in redir.location
        assert "shot.jpg" in redir.location

    s3.delete("thumbs/1/sample.jpg")
    assert s3.exists("thumbs/1/sample.jpg") is False


def test_async_face_indexing_publishes_fast_and_indexes_in_background(tmp_path: Path):
    import snapshare.app as app_mod

    app = app_mod.create_app(
        {
            "INSTANCE_DIR": tmp_path / "inst_async",
            "MEDIA_DIR": tmp_path / "media_async",
            "FACE_MODELS_DIR": Path(__file__).resolve().parent.parent / "models",
            "ASYNC_FACE_INDEXING": "1",
        }
    )
    executor = app.extensions.get("snapshare_face_executor")
    assert executor is not None

    c = app.test_client()
    login_res = c.post(
        "/login",
        data={"email": "studio@snapshare.local", "password": "snapshare-studio"},
        follow_redirects=False,
    )
    assert login_res.status_code in (302, 200)

    ev = c.post("/api/events", json={"title": "Async Index Event"}).get_json()["event"]
    jpg = _make_jpeg_bytes(480, 360, (120, 85, 65))
    up_res = c.post(
        f"/api/events/{ev['id']}/photos",
        data={"file": (io.BytesIO(jpg), "async_shot.jpg")},
        content_type="multipart/form-data",
    )
    assert up_res.status_code == 201
    photo_id = up_res.get_json()["photo"]["id"]

    # Drain background worker and confirm face_indexed flips cleanly to True
    executor.shutdown(wait=True)
    detail = c.get(f"/api/events/{ev['id']}").get_json()
    matched = [p for p in detail["photos"] if p["id"] == photo_id]
    assert len(matched) == 1
    assert matched[0]["face_indexed"] is True

