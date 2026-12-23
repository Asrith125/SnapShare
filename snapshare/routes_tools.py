"""Studio management tools routes: calendar, quotes, payments, team, enquiries, branding, selections, reviews."""

from __future__ import annotations

import json
import secrets
from typing import Any

from flask import Blueprint, current_app, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash

from snapshare.auth import (
    get_current_user,
    get_supabase_auth,
    login_required,
    owner_required,
    queue_supabase_auth_cookies,
)
from snapshare.db import utc_now_iso
from snapshare.media_engine import MediaValidationError, save_branding_logo
from snapshare.services import get_studio_settings, serialize_photo
from snapshare.supabase_auth import SupabaseAuthError


tools_bp = Blueprint("tools", __name__)


def _db():
    return current_app.extensions["snapshare_db"]


def _storage():
    return current_app.extensions["snapshare_storage"]


def _json_payload() -> dict[str, Any]:
    return request.get_json(silent=True) or {}


def _delete_by_id(table: str, item_id: int):
    db = _db()
    affected = db.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
    if not affected:
        return jsonify({"error": "Record not found."}), 404
    return jsonify({"deleted": True, "id": item_id})


# --- Overview ---


@tools_bp.get("/api/tools/overview")
@login_required
def api_tools_overview():
    db = _db()
    bookings_count = db.query_one("SELECT COUNT(*) AS cnt FROM bookings") or {"cnt": 0}
    enquiries_new = (
        db.query_one("SELECT COUNT(*) AS cnt FROM enquiries WHERE status = 'new'")
        or {"cnt": 0}
    )
    payments_sum = (
        db.query_one(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM payments WHERE status = 'recorded'"
        )
        or {"total": 0}
    )
    portfolio_cnt = (
        db.query_one("SELECT COUNT(*) AS cnt FROM photos WHERE in_portfolio = 1")
        or {"cnt": 0}
    )
    selections_cnt = db.query_one("SELECT COUNT(*) AS cnt FROM album_selections") or {
        "cnt": 0
    }
    reviews_cnt = db.query_one("SELECT COUNT(*) AS cnt FROM reviews") or {"cnt": 0}
    return jsonify(
        {
            "bookings": int(bookings_count["cnt"]),
            "new_enquiries": int(enquiries_new["cnt"]),
            "total_payments": round(float(payments_sum["total"] or 0), 2),
            "portfolio_photos": int(portfolio_cnt["cnt"]),
            "album_selections": int(selections_cnt["cnt"]),
            "reviews": int(reviews_cnt["cnt"]),
        }
    )


# --- 01 Calendar / Bookings ---


@tools_bp.get("/api/tools/bookings")
@login_required
def api_list_bookings():
    rows = _db().query_all(
        """
        SELECT b.*, e.title AS linked_event_title
        FROM bookings b
        LEFT JOIN events e ON e.id = b.linked_event_id
        ORDER BY b.booking_date ASC, b.id DESC
        """
    )
    return jsonify({"bookings": rows})


