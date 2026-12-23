# SnapShare AI

Event photography workspace for live camera-folder syncing, QR-code guest galleries, AI selfie photo discovery, owner archives, and daily studio management.

## Features

- **Automatic Camera Folder Sync** (`/studio`): Browser File System Access API (`showDirectoryPicker`) recursively watches a tethered camera save folder and subfolders, waits for JPG writes to finish settling, verifies server publication via `/api/events/<id>/sync-manifest` before skipping, and persists folder access in IndexedDB across refreshes.
- **Manual JPEG Intake**: Drag-and-drop or multi-file JPEG upload directly inside Studio.
- **Live Guest Gallery & QR** (`/g/<guest_token>`): Mobile-friendly gallery that automatically checks for new photos while open, supports multi-photo ZIP download and Download All, and expires guest access automatically when the photographer closes the event.
- **AI Selfie Search ("Find my photos")**: Powered by OpenCV YuNet face detection and SFace 128-D cosine embeddings when face models are present in `FACE_MODELS_DIR` (degrades gracefully if unavailable).
- **Event Owner Archive** (`/archive/<archive_token>`): Closing an event prepares a full-resolution ZIP archive with `event-manifest.json` while expiring guest QR access. Reopening restores guest access.
- **Studio Management Tools** (`/studio/tools`):
  - **01 Calendar**: Bookings & event date tracking
  - **02 Quotes & Payments**: Itemized client quotes & payment ledger
  - **03 Team & Enquiries**: Studio crew roster & incoming client enquiries (including public enquiry intake on `/portfolio`)
  - **04 Branding & Portfolio**: Custom studio colors, logo upload, and portfolio photo curation
  - **05 Album Selections & Reviews**: Client favorite lists & testimonial moderation
  - **06 Readiness & Account**: Live `/api/health` diagnostics & password management

## Local Setup

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
# source .venv/bin/activate

pip install -r requirements.txt
python scripts/download_face_models.py
python app.py
```

Open `http://127.0.0.1:5000` and sign in at `/login` (default local credentials: `studio@snapshare.local` / `snapshare-studio`, configurable via `STUDIO_EMAIL` and `STUDIO_PASSWORD`).

## Free Persistent Hosting (Render Free + Supabase Free — \$0, No Card)

To keep both your **database** and **uploaded photos** permanently across Render restarts/redeploys for free:

1. Create a free project at **supabase.com** (includes PostgreSQL + 1 GB Storage without a credit card).
2. Copy the PostgreSQL connection string (`DATABASE_URL`), Project URL (`SUPABASE_URL`), Publishable key (`SUPABASE_PUBLISHABLE_KEY`), and `service_role` key (`SUPABASE_SERVICE_ROLE_KEY`).
3. Deploy this repository on **Render Free** via [render.yaml](render.yaml), then add those 4 variables in Render Dashboard → **Environment**:
   - `DATABASE_URL` = Supabase PostgreSQL Transaction Pooler URL
   - `SUPABASE_URL` = `https://<project-ref>.supabase.co`
   - `SUPABASE_PUBLISHABLE_KEY` = Supabase `sb_publishable_...` key (enables Supabase Auth + JWKS JWT route protection)
   - `SUPABASE_SERVICE_ROLE_KEY` = Supabase `service_role` key (SnapShare auto-creates the private `snapshare-media` bucket)
   - *(Optional)* `STUDIO_ADMIN_EMAILS` = comma-separated photographer emails allowed to sign in as Studio owners via Supabase Auth
4. Verify `GET /api/health` reports `auth.provider: "supabase"`, `database.backend: "postgresql"`, and `media_storage.backend: "supabase"`.

*(Without `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY`, SnapShare stores photos locally in `MEDIA_DIR`, which resets on Render Free restarts.)*

## Pre-Event Readiness Trial

1. Create a test event in Studio and select your camera's tethered save folder.
2. Drop or shoot sample JPGs (including subfolders) and confirm settling, upload, and verification in Studio.
3. Scan the event QR code on a real guest phone browser and verify live gallery updates, ZIP downloads, and AI selfie search with consenting participants.
4. Close the event to verify guest access expires and the owner archive ZIP downloads cleanly.
