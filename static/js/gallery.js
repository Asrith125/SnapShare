/**
 * SnapShare Guest Live Gallery + AI Selfie Search Controller
 */
(function () {
  "use strict";

  const boot = window.GALLERY_BOOT || {};
  const guestToken = boot.guestToken;
  const POLL_MS = 4000;

  let allPhotos = [];
  let matchPhotos = null; // null = showing allPhotos; Array = showing selfie matches
  let selectedIds = new Set();
  let selectMode = false;
  let maxPhotoId = 0;
  let lightboxList = [];
  let lightboxIdx = 0;
  let cameraStream = null;
  let searchFilter = "";
  let sortOrder = "newest";
  let selectedOnlyFilter = false;
  let minMatchPct = 36;
  let lastSelfieUrl = null;
  let touchStartX = null;

  const el = (id) => document.getElementById(id);

  function escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function currentDisplayList() {
    let base = matchPhotos !== null
      ? matchPhotos.filter((p) => Math.round((p.match_score || 0) * 100) >= minMatchPct)
      : allPhotos.slice();

    if (selectedOnlyFilter) {
      base = base.filter((p) => selectedIds.has(p.id));
    }
    const q = searchFilter.trim().toLowerCase();
    if (q) {
      base = base.filter((p) => (p.original_filename || "").toLowerCase().includes(q));
    }
    if (matchPhotos === null && sortOrder === "oldest") {
      base.sort((a, b) => a.id - b.id);
    } else if (matchPhotos === null && sortOrder === "newest") {
      base.sort((a, b) => b.id - a.id);
    }
    return base;
  }

  function renderCountLine(visibleCount) {
    const countEl = el("gallery-count-line");
    const selChip = el("btn-filter-selected");
    if (selChip) {
      selChip.textContent = `Selected only (${selectedIds.size})`;
      selChip.classList.toggle("active", selectedOnlyFilter);
    }
    if (!countEl) return;
    if (matchPhotos !== null) {
      countEl.textContent = `${visibleCount} selfie match${visibleCount === 1 ? "" : "es"} shown out of ${allPhotos.length} event photos`;
    } else {
      countEl.textContent = `${allPhotos.length} photo${allPhotos.length === 1 ? "" : "s"} • checks automatically for new shots`;
    }
  }

  function renderSelectionBar() {
    const bar = el("gallery-selection-bar");
    const lbl = el("selected-count-label");
    if (!bar) return;
    if (selectedIds.size > 0) {
      bar.classList.add("visible");
      if (lbl) lbl.textContent = `${selectedIds.size} selected`;
    } else {
      bar.classList.remove("visible");
    }
  }

  function renderGrid() {
    const grid = el("gallery-grid");
    if (!grid) return;
    const list = currentDisplayList();
    renderCountLine(list.length);
    renderSelectionBar();

    if (!list.length) {
      grid.innerHTML =
        matchPhotos !== null
          ? '<div class="card" style="grid-column:1/-1;"><p class="muted" style="margin:0;">No matches exceeded the face similarity threshold. Lower the match slider or try a clearer, well-lit front-facing selfie.</p></div>'
          : allPhotos.length > 0
          ? '<div class="card" style="grid-column:1/-1;"><p class="muted" style="margin:0;">No photos match the active search or selection filter.</p></div>'
          : '<div class="card" style="grid-column:1/-1;"><p class="muted" style="margin:0;">Waiting for the photographer to publish the first photos. Leave this page open — new shots appear automatically.</p></div>';
      return;
    }

    grid.innerHTML = list
      .map((p, idx) => {
        const isSel = selectedIds.has(p.id);
        const matchPill = p.confidence_label
          ? `<span class="photo-match-pill">${escapeHtml(p.confidence_label)} (${Math.round((p.match_score || 0) * 100)}%)</span>`
          : "";
        return `
          <div class="photo-card ${isSel ? "selected" : ""}">
            <button type="button" class="photo-select-pill ${isSel ? "active" : ""}" data-select-id="${p.id}">
              ${isSel ? "✓ Selected" : "Select"}
            </button>
            ${matchPill}
            <div class="photo-thumb-wrap" data-lb-idx="${idx}">
              <img src="${p.thumb_url}" alt="${escapeHtml(p.original_filename)}" loading="lazy">
            </div>
            <div class="photo-meta">
              <span class="photo-name">${escapeHtml(p.original_filename)}</span>
              <a class="btn btn-outline btn-sm" href="${p.original_url}?download=1" download>Save</a>
            </div>
          </div>
        `;
      })
      .join("");

    grid.querySelectorAll("[data-select-id]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        toggleSelect(Number(btn.dataset.selectId));
      });
    });

    grid.querySelectorAll("[data-lb-idx]").forEach((wrap) => {
      wrap.addEventListener("click", () => {
        const idx = Number(wrap.dataset.lbIdx);
        if (selectMode) {
          const item = list[idx];
          if (item) toggleSelect(item.id);
        } else {
          openLightbox(list, idx);
        }
      });
    });
  }

  function toggleSelect(photoId) {
    if (selectedIds.has(photoId)) selectedIds.delete(photoId);
    else selectedIds.add(photoId);
    renderGrid();
  }

  function openLightbox(list, idx) {
    lightboxList = list;
    if (!lightboxList.length) return;
    lightboxIdx = (idx + lightboxList.length) % lightboxList.length;
    const p = lightboxList[lightboxIdx];
    el("gl-img").src = p.preview_url;
    el("gl-title").textContent = p.original_filename;
    const ctr = el("gl-counter");
    if (ctr) ctr.textContent = `${lightboxIdx + 1} of ${lightboxList.length}`;
    el("gl-download").href = p.original_url + "?download=1";
    el("gl-select").textContent = selectedIds.has(p.id) ? "✓ Selected" : "Select";
    el("gallery-lightbox").classList.add("open");
  }

  async function fetchPhotos(initial) {
    const query = initial || maxPhotoId <= 0 ? "" : "?after_id=" + maxPhotoId;
    try {
      const res = await fetch("/api/gallery/" + encodeURIComponent(guestToken) + "/photos" + query, {
        cache: "no-store",
      });
      if (res.status === 410) {
        window.location.reload();
        return;
      }
      if (!res.ok) return;
      const data = await res.json();
      const incoming = data.photos || [];
      if (initial) {
        allPhotos = incoming;
      } else if (incoming.length > 0) {
        const existingIds = new Set(allPhotos.map((p) => p.id));
        const fresh = incoming.filter((p) => !existingIds.has(p.id));
        if (fresh.length > 0) {
          allPhotos = fresh.concat(allPhotos);
          window.SnapToast(`+${fresh.length} new photo${fresh.length === 1 ? "" : "s"} added to gallery`);
        }
      }
      for (const p of allPhotos) {
        if (p.id > maxPhotoId) maxPhotoId = p.id;
      }
      if (initial || incoming.length > 0) {
        renderGrid();
      }
    } catch (_) {
      // Transient offline / network glitch while at venue
    }
  }

  async function submitSelfieBlob(blob, filename) {
    const statusEl = el("selfie-status");
    if (statusEl) statusEl.textContent = "Comparing selfie against indexed event photos...";
    const fd = new FormData();
    fd.append("selfie", blob, filename || "selfie.jpg");
    try {
      const res = await fetch("/api/gallery/" + encodeURIComponent(guestToken) + "/selfie-search", {
        method: "POST",
        body: fd,
      });
      const data = await res.json();
      if (!res.ok) {
        if (statusEl) statusEl.textContent = data.error || "Selfie search failed.";
        window.SnapToast(data.error || "Selfie search failed.", true);
        return;
      }
      matchPhotos = data.matches || [];
      minMatchPct = Math.round((data.threshold || 0.36) * 100);
      const slider = el("selfie-score-slider");
      const scoreLbl = el("selfie-score-label");
      if (slider) {
        slider.min = String(minMatchPct);
        slider.value = String(minMatchPct);
      }
      if (scoreLbl) scoreLbl.textContent = minMatchPct + "%";

      const thumb = el("selfie-preview-thumb");
      if (thumb) {
        if (lastSelfieUrl) URL.revokeObjectURL(lastSelfieUrl);
        lastSelfieUrl = URL.createObjectURL(blob);
        thumb.src = lastSelfieUrl;
        thumb.style.display = "block";
      }

      window.closeSelfieModal();
      const banner = el("selfie-filter-banner");
      if (banner) {
        banner.style.display = "block";
        el("selfie-banner-text").textContent =
          `Found ${matchPhotos.length} possible match${matchPhotos.length === 1 ? "" : "es"} (checked ${data.indexed_faces} indexed face${data.indexed_faces === 1 ? "" : "s"})`;
      }
      renderGrid();
    } catch (err) {
      if (statusEl) statusEl.textContent = "Network error during selfie search.";
    }
  }

  function stopCamera() {
    if (cameraStream) {
      cameraStream.getTracks().forEach((t) => t.stop());
      cameraStream = null;
    }
    const camBox = el("selfie-camera-box");
    if (camBox) camBox.style.display = "none";
  }

  window.closeSelfieModal = function () {
    stopCamera();
    el("selfie-modal")?.classList.remove("open");
  };

  // Controls
  el("btn-toggle-select-mode")?.addEventListener("click", () => {
    selectMode = !selectMode;
    el("btn-toggle-select-mode").textContent = selectMode ? "Done selecting" : "Select photos";
    window.SnapToast(selectMode ? "Tap photos to select them" : "Tap photos to view full screen");
  });

  el("btn-clear-selected")?.addEventListener("click", () => {
    selectedIds.clear();
    renderGrid();
  });

  el("btn-download-selected")?.addEventListener("click", async () => {
    if (!selectedIds.size) return;
    const res = await fetch("/api/gallery/" + encodeURIComponent(guestToken) + "/download-zip", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ photo_ids: Array.from(selectedIds) }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      window.SnapToast(err.error || "Download failed.", true);
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "selected-photos.zip";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  });

  el("btn-open-album-modal")?.addEventListener("click", () => {
    el("album-selection-modal").classList.add("open");
  });

  el("album-selection-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());
    payload.photo_ids = Array.from(selectedIds);
    const res = await fetch("/api/gallery/" + encodeURIComponent(guestToken) + "/album-selection", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      window.SnapToast(data.error || "Could not submit selection.", true);
      return;
    }
    el("album-selection-modal").classList.remove("open");
    window.SnapToast(`Sent ${data.photo_count} album picks to the studio.`);
  });

  el("btn-open-selfie-search")?.addEventListener("click", () => {
    el("selfie-status").textContent = "";
    el("selfie-modal").classList.add("open");
  });

  el("btn-start-camera")?.addEventListener("click", async () => {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      window.SnapToast("Camera access unavailable here — upload a selfie photo instead.", true);
      return;
    }
    try {
      cameraStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 960 }, height: { ideal: 960 } },
        audio: false,
      });
      const video = el("selfie-video");
      video.srcObject = cameraStream;
      el("selfie-camera-box").style.display = "block";
    } catch (err) {
      window.SnapToast("Could not access front camera. Upload a selfie instead.", true);
    }
  });

  el("btn-stop-camera")?.addEventListener("click", stopCamera);

  el("btn-snap-selfie")?.addEventListener("click", () => {
    const video = el("selfie-video");
    if (!video || !video.videoWidth) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    stopCamera();
    canvas.toBlob((blob) => {
      if (blob) submitSelfieBlob(blob, "camera-selfie.jpg");
    }, "image/jpeg", 0.92);
  });

  el("selfie-file-input")?.addEventListener("change", (e) => {
    const file = e.target.files && e.target.files[0];
    if (file) submitSelfieBlob(file, file.name);
    e.target.value = "";
  });

  el("btn-show-all-photos")?.addEventListener("click", () => {
    matchPhotos = null;
    el("selfie-filter-banner").style.display = "none";
    renderGrid();
  });

  el("btn-retry-selfie")?.addEventListener("click", () => {
    el("selfie-status").textContent = "";
    el("selfie-modal")?.classList.add("open");
  });

  el("selfie-score-slider")?.addEventListener("input", (e) => {
    minMatchPct = Number(e.target.value || 36);
    const lbl = el("selfie-score-label");
    if (lbl) lbl.textContent = minMatchPct + "%";
    const visible = currentDisplayList().length;
    el("selfie-banner-text").textContent =
      `Showing ${visible} of ${matchPhotos ? matchPhotos.length : 0} selfie match(es) ≥ ${minMatchPct}%`;
    renderGrid();
  });

  el("btn-select-all-matches")?.addEventListener("click", () => {
    if (!matchPhotos) return;
    for (const p of currentDisplayList()) selectedIds.add(p.id);
    renderGrid();
  });

  el("gallery-search-input")?.addEventListener("input", (e) => {
    searchFilter = e.target.value || "";
    renderGrid();
  });

  el("gallery-sort-select")?.addEventListener("change", (e) => {
    sortOrder = e.target.value || "newest";
    renderGrid();
  });

  el("btn-filter-selected")?.addEventListener("click", () => {
    selectedOnlyFilter = !selectedOnlyFilter;
    renderGrid();
  });

  el("btn-share-gallery")?.addEventListener("click", async () => {
    const shareUrl = window.location.href;
    if (navigator.share) {
      try {
        await navigator.share({ title: document.title, url: shareUrl });
        return;
      } catch (_) {
        // User cancelled or unsupported fallback below
      }
    }
    try {
      await navigator.clipboard.writeText(shareUrl);
      window.SnapToast("Gallery link copied to clipboard.");
    } catch (_) {
      window.SnapToast("Copy the link from the address bar to share.");
    }
  });

  el("gl-prev")?.addEventListener("click", () => openLightbox(lightboxList, lightboxIdx - 1));
  el("gl-next")?.addEventListener("click", () => openLightbox(lightboxList, lightboxIdx + 1));

  document.addEventListener("keydown", (e) => {
    const lb = el("gallery-lightbox");
    if (!lb || !lb.classList.contains("open")) return;
    if (e.key === "ArrowLeft") openLightbox(lightboxList, lightboxIdx - 1);
    else if (e.key === "ArrowRight") openLightbox(lightboxList, lightboxIdx + 1);
  });

  el("gl-stage")?.addEventListener(
    "touchstart",
    (e) => {
      if (e.touches && e.touches.length === 1) touchStartX = e.touches[0].clientX;
    },
    { passive: true }
  );
  el("gl-stage")?.addEventListener("touchend", (e) => {
    if (touchStartX === null || !e.changedTouches || !e.changedTouches.length) return;
    const dx = e.changedTouches[0].clientX - touchStartX;
    touchStartX = null;
    if (Math.abs(dx) >= 48) {
      if (dx > 0) openLightbox(lightboxList, lightboxIdx - 1);
      else openLightbox(lightboxList, lightboxIdx + 1);
    }
  });
  el("gl-select")?.addEventListener("click", () => {
    const p = lightboxList[lightboxIdx];
    if (p) {
      toggleSelect(p.id);
      el("gl-select").textContent = selectedIds.has(p.id) ? "✓ Selected" : "Select";
    }
  });

  el("guest-review-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const res = await fetch("/api/gallery/" + encodeURIComponent(guestToken) + "/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      window.SnapToast(data.error || "Could not submit review.", true);
      return;
    }
    e.target.reset();
    window.SnapToast("Thank you! Your review was sent to the studio.");
  });

  // Boot + visibility-aware live polling
  fetchPhotos(true);
  setInterval(() => {
    if (!document.hidden) fetchPhotos(false);
  }, POLL_MS);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) fetchPhotos(false);
  });
})();