@tools_bp.post("/api/tools/bookings")
@login_required
def api_create_booking():
    p = _json_payload()
    title = str(p.get("title") or "").strip()
    booking_date = str(p.get("booking_date") or "").strip()
    client_name = str(p.get("client_name") or "").strip()
    if not title or not booking_date or not client_name:
        return jsonify({"error": "Title, booking date, and client name are required."}), 400

    linked = p.get("linked_event_id")
    linked_id = int(linked) if str(linked or "").isdigit() else None
    new_id = _db().insert(
        """
        INSERT INTO bookings (
            title, event_type, booking_date, start_time, end_time, venue,
            client_name, client_contact, status, linked_event_id, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            title,
            str(p.get("event_type") or "Wedding").strip(),
            booking_date,
            str(p.get("start_time") or "").strip(),
            str(p.get("end_time") or "").strip(),
            str(p.get("venue") or "").strip(),
            client_name,
            str(p.get("client_contact") or "").strip(),
            str(p.get("status") or "confirmed").strip(),
            linked_id,
            str(p.get("notes") or "").strip(),
            utc_now_iso(),
        ),
    )
    row = _db().query_one("SELECT * FROM bookings WHERE id = ?", (new_id,))
    return jsonify({"booking": row}), 201


@tools_bp.patch("/api/tools/bookings/<int:item_id>")
@login_required
def api_update_booking(item_id: int):
    db = _db()
    if not db.query_one("SELECT id FROM bookings WHERE id = ?", (item_id,)):
        return jsonify({"error": "Booking not found."}), 404
    p = _json_payload()
    fields = (
        "title",
        "event_type",
        "booking_date",
        "start_time",
        "end_time",
        "venue",
        "client_name",
        "client_contact",
        "status",
        "notes",
    )
    updates, params = [], []
    for f in fields:
        if f in p:
            updates.append(f"{f} = ?")
            params.append(str(p[f] or "").strip())
    if "linked_event_id" in p:
        updates.append("linked_event_id = ?")
        val = p["linked_event_id"]
        params.append(int(val) if str(val or "").isdigit() else None)
    if updates:
        params.append(item_id)
        db.execute(f"UPDATE bookings SET {', '.join(updates)} WHERE id = ?", params)
    return jsonify({"booking": db.query_one("SELECT * FROM bookings WHERE id = ?", (item_id,))})


@tools_bp.delete("/api/tools/bookings/<int:item_id>")
@login_required
def api_delete_booking(item_id: int):
    return _delete_by_id("bookings", item_id)


# --- 02 Quotes & Payments ---


def _compute_quote_totals(items: list[dict], tax_amount: float) -> tuple[list[dict], float, float]:
    normalized = []
    subtotal = 0.0
    for item in items:
        desc = str(item.get("description") or "").strip()
        if not desc:
            continue
        qty = float(item.get("qty") or 1)
        unit_price = float(item.get("unit_price") or 0)
        line_total = round(qty * unit_price, 2)
        subtotal += line_total
        normalized.append(
            {
                "description": desc,
                "qty": qty,
                "unit_price": round(unit_price, 2),
                "total": line_total,
            }
        )
    subtotal = round(subtotal, 2)
    total = round(subtotal + float(tax_amount or 0), 2)
    return normalized, subtotal, total


@tools_bp.get("/api/tools/quotes")
@login_required
def api_list_quotes():
    rows = _db().query_all("SELECT * FROM quotes ORDER BY id DESC")
    for r in rows:
        try:
            r["items"] = json.loads(r.get("items_json") or "[]")
        except Exception:
            r["items"] = []
    return jsonify({"quotes": rows})


@tools_bp.post("/api/tools/quotes")
@login_required
def api_create_quote():
    p = _json_payload()
    client_name = str(p.get("client_name") or "").strip()
    event_title = str(p.get("event_title") or "").strip()
    if not client_name or not event_title:
        return jsonify({"error": "Client name and event title are required."}), 400

    raw_items = p.get("items") or []
    tax_amount = float(p.get("tax_amount") or 0)
    items, subtotal, total = _compute_quote_totals(raw_items, tax_amount)
    if not items and p.get("total_amount"):
        subtotal = round(float(p["total_amount"]), 2)
        total = round(subtotal + tax_amount, 2)
        items = [
            {
                "description": f"{event_title} photography package",
                "qty": 1,
                "unit_price": subtotal,
                "total": subtotal,
            }
        ]

    quote_number = str(p.get("quote_number") or "").strip() or f"Q-{secrets.token_hex(3).upper()}"
    new_id = _db().insert(
        """
        INSERT INTO quotes (
            quote_number, client_name, client_email, event_title, event_date,
            items_json, subtotal, tax_amount, total_amount, currency, status,
            valid_until, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            quote_number,
            client_name,
            str(p.get("client_email") or "").strip(),
            event_title,
            str(p.get("event_date") or "").strip(),
            json.dumps(items),
            subtotal,
            round(tax_amount, 2),
            total,
            str(p.get("currency") or "USD").strip().upper(),
            str(p.get("status") or "draft").strip(),
            str(p.get("valid_until") or "").strip(),
            str(p.get("notes") or "").strip(),
            utc_now_iso(),
        ),
    )
    row = _db().query_one("SELECT * FROM quotes WHERE id = ?", (new_id,))
    assert row is not None
    row["items"] = items
    return jsonify({"quote": row}), 201


