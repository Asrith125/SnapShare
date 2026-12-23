"""Database schema initialization and default studio bootstrap."""

from __future__ import annotations

from werkzeug.security import generate_password_hash

from snapshare.config import AppConfig
from snapshare.db import Database, utc_now_iso


def init_schema(db: Database, config: AppConfig) -> None:
    """Create database tables if absent and seed initial studio owner & settings."""
    pk = (
        "INTEGER PRIMARY KEY AUTOINCREMENT"
        if db.backend == "sqlite"
        else "SERIAL PRIMARY KEY"
    )
    blob = "BLOB" if db.backend == "sqlite" else "BYTEA"

    statements = [
        f"""
        CREATE TABLE IF NOT EXISTS users (
            id {pk},
            email TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            password_hash TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL DEFAULT 'owner',
            supabase_uid TEXT UNIQUE,
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS studio_settings (
            id {pk},
            studio_name TEXT NOT NULL,
            tagline TEXT NOT NULL,
            primary_color TEXT NOT NULL DEFAULT '#18312A',
            accent_color TEXT NOT NULL DEFAULT '#1E5B4B',
            logo_path TEXT NOT NULL DEFAULT '',
            website_url TEXT NOT NULL DEFAULT '',
            contact_email TEXT NOT NULL DEFAULT '',
            contact_phone TEXT NOT NULL DEFAULT '',
            instagram_handle TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS events (
            id {pk},
            slug TEXT NOT NULL UNIQUE,
            guest_token TEXT NOT NULL UNIQUE,
            archive_token TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'Wedding',
            event_date TEXT NOT NULL DEFAULT '',
            venue TEXT NOT NULL DEFAULT '',
            client_name TEXT NOT NULL DEFAULT '',
            client_email TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            face_search_enabled INTEGER NOT NULL DEFAULT 1,
            allow_bulk_download INTEGER NOT NULL DEFAULT 1,
            notes TEXT NOT NULL DEFAULT '',
            folder_hint TEXT NOT NULL DEFAULT '',
            archive_path TEXT NOT NULL DEFAULT '',
            archive_ready INTEGER NOT NULL DEFAULT 0,
            owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            closed_at TEXT NOT NULL DEFAULT ''
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_events_owner_id
        ON events (owner_id)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS photos (
            id {pk},
            event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            original_filename TEXT NOT NULL,
            relative_path TEXT NOT NULL,
            file_hash TEXT NOT NULL,
            file_size INTEGER NOT NULL,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            original_path TEXT NOT NULL,
            preview_path TEXT NOT NULL,
            thumb_path TEXT NOT NULL,
            captured_at TEXT NOT NULL DEFAULT '',
            uploaded_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'manual_import',
            status TEXT NOT NULL DEFAULT 'published',
            in_portfolio INTEGER NOT NULL DEFAULT 0,
            face_indexed INTEGER NOT NULL DEFAULT 0,
            face_count INTEGER NOT NULL DEFAULT 0
        )
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_photos_event_hash
        ON photos (event_id, file_hash)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_photos_event_id
        ON photos (event_id, id)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_photos_portfolio
        ON photos (in_portfolio, status)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS photo_faces (
            id {pk},
            photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
            event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            bbox_json TEXT NOT NULL,
            confidence REAL NOT NULL DEFAULT 0.0,
            embedding_blob {blob} NOT NULL,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_photo_faces_event_id
        ON photo_faces (event_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_photo_faces_photo_id
        ON photo_faces (photo_id)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS bookings (
            id {pk},
            title TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'Wedding',
            booking_date TEXT NOT NULL,
            start_time TEXT NOT NULL DEFAULT '',
            end_time TEXT NOT NULL DEFAULT '',
            venue TEXT NOT NULL DEFAULT '',
            client_name TEXT NOT NULL,
            client_contact TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'confirmed',
            linked_event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_bookings_linked_event_id
        ON bookings (linked_event_id)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS quotes (
            id {pk},
            quote_number TEXT NOT NULL UNIQUE,
            client_name TEXT NOT NULL,
            client_email TEXT NOT NULL DEFAULT '',
            event_title TEXT NOT NULL,
            event_date TEXT NOT NULL DEFAULT '',
            items_json TEXT NOT NULL DEFAULT '[]',
            subtotal REAL NOT NULL DEFAULT 0.0,
            tax_amount REAL NOT NULL DEFAULT 0.0,
            total_amount REAL NOT NULL DEFAULT 0.0,
            currency TEXT NOT NULL DEFAULT 'USD',
            status TEXT NOT NULL DEFAULT 'draft',
            valid_until TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS payments (
            id {pk},
            quote_id INTEGER REFERENCES quotes(id) ON DELETE SET NULL,
            booking_id INTEGER REFERENCES bookings(id) ON DELETE SET NULL,
            client_name TEXT NOT NULL,
            amount REAL NOT NULL DEFAULT 0.0,
            currency TEXT NOT NULL DEFAULT 'USD',
            method TEXT NOT NULL DEFAULT 'bank_transfer',
            reference TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded',
            paid_at TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_payments_quote_id
        ON payments (quote_id)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_payments_booking_id
        ON payments (booking_id)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS team_members (
            id {pk},
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            email TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            availability TEXT NOT NULL DEFAULT 'available',
            rate_notes TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS enquiries (
            id {pk},
            client_name TEXT NOT NULL,
            client_email TEXT NOT NULL DEFAULT '',
            client_phone TEXT NOT NULL DEFAULT '',
            event_type TEXT NOT NULL DEFAULT 'Wedding',
            event_date TEXT NOT NULL DEFAULT '',
            venue TEXT NOT NULL DEFAULT '',
            budget TEXT NOT NULL DEFAULT '',
            message TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'new',
            created_at TEXT NOT NULL
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS album_selections (
            id {pk},
            event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
            client_name TEXT NOT NULL,
            client_email TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL,
            photo_ids_json TEXT NOT NULL DEFAULT '[]',
            notes TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'submitted',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_album_selections_event_id
        ON album_selections (event_id)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS reviews (
            id {pk},
            event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
            reviewer_name TEXT NOT NULL,
            rating INTEGER NOT NULL DEFAULT 5,
            comment TEXT NOT NULL,
            featured INTEGER NOT NULL DEFAULT 0,
            approved INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_reviews_event_id
        ON reviews (event_id)
        """,
    ]
    if db.backend == "postgresql":
        statements.append(
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS supabase_uid TEXT UNIQUE"
        )
        statements.append(
            """
            DO $$
            DECLARE
                tbl text;
                has_anon boolean := EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon');
                has_auth boolean := EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated');
                tbls text[] := ARRAY[
                    'users', 'studio_settings', 'events', 'photos', 'photo_faces',
                    'bookings', 'quotes', 'payments', 'team_members', 'enquiries',
                    'album_selections', 'reviews'
                ];
            BEGIN
                IF has_anon OR has_auth THEN
                    FOREACH tbl IN ARRAY tbls LOOP
                        EXECUTE 'ALTER TABLE ' || quote_ident(current_schema()) || '.' || quote_ident(tbl) || ' ENABLE ROW LEVEL SECURITY';
                        IF has_anon THEN
                            EXECUTE 'REVOKE ALL ON TABLE ' || quote_ident(current_schema()) || '.' || quote_ident(tbl) || ' FROM anon';
                        END IF;
                        IF has_auth THEN
                            EXECUTE 'REVOKE ALL ON TABLE ' || quote_ident(current_schema()) || '.' || quote_ident(tbl) || ' FROM authenticated';
                        END IF;
                    END LOOP;
                END IF;
            END $$
            """
        )
    db.executescript(statements)

    if db.backend == "sqlite":
        cols = {r["name"] for r in db.query_all("PRAGMA table_info(users)")}
        if "supabase_uid" not in cols:
            db.execute("ALTER TABLE users ADD COLUMN supabase_uid TEXT")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_supabase_uid ON users (supabase_uid)"
            )

    now = utc_now_iso()
    user_count_row = db.query_one("SELECT COUNT(*) AS cnt FROM users")
    if not user_count_row or int(user_count_row["cnt"]) == 0:
        db.insert(
            """
            INSERT INTO users (email, name, password_hash, role, created_at)
            VALUES (?, ?, ?, 'owner', ?)
            """,
            (
                config.default_studio_email,
                "Lead Photographer",
                generate_password_hash(config.default_studio_password),
                now,
            ),
        )

    settings_row = db.query_one("SELECT id FROM studio_settings LIMIT 1")
    if not settings_row:
        db.insert(
            """
            INSERT INTO studio_settings (
                studio_name, tagline, primary_color, accent_color,
                contact_email, updated_at
            ) VALUES (?, ?, '#18312A', '#1E5B4B', ?, ?)
            """,
            (
                config.default_studio_name,
                "Live event galleries, automatic folder sync, and AI selfie discovery.",
                config.default_studio_email,
                now,
            ),
        )
