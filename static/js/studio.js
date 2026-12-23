/**
 * SnapShare Studio Workspace Controller
 */
(function () {
  "use strict";

  const boot = window.STUDIO_BOOT || { events: [], activeEventId: null };
  let events = boot.events || [];
  let activeEventId = boot.activeEventId || (events[0] ? events[0].id : null);
  let activePhotos = [];
  let lightboxList = [];
  let lightboxIndex = 0;
  let eventFilter = "all";
  let eventSearch = "";
  let photoFilter = "all";
  let photoSearch = "";
  let selectedPhotoIds = new Set();
  let faceModelsAvailable = false;
  let pendingFaceTimer = null;

  const el = (id) => document.getElementById(id);

  const syncEngine = new window.SnapFolderSyncEngine({
    onStateChange: renderSyncState,
    onPhotosPublished: () => {
      if (activeEventId) loadEventDetail(activeEventId, true);
    },
    onEventMissing: async () => {
      window.SnapToast(
        "This event was not found on the server (404). Refreshing events list.",
        true
      );
      await refreshEventsList();
      if (!getActiveEvent()) {
        activeEventId = events[0] ? events[0].id : null;
        if (activeEventId) await selectEvent(activeEventId);
        else renderActiveEventHeader(null);
      }
    },
  });

  function getActiveEvent() {
    return events.find((e) => Number(e.id) === Number(activeEventId)) || null;
  }

  function filteredEvents() {
    const q = eventSearch.trim().toLowerCase();
    return events.filter((ev) => {
      if (eventFilter !== "all" && ev.status !== eventFilter) return false;
      if (!q) return true;
      const hay = [ev.title, ev.event_type, ev.venue, ev.client_name]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }

  function renderEventList() {
    const container = el("studio-event-list");
    const countBadge = el("studio-event-count-badge");
    if (countBadge) countBadge.textContent = String(events.length);
    if (!container) return;
    if (!events.length) {
      container.innerHTML =
        '<div class="muted" style="font-size:0.86rem;">No events yet. Create your first event to start syncing photos.</div>';
      return;
    }
    const visible = filteredEvents();
    if (!visible.length) {
      container.innerHTML =
        '<div class="muted" style="font-size:0.84rem;">No events match the current filter.</div>';
      return;
    }
    container.innerHTML = visible
      .map((ev) => {
        const isActive = Number(ev.id) === Number(activeEventId);
        const statusClass = ev.status === "open" ? "badge-ok" : "badge-warn";
        return `
          <button type="button" class="event-item ${isActive ? "active" : ""}" data-event-id="${ev.id}">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem;">
              <strong style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(ev.title)}</strong>
              <span class="badge ${statusClass}">${ev.status === "open" ? "Live" : "Closed"}</span>
            </div>
            <div class="muted" style="font-size:0.78rem; margin-top:0.25rem;">
              ${escapeHtml(ev.event_type)}${ev.event_date ? " • " + escapeHtml(ev.event_date) : ""} • ${ev.photo_count} photos
            </div>
          </button>
        `;
      })
      .join("");

    container.querySelectorAll(".event-item").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectEvent(Number(btn.dataset.eventId));
      });
    });
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderSyncState(state) {
    const folderLabel = el("sync-folder-name");
    const statusPill = el("sync-status-pill");
    const btnStart = el("btn-sync-toggle");
    const btnScan = el("btn-sync-scan");
    const btnForget = el("btn-sync-forget");
    const resumeBanner = el("sync-resume-banner");
    const resumeFolderSpan = el("sync-resume-folder-name");

    if (folderLabel) {
      folderLabel.textContent = state.folderName || "No folder chosen";
    }
    if (statusPill) {
      if (state.running) {
        statusPill.className = "badge badge-ok";
        statusPill.innerHTML = '<span class="dot-live"></span> Watching folder';
      } else if (state.hasHandle) {
        statusPill.className = "badge";
        statusPill.textContent = "Folder ready (paused)";
      } else {
        statusPill.className = "badge";
        statusPill.textContent = "Not watching";
      }
    }
    if (btnStart) {
      btnStart.disabled = !state.hasHandle;
      btnStart.textContent = state.running ? "Stop Sync" : "Start Sync";
    }
    if (btnScan) btnScan.disabled = !state.hasHandle || state.scanning;
    if (btnForget) btnForget.disabled = !state.hasHandle && state.resumeStatus !== "needs_permission";

    if (resumeBanner) {
      if (state.resumeStatus === "needs_permission") {
        resumeBanner.style.display = "flex";
        if (resumeFolderSpan) resumeFolderSpan.textContent = state.folderName || "previous folder";
      } else {
        resumeBanner.style.display = "none";
      }
    }

    if (el("stat-discovered")) el("stat-discovered").textContent = state.stats.discovered;
    if (el("stat-settling")) el("stat-settling").textContent = state.stats.settling;
    if (el("stat-uploaded")) el("stat-uploaded").textContent = state.stats.uploaded;
    if (el("stat-skipped")) el("stat-skipped").textContent = state.stats.skipped;

    const feedEl = el("sync-feed");
    if (feedEl) {
      if (!state.feed.length) {
        feedEl.innerHTML = '<div class="muted">Select your camera save folder to watch existing and incoming JPGs.</div>';
      } else {
        feedEl.innerHTML = state.feed
          .map(
            (row) => `
          <div class="sync-feed-row">
            <span style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
              <strong>${escapeHtml(row.relativePath)}</strong>
              <span class="muted"> — ${escapeHtml(row.detail)}</span>
            </span>
            <span class="muted" style="white-space:nowrap;">${escapeHtml(row.statusLabel)} · ${escapeHtml(row.at)}</span>
          </div>
        `
          )
          .join("");
      }
    }
  }

  function renderActiveEventHeader(ev) {
    const emptyState = el("studio-empty-state");
    const workspace = el("studio-event-workspace");
    if (!ev) {
      if (emptyState) emptyState.style.display = "block";
      if (workspace) workspace.style.display = "none";
      return;
    }
    if (emptyState) emptyState.style.display = "none";
    if (workspace) workspace.style.display = "block";

    el("ev-title").textContent = ev.title;
    el("ev-subtitle").textContent =
      [ev.event_type, ev.event_date, ev.venue, ev.client_name].filter(Boolean).join(" • ") ||
      "Live event gallery";

    const statusBadge = el("ev-status-badge");
    if (ev.status === "open") {
      statusBadge.className = "badge badge-ok";
      statusBadge.textContent = "Open • Guest link active";
      el("btn-close-event").style.display = "inline-flex";
      el("btn-reopen-event").style.display = "none";
      el("guest-expired-note").style.display = "none";
    } else {
      statusBadge.className = "badge badge-warn";
      statusBadge.textContent = "Closed • Guest link expired";
      el("btn-close-event").style.display = "none";
      el("btn-reopen-event").style.display = "inline-flex";
      el("guest-expired-note").style.display = "block";
    }

    el("ev-photo-count").textContent = ev.photo_count;
    el("ev-face-count").textContent = ev.total_faces;
    el("toggle-face-search").checked = Boolean(ev.face_search_enabled);
    el("toggle-bulk-download").checked = Boolean(ev.allow_bulk_download);

    // Guest QR & Link
    el("guest-link-input").value = ev.guest_url;
    el("btn-open-guest").href = ev.guest_path;
    el("btn-download-qr").href = ev.qr_url + "?download=1";
    el("event-qr-img").src = ev.qr_url + "?t=" + Date.now();

    // Archive controls
    el("btn-download-archive").href = ev.archive_download_url;
    el("archive-link-input").value = ev.archive_url;
    el("btn-open-archive").href = ev.archive_url;
    el("archive-status-text").textContent =
      ev.status === "closed"
        ? "Event closed — Owner archive ready for download and sharing."
        : "Event is open. Close the event to expire guest access and prepare the owner archive.";
  }

  function filteredPhotos() {
    const q = photoSearch.trim().toLowerCase();
    return activePhotos.filter((p) => {
      if (photoFilter === "portfolio" && !p.in_portfolio) return false;
      if (photoFilter === "faces" && (!p.face_indexed || Number(p.face_count) <= 0)) return false;
      if (photoFilter === "no_faces" && Number(p.face_count) > 0) return false;
      if (!q) return true;
      return (p.relative_path || p.original_filename || "").toLowerCase().includes(q);
    });
  }

  function updateBulkActionButtons() {
    const hasSel = selectedPhotoIds.size > 0;
    const toggleIds = [
      "btn-studio-bulk-star",
      "btn-studio-bulk-unstar",
      "btn-studio-bulk-delete",
      "btn-studio-clear-sel",
    ];
    for (const id of toggleIds) {
      const node = el(id);
      if (node) node.style.display = hasSel ? "inline-flex" : "none";
    }
    const delBtn = el("btn-studio-bulk-delete");
    if (delBtn && hasSel) {
      delBtn.textContent = `Delete (${selectedPhotoIds.size})`;
    }
  }

  function renderPhotoGrid() {
    const grid = el("studio-photo-grid");
    updateBulkActionButtons();
    if (!grid) return;
    if (!activePhotos.length) {
      grid.innerHTML =
        '<div class="card" style="grid-column:1/-1;"><p class="muted" style="margin:0;">No photos published in this event yet. Start Folder Sync or drop JPEG photos above.</p></div>';
      return;
    }

    const list = filteredPhotos();
    if (!list.length) {
      grid.innerHTML =
        '<div class="card" style="grid-column:1/-1;"><p class="muted" style="margin:0;">No photos match the current search or filter.</p></div>';
      return;
    }

    grid.innerHTML = list
      .map((p, idx) => {
        const starText = p.in_portfolio ? "★ In Portfolio" : "☆ Portfolio";
        const starCls = p.in_portfolio ? "btn-accent" : "btn-outline";
        const faceBadge = p.face_indexed
          ? `<span class="badge">${p.face_count} face${p.face_count === 1 ? "" : "s"}</span>`
          : faceModelsAvailable
          ? '<span class="badge badge-warn">Indexing faces...</span>'
          : '<span class="badge">No face index</span>';
        const isSel = selectedPhotoIds.has(p.id);
        return `
          <div class="photo-card ${isSel ? "selected" : ""}">
            <button type="button" class="photo-select-pill ${isSel ? "active" : ""}" data-studio-sel-id="${p.id}">
              ${isSel ? "✓ Selected" : "Select"}
            </button>
            <div class="photo-thumb-wrap" data-lb-idx="${idx}">
              <img src="${p.thumb_url}" alt="${escapeHtml(p.original_filename)}" loading="lazy">
            </div>
            <div style="padding:0.55rem 0.7rem; display:flex; flex-direction:column; gap:0.4rem;">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:0.35rem;">
                <span class="photo-name" title="${escapeHtml(p.relative_path)}">${escapeHtml(p.relative_path)}</span>
              </div>
              <div style="display:flex; justify-content:space-between; align-items:center; gap:0.35rem; flex-wrap:wrap;">
                ${faceBadge}
                <div style="display:flex; gap:0.3rem;">
                  <button type="button" class="btn btn-sm ${starCls}" data-portfolio-id="${p.id}" data-in-portfolio="${p.in_portfolio ? "1" : "0"}">${starText}</button>
                  <button type="button" class="btn btn-sm btn-danger" data-delete-id="${p.id}">Delete</button>
                </div>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    grid.querySelectorAll("[data-studio-sel-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const pid = Number(btn.dataset.studioSelId);
        if (selectedPhotoIds.has(pid)) selectedPhotoIds.delete(pid);
        else selectedPhotoIds.add(pid);
        renderPhotoGrid();
      });
    });

    grid.querySelectorAll("[data-lb-idx]").forEach((node) => {
      node.addEventListener("click", () => openLightbox(Number(node.dataset.lbIdx), list));
    });
    grid.querySelectorAll("[data-portfolio-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = Number(btn.dataset.portfolioId);
        const nextVal = btn.dataset.inPortfolio !== "1";
        await togglePortfolioState(pid, nextVal);
      });
    });
    grid.querySelectorAll("[data-delete-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!confirm("Delete this photo from the event and media directory?")) return;
        const pid = Number(btn.dataset.deleteId);
        const res = await fetch("/api/photos/" + pid, { method: "DELETE" });
        if (res.ok) {
          selectedPhotoIds.delete(pid);
          activePhotos = activePhotos.filter((x) => x.id !== pid);
          renderPhotoGrid();
          await refreshEventsList();
          window.SnapToast("Photo deleted");
        }
      });
    });
  }

  async function togglePortfolioState(pid, nextVal) {
    const res = await fetch("/api/photos/" + pid, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ in_portfolio: nextVal }),
    });
    if (res.ok) {
      const data = await res.json();
      const target = activePhotos.find((x) => x.id === pid);
      if (target) target.in_portfolio = data.photo.in_portfolio;
      renderPhotoGrid();
      syncLightboxPortfolioBtn();
      window.SnapToast(nextVal ? "Added to Studio Portfolio" : "Removed from Portfolio");
    }
  }

  function syncLightboxPortfolioBtn() {
    const btn = el("studio-lb-portfolio");
    const p = lightboxList[lightboxIndex];
    if (!btn || !p) return;
    btn.textContent = p.in_portfolio ? "★ In Portfolio" : "☆ Portfolio";
    btn.className = "btn btn-sm " + (p.in_portfolio ? "btn-accent" : "btn-ghost-light");
  }

  function openLightbox(idx, sourceList) {
    lightboxList = sourceList || filteredPhotos();
    if (!lightboxList.length) return;
    lightboxIndex = (idx + lightboxList.length) % lightboxList.length;
    const p = lightboxList[lightboxIndex];
    el("studio-lb-img").src = p.preview_url;
    el("studio-lb-title").textContent = p.relative_path;
    const metaEl = el("studio-lb-meta");
    if (metaEl) {
      const mb = (Number(p.file_size || 0) / (1024 * 1024)).toFixed(2);
      metaEl.textContent =
        `${lightboxIndex + 1} of ${lightboxList.length} • ${p.width}×${p.height} • ${mb} MB • ${p.face_count} face(s)` +
        (p.captured_at ? ` • ${p.captured_at}` : "");
    }
    el("studio-lb-download").href = p.original_url;
    syncLightboxPortfolioBtn();
    el("studio-lightbox").classList.add("open");
  }

  async function refreshEventsList() {
    const res = await fetch("/api/events", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    events = data.events || [];
    renderEventList();
    const cur = getActiveEvent();
    if (cur) renderActiveEventHeader(cur);
  }

  async function loadEventDetail(eventId, skipSyncReset) {
    const res = await fetch("/api/events/" + eventId, { cache: "no-store" });
    if (!res.ok) {
      if (res.status === 404) {
        events = events.filter((e) => Number(e.id) !== Number(eventId));
        activeEventId = events[0] ? events[0].id : null;
        renderEventList();
        if (activeEventId) {
          await selectEvent(activeEventId);
        } else {
          renderActiveEventHeader(null);
        }
        window.SnapToast("Event no longer exists — create a new event or select another.", true);
      }
      return;
    }
    const data = await res.json();
    faceModelsAvailable = Boolean(data.face_status && data.face_status.available);
    const idx = events.findIndex((e) => Number(e.id) === Number(eventId));
    if (idx >= 0) events[idx] = data.event;
    else events.unshift(data.event);
    activePhotos = data.photos || [];
    renderEventList();
    renderActiveEventHeader(data.event);
    renderPhotoGrid();
    if (!skipSyncReset) {
      await syncEngine.setEvent(eventId);
    }

    if (pendingFaceTimer) {
      clearTimeout(pendingFaceTimer);
      pendingFaceTimer = null;
    }
    if (faceModelsAvailable && activePhotos.some((p) => !p.face_indexed)) {
      pendingFaceTimer = setTimeout(() => {
        if (Number(activeEventId) === Number(eventId)) {
          loadEventDetail(eventId, true);
        }
      }, 2500);
    }
  }

  async function selectEvent(eventId) {
    activeEventId = eventId;
    selectedPhotoIds.clear();
    const url = new URL(window.location.href);
    url.searchParams.set("event", String(eventId));
    window.history.replaceState({}, "", url.toString());
    await loadEventDetail(eventId, false);
  }

  async function runBulkPhotoAction(action) {
    if (!activeEventId || !selectedPhotoIds.size) return;
    const ids = Array.from(selectedPhotoIds);
    if (action === "delete" && !confirm(`Permanently delete ${ids.length} selected photo(s)?`)) {
      return;
    }
    const res = await fetch("/api/events/" + activeEventId + "/photos/bulk", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, photo_ids: ids }),
    });
    const data = await res.json();
    if (!res.ok) {
      window.SnapToast(data.error || "Bulk photo action failed.", true);
      return;
    }
    if (action === "delete") {
      selectedPhotoIds.clear();
      window.SnapToast(`Deleted ${data.deleted || ids.length} photo(s).`);
    } else if (action === "portfolio_add") {
      window.SnapToast(`Added ${ids.length} photo(s) to Studio Portfolio.`);
    } else {
      window.SnapToast(`Removed ${ids.length} photo(s) from Portfolio.`);
    }
    await loadEventDetail(activeEventId, true);
  }

  async function uploadManualFiles(fileList) {
    if (!activeEventId || !fileList || !fileList.length) return;
    const jpgs = Array.from(fileList).filter((f) => /\.(jpe?g)$/i.test(f.name));
    if (!jpgs.length) {
      window.SnapToast("Only JPG / JPEG files can be imported.", true);
      return;
    }
    const statusEl = el("manual-upload-status");
    const progWrap = el("manual-upload-progress-wrap");
    const progFill = el("manual-upload-progress-fill");
    if (progWrap) progWrap.style.display = "block";
    if (progFill) progFill.style.width = "0%";

    let okCount = 0;
    let errCount = 0;
    let doneCount = 0;
    const total = jpgs.length;
    const concurrency = Math.min(3, total);
    let cursor = 0;

    if (statusEl) statusEl.textContent = `Uploading 0 of ${total} JPEG files...`;

    async function worker() {
      while (cursor < total) {
        const file = jpgs[cursor++];
        const fd = new FormData();
        fd.append("file", file, file.name);
        fd.append("relative_path", file.name);
        fd.append("source", "manual_import");
        try {
          const res = await fetch("/api/events/" + activeEventId + "/photos", {
            method: "POST",
            body: fd,
          });
          if (res.ok) okCount += 1;
          else errCount += 1;
        } catch (_) {
          errCount += 1;
        }
        doneCount += 1;
        const pct = Math.round((doneCount / total) * 100);
        if (progFill) progFill.style.width = pct + "%";
        if (statusEl) {
          statusEl.textContent = `Uploading ${doneCount} of ${total} (${pct}%)...`;
        }
      }
    }

    await Promise.all(Array.from({ length: concurrency }, () => worker()));
    if (statusEl) {
      statusEl.textContent =
        "Imported " + okCount + " photo(s)" + (errCount ? ", " + errCount + " failed" : "") + ".";
    }
    setTimeout(() => {
      if (progWrap) progWrap.style.display = "none";
    }, 1200);
    await loadEventDetail(activeEventId, true);
    window.SnapToast("Imported " + okCount + " photo(s)");
  }

  // Event Listeners
  el("btn-new-event-open")?.addEventListener("click", () => {
    el("new-event-modal").classList.add("open");
  });
  el("btn-new-event-open-empty")?.addEventListener("click", () => {
    el("new-event-modal").classList.add("open");
  });

  el("create-event-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());
    payload.face_search_enabled = e.target.face_search_enabled.checked;
    payload.allow_bulk_download = e.target.allow_bulk_download.checked;
    const res = await fetch("/api/events", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      window.SnapToast(data.error || "Could not create event", true);
      return;
    }
    e.target.reset();
    el("new-event-modal").classList.remove("open");
    events.unshift(data.event);
    await selectEvent(data.event.id);
    window.SnapToast("Event created: " + data.event.title);
  });

  el("btn-choose-folder")?.addEventListener("click", async () => {
    try {
      await syncEngine.chooseFolder();
    } catch (err) {
      window.SnapToast(err.message || "Could not select folder", true);
    }
  });

  el("btn-sync-toggle")?.addEventListener("click", async () => {
    if (syncEngine.running) syncEngine.stop(true);
    else await syncEngine.start();
  });

  el("btn-sync-scan")?.addEventListener("click", () => syncEngine.scanOnce(true));
  el("btn-sync-forget")?.addEventListener("click", () => syncEngine.forgetFolder());
  el("btn-sync-resume")?.addEventListener("click", async () => {
    const ok = await syncEngine.resumeSavedFolder();
    if (!ok) window.SnapToast("Folder access was not granted.", true);
  });

  el("fallback-folder-input")?.addEventListener("change", async (e) => {
    try {
      await syncEngine.uploadFallbackFiles(e.target.files);
    } catch (err) {
      window.SnapToast(err.message, true);
    } finally {
      e.target.value = "";
    }
  });

  // Manual JPEG import
  const dropzone = el("manual-dropzone");
  const manualInput = el("manual-jpeg-input");
  dropzone?.addEventListener("click", () => manualInput?.click());
  dropzone?.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone?.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone?.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    uploadManualFiles(e.dataTransfer.files);
  });
  manualInput?.addEventListener("change", (e) => {
    uploadManualFiles(e.target.files);
    e.target.value = "";
  });

  // Toggles & Actions
  el("toggle-face-search")?.addEventListener("change", async (e) => {
    if (!activeEventId) return;
    await fetch("/api/events/" + activeEventId, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ face_search_enabled: e.target.checked }),
    });
    window.SnapToast("AI selfie search " + (e.target.checked ? "enabled" : "disabled"));
  });

  el("toggle-bulk-download")?.addEventListener("change", async (e) => {
    if (!activeEventId) return;
    await fetch("/api/events/" + activeEventId, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ allow_bulk_download: e.target.checked }),
    });
    window.SnapToast("Guest Download All " + (e.target.checked ? "enabled" : "disabled"));
  });

  el("btn-close-event")?.addEventListener("click", async () => {
    if (!activeEventId) return;
    if (!confirm("Close this event? Guest QR access will expire and the owner ZIP archive will be prepared.")) return;
    const res = await fetch("/api/events/" + activeEventId + "/close", { method: "POST" });
    if (res.ok) {
      await loadEventDetail(activeEventId, true);
      window.SnapToast("Event closed and owner archive prepared.");
    }
  });

  el("btn-reopen-event")?.addEventListener("click", async () => {
    if (!activeEventId) return;
    const res = await fetch("/api/events/" + activeEventId + "/reopen", { method: "POST" });
    if (res.ok) {
      await loadEventDetail(activeEventId, true);
      window.SnapToast("Event reopened — guest gallery link is live again.");
    }
  });

  el("btn-delete-event")?.addEventListener("click", async () => {
    const ev = getActiveEvent();
    if (!ev) return;
    if (!confirm(`Permanently delete "${ev.title}" and all its photos?`)) return;
    const res = await fetch("/api/events/" + ev.id, { method: "DELETE" });
    if (res.ok) {
      syncEngine.stop(true);
      events = events.filter((x) => Number(x.id) !== Number(ev.id));
      activeEventId = events[0] ? events[0].id : null;
      renderEventList();
      if (activeEventId) await selectEvent(activeEventId);
      else renderActiveEventHeader(null);
      window.SnapToast("Event deleted.");
    }
  });

  el("btn-reindex-faces")?.addEventListener("click", async () => {
    if (!activeEventId) return;
    const res = await fetch("/api/events/" + activeEventId + "/reindex-faces", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      window.SnapToast(data.error || "Could not re-index faces.", true);
      return;
    }
    await loadEventDetail(activeEventId, true);
    window.SnapToast(`Indexed ${data.total_faces} face(s) across ${data.indexed_photos} photo(s).`);
  });

  async function copyText(inputEl, successMsg) {
    const val = inputEl ? inputEl.value : "";
    if (!val) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(val);
      } else {
        inputEl.select();
        document.execCommand("copy");
      }
      window.SnapToast(successMsg);
    } catch (_) {
      inputEl.select();
      window.SnapToast("Press Ctrl+C to copy link");
    }
  }

  el("btn-copy-guest-link")?.addEventListener("click", () => {
    copyText(el("guest-link-input"), "Guest gallery link copied.");
  });

  el("btn-copy-archive-link")?.addEventListener("click", () => {
    copyText(el("archive-link-input"), "Owner archive link copied.");
  });

  el("studio-lb-prev")?.addEventListener("click", () => openLightbox(lightboxIndex - 1, lightboxList));
  el("studio-lb-next")?.addEventListener("click", () => openLightbox(lightboxIndex + 1, lightboxList));
  el("studio-lb-portfolio")?.addEventListener("click", () => {
    const p = lightboxList[lightboxIndex];
    if (p) togglePortfolioState(p.id, !p.in_portfolio);
  });

  document.addEventListener("keydown", (e) => {
    const lb = el("studio-lightbox");
    if (!lb || !lb.classList.contains("open")) return;
    if (e.key === "ArrowLeft") openLightbox(lightboxIndex - 1, lightboxList);
    else if (e.key === "ArrowRight") openLightbox(lightboxIndex + 1, lightboxList);
  });

  // Sidebar & Photo Filtering
  el("studio-event-search")?.addEventListener("input", (e) => {
    eventSearch = e.target.value || "";
    renderEventList();
  });
  document.querySelectorAll("[data-ev-filter]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("[data-ev-filter]").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      eventFilter = chip.dataset.evFilter || "all";
      renderEventList();
    });
  });

  el("studio-photo-search")?.addEventListener("input", (e) => {
    photoSearch = e.target.value || "";
    renderPhotoGrid();
  });
  document.querySelectorAll("[data-photo-filter]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.querySelectorAll("[data-photo-filter]").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      photoFilter = chip.dataset.photoFilter || "all";
      renderPhotoGrid();
    });
  });

  el("btn-studio-select-all")?.addEventListener("click", () => {
    for (const p of filteredPhotos()) selectedPhotoIds.add(p.id);
    renderPhotoGrid();
  });
  el("btn-studio-clear-sel")?.addEventListener("click", () => {
    selectedPhotoIds.clear();
    renderPhotoGrid();
  });
  el("btn-studio-bulk-star")?.addEventListener("click", () => runBulkPhotoAction("portfolio_add"));
  el("btn-studio-bulk-unstar")?.addEventListener("click", () => runBulkPhotoAction("portfolio_remove"));
  el("btn-studio-bulk-delete")?.addEventListener("click", () => runBulkPhotoAction("delete"));

  // Edit Event Modal
  el("btn-edit-event-open")?.addEventListener("click", () => {
    const ev = getActiveEvent();
    const form = el("edit-event-form");
    if (!ev || !form) return;
    form.title.value = ev.title || "";
    form.event_type.value = ev.event_type || "Wedding";
    form.event_date.value = ev.event_date || "";
    form.venue.value = ev.venue || "";
    form.client_name.value = ev.client_name || "";
    form.client_email.value = ev.client_email || "";
    form.notes.value = ev.notes || "";
    el("edit-event-modal").classList.add("open");
  });

  el("edit-event-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (!activeEventId) return;
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const res = await fetch("/api/events/" + activeEventId, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      window.SnapToast(data.error || "Could not update event details.", true);
      return;
    }
    el("edit-event-modal").classList.remove("open");
    await loadEventDetail(activeEventId, true);
    window.SnapToast("Event details updated.");
  });

  // Printable QR Poster Modal
  el("btn-open-qr-poster")?.addEventListener("click", () => {
    const ev = getActiveEvent();
    if (!ev) return;
    el("poster-event-title").textContent = ev.title;
    el("poster-event-meta").textContent = [ev.event_type, ev.event_date, ev.venue].filter(Boolean).join(" • ");
    el("poster-qr-img").src = ev.qr_url + "?t=" + Date.now();
    el("poster-guest-url").textContent = ev.guest_url;
    el("qr-poster-modal").classList.add("open");
  });
  el("btn-print-qr-poster")?.addEventListener("click", () => window.print());

  // Fast HD Web Sync Toggle
  const fastHdCheckbox = el("toggle-sync-fast-hd");
  if (fastHdCheckbox) {
    const savedFast = localStorage.getItem("snapshare_fast_hd") === "1";
    fastHdCheckbox.checked = savedFast;
    syncEngine.setFastHdMode(savedFast);
    fastHdCheckbox.addEventListener("change", (e) => {
      const enabled = Boolean(e.target.checked);
      localStorage.setItem("snapshare_fast_hd", enabled ? "1" : "0");
      syncEngine.setFastHdMode(enabled);
      window.SnapToast(
        enabled
          ? "Fast HD Web Sync enabled (resizes large JPGs before upload)."
          : "Fast HD Web Sync disabled (uploads original files)."
      );
    });
  }

  // Initial load
  if (!syncEngine.supportsDirectoryPicker()) {
    const note = el("sync-compat-note");
    if (note) note.style.display = "block";
  }
  renderEventList();
  if (activeEventId) {
    loadEventDetail(activeEventId, false);
  } else {
    renderActiveEventHeader(null);
  }
})();