@tools_bp.patch("/api/tools/quotes/<int:item_id>")
@login_required
def api_update_quote(item_id: int):
    db = _db()
    existing = db.query_one("SELECT * FROM quotes WHERE id = ?", (item_id,))
    if not existing:
        return jsonify({"error": "Quote not found."}), 404
    p = _json_payload()
    updates, params = [], []
    for f in ("client_name", "client_email", "event_title", "event_date", "currency", "status", "valid_until", "notes"):
        if f in p:
            updates.append(f"{f} = ?")
            params.append(str(p[f] or "").strip())
    if "items" in p or "tax_amount" in p:
        raw_items = p.get("items") if "items" in p else json.loads(existing["items_json"] or "[]")
        tax = float(p.get("tax_amount") if "tax_amount" in p else existing["tax_amount"])
        items, subtotal, total = _compute_quote_totals(raw_items, tax)
        updates.extend(["items_json = ?", "subtotal = ?", "tax_amount = ?", "total_amount = ?"])
        params.extend([json.dumps(items), subtotal, round(tax, 2), total])
    if updates:
        params.append(item_id)
        db.execute(f"UPDATE quotes SET {', '.join(updates)} WHERE id = ?", params)
    row = db.query_one("SELECT * FROM quotes WHERE id = ?", (item_id,))
    assert row is not None
    row["items"] = json.loads(row.get("items_json") or "[]")
    return jsonify({"quote": row})


@tools_bp.delete("/api/tools/quotes/<int:item_id>")
@login_required
def api_delete_quote(item_id: int):
    return _delete_by_id("quotes", item_id)


@tools_bp.get("/api/tools/payments")
@login_required
def api_list_payments():
    rows = _db().query_all(
        """
        SELECT p.*, q.quote_number
        FROM payments p
        LEFT JOIN quotes q ON q.id = p.quote_id
        ORDER BY p.id DESC
        """
    )
    return jsonify({"payments": rows})


@tools_bp.post("/api/tools/payments")
@login_required
def api_create_payment():
    p = _json_payload()
    client_name = str(p.get("client_name") or "").strip()
    amount = float(p.get("amount") or 0)
    if not client_name or amount <= 0:
        return jsonify({"error": "Client name and positive payment amount are required."}), 400

    quote_id = int(p["quote_id"]) if str(p.get("quote_id") or "").isdigit() else None
    booking_id = int(p["booking_id"]) if str(p.get("booking_id") or "").isdigit() else None
    new_id = _db().insert(
        """
        INSERT INTO payments (
            quote_id, booking_id, client_name, amount, currency,
            method, reference, status, paid_at, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            quote_id,
            booking_id,
            client_name,
            round(amount, 2),
            str(p.get("currency") or "USD").strip().upper(),
            str(p.get("method") or "bank_transfer").strip(),
            str(p.get("reference") or "").strip(),
            str(p.get("status") or "recorded").strip(),
            str(p.get("paid_at") or utc_now_iso()[:10]).strip(),
            str(p.get("notes") or "").strip(),
            utc_now_iso(),
        ),
    )
    if quote_id and p.get("mark_quote_paid"):
        _db().execute("UPDATE quotes SET status = 'paid' WHERE id = ?", (quote_id,))
    row = _db().query_one("SELECT * FROM payments WHERE id = ?", (new_id,))
    return jsonify({"payment": row}), 201


@tools_bp.patch("/api/tools/payments/<int:item_id>")
@login_required
def api_update_payment(item_id: int):
    db = _db()
    if not db.query_one("SELECT id FROM payments WHERE id = ?", (item_id,)):
        return jsonify({"error": "Payment not found."}), 404
    p = _json_payload()
    updates, params = [], []
    for f in ("client_name", "currency", "method", "reference", "status", "paid_at", "notes"):
        if f in p:
            updates.append(f"{f} = ?")
            params.append(str(p[f] or "").strip())
    if "amount" in p:
        updates.append("amount = ?")
        params.append(round(float(p["amount"]), 2))
    if updates:
        params.append(item_id)
        db.execute(f"UPDATE payments SET {', '.join(updates)} WHERE id = ?", params)
    return jsonify({"payment": db.query_one("SELECT * FROM payments WHERE id = ?", (item_id,))})


@tools_bp.delete("/api/tools/payments/<int:item_id>")
@login_required
def api_delete_payment(item_id: int):
    return _delete_by_id("payments", item_id)


# --- 03 Team & Enquiries ---


@tools_bp.get("/api/tools/team")
@login_required
def api_list_team():
    rows = _db().query_all("SELECT * FROM team_members ORDER BY active DESC, id DESC")
    for r in rows:
        r["active"] = bool(r["active"])
    return jsonify({"team": rows})


@tools_bp.post("/api/tools/team")
@login_required
def api_create_team_member():
    p = _json_payload()
    name = str(p.get("name") or "").strip()
    role = str(p.get("role") or "").strip()
    if not name or not role:
        return jsonify({"error": "Team member name and role are required."}), 400
    new_id = _db().insert(
        """
        INSERT INTO team_members (
            name, role, email, phone, availability, rate_notes, active, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            name,
            role,
            str(p.get("email") or "").strip(),
            str(p.get("phone") or "").strip(),
            str(p.get("availability") or "available").strip(),
            str(p.get("rate_notes") or "").strip(),
            1 if p.get("active", True) else 0,
            utc_now_iso(),
        ),
    )
    row = _db().query_one("SELECT * FROM team_members WHERE id = ?", (new_id,))
    assert row is not None
    row["active"] = bool(row["active"])
    return jsonify({"member": row}), 201


