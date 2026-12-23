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

## Free Cloud Hosting Options (\$0, No Card)

### Option A: Hugging Face Spaces (16 GB RAM, 2 vCPU, Docker — Recommended)
1. Create a new **Docker Space** (Blank) at `https://huggingface.co/new-space` and connect or push this repo (`Dockerfile` exposes port `7860` with OpenCV YuNet+SFace baked in).
2. Under **Space Settings → Variables & Secrets**, add your Supabase credentials (`DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, plus `STUDIO_PASSWORD` and `SECRET_KEY`).

### Option B: Instant Live HTTPS Tunnel from Your Laptop (`cloudflared`)
```powershell
python -m flask --app wsgi:app run --host 0.0.0.0 --port 5000 --no-reload
cloudflared tunnel --url http://127.0.0.1:5000
```

### Option C: Render Free + Supabase Free
See [render.yaml](render.yaml) — add the 4 Supabase environment variables in Render Dashboard → **Environment**.

*(Without `SUPABASE_URL` + `SUPABASE_SERVICE_ROLE_KEY`, SnapShare stores photos locally in `MEDIA_DIR`.)*

## Pre-Event Readiness Trial

1. Create a test event in Studio and select your camera's tethered save folder.
2. Drop or shoot sample JPGs (including subfolders) and confirm settling, upload, and verification in Studio.
3. Scan the event QR code on a real guest phone browser and verify live gallery updates, ZIP downloads, and AI selfie search with consenting participants.
4. Close the event to verify guest access expires and the owner archive ZIP downloads cleanly.
