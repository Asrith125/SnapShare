/**
 * SnapShare Studio Management Tools Controller
 */
(function () {
  "use strict";

  const el = (id) => document.getElementById(id);

  function esc(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function api(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || "Request failed");
    return data;
  }

  // Tabs
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => (p.style.display = "none"));
      btn.classList.add("active");
      const panel = el("tab-" + btn.dataset.tab);
      if (panel) panel.style.display = "block";
      if (btn.dataset.tab === "branding") loadPortfolioPhotos();
      if (btn.dataset.tab === "readiness") {
        loadHealth();
        loadStudioUsers();
      }
    });
  });

  async function loadOverview() {
    const d = await api("/api/tools/overview");
    el("kpi-bookings").textContent = d.bookings;
    el("kpi-payments").textContent = "$" + Number(d.total_payments || 0).toFixed(2);
    el("kpi-enquiries").textContent = d.new_enquiries;
    el("kpi-portfolio").textContent = d.portfolio_photos;
    el("kpi-selections").textContent = d.album_selections;
    el("kpi-reviews").textContent = d.reviews;
  }

  // --- 01 Calendar ---
  async function loadBookings() {
    const d = await api("/api/tools/bookings");
    const tbody = el("bookings-tbody");
    if (!d.bookings.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="muted">No bookings logged yet.</td></tr>';
      return;
    }
    tbody.innerHTML = d.bookings
      .map(
        (b) => `
      <tr>
        <td><strong>${esc(b.booking_date)}</strong><div class="muted" style="font-size:0.78rem;">${esc(b.start_time)}${b.end_time ? "–" + esc(b.end_time) : ""}</div></td>
        <td><strong>${esc(b.title)}</strong><div class="muted" style="font-size:0.78rem;">${esc(b.event_type)}</div></td>
        <td>${esc(b.client_name)}<div class="muted" style="font-size:0.78rem;">${esc(b.client_contact)}</div></td>
        <td>${esc(b.venue || "—")}</td>
        <td>
          <select class="select" data-booking-status="${b.id}" style="padding:0.25rem 0.45rem; font-size:0.8rem;">
            ${["confirmed", "inquiry", "completed", "cancelled"]
              .map((s) => `<option value="${s}" ${b.status === s ? "selected" : ""}>${s}</option>`)
              .join("")}
          </select>
        </td>
        <td><button type="button" class="btn btn-danger btn-sm" data-del-booking="${b.id}">Delete</button></td>
      </tr>
    `
      )
      .join("");

    tbody.querySelectorAll("[data-booking-status]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        await api("/api/tools/bookings/" + sel.dataset.bookingStatus, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: sel.value }),
        });
        window.SnapToast("Booking status updated");
      });
    });

    tbody.querySelectorAll("[data-del-booking]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/bookings/" + btn.dataset.delBooking, { method: "DELETE" });
        await Promise.all([loadBookings(), loadOverview()]);
      });
    });
  }

  el("booking-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const payload = Object.fromEntries(new FormData(e.target).entries());
      await api("/api/tools/bookings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      e.target.reset();
      await Promise.all([loadBookings(), loadOverview()]);
      window.SnapToast("Booking saved.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  // --- 02 Quotes & Payments ---
  function addQuoteLine(desc, qty, price) {
    const row = document.createElement("div");
    row.style.cssText = "display:grid; grid-template-columns:1.6fr 0.55fr 0.8fr auto; gap:0.4rem;";
    row.innerHTML = `
      <input class="input q-desc" placeholder="Package or item" value="${esc(desc || "")}">
      <input class="input q-qty" type="number" min="1" step="1" value="${qty || 1}">
      <input class="input q-price" type="number" min="0" step="0.01" placeholder="Price" value="${price || ""}">
      <button type="button" class="btn btn-outline btn-sm" onclick="this.parentElement.remove()">×</button>
    `;
    el("quote-items-container").appendChild(row);
  }

  el("btn-add-quote-line")?.addEventListener("click", () => addQuoteLine("", 1, ""));

  async function loadQuotesAndPayments() {
    const [qData, pData] = await Promise.all([
      api("/api/tools/quotes"),
      api("/api/tools/payments"),
    ]);

    const qSel = el("payment-quote-select");
    if (qSel) {
      qSel.innerHTML =
        '<option value="">None</option>' +
        qData.quotes
          .map((q) => `<option value="${q.id}">${esc(q.quote_number)} — ${esc(q.client_name)} (${q.currency} ${q.total_amount})</option>`)
          .join("");
    }

    const qtbody = el("quotes-tbody");
    qtbody.innerHTML = qData.quotes.length
      ? qData.quotes
          .map(
            (q) => `
        <tr>
          <td><strong>${esc(q.quote_number)}</strong></td>
          <td>${esc(q.client_name)}</td>
          <td>${esc(q.event_title)}</td>
          <td><strong>${esc(q.currency)} ${Number(q.total_amount).toFixed(2)}</strong></td>
          <td>
            <select class="select" data-quote-status="${q.id}" style="padding:0.25rem 0.45rem; font-size:0.8rem;">
              ${["draft", "sent", "accepted", "paid", "cancelled"]
                .map((s) => `<option value="${s}" ${q.status === s ? "selected" : ""}>${s}</option>`)
                .join("")}
            </select>
          </td>
          <td><button type="button" class="btn btn-danger btn-sm" data-del-quote="${q.id}">Delete</button></td>
        </tr>
      `
          )
          .join("")
      : '<tr><td colspan="6" class="muted">No quotes created yet.</td></tr>';

    qtbody.querySelectorAll("[data-quote-status]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        await api("/api/tools/quotes/" + sel.dataset.quoteStatus, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: sel.value }),
        });
        window.SnapToast("Quote status updated.");
      });
    });

    qtbody.querySelectorAll("[data-del-quote]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/quotes/" + btn.dataset.delQuote, { method: "DELETE" });
        await loadQuotesAndPayments();
      });
    });

    const ptbody = el("payments-tbody");
    ptbody.innerHTML = pData.payments.length
      ? pData.payments
          .map(
            (p) => `
        <tr>
          <td>${esc(p.paid_at)}</td>
          <td>${esc(p.client_name)}</td>
          <td>${esc(p.quote_number || "—")}</td>
          <td>${esc(p.method)}</td>
          <td>${esc(p.reference || "—")}</td>
          <td><strong>${esc(p.currency)} ${Number(p.amount).toFixed(2)}</strong></td>
          <td><button type="button" class="btn btn-danger btn-sm" data-del-payment="${p.id}">Delete</button></td>
        </tr>
      `
          )
          .join("")
      : '<tr><td colspan="7" class="muted">No payments recorded yet.</td></tr>';

    ptbody.querySelectorAll("[data-del-payment]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/payments/" + btn.dataset.delPayment, { method: "DELETE" });
        await Promise.all([loadQuotesAndPayments(), loadOverview()]);
      });
    });
  }

  el("quote-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());
    const items = [];
    el("quote-items-container")
      .querySelectorAll("div")
      .forEach((row) => {
        const description = row.querySelector(".q-desc")?.value?.trim();
        const qty = Number(row.querySelector(".q-qty")?.value || 1);
        const unit_price = Number(row.querySelector(".q-price")?.value || 0);
        if (description) items.push({ description, qty, unit_price });
      });
    payload.items = items;
    try {
      await api("/api/tools/quotes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      e.target.reset();
      el("quote-items-container").innerHTML = "";
      addQuoteLine("Full-day wedding coverage", 1, 1800);
      await loadQuotesAndPayments();
      window.SnapToast("Quote created.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  el("payment-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());
    payload.mark_quote_paid = e.target.mark_quote_paid.checked;
    try {
      await api("/api/tools/payments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      e.target.reset();
      await Promise.all([loadQuotesAndPayments(), loadOverview()]);
      window.SnapToast("Payment recorded.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  // --- 03 Team & Enquiries ---
  async function loadTeamAndEnquiries() {
    const [tData, eData] = await Promise.all([
      api("/api/tools/team"),
      api("/api/tools/enquiries"),
    ]);

    const ttbody = el("team-tbody");
    ttbody.innerHTML = tData.team.length
      ? tData.team
          .map(
            (m) => `
        <tr>
          <td><strong>${esc(m.name)}</strong><div class="muted" style="font-size:0.78rem;">${esc(m.rate_notes)}</div></td>
          <td>${esc(m.role)}</td>
          <td>${esc(m.email || m.phone || "—")}</td>
          <td><span class="badge ${m.active ? "badge-ok" : ""}">${esc(m.availability)}</span></td>
          <td><button type="button" class="btn btn-danger btn-sm" data-del-team="${m.id}">Remove</button></td>
        </tr>
      `
          )
          .join("")
      : '<tr><td colspan="5" class="muted">No team members added yet.</td></tr>';

    ttbody.querySelectorAll("[data-del-team]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/team/" + btn.dataset.delTeam, { method: "DELETE" });
        await loadTeamAndEnquiries();
      });
    });

    const etbody = el("enquiries-tbody");
    etbody.innerHTML = eData.enquiries.length
      ? eData.enquiries
          .map(
            (enq) => `
        <tr>
          <td><strong>${esc(enq.client_name)}</strong><div class="muted" style="font-size:0.78rem;">${esc(enq.client_email || enq.client_phone)}</div></td>
          <td>${esc(enq.event_type)} ${enq.event_date ? "• " + esc(enq.event_date) : ""}<div class="muted" style="font-size:0.78rem;">${esc(enq.budget)}</div></td>
          <td>
            <select class="select" data-enq-status="${enq.id}" style="padding:0.25rem 0.45rem; font-size:0.8rem;">
              ${["new", "contacted", "quoted", "booked", "archived"]
                .map((s) => `<option value="${s}" ${enq.status === s ? "selected" : ""}>${s}</option>`)
                .join("")}
            </select>
          </td>
          <td style="display:flex; gap:0.3rem; flex-wrap:wrap;">
            <button type="button" class="btn btn-outline btn-sm" data-book-enq="${enq.id}" data-client="${esc(enq.client_name)}" data-date="${esc(enq.event_date)}" data-type="${esc(enq.event_type)}" data-venue="${esc(enq.venue)}">Book</button>
            <button type="button" class="btn btn-danger btn-sm" data-del-enq="${enq.id}">Delete</button>
          </td>
        </tr>
      `
          )
          .join("")
      : '<tr><td colspan="4" class="muted">No client enquiries yet.</td></tr>';

    etbody.querySelectorAll("[data-enq-status]").forEach((sel) => {
      sel.addEventListener("change", async () => {
        await api("/api/tools/enquiries/" + sel.dataset.enqStatus, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: sel.value }),
        });
        await loadOverview();
      });
    });

    etbody.querySelectorAll("[data-book-enq]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const bDate = btn.dataset.date || new Date().toISOString().slice(0, 10);
        await api("/api/tools/bookings", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            title: `${btn.dataset.client} ${btn.dataset.type || "Event"}`,
            booking_date: bDate,
            client_name: btn.dataset.client,
            event_type: btn.dataset.type || "Wedding",
            venue: btn.dataset.venue || "",
            status: "confirmed",
          }),
        });
        await api("/api/tools/enquiries/" + btn.dataset.bookEnq, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: "booked" }),
        });
        await Promise.all([loadTeamAndEnquiries(), loadBookings(), loadOverview()]);
        window.SnapToast("Converted enquiry to booking.");
      });
    });

    etbody.querySelectorAll("[data-del-enq]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/enquiries/" + btn.dataset.delEnq, { method: "DELETE" });
        await Promise.all([loadTeamAndEnquiries(), loadOverview()]);
      });
    });
  }

  el("team-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/tools/team", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())),
      });
      e.target.reset();
      await loadTeamAndEnquiries();
      window.SnapToast("Team member added.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  el("enquiry-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/tools/enquiries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())),
      });
      e.target.reset();
      await Promise.all([loadTeamAndEnquiries(), loadOverview()]);
      window.SnapToast("Enquiry saved.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  // --- 04 Branding & Portfolio ---
  async function loadBranding() {
    const d = await api("/api/tools/branding");
    const b = d.branding;
    const form = el("branding-form");
    if (!form) return;
    for (const k of ["studio_name", "tagline", "primary_color", "accent_color", "contact_email", "contact_phone", "instagram_handle", "website_url"]) {
      if (form[k] && b[k] !== undefined) form[k].value = b[k];
    }
  }

  async function loadPortfolioPhotos() {
    const d = await api("/api/tools/portfolio-photos");
    const grid = el("tools-portfolio-grid");
    if (!d.photos.length) {
      grid.innerHTML = '<div class="muted">Publish event photos first to curate your portfolio.</div>';
      return;
    }
    grid.innerHTML = d.photos
      .map(
        (p) => `
      <div class="photo-card ${p.in_portfolio ? "selected" : ""}">
        <div class="photo-thumb-wrap">
          <img src="${p.thumb_url}" alt="${esc(p.original_filename)}" loading="lazy">
        </div>
        <div class="photo-meta">
          <span class="photo-name">${esc(p.event_title)}</span>
          <button type="button" class="btn btn-sm ${p.in_portfolio ? "btn-accent" : "btn-outline"}" data-toggle-port="${p.id}" data-active="${p.in_portfolio ? "1" : "0"}">
            ${p.in_portfolio ? "★ Featured" : "☆ Feature"}
          </button>
        </div>
      </div>
    `
      )
      .join("");

    grid.querySelectorAll("[data-toggle-port]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextVal = btn.dataset.active !== "1";
        await api("/api/photos/" + btn.dataset.togglePort, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ in_portfolio: nextVal }),
        });
        await Promise.all([loadPortfolioPhotos(), loadOverview()]);
        window.SnapToast(nextVal ? "Featured in Portfolio" : "Removed from Portfolio");
      });
    });
  }

  el("branding-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api("/api/tools/branding", { method: "POST", body: fd });
      window.SnapToast("Studio branding saved. Reload to preview updated colors/logo.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  // --- 05 Selections & Reviews ---
  async function loadSelectionsAndReviews() {
    const [sData, rData] = await Promise.all([
      api("/api/tools/album-selections"),
      api("/api/tools/reviews"),
    ]);

    const sList = el("selections-list");
    sList.innerHTML = sData.album_selections.length
      ? sData.album_selections
          .map(
            (s) => `
        <div style="border:1px solid var(--border); border-radius:10px; padding:0.7rem 0.85rem;">
          <div style="display:flex; justify-content:space-between; gap:0.5rem; flex-wrap:wrap;">
            <strong>${esc(s.title)}</strong>
            <span class="badge">${(s.photo_ids || []).length} photos • ${esc(s.status)}</span>
          </div>
          <div class="muted" style="font-size:0.82rem; margin:0.2rem 0 0.5rem;">
            ${esc(s.client_name)} • ${esc(s.event_title)} ${s.notes ? " — " + esc(s.notes) : ""}
          </div>
          <div style="display:flex; gap:0.4rem; flex-wrap:wrap;">
            <button type="button" class="btn btn-outline btn-sm" data-approve-sel="${s.id}">Approve</button>
            <button type="button" class="btn btn-danger btn-sm" data-del-sel="${s.id}">Delete</button>
          </div>
        </div>
      `
          )
          .join("")
      : '<div class="muted">No album selections submitted yet.</div>';

    sList.querySelectorAll("[data-approve-sel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/album-selections/" + btn.dataset.approveSel, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: "approved" }),
        });
        await loadSelectionsAndReviews();
      });
    });

    sList.querySelectorAll("[data-del-sel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/album-selections/" + btn.dataset.delSel, { method: "DELETE" });
        await Promise.all([loadSelectionsAndReviews(), loadOverview()]);
      });
    });

    const rList = el("reviews-list");
    rList.innerHTML = rData.reviews.length
      ? rData.reviews
          .map(
            (r) => `
        <div style="border:1px solid var(--border); border-radius:10px; padding:0.7rem 0.85rem;">
          <div style="display:flex; justify-content:space-between; gap:0.5rem;">
            <strong>${esc(r.reviewer_name)} (${"★".repeat(r.rating)})</strong>
            <span class="badge ${r.approved ? "badge-ok" : "badge-warn"}">${r.approved ? "Approved" : "Pending"}</span>
          </div>
          <p style="margin:0.3rem 0 0.5rem; font-size:0.86rem;">“${esc(r.comment)}”</p>
          <div style="display:flex; gap:0.4rem; flex-wrap:wrap;">
            <button type="button" class="btn btn-outline btn-sm" data-toggle-approve="${r.id}" data-val="${r.approved ? "0" : "1"}">${r.approved ? "Unapprove" : "Approve"}</button>
            <button type="button" class="btn btn-outline btn-sm" data-toggle-feature="${r.id}" data-val="${r.featured ? "0" : "1"}">${r.featured ? "Unfeature" : "Feature"}</button>
            <button type="button" class="btn btn-danger btn-sm" data-del-rev="${r.id}">Delete</button>
          </div>
        </div>
      `
          )
          .join("")
      : '<div class="muted">No reviews yet.</div>';

    rList.querySelectorAll("[data-toggle-approve]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/reviews/" + btn.dataset.toggleApprove, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ approved: btn.dataset.val === "1" }),
        });
        await loadSelectionsAndReviews();
      });
    });

    rList.querySelectorAll("[data-toggle-feature]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/reviews/" + btn.dataset.toggleFeature, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ featured: btn.dataset.val === "1" }),
        });
        await loadSelectionsAndReviews();
      });
    });

    rList.querySelectorAll("[data-del-rev]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/tools/reviews/" + btn.dataset.delRev, { method: "DELETE" });
        await Promise.all([loadSelectionsAndReviews(), loadOverview()]);
      });
    });
  }

  el("selection-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = Object.fromEntries(new FormData(e.target).entries());
    raw.photo_ids = (raw.photo_ids_csv || "")
      .split(",")
      .map((s) => s.trim())
      .filter((s) => /^\d+$/.test(s))
      .map(Number);
    try {
      await api("/api/tools/album-selections", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(raw),
      });
      e.target.reset();
      await Promise.all([loadSelectionsAndReviews(), loadOverview()]);
      window.SnapToast("Album selection saved.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  el("review-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/tools/reviews", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())),
      });
      e.target.reset();
      await Promise.all([loadSelectionsAndReviews(), loadOverview()]);
      window.SnapToast("Review saved.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  // --- 06 Readiness & Account ---
  async function loadHealth() {
    const box = el("health-diagnostics");
    try {
      const d = await api("/api/health");
      const ms = d.media_storage || {};
      const authInfo = d.auth || {};
      const storageDetail =
        ms.backend === "s3"
          ? `S3 bucket <code>${esc(ms.bucket || "")}</code> (${esc(ms.region || "auto")})`
          : ms.backend === "supabase"
          ? `Supabase bucket <code>${esc(ms.bucket || "")}</code>`
          : `<code>${esc(ms.path || "")}</code> (${ms.free_mb || 0} MB free)`;
      box.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:0.5rem; color:var(--ink);">
          <div><strong>Authentication:</strong> <span class="badge badge-ok">${esc(authInfo.provider || "local")}</span></div>
          <div><strong>Database:</strong> <span class="badge ${d.database.ok ? "badge-ok" : "badge-danger"}">${esc(d.database.backend)} (${d.database.ok ? "Connected" : "Error"})</span></div>
          <div><strong>Media storage (${esc(ms.backend || "local")}):</strong> <span class="badge ${ms.ok ? "badge-ok" : "badge-danger"}">${ms.ok ? "Ready" : "Error"}</span> ${storageDetail}</div>
          <div><strong>AI Face models:</strong> <span class="badge ${d.face_models.available ? "badge-ok" : "badge-warn"}">${esc(d.face_models.engine)}</span></div>
          ${ms.error ? `<div class="muted" style="font-size:0.82rem;">${esc(ms.error)}</div>` : ""}
          ${d.face_models.error ? `<div class="muted" style="font-size:0.82rem;">${esc(d.face_models.error)}</div>` : ""}
        </div>
      `;
    } catch (err) {
      box.textContent = "Health check failed: " + err.message;
    }
  }

  async function loadStudioUsers() {
    const list = el("studio-users-list");
    if (!list) return;
    try {
      const d = await api("/api/tools/studio-users");
      list.innerHTML = (d.users || [])
        .map(
          (u) => `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; padding:0.45rem 0.65rem; border:1px solid var(--border); border-radius:8px; font-size:0.84rem;">
          <div>
            <strong>${esc(u.email)}</strong>
            <span class="badge">${esc(u.role)}</span>
            ${u.supabase_uid ? '<span class="badge badge-ok">Supabase linked</span>' : ""}
          </div>
          <button type="button" class="btn btn-danger btn-sm" data-del-studio-user="${u.id}">Remove</button>
        </div>
      `
        )
        .join("");

      list.querySelectorAll("[data-del-studio-user]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api("/api/tools/studio-users/" + btn.dataset.delStudioUser, {
              method: "DELETE",
            });
            await loadStudioUsers();
            window.SnapToast("Studio account removed.");
          } catch (err) {
            window.SnapToast(err.message, true);
          }
        });
      });
    } catch (_) {
      // Non-owners don't load studio-users management
    }
  }

  el("studio-user-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/tools/studio-users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())),
      });
      e.target.reset();
      await loadStudioUsers();
      window.SnapToast("Authorized Studio account saved.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  el("password-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api("/api/tools/account/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(e.target).entries())),
      });
      e.target.reset();
      window.SnapToast("Studio password updated.");
    } catch (err) {
      window.SnapToast(err.message, true);
    }
  });

  // Initial load
  addQuoteLine("Full-day wedding coverage", 1, 1800);
  Promise.all([
    loadOverview(),
    loadBookings(),
    loadQuotesAndPayments(),
    loadTeamAndEnquiries(),
    loadBranding(),
    loadSelectionsAndReviews(),
  ]).catch((err) => window.SnapToast(err.message, true));
})();