@tools_bp.patch("/api/tools/team/<int:item_id>")
@login_required
def api_update_team_member(item_id: int):
    db = _db()
    if not db.query_one("SELECT id FROM team_members WHERE id = ?", (item_id,)):
        return jsonify({"error": "Team member not found."}), 404
    p = _json_payload()
    updates, params = [], []
    for f in ("name", "role", "email", "phone", "availability", "rate_notes"):
        if f in p:
            updates.append(f"{f} = ?")
            params.append(str(p[f] or "").strip())
    if "active" in p:
        updates.append("active = ?")
        params.append(1 if bool(p["active"]) else 0)
    if updates:
        params.append(item_id)
        db.execute(f"UPDATE team_members SET {', '.join(updates)} WHERE id = ?", params)
    row = db.query_one("SELECT * FROM team_members WHERE id = ?", (item_id,))
    assert row is not None
    row["active"] = bool(row["active"])
    return jsonify({"member": row})


@tools_bp.delete("/api/tools/team/<int:item_id>")
@login_required
def api_delete_team_member(item_id: int):
    return _delete_by_id("team_members", item_id)


def _insert_enquiry(p: dict[str, Any]):
    client_name = str(p.get("client_name") or "").strip()
    if not client_name:
        raise ValueError("Client name is required.")
    new_id = _db().insert(
        """
        INSERT INTO enquiries (
            client_name, client_email, client_phone, event_type,
            event_date, venue, budget, message, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            client_name,
            str(p.get("client_email") or "").strip(),
            str(p.get("client_phone") or "").strip(),
            str(p.get("event_type") or "Wedding").strip(),
            str(p.get("event_date") or "").strip(),
            str(p.get("venue") or "").strip(),
            str(p.get("budget") or "").strip(),
            str(p.get("message") or "").strip(),
            str(p.get("status") or "new").strip(),
            utc_now_iso(),
        ),
    )
    return _db().query_one("SELECT * FROM enquiries WHERE id = ?", (new_id,))


@tools_bp.post("/api/enquiries")
def api_public_submit_enquiry():
    try:
        row = _insert_enquiry(_json_payload())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"enquiry": row, "submitted": True}), 201


@tools_bp.get("/api/tools/enquiries")
@login_required
def api_list_enquiries():
    return jsonify({"enquiries": _db().query_all("SELECT * FROM enquiries ORDER BY id DESC")})


@tools_bp.post("/api/tools/enquiries")
@login_required
def api_create_enquiry():
    try:
        row = _insert_enquiry(_json_payload())
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"enquiry": row}), 201


@tools_bp.patch("/api/tools/enquiries/<int:item_id>")
@login_required
def api_update_enquiry(item_id: int):
    db = _db()
    if not db.query_one("SELECT id FROM enquiries WHERE id = ?", (item_id,)):
        return jsonify({"error": "Enquiry not found."}), 404
    p = _json_payload()
    updates, params = [], []
    for f in ("client_name", "client_email", "client_phone", "event_type", "event_date", "venue", "budget", "message", "status"):
        if f in p:
            updates.append(f"{f} = ?")
            params.append(str(p[f] or "").strip())
    if updates:
        params.append(item_id)
        db.execute(f"UPDATE enquiries SET {', '.join(updates)} WHERE id = ?", params)
    return jsonify({"enquiry": db.query_one("SELECT * FROM enquiries WHERE id = ?", (item_id,))})


@tools_bp.delete("/api/tools/enquiries/<int:item_id>")
@login_required
def api_delete_enquiry(item_id: int):
    return _delete_by_id("enquiries", item_id)


# --- 04 Branding & Portfolio ---


@tools_bp.get("/api/tools/branding")
@login_required
def api_get_branding():
    return jsonify({"branding": get_studio_settings(_db())})


@tools_bp.post("/api/tools/branding")
@login_required
def api_save_branding():
    db = _db()
    current = get_studio_settings(db)
    data = request.get_json(silent=True) or request.form.to_dict() or {}

    logo_path = current.get("logo_path") or ""
    if "logo" in request.files and request.files["logo"].filename:
        try:
            logo_path = save_branding_logo(
                request.files["logo"].read(),
                _storage(),
                request.files["logo"].filename,
            )
        except MediaValidationError as exc:
            return jsonify({"error": str(exc)}), 400
    elif data.get("clear_logo") in (True, "1", "true"):
        logo_path = ""

    db.execute(
        """
        UPDATE studio_settings SET
            studio_name = ?,
            tagline = ?,
            primary_color = ?,
            accent_color = ?,
            logo_path = ?,
            website_url = ?,
            contact_email = ?,
            contact_phone = ?,
            instagram_handle = ?,
            updated_at = ?
        WHERE id = ?
        """,
        (
            str(data.get("studio_name") or current["studio_name"]).strip(),
            str(data.get("tagline") or current["tagline"]).strip(),
            str(data.get("primary_color") or current["primary_color"]).strip(),
            str(data.get("accent_color") or current["accent_color"]).strip(),
            logo_path,
            str(data.get("website_url") if "website_url" in data else current.get("website_url", "")).strip(),
            str(data.get("contact_email") if "contact_email" in data else current.get("contact_email", "")).strip(),
            str(data.get("contact_phone") if "contact_phone" in data else current.get("contact_phone", "")).strip(),
            str(data.get("instagram_handle") if "instagram_handle" in data else current.get("instagram_handle", "")).strip(),
            utc_now_iso(),
            int(current["id"]),
        ),
    )
    return jsonify({"branding": get_studio_settings(db)})


@tools_bp.get("/api/tools/portfolio-photos")
@login_required
def api_list_portfolio_photos():
    rows = _db().query_all(
        """
        SELECT p.*, e.title AS event_title
        FROM photos p
        JOIN events e ON e.id = p.event_id
        WHERE p.status = 'published'
        ORDER BY p.in_portfolio DESC, p.id DESC
        LIMIT 120
        """
    )
    result = []
    for r in rows:
        item = serialize_photo(r, studio_mode=True)
        item["event_title"] = r["event_title"]
        result.append(item)
    return jsonify({"photos": result})


# --- 05 Album Selections & Reviews ---


@tools_bp.get("/api/tools/album-selections")
@login_required
def api_list_album_selections():
    rows = _db().query_all(
        """
        SELECT a.*, e.title AS event_title
        FROM album_selections a
        JOIN events e ON e.id = a.event_id
        ORDER BY a.id DESC
        """
    )
    for r in rows:
        try:
            r["photo_ids"] = json.loads(r.get("photo_ids_json") or "[]")
        except Exception:
            r["photo_ids"] = []
    return jsonify({"album_selections": rows})


@tools_bp.post("/api/tools/album-selections")
@login_required
def api_create_album_selection():
    p = _json_payload()
    event_id = p.get("event_id")
    client_name = str(p.get("client_name") or "").strip()
    title = str(p.get("title") or "").strip()
    if not str(event_id or "").isdigit() or not client_name or not title:
        return jsonify({"error": "Event, client name, and selection title are required."}), 400
    photo_ids = [int(pid) for pid in (p.get("photo_ids") or []) if str(pid).isdigit()]
    now = utc_now_iso()
    new_id = _db().insert(
        """
        INSERT INTO album_selections (
            event_id, client_name, client_email, title, photo_ids_json,
            notes, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(event_id),
            client_name,
            str(p.get("client_email") or "").strip(),
            title,
            json.dumps(photo_ids),
            str(p.get("notes") or "").strip(),
            str(p.get("status") or "draft").strip(),
            now,
            now,
        ),
    )
    row = _db().query_one("SELECT * FROM album_selections WHERE id = ?", (new_id,))
    assert row is not None
    row["photo_ids"] = photo_ids
    return jsonify({"album_selection": row}), 201


@tools_bp.patch("/api/tools/album-selections/<int:item_id>")
@login_required
def api_update_album_selection(item_id: int):
    db = _db()
    if not db.query_one("SELECT id FROM album_selections WHERE id = ?", (item_id,)):
        return jsonify({"error": "Album selection not found."}), 404
    p = _json_payload()
    updates, params = ["updated_at = ?"], [utc_now_iso()]
    for f in ("client_name", "client_email", "title", "notes", "status"):
        if f in p:
            updates.append(f"{f} = ?")
            params.append(str(p[f] or "").strip())
    if "photo_ids" in p:
        clean_ids = [int(pid) for pid in (p.get("photo_ids") or []) if str(pid).isdigit()]
        updates.append("photo_ids_json = ?")
        params.append(json.dumps(clean_ids))
    params.append(item_id)
    db.execute(f"UPDATE album_selections SET {', '.join(updates)} WHERE id = ?", params)
    row = db.query_one("SELECT * FROM album_selections WHERE id = ?", (item_id,))
    assert row is not None
    row["photo_ids"] = json.loads(row.get("photo_ids_json") or "[]")
    return jsonify({"album_selection": row})


@tools_bp.delete("/api/tools/album-selections/<int:item_id>")
@login_required
def api_delete_album_selection(item_id: int):
    return _delete_by_id("album_selections", item_id)


@tools_bp.get("/api/tools/reviews")
@login_required
def api_list_reviews():
    rows = _db().query_all(
        """
        SELECT r.*, e.title AS event_title
        FROM reviews r
        LEFT JOIN events e ON e.id = r.event_id
        ORDER BY r.id DESC
        """
    )
    for r in rows:
        r["featured"] = bool(r["featured"])
        r["approved"] = bool(r["approved"])
    return jsonify({"reviews": rows})


@tools_bp.post("/api/tools/reviews")
@login_required
def api_create_review():
    p = _json_payload()
    reviewer = str(p.get("reviewer_name") or "").strip()
    comment = str(p.get("comment") or "").strip()
    if not reviewer or not comment:
        return jsonify({"error": "Reviewer name and comment are required."}), 400
    rating = max(1, min(5, int(p.get("rating") or 5)))
    event_id = int(p["event_id"]) if str(p.get("event_id") or "").isdigit() else None
    new_id = _db().insert(
        """
        INSERT INTO reviews (event_id, reviewer_name, rating, comment, featured, approved, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            event_id,
            reviewer,
            rating,
            comment,
            1 if p.get("featured") else 0,
            1 if p.get("approved", True) else 0,
            utc_now_iso(),
        ),
    )
    row = _db().query_one("SELECT * FROM reviews WHERE id = ?", (new_id,))
    assert row is not None
    row["featured"] = bool(row["featured"])
    row["approved"] = bool(row["approved"])
    return jsonify({"review": row}), 201


@tools_bp.patch("/api/tools/reviews/<int:item_id>")
@login_required
def api_update_review(item_id: int):
    db = _db()
    if not db.query_one("SELECT id FROM reviews WHERE id = ?", (item_id,)):
        return jsonify({"error": "Review not found."}), 404
    p = _json_payload()
    updates, params = [], []
    if "reviewer_name" in p:
        updates.append("reviewer_name = ?")
        params.append(str(p["reviewer_name"] or "").strip())
    if "comment" in p:
        updates.append("comment = ?")
        params.append(str(p["comment"] or "").strip())
    if "rating" in p:
        updates.append("rating = ?")
        params.append(max(1, min(5, int(p["rating"]))))
    for b in ("featured", "approved"):
        if b in p:
            updates.append(f"{b} = ?")
            params.append(1 if bool(p[b]) else 0)
    if updates:
        params.append(item_id)
        db.execute(f"UPDATE reviews SET {', '.join(updates)} WHERE id = ?", params)
    row = db.query_one("SELECT * FROM reviews WHERE id = ?", (item_id,))
    assert row is not None
    row["featured"] = bool(row["featured"])
    row["approved"] = bool(row["approved"])
    return jsonify({"review": row})


@tools_bp.delete("/api/tools/reviews/<int:item_id>")
@login_required
def api_delete_review(item_id: int):
    return _delete_by_id("reviews", item_id)


# --- Account Password & Authorized Studio Users ---


@tools_bp.post("/api/tools/account/password")
@login_required
def api_update_password():
    db = _db()
    user = get_current_user()
    assert user is not None
    p = _json_payload()
    current_pw = str(p.get("current_password") or "")
    new_pw = str(p.get("new_password") or "")
    if len(new_pw) < 8:
        return jsonify({"error": "New password must be at least 8 characters."}), 400

    supa_auth = get_supabase_auth()
    if supa_auth is not None and user.get("auth_provider") == "supabase":
        try:
            verified = supa_auth.sign_in_with_password(user["email"], current_pw)
            fresh_token = str(verified.get("access_token") or "")
            supa_auth.update_password(fresh_token, new_pw)
            queue_supabase_auth_cookies(
                fresh_token,
                str(verified.get("refresh_token") or ""),
            )
            return jsonify({"updated": True, "provider": "supabase"})
        except SupabaseAuthError as exc:
            return jsonify({"error": exc.message}), 400

    full_user = db.query_one("SELECT * FROM users WHERE id = ?", (int(user["id"]),))
    if not full_user or not full_user.get("password_hash") or not check_password_hash(full_user["password_hash"], current_pw):
        return jsonify({"error": "Current password is incorrect."}), 400
    db.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (generate_password_hash(new_pw), int(user["id"])),
    )
    return jsonify({"updated": True, "provider": "local"})


@tools_bp.get("/api/tools/studio-users")
@owner_required
def api_list_studio_users():
    rows = _db().query_all(
        "SELECT id, email, name, role, supabase_uid, created_at FROM users ORDER BY id ASC"
    )
    return jsonify({"users": rows})


@tools_bp.post("/api/tools/studio-users")
@owner_required
def api_invite_studio_user():
    db = _db()
    p = _json_payload()
    email = str(p.get("email") or "").strip().lower()
    name = str(p.get("name") or "").strip() or (email.split("@")[0] if email else "")
    role = str(p.get("role") or "member").strip().lower()
    if role not in ("owner", "member"):
        role = "member"
    if not email or "@" not in email:
        return jsonify({"error": "Valid email is required."}), 400

    existing = db.query_one("SELECT id FROM users WHERE LOWER(email) = ?", (email,))
    if existing:
        db.execute(
            "UPDATE users SET name = ?, role = ? WHERE id = ?",
            (name, role, int(existing["id"])),
        )
        row = db.query_one(
            "SELECT id, email, name, role, supabase_uid, created_at FROM users WHERE id = ?",
            (int(existing["id"]),),
        )
        return jsonify({"user": row}), 200

    new_id = db.insert(
        """
        INSERT INTO users (email, name, password_hash, role, created_at)
        VALUES (?, ?, '', ?, ?)
        """,
        (email, name, role, utc_now_iso()),
    )
    row = db.query_one(
        "SELECT id, email, name, role, supabase_uid, created_at FROM users WHERE id = ?",
        (new_id,),
    )
    return jsonify({"user": row}), 201


@tools_bp.delete("/api/tools/studio-users/<int:user_id>")
@owner_required
def api_remove_studio_user(user_id: int):
    me = get_current_user()
    if me and int(me["id"]) == user_id:
        return jsonify({"error": "You cannot remove your own currently signed-in account."}), 400
    return _delete_by_id("users", user_id)
