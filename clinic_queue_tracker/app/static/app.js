/* CareQueue — Vanilla SPA consuming the FastAPI REST API */

const state = {
  token: localStorage.getItem("cq_token") || "",
  user: null,
  branches: [],
  doctors: [],
  activeView: "",
  notifications: [],
  // Shared selections
  selectedBranchId: "",
  selectedDoctorId: "",
  selectedDate: tomorrowIso(),
  selectedSlot: "",
  activeConsultation: null,
};

const NAV_BY_ROLE = {
  PATIENT: [
    { id: "p-overview", label: "Overview", subtitle: "Your upcoming care at a glance" },
    { id: "p-book", label: "Book Appointment", subtitle: "Pick a branch, doctor, and live slot" },
    { id: "p-appointments", label: "Appointments & History", subtitle: "Track queue status, reschedule, or cancel" },
    { id: "p-followups", label: "Follow-Ups", subtitle: "Doctor recommendations and bookings" },
    { id: "p-settings", label: "Profile & Alerts", subtitle: "Manage contact details and opt-in preferences" },
  ],
  RECEPTIONIST: [
    { id: "r-queue", label: "Live Queue & Intake", subtitle: "Walk-ins, emergencies, priorities, and re-entry" },
    { id: "r-checkin", label: "Bookings & Check-In", subtitle: "Book slots, check in, detect branch mismatch, transfer" },
    { id: "r-patients", label: "Patients", subtitle: "Search, register, and view centralized visit history" },
    { id: "r-reports", label: "Daily Reports", subtitle: "Clinic throughput and follow-up compliance" },
  ],
  DOCTOR: [
    { id: "d-queue", label: "My Queue & Consultation", subtitle: "Start, delay, complete, refer, and reorder queue" },
    { id: "d-availability", label: "Availability & Schedule", subtitle: "Manage status, split shifts, breaks, and transit delays" },
    { id: "d-followups", label: "Patient Follow-Ups", subtitle: "Extend validity or close recommendations" },
  ],
  ADMIN: [
    { id: "a-analytics", label: "Analytics & Reports", subtitle: "Daily metrics, follow-up compliance, and doctor KPIs" },
    { id: "a-branches", label: "Branches & Closure", subtitle: "Configure clinic settings or close a branch" },
    { id: "a-staff", label: "Doctors & Staff", subtitle: "Register doctors/receptionists, schedules, and deactivation" },
    { id: "a-rules", label: "Rules & Audit Logs", subtitle: "No-show sweeps, delay detection, and immutable audit trail" },
  ],
};

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function tomorrowIso() {
  const d = new Date();
  d.setDate(d.getDate() + 1);
  return d.toISOString().slice(0, 10);
}

function monthStartIso() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-01`;
}

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function shortId(id) {
  if (!id) return "—";
  return id.length > 10 ? id.slice(0, 8) + "…" : id;
}

function branchName(branchId) {
  const b = state.branches.find((x) => x.branchId === branchId);
  return b ? b.branchName : shortId(branchId);
}

function doctorName(doctorId) {
  const d = state.doctors.find((x) => x.doctorId === doctorId);
  return d ? d.fullName : shortId(doctorId);
}

function formatDateTime(iso) {
  if (!iso) return "—";
  return iso.replace("T", " ").slice(0, 16);
}

function statusPill(status) {
  const map = {
    SCHEDULED: "pill-blue",
    CHECKED_IN: "pill-teal",
    WAITING: "pill-teal",
    IN_CONSULTATION: "pill-green",
    IN_PROGRESS: "pill-green",
    DELAYED: "pill-amber",
    COMPLETED: "pill-green",
    CANCELLED: "pill-slate",
    NO_SHOW: "pill-red",
    LEFT_WITHOUT_CONSULTATION: "pill-amber",
    LEFT_QUEUE: "pill-amber",
    REMOVED: "pill-slate",
    TRANSFERRED_OUT: "pill-slate",
    REQUIRES_REASSIGNMENT: "pill-red",
    RECOMMENDED: "pill-blue",
    PENDING: "pill-amber",
    BOOKED: "pill-teal",
    MISSED: "pill-red",
    NOT_REQUIRED: "pill-slate",
    AVAILABLE: "pill-green",
    BUSY: "pill-amber",
    ON_BREAK: "pill-blue",
    UNAVAILABLE: "pill-red",
    EMERGENCY: "pill-red",
    HIGH: "pill-amber",
    NORMAL: "pill-blue",
    WALK_IN: "pill-slate",
    SENT: "pill-green",
    FAILED: "pill-red",
    SKIPPED_OPT_OUT: "pill-slate",
  };
  const cls = map[status] || "pill-slate";
  return `<span class="status-pill ${cls}">${esc(String(status || "—").replaceAll("_", " "))}</span>`;
}

function formatApiError(data, fallback) {
  if (!data) return fallback || "Request failed";
  if (typeof data.message === "string") {
    return data.errorCode ? `${data.errorCode}: ${data.message}` : data.message;
  }
  if (Array.isArray(data.detail)) {
    return data.detail
      .map((item) => {
        const loc = Array.isArray(item.loc) ? item.loc[item.loc.length - 1] : "field";
        return `${loc}: ${item.msg}`;
      })
      .join(" | ");
  }
  if (typeof data.detail === "string") return data.detail;
  return fallback || "Request failed";
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }
  if (state.token) {
    headers["Authorization"] = `Bearer ${state.token}`;
  }
  const res = await fetch(path, {
    method: options.method || "GET",
    headers,
    body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
  });
  let data = null;
  const text = await res.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { message: text };
    }
  }
  if (res.status === 401 && path !== "/api/auth/login" && path !== "/api/auth/register") {
    logout(false);
    showToast("Session expired. Please sign in again.", "error");
    throw new Error(formatApiError(data, "Unauthorized"));
  }
  if (!res.ok) {
    const err = new Error(formatApiError(data, `HTTP ${res.status}`));
    err.status = res.status;
    err.data = data;
    throw err;
  }
  return data;
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4200);
}

function openModal(title, html, onMount) {
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = html;
  document.getElementById("modal-overlay").classList.remove("hidden");
  if (typeof onMount === "function") onMount(document.getElementById("modal-body"));
}

function closeModal() {
  document.getElementById("modal-overlay").classList.add("hidden");
  document.getElementById("modal-body").innerHTML = "";
}

function openDrawer() {
  renderNotificationsDrawer();
  document.getElementById("drawer-overlay").classList.remove("hidden");
}

function closeDrawer() {
  document.getElementById("drawer-overlay").classList.add("hidden");
}

async function loadPublicBranches() {
  try {
    state.branches = await api("/api/branches");
    const sel = document.getElementById("signup-branch");
    if (sel) {
      sel.innerHTML =
        `<option value="">No preference</option>` +
        state.branches
          .filter((b) => b.isActive)
          .map((b) => `<option value="${esc(b.branchId)}">${esc(b.branchName)} (${esc(b.branchCode)})</option>`)
          .join("");
    }
  } catch {
    state.branches = [];
  }
}

async function loadDirectory() {
  const [branches, doctors] = await Promise.all([
    api("/api/branches"),
    api("/api/doctors"),
  ]);
  state.branches = branches || [];
  state.doctors = doctors || [];
  if (!state.selectedBranchId && state.branches.length > 0) {
    const active = state.branches.find((b) => b.isActive) || state.branches[0];
    state.selectedBranchId = state.user?.homeBranchId || active.branchId;
  }
  if (!state.selectedDoctorId && state.doctors.length > 0) {
    state.selectedDoctorId = state.user?.doctorId || state.doctors[0].doctorId;
  }
}

function roleHasNotifications() {
  return Boolean(state.user && (state.user.role === "PATIENT" || state.user.role === "DOCTOR"));
}

async function loadNotifications() {
  if (!state.token || !roleHasNotifications()) {
    state.notifications = [];
    const badge = document.getElementById("notif-count");
    if (badge) badge.textContent = "0";
    return;
  }
  try {
    state.notifications = await api("/api/notifications/me");
    document.getElementById("notif-count").textContent = String(state.notifications.length);
  } catch {
    state.notifications = [];
  }
}

function updateNotifCountBadge() {
  const badge = document.getElementById("notif-count");
  if (badge) badge.textContent = String(state.notifications.length);
  const clearBtn = document.getElementById("drawer-clear-all");
  if (clearBtn) clearBtn.disabled = state.notifications.length === 0;
}

function renderNotificationsDrawer() {
  const body = document.getElementById("drawer-body");
  updateNotifCountBadge();
  if (!state.notifications.length) {
    body.innerHTML = `<div class="empty-state">No notifications yet.</div>`;
    return;
  }
  body.innerHTML = state.notifications
    .map(
      (n) => `
      <div class="notif-item" data-notif-id="${esc(n.notificationId)}">
        <div class="notif-meta">
          <strong>${esc(n.type.replaceAll("_", " "))}</strong>
          <div class="notif-actions">
            ${statusPill(n.deliveryStatus)}
            <button type="button" class="notif-dismiss" data-dismiss-notif="${esc(n.notificationId)}" title="Remove notification" aria-label="Remove notification">✕</button>
          </div>
        </div>
        <p>${esc(n.message)}</p>
        <div class="notif-meta" style="justify-content:flex-end;">
          <span>${esc(formatDateTime(n.createdAt))}</span>
        </div>
      </div>`
    )
    .join("");

  body.querySelectorAll("[data-dismiss-notif]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.dismissNotif;
      btn.disabled = true;
      try {
        await api(`/api/notifications/me/${encodeURIComponent(id)}`, { method: "DELETE" });
        state.notifications = state.notifications.filter((n) => n.notificationId !== id);
        renderNotificationsDrawer();
      } catch (err) {
        btn.disabled = false;
        showToast(err.message, "error");
      }
    });
  });
}

function branchOptionsHtml(selectedId = "", includeAll = false, activeOnly = false) {
  const list = activeOnly ? state.branches.filter((b) => b.isActive) : state.branches;
  const head = includeAll ? `<option value="">All branches</option>` : "";
  return (
    head +
    list
      .map(
        (b) =>
          `<option value="${esc(b.branchId)}" ${b.branchId === selectedId ? "selected" : ""}>${esc(b.branchName)} (${esc(b.branchCode)})${b.isActive ? "" : " [Closed]"}</option>`
      )
      .join("")
  );
}

function doctorOptionsHtml(selectedId = "", includeAny = false) {
  const head = includeAny ? `<option value="">Auto-assign matching specialist</option>` : "";
  return (
    head +
    state.doctors
      .map(
        (d) =>
          `<option value="${esc(d.doctorId)}" ${d.doctorId === selectedId ? "selected" : ""}>${esc(d.fullName)} — ${esc(d.specialization)}</option>`
      )
      .join("")
  );
}

function showAuthView() {
  document.getElementById("auth-view").classList.remove("hidden");
  document.getElementById("app-view").classList.add("hidden");
  loadPublicBranches();
}

function showAppView() {
  document.getElementById("auth-view").classList.add("hidden");
  document.getElementById("app-view").classList.remove("hidden");

  const u = state.user;
  document.getElementById("sidebar-role-label").textContent = u.role;
  document.getElementById("user-name").textContent = u.name;
  document.getElementById("user-email").textContent = u.email;
  document.getElementById("user-avatar").textContent = (u.name || "U").slice(0, 1).toUpperCase();
  const notifBtn = document.getElementById("notif-btn");
  if (notifBtn) {
    notifBtn.classList.toggle("hidden", !roleHasNotifications());
  }
  if (!roleHasNotifications()) closeDrawer();

  renderNav();
}

function renderNav() {
  const items = NAV_BY_ROLE[state.user.role] || [];
  if (!items.some((i) => i.id === state.activeView)) {
    state.activeView = items[0]?.id || "";
  }
  const nav = document.getElementById("sidebar-nav");
  nav.innerHTML = items
    .map(
      (item) => `
      <button type="button" class="nav-item ${item.id === state.activeView ? "active" : ""}" data-view="${esc(item.id)}">
        <span class="nav-dot"></span>
        <span>${esc(item.label)}</span>
      </button>`
    )
    .join("");
  nav.querySelectorAll("[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeView = btn.dataset.view;
      document.getElementById("sidebar").classList.remove("open");
      renderNav();
      renderCurrentView();
    });
  });
}

function logout(toast = true) {
  state.token = "";
  state.user = null;
  state.activeView = "";
  state.activeConsultation = null;
  state.selectedSlot = "";
  localStorage.removeItem("cq_token");
  showAuthView();
  if (toast) showToast("Signed out.");
}

async function bootstrapSession() {
  if (!state.token) {
    showAuthView();
    return;
  }
  try {
    state.user = await api("/api/auth/me");
    await loadDirectory();
    await loadNotifications();
    showAppView();
    await renderCurrentView();
  } catch {
    showAuthView();
  }
}

async function renderCurrentView() {
  const items = NAV_BY_ROLE[state.user.role] || [];
  const meta = items.find((i) => i.id === state.activeView) || items[0];
  if (meta) {
    document.getElementById("page-title").textContent = meta.label;
    document.getElementById("page-subtitle").textContent = meta.subtitle;
  }
  const content = document.getElementById("content");
  content.innerHTML = `<div class="empty-state">Loading…</div>`;
  try {
    await loadNotifications();
    switch (state.activeView) {
      // Patient
      case "p-overview": await renderPatientOverview(content); break;
      case "p-book": await renderPatientBook(content); break;
      case "p-appointments": await renderPatientAppointments(content); break;
      case "p-followups": await renderPatientFollowUps(content); break;
      case "p-settings": await renderPatientSettings(content); break;
      // Receptionist
      case "r-queue": await renderReceptionQueue(content); break;
      case "r-checkin": await renderReceptionCheckIn(content); break;
      case "r-patients": await renderReceptionPatients(content); break;
      case "r-reports": await renderReportsView(content, false); break;
      // Doctor
      case "d-queue": await renderDoctorQueue(content); break;
      case "d-availability": await renderDoctorAvailability(content); break;
      case "d-followups": await renderDoctorFollowUps(content); break;
      // Admin
      case "a-analytics": await renderReportsView(content, true); break;
      case "a-branches": await renderAdminBranches(content); break;
      case "a-staff": await renderAdminStaff(content); break;
      case "a-rules": await renderAdminRules(content); break;
      default: content.innerHTML = `<div class="empty-state">Select a section from the sidebar.</div>`;
    }
  } catch (err) {
    content.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
  }
}

/* ===========================
   PATIENT VIEWS
   =========================== */
async function renderPatientOverview(container) {
  const pid = state.user.patientId;
  const history = await api(`/api/patients/${pid}/history`);
  const upcoming = history.appointments.filter((a) =>
    ["SCHEDULED", "CHECKED_IN", "WAITING", "IN_CONSULTATION"].includes(a.status)
  );
  const openFollowUps = history.followUps.filter((f) =>
    ["RECOMMENDED", "PENDING", "MISSED", "BOOKED"].includes(f.status)
  );
  const activeQueue = history.appointments.find((a) => a.status === "WAITING");
  let queueCardHtml = "";
  if (activeQueue) {
    try {
      const qs = await api(`/api/appointments/${activeQueue.appointmentId}/queue-status`);
      queueCardHtml = `
        <div class="card highlight">
          <div class="flex-between">
            <div>
              <p class="muted">Live Queue Status · ${esc(activeQueue.appointmentCode)}</p>
              <h3>Position #${esc(qs.queuePosition)} · Est. Wait ${esc(qs.estimatedWaitMins)} mins</h3>
            </div>
            <div class="flex-wrap">
              ${statusPill(qs.priorityLevel)}
              <button type="button" class="btn btn-danger btn-sm" data-leave-qe="${esc(qs.queueEntryId)}">Leave Queue</button>
            </div>
          </div>
        </div>`;
    } catch { /* ignore */ }
  }

  container.innerHTML = `
    <div class="kpi-grid">
      <div class="kpi-card">
        <span class="kpi-label">Upcoming Appointments</span>
        <span class="kpi-value">${upcoming.length}</span>
        <span class="kpi-note">Across all hospital branches</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Active Follow-Ups</span>
        <span class="kpi-value">${openFollowUps.length}</span>
        <span class="kpi-note">Recommended, missed, or booked</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Completed Consultations</span>
        <span class="kpi-value">${history.consultations.length}</span>
        <span class="kpi-note">Centralized visit history</span>
      </div>
      <div class="kpi-card">
        <span class="kpi-label">Notifications</span>
        <span class="kpi-value">${state.notifications.length}</span>
        <span class="kpi-note">Reminders &amp; queue alerts</span>
      </div>
    </div>
    ${queueCardHtml}
    <div class="card">
      <div class="card-header">
        <h3>Upcoming Appointments</h3>
        <button type="button" class="btn btn-primary btn-sm" id="goto-book">+ Book Appointment</button>
      </div>
      ${
        upcoming.length
          ? `<div class="table-wrap"><table>
              <thead><tr><th>Doctor</th><th>Branch</th><th>Date &amp; Time</th><th>Status</th></tr></thead>
              <tbody>${upcoming
                .slice(0, 6)
                .map(
                  (a) => `<tr>
                    <td>${esc(doctorName(a.doctorId))}</td>
                    <td>${esc(branchName(a.branchId))}</td>
                    <td>${esc(a.date)} · ${esc(a.time)}</td>
                    <td>${statusPill(a.status)}</td>
                  </tr>`
                )
                .join("")}</tbody>
            </table></div>`
          : `<div class="empty-state">No upcoming appointments yet. Click <strong>Book Appointment</strong> to schedule one.</div>`
      }
    </div>`;

  document.getElementById("goto-book").addEventListener("click", () => {
    state.activeView = "p-book";
    renderNav();
    renderCurrentView();
  });
  container.querySelectorAll("[data-leave-qe]").forEach((btn) => {
    btn.addEventListener("click", () => openLeaveQueueModal(btn.dataset.leaveQe));
  });
}

async function renderPatientBook(container) {
  await loadDirectory();
  state.selectedSlot = "";
  container.innerHTML = `
    <div class="card stack-md">
      <div class="card-header"><h3>Choose Branch, Doctor &amp; Date</h3></div>
      <div class="form-row-3">
        <div class="field">
          <label for="book-branch">Branch</label>
          <select id="book-branch">${branchOptionsHtml(state.selectedBranchId, false, true)}</select>
        </div>
        <div class="field">
          <label for="book-doctor">Doctor</label>
          <select id="book-doctor"></select>
        </div>
        <div class="field">
          <label for="book-date">Appointment Date</label>
          <input id="book-date" type="date" min="${esc(todayIso())}" value="${esc(state.selectedDate)}" />
        </div>
      </div>
      <div id="book-error" class="alert alert-error hidden"></div>
      <div class="stack-sm">
        <div class="flex-between">
          <strong>Available Time Slots</strong>
          <span class="muted" id="slot-hint">Select a slot below</span>
        </div>
        <div id="slot-grid" class="slot-grid"></div>
      </div>
      <div class="flex-between">
        <span class="muted" id="book-summary">No slot selected</span>
        <button type="button" class="btn btn-primary" id="confirm-book-btn" disabled>Confirm Appointment</button>
      </div>
    </div>`;

  const branchSel = document.getElementById("book-branch");
  const docSel = document.getElementById("book-doctor");
  const dateInp = document.getElementById("book-date");
  const slotGrid = document.getElementById("slot-grid");
  const errBox = document.getElementById("book-error");
  const confirmBtn = document.getElementById("confirm-book-btn");
  const summary = document.getElementById("book-summary");

  async function refreshDoctors() {
    const branchId = branchSel.value;
    state.selectedBranchId = branchId;
    const docs = await api(`/api/doctors?branchId=${encodeURIComponent(branchId)}`);
    if (!docs.length) {
      docSel.innerHTML = `<option value="">No doctors at this branch</option>`;
    } else {
      docSel.innerHTML = docs
        .map(
          (d) =>
            `<option value="${esc(d.doctorId)}">${esc(d.fullName)} — ${esc(d.specialization)} (${d.consultationDurationMins}m)</option>`
        )
        .join("");
    }
    await refreshSlots();
  }

  async function refreshSlots() {
    state.selectedSlot = "";
    confirmBtn.disabled = true;
    summary.textContent = "No slot selected";
    errBox.classList.add("hidden");
    const branchId = branchSel.value;
    const doctorId = docSel.value;
    const dt = dateInp.value;
    state.selectedDate = dt;
    if (!branchId || !doctorId || !dt) {
      slotGrid.innerHTML = `<div class="empty-state">Select a branch, doctor, and date.</div>`;
      return;
    }
    try {
      const data = await api(
        `/api/doctors/${encodeURIComponent(doctorId)}/slots?branchId=${encodeURIComponent(branchId)}&date=${encodeURIComponent(dt)}`
      );
      if (!data.availableSlots.length) {
        const msg =
          data.reason ||
          `No open slots on ${dt} at this branch. Please choose another date.`;
        slotGrid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">${esc(msg)}</div>`;
        return;
      }
      slotGrid.innerHTML = data.availableSlots
        .map((s) => `<button type="button" class="slot-btn" data-slot="${esc(s)}">${esc(s)}</button>`)
        .join("");
      slotGrid.querySelectorAll("[data-slot]").forEach((btn) => {
        btn.addEventListener("click", () => {
          slotGrid.querySelectorAll(".slot-btn").forEach((b) => b.classList.remove("selected"));
          btn.classList.add("selected");
          state.selectedSlot = btn.dataset.slot;
          confirmBtn.disabled = false;
          summary.textContent = `${branchName(branchId)} · ${dt} at ${state.selectedSlot}`;
        });
      });
    } catch (err) {
      slotGrid.innerHTML = "";
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  }

  branchSel.addEventListener("change", refreshDoctors);
  docSel.addEventListener("change", refreshSlots);
  dateInp.addEventListener("change", refreshSlots);
  confirmBtn.addEventListener("click", async () => {
    errBox.classList.add("hidden");
    confirmBtn.disabled = true;
    try {
      const res = await api("/api/appointments", {
        method: "POST",
        body: {
          patient_id: state.user.patientId,
          doctor_id: docSel.value,
          branch_id: branchSel.value,
          appointment_date: dateInp.value,
          appointment_time: state.selectedSlot,
        },
      });
      showToast(`Booked ${res.appointmentCode} successfully!`, "success");
      state.activeView = "p-appointments";
      renderNav();
      await renderCurrentView();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
      confirmBtn.disabled = false;
    }
  });

  await refreshDoctors();
}

async function renderPatientAppointments(container) {
  const pid = state.user.patientId;
  const history = await api(`/api/patients/${pid}/history`);

  container.innerHTML = `
    <div class="card">
      <div class="card-header">
        <h3>My Appointments (${history.appointments.length})</h3>
        <button type="button" class="btn btn-primary btn-sm" id="btn-new-appt">+ Book New</button>
      </div>
      ${
        history.appointments.length
          ? `<div class="table-wrap"><table>
              <thead><tr><th>Doctor</th><th>Branch</th><th>Date &amp; Time</th><th>Booking Type</th><th>Status</th><th>Actions</th></tr></thead>
              <tbody>${history.appointments
                .map((a) => {
                  const canManage = ["SCHEDULED", "REQUIRES_REASSIGNMENT"].includes(a.status);
                  const inQueue = a.status === "WAITING" || a.status === "IN_CONSULTATION";
                  return `<tr>
                    <td>${esc(doctorName(a.doctorId))}</td>
                    <td>${esc(branchName(a.branchId))}</td>
                    <td>${esc(a.date)} · ${esc(a.time)}</td>
                    <td>${esc(a.bookingType)}</td>
                    <td>${statusPill(a.status)}</td>
                    <td>
                      <div class="flex-wrap">
                        ${inQueue ? `<button class="btn btn-secondary btn-xs" data-track="${esc(a.appointmentId)}">Track Queue</button>` : ""}
                        ${canManage ? `<button class="btn btn-secondary btn-xs" data-resched="${esc(a.appointmentId)}" data-doc="${esc(a.doctorId)}" data-branch="${esc(a.branchId)}" data-date="${esc(a.date)}">Reschedule</button>` : ""}
                        ${canManage ? `<button class="btn btn-danger btn-xs" data-cancel="${esc(a.appointmentId)}">Cancel</button>` : ""}
                      </div>
                    </td>
                  </tr>`;
                })
                .join("")}</tbody>
            </table></div>`
          : `<div class="empty-state">No appointments found.</div>`
      }
    </div>

    <div class="card">
      <div class="card-header"><h3>Consultation History (${history.consultations.length})</h3></div>
      ${
        history.consultations.length
          ? `<div class="table-wrap"><table>
              <thead><tr><th>Started</th><th>Doctor</th><th>Branch</th><th>Duration</th><th>Delay</th><th>Status</th><th>Notes</th></tr></thead>
              <tbody>${history.consultations
                .map(
                  (c) => `<tr>
                    <td>${esc(formatDateTime(c.startedAt))}</td>
                    <td>${esc(doctorName(c.doctorId))}</td>
                    <td>${esc(branchName(c.branchId))}</td>
                    <td>${c.actualDurationMins != null ? `${c.actualDurationMins} min` : "—"}</td>
                    <td>${c.delayMins ? `+${c.delayMins} min` : "0"}</td>
                    <td>${statusPill(c.status)}</td>
                    <td>${esc(c.outcomeNotes || "—")}</td>
                  </tr>`
                )
                .join("")}</tbody>
            </table></div>`
          : `<div class="empty-state">No completed consultations yet.</div>`
      }
    </div>`;

  document.getElementById("btn-new-appt").addEventListener("click", () => {
    state.activeView = "p-book";
    renderNav();
    renderCurrentView();
  });

  container.querySelectorAll("[data-track]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const qs = await api(`/api/appointments/${btn.dataset.track}/queue-status`);
        openModal(
          "Live Queue Status",
          `<div class="stack-md">
            <div class="kpi-grid">
              <div class="kpi-card"><span class="kpi-label">Position</span><span class="kpi-value">#${qs.queuePosition}</span></div>
              <div class="kpi-card"><span class="kpi-label">Patients Ahead</span><span class="kpi-value">${qs.patientsAhead}</span></div>
              <div class="kpi-card"><span class="kpi-label">Estimated Wait</span><span class="kpi-value">${qs.estimatedWaitMins}m</span></div>
            </div>
            <div class="flex-between">
              <span>${statusPill(qs.priorityLevel)} ${statusPill(qs.queueStatus)}</span>
              ${qs.queueStatus === "WAITING" ? `<button type="button" class="btn btn-danger btn-sm" id="modal-leave-btn">Leave Queue</button>` : ""}
            </div>
          </div>`,
          (body) => {
            const leaveBtn = body.querySelector("#modal-leave-btn");
            if (leaveBtn) leaveBtn.addEventListener("click", () => openLeaveQueueModal(qs.queueEntryId));
          }
        );
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });

  container.querySelectorAll("[data-resched]").forEach((btn) => {
    btn.addEventListener("click", () =>
      openRescheduleModal(btn.dataset.resched, btn.dataset.branch, btn.dataset.date, btn.dataset.doc)
    );
  });

  container.querySelectorAll("[data-cancel]").forEach((btn) => {
    btn.addEventListener("click", () => openCancelModal(btn.dataset.cancel));
  });
}

function openRescheduleModal(apptId, branchId, curDate, curDoctorId) {
  const curDoc = state.doctors.find((d) => d.doctorId === curDoctorId);
  const dept = curDoc ? curDoc.specialization : "";
  const initialDate = curDate && curDate >= todayIso() ? curDate : todayIso();
  openModal(
    "Reschedule Appointment",
    `<form id="resched-form" class="stack-md">
      <div class="field"><label>Branch</label><select name="branch_id" id="resched-branch">${branchOptionsHtml(branchId, false, true)}</select></div>
      <div class="field">
        <label>Doctor${dept ? ` (${esc(dept)})` : ""}</label>
        <select name="doctor_id" id="resched-doctor" required><option value="">Loading available doctors...</option></select>
      </div>
      <p id="resched-doc-hint" class="muted" style="margin:0;font-size:12px;">Showing available doctors from the same department${dept ? ` (${esc(dept)})` : ""}.</p>
      <div class="field"><label>New Date</label><input name="appointment_date" id="resched-date" type="date" min="${esc(todayIso())}" value="${esc(initialDate)}" required /></div>
      <div class="field">
        <label>Available Time Slots</label>
        <div id="resched-slot-grid" class="slot-grid"><div class="empty-state" style="grid-column:1/-1;">Loading slots...</div></div>
      </div>
      <p id="resched-slot-summary" class="muted" style="margin:0;font-size:12px;">No slot selected</p>
      <div id="resched-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-primary" id="resched-submit" disabled>Save New Slot</button>
    </form>`,
    (body) => {
      const branchSel = body.querySelector("#resched-branch");
      const docSel = body.querySelector("#resched-doctor");
      const dateInp = body.querySelector("#resched-date");
      const slotGrid = body.querySelector("#resched-slot-grid");
      const slotSummary = body.querySelector("#resched-slot-summary");
      const hint = body.querySelector("#resched-doc-hint");
      const submitBtn = body.querySelector("#resched-submit");
      let selectedTime = "";

      async function loadRescheduleSlots() {
        selectedTime = "";
        submitBtn.disabled = true;
        slotSummary.textContent = "No slot selected";
        const selectedBranch = branchSel.value;
        const selectedDoctor = docSel.value;
        const selectedDate = dateInp.value;
        if (!selectedBranch || !selectedDoctor || !selectedDate) {
          slotGrid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">Select branch, doctor, and date.</div>`;
          return;
        }
        slotGrid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">Checking available slots...</div>`;
        try {
          const data = await api(
            `/api/doctors/${encodeURIComponent(selectedDoctor)}/slots?branchId=${encodeURIComponent(selectedBranch)}&date=${encodeURIComponent(selectedDate)}`
          );
          if (!data.availableSlots.length) {
            const msg = data.reason || `No open slots on ${selectedDate} at this branch.`;
            slotGrid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">${esc(msg)}</div>`;
            return;
          }
          slotGrid.innerHTML = data.availableSlots
            .map((s) => `<button type="button" class="slot-btn" data-rslot="${esc(s)}">${esc(s)}</button>`)
            .join("");
          slotGrid.querySelectorAll("[data-rslot]").forEach((sBtn) => {
            sBtn.addEventListener("click", () => {
              slotGrid.querySelectorAll(".slot-btn").forEach((b) => b.classList.remove("selected"));
              sBtn.classList.add("selected");
              selectedTime = sBtn.dataset.rslot;
              submitBtn.disabled = false;
              slotSummary.textContent = `Selected: ${selectedDate} at ${selectedTime}`;
            });
          });
        } catch (err) {
          slotGrid.innerHTML = `<div class="alert alert-error" style="grid-column:1/-1;">${esc(err.message)}</div>`;
        }
      }

      async function loadSameDeptDoctors() {
        const selectedBranch = branchSel.value;
        selectedTime = "";
        submitBtn.disabled = true;
        docSel.innerHTML = `<option value="">Loading available doctors...</option>`;
        try {
          const params = new URLSearchParams({ available: "true" });
          if (dept) params.set("specialization", dept);
          if (selectedBranch) params.set("branchId", selectedBranch);
          const docs = await api(`/api/doctors?${params.toString()}`);
          if (!docs.length) {
            docSel.innerHTML = `<option value="">No available ${esc(dept || "department")} doctors at this branch</option>`;
            hint.textContent = "Try selecting another branch.";
            slotGrid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">No available doctors in ${esc(dept || "this department")} at this branch.</div>`;
            submitBtn.disabled = true;
            return;
          }
          docSel.innerHTML = docs
            .map(
              (d) =>
                `<option value="${esc(d.doctorId)}" ${d.doctorId === curDoctorId ? "selected" : ""}>${esc(d.fullName)} — ${esc(d.specialization)}</option>`
            )
            .join("");
          hint.textContent = `${docs.length} available doctor(s) in ${dept || "this department"} at ${branchName(selectedBranch)}.`;
          await loadRescheduleSlots();
        } catch (err) {
          docSel.innerHTML = `<option value="">Failed to load doctors</option>`;
          hint.textContent = err.message;
          submitBtn.disabled = true;
        }
      }

      branchSel.addEventListener("change", loadSameDeptDoctors);
      docSel.addEventListener("change", loadRescheduleSlots);
      dateInp.addEventListener("change", loadRescheduleSlots);
      loadSameDeptDoctors();

      body.querySelector("#resched-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!selectedTime) return;
        const fd = new FormData(e.target);
        try {
          await api(`/api/appointments/${apptId}/reschedule`, {
            method: "PATCH",
            body: {
              branch_id: fd.get("branch_id"),
              doctor_id: fd.get("doctor_id"),
              appointment_date: fd.get("appointment_date"),
              appointment_time: selectedTime,
            },
          });
          closeModal();
          showToast("Appointment rescheduled!", "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#resched-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

function openCancelModal(apptId) {
  openModal(
    "Cancel Appointment",
    `<form id="cancel-form" class="stack-md">
      <p class="muted">Patients can self-cancel up to 120 minutes before their slot. Staff can cancel anytime.</p>
      <div class="field"><label>Reason</label><input name="reason" value="Change of plans" required /></div>
      <div id="cancel-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-danger">Confirm Cancellation</button>
    </form>`,
    (body) => {
      body.querySelector("#cancel-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          await api(`/api/appointments/${apptId}/cancel`, {
            method: "PATCH",
            body: { reason: fd.get("reason") },
          });
          closeModal();
          showToast("Appointment cancelled.", "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#cancel-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

function openLeaveQueueModal(queueEntryId) {
  openModal(
    "Leave Active Queue",
    `<form id="leave-form" class="stack-md">
      <p class="muted">You'll be marked <strong>LEFT WITHOUT CONSULTATION</strong> and may rejoin once on the same day via reception.</p>
      <div class="field"><label>Reason</label><input name="reason" value="Stepped out" required /></div>
      <div id="leave-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-danger">Leave Queue</button>
    </form>`,
    (body) => {
      body.querySelector("#leave-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          await api(`/api/queue/${queueEntryId}/leave`, {
            method: "POST",
            body: { reason: fd.get("reason") },
          });
          closeModal();
          showToast("Left queue.", "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#leave-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

async function renderPatientFollowUps(container) {
  const pid = state.user.patientId;
  const rows = await api(`/api/patients/${pid}/follow-ups`);
  container.innerHTML = rows.length
    ? `<div class="grid-3">${rows
        .map((fu) => {
          const canBook = ["RECOMMENDED", "PENDING", "MISSED"].includes(fu.status);
          return `<div class="card stack-sm">
            <div class="flex-between">
              <strong>${esc(doctorName(fu.recommendedDoctorId))}</strong>
              ${statusPill(fu.status)}
            </div>
            <p class="muted">Recommended: <strong>${esc(fu.recommendedDate)}</strong></p>
            <p class="muted">Valid until: ${esc(fu.validUntilDate)}</p>
            <p class="muted">Branch: ${esc(branchName(fu.preferredBranchId))}</p>
            ${fu.notes ? `<p>${esc(fu.notes)}</p>` : ""}
            ${fu.actualVisitDate ? `<p class="muted">Completed on: ${esc(fu.actualVisitDate)}</p>` : ""}
            ${
              canBook
                ? `<button type="button" class="btn btn-primary btn-sm" data-book-fu="${esc(fu.followUpId)}" data-doc="${esc(fu.recommendedDoctorId)}" data-branch="${esc(fu.preferredBranchId || state.selectedBranchId)}" data-date="${esc(fu.recommendedDate)}">Book Follow-Up</button>`
                : ""
            }
          </div>`;
        })
        .join("")}</div>`
    : `<div class="empty-state">No follow-up recommendations yet.</div>`;

  container.querySelectorAll("[data-book-fu]").forEach((btn) => {
    btn.addEventListener("click", () => {
      openModal(
        "Book Follow-Up Appointment",
        `<form id="fu-book-form" class="stack-md">
          <div class="field"><label>Branch</label><select name="branch_id">${branchOptionsHtml(btn.dataset.branch, false, true)}</select></div>
          <div class="field"><label>Doctor (same specialization if switching)</label><select name="doctor_id">${doctorOptionsHtml(btn.dataset.doc)}</select></div>
          <div class="form-row">
            <div class="field"><label>Date</label><input name="appointment_date" type="date" min="${esc(todayIso())}" value="${esc(btn.dataset.date)}" required /></div>
            <div class="field"><label>Time (HH:MM)</label><input name="appointment_time" type="time" value="10:00" required /></div>
          </div>
          <label class="checkbox-line">
            <input type="checkbox" name="approved" />
            <span>I approve switching to an alternative doctor (same specialization)</span>
          </label>
          <div id="fu-book-err" class="alert alert-error hidden"></div>
          <button type="submit" class="btn btn-primary">Confirm Follow-Up</button>
        </form>`,
        (body) => {
          body.querySelector("#fu-book-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            try {
              const res = await api(`/api/follow-ups/${btn.dataset.bookFu}/book`, {
                method: "POST",
                body: {
                  branch_id: fd.get("branch_id"),
                  doctor_id: fd.get("doctor_id"),
                  appointment_date: fd.get("appointment_date"),
                  appointment_time: fd.get("appointment_time"),
                  patient_approved_alternative_doctor: Boolean(fd.get("approved")),
                },
              });
              closeModal();
              showToast(
                res.isOutsideRecommendedWindow
                  ? `Booked ${res.appointmentCode} (flagged outside recommended window).`
                  : `Booked follow-up ${res.appointmentCode}!`,
                "success"
              );
              await renderCurrentView();
            } catch (err) {
              const box = body.querySelector("#fu-book-err");
              box.textContent = err.message;
              box.classList.remove("hidden");
            }
          });
        }
      );
    });
  });
}

async function renderPatientSettings(container) {
  const p = await api(`/api/patients/${state.user.patientId}`);
  container.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3>Profile &amp; Notification Preferences</h3></div>
        <form id="patient-pref-form" class="stack-md">
          <div class="field"><label>Full Name</label><input name="full_name" value="${esc(p.fullName)}" required /></div>
          <div class="form-row">
            <div class="field"><label>Age</label><input name="age" type="number" min="0" max="130" value="${esc(p.age)}" required /></div>
            <div class="field"><label>Phone</label><input name="phone" value="${esc(p.phone)}" required /></div>
          </div>
          <div class="field"><label>Email</label><input name="email" type="email" value="${esc(p.email || "")}" /></div>
          <label class="checkbox-line">
            <input type="checkbox" name="allow" ${p.allowNonessentialNotifications ? "checked" : ""} />
            <span>Receive non-essential reminders (follow-up suggestions, routine updates)</span>
          </label>
          <p class="muted">Essential safety alerts (cancellations, delays, turn approaching) are always sent.</p>
          <div id="pref-err" class="alert alert-error hidden"></div>
          <button type="submit" class="btn btn-primary">Save Changes</button>
        </form>
      </div>
      <div class="card">
        <div class="card-header"><h3>Patient Identity</h3></div>
        <div class="stack-sm">
          <p class="muted">Patient ID (share with reception for walk-ins):</p>
          <div class="alert alert-info mono">${esc(p.patientId)}</div>
          <p class="muted">User ID:</p>
          <div class="alert alert-info mono">${esc(state.user.userId)}</div>
        </div>
      </div>
    </div>`;

  document.getElementById("patient-pref-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api(`/api/patients/${p.patientId}`, {
        method: "PUT",
        body: {
          full_name: fd.get("full_name"),
          age: Number(fd.get("age")),
          phone: fd.get("phone"),
          email: fd.get("email") || null,
          allow_nonessential_notifications: Boolean(fd.get("allow")),
        },
      });
      showToast("Profile updated.", "success");
    } catch (err) {
      const box = document.getElementById("pref-err");
      box.textContent = err.message;
      box.classList.remove("hidden");
    }
  });
}

/* ===========================
   RECEPTIONIST VIEWS
   =========================== */
function renderNoShowTable(rows) {
  return `<div class="table-wrap"><table>
    <thead><tr><th>Patient</th><th>Phone</th><th>Doctor</th><th>Date &amp; Time</th><th>Booking Type</th><th>Follow-Up</th></tr></thead>
    <tbody>${rows
      .map(
        (r) => `<tr>
          <td><strong>${esc(r.patientName)}</strong></td>
          <td class="mono">${esc(r.patientPhone || "—")}</td>
          <td>${esc(r.doctorName)}</td>
          <td class="mono">${esc(r.appointmentDate)} · ${esc(r.appointmentTime)}</td>
          <td>${esc(r.bookingType)}</td>
          <td>${r.followUpMissed ? statusPill("MISSED") : `<span class="muted">—</span>`}</td>
        </tr>`
      )
      .join("")}</tbody>
  </table></div>`;
}

function showNoShowSweepModal(res) {
  const newlyMarked = Array.isArray(res.markedNoShowDetails) ? res.markedNoShowDetails : [];
  const alreadyToday = Array.isArray(res.existingNoShowToday) ? res.existingNoShowToday : [];
  const hasAny = newlyMarked.length > 0 || alreadyToday.length > 0;
  openModal(
    "No-Show Sweep Results",
    `<div class="stack-md">
      <div class="alert ${hasAny ? "alert-warn" : "alert-info"}">
        Checked <strong>${res.evaluatedCount}</strong> scheduled appointment(s) ·
        <strong>${res.markedNoShowCount}</strong> newly marked NO_SHOW ·
        <strong>${res.markedMissedFollowUpsCount}</strong> missed follow-up(s).
      </div>
      ${
        newlyMarked.length
          ? `<div class="stack-sm">
              <h4>Newly Marked as No-Show (${newlyMarked.length})</h4>
              ${renderNoShowTable(newlyMarked)}
            </div>`
          : ""
      }
      ${
        alreadyToday.length
          ? `<div class="stack-sm">
              <h4>Already Marked No-Show Today (${alreadyToday.length})</h4>
              ${renderNoShowTable(alreadyToday)}
            </div>`
          : ""
      }
      ${
        !hasAny
          ? `<div class="empty-state">No missed appointments found. Everyone scheduled so far is on time, checked in, or completed.</div>`
          : ""
      }
    </div>`
  );
}

async function renderReceptionQueue(container) {
  await loadDirectory();
  container.innerHTML = `
    <div class="card stack-md">
      <div class="filter-bar">
        <div class="field" style="flex:1;min-width:220px;"><label>Branch</label><select id="rq-branch">${branchOptionsHtml(state.selectedBranchId)}</select></div>
        <div class="field" style="flex:1;min-width:220px;"><label>Doctor</label><select id="rq-doctor">
          <option value="">All doctors</option>
          ${state.doctors
            .map((d) => `<option value="${esc(d.doctorId)}">${esc(d.fullName)} — ${esc(d.specialization)}</option>`)
            .join("")}
        </select></div>
        <div class="field" style="min-width:170px;"><label>Date</label><input id="rq-date" type="date" value="${esc(todayIso())}" /></div>
        <button type="button" class="btn btn-secondary" id="rq-load">Load Queue</button>
      </div>
      <div class="flex-wrap" style="border-top:1px solid var(--border);padding-top:12px;">
        <button type="button" class="btn btn-primary" id="rq-walkin">+ Walk-In</button>
        <button type="button" class="btn btn-danger" id="rq-emergency">+ Emergency</button>
        <button type="button" class="btn btn-amber" id="rq-transit">Transit Delay</button>
        <button type="button" class="btn btn-ghost" id="rq-sweep">No-Show Sweep</button>
      </div>
    </div>
    <div id="rq-summary"></div>
    <div id="rq-cards" class="stack-md"></div>`;

  const branchSel = document.getElementById("rq-branch");
  const docSel = document.getElementById("rq-doctor");
  const dateInp = document.getElementById("rq-date");
  const rqSummary = document.getElementById("rq-summary");
  const rqCards = document.getElementById("rq-cards");

  function renderDayRows(appts, selectedDate) {
    if (!appts.length) {
      return `<div class="empty-state">No appointments or waiting patients for this doctor on ${esc(selectedDate)}.</div>`;
    }
    const isToday = selectedDate === todayIso();
    return `<div class="table-wrap"><table>
      <thead><tr><th>Time</th><th>Patient</th><th>Booking Type</th><th>Queue</th><th>Status</th><th>Actions</th></tr></thead>
      <tbody>${appts
        .map((a) => {
          const queueCell = a.queueEntryId
            ? `<div class="stack-xs">
                <span><strong>${a.queueStatus === "IN_CONSULTATION" ? "IN" : a.queuePosition ? "#" + a.queuePosition : "—"}</strong> ${a.priorityLevel ? statusPill(a.priorityLevel) : ""}</span>
                <span class="muted">${a.queueStatus === "WAITING" ? `${a.estimatedWaitMins ?? 0} min wait` : esc(a.queueStatus || "")}</span>
              </div>`
            : `<span class="muted">—</span>`;
          let actionsHtml = `<span class="muted">—</span>`;
          if (a.queueStatus === "WAITING") {
            actionsHtml = `<div class="flex-wrap">
              <button class="btn btn-secondary btn-xs" data-prio="${esc(a.queueEntryId)}" data-cur="${esc(a.priorityLevel || "NORMAL")}">Priority</button>
              <button class="btn btn-danger btn-xs" data-leave="${esc(a.queueEntryId)}">Leave</button>
            </div>`;
          } else if (a.queueStatus === "IN_CONSULTATION") {
            actionsHtml = `<span class="muted">Protected</span>`;
          } else if (a.queueStatus === "LEFT_QUEUE" && isToday) {
            actionsHtml = (a.rejoinCount || 0) < 1
              ? `<button class="btn btn-secondary btn-xs" data-rejoin="${esc(a.queueEntryId)}">Rejoin</button>`
              : `<span class="muted">Rejoin used</span>`;
          } else if (a.status === "SCHEDULED" && isToday) {
            actionsHtml = `<button class="btn btn-primary btn-xs" data-checkin="${esc(a.appointmentId)}">Check In</button>`;
          }
          return `<tr>
            <td class="mono"><strong>${esc(a.appointmentTime)}</strong></td>
            <td><strong>${esc(a.patientName)}</strong>${a.patientPhone ? `<div class="muted mono">${esc(a.patientPhone)}</div>` : ""}</td>
            <td>${esc(a.bookingType)}</td>
            <td>${queueCell}</td>
            <td>${statusPill(a.status)}</td>
            <td>${actionsHtml}</td>
          </tr>`;
        })
        .join("")}</tbody>
    </table></div>`;
  }

  function renderSummaryStrip(allAppts, selectedDate) {
    let scheduled = 0;
    let activeQueue = 0;
    let completed = 0;
    let noShow = 0;
    let cancelled = 0;
    allAppts.forEach((a) => {
      if (a.status === "SCHEDULED") scheduled += 1;
      else if (a.queueStatus === "WAITING" || a.queueStatus === "IN_CONSULTATION" || a.status === "CHECKED_IN" || a.status === "WAITING" || a.status === "IN_CONSULTATION") activeQueue += 1;
      else if (a.status === "COMPLETED") completed += 1;
      else if (a.status === "NO_SHOW") noShow += 1;
      else cancelled += 1;
    });
    const totalLabel = selectedDate === todayIso() ? "Total Today" : `Total (${selectedDate})`;
    rqSummary.innerHTML = `<div class="kpi-grid kpi-grid-6">
      <div class="kpi-card"><div class="kpi-label">${esc(totalLabel)}</div><div class="kpi-value">${allAppts.length}</div></div>
      <div class="kpi-card"><div class="kpi-label">Scheduled</div><div class="kpi-value">${scheduled}</div></div>
      <div class="kpi-card"><div class="kpi-label">In Queue / Room</div><div class="kpi-value">${activeQueue}</div></div>
      <div class="kpi-card"><div class="kpi-label">Completed</div><div class="kpi-value">${completed}</div></div>
      <div class="kpi-card"><div class="kpi-label">No-Show</div><div class="kpi-value">${noShow}</div></div>
      <div class="kpi-card"><div class="kpi-label">Cancelled / Other</div><div class="kpi-value">${cancelled}</div></div>
    </div>`;
  }

  async function loadQueue() {
    state.selectedBranchId = branchSel.value;
    const chosenDocId = docSel.value;
    const selectedDate = dateInp.value || todayIso();
    const targetDocs = chosenDocId
      ? state.doctors.filter((d) => d.doctorId === chosenDocId)
      : state.doctors;

    if (!targetDocs.length) {
      rqSummary.innerHTML = "";
      rqCards.innerHTML = `<div class="card"><div class="empty-state">No doctors found.</div></div>`;
      return;
    }

    const qParams = new URLSearchParams({ date: selectedDate, branchId: branchSel.value });
    if (chosenDocId) qParams.set("doctorId", chosenDocId);
    const dayAppts = await api(`/api/appointments?${qParams.toString()}`);

    renderSummaryStrip(dayAppts, selectedDate);

    const byDoctor = new Map();
    targetDocs.forEach((d) => byDoctor.set(d.doctorId, []));
    dayAppts.forEach((a) => {
      if (!byDoctor.has(a.doctorId)) byDoctor.set(a.doctorId, []);
      byDoctor.get(a.doctorId).push(a);
    });

    rqCards.innerHTML = targetDocs
      .map((doctor) => {
        const rows = byDoctor.get(doctor.doctorId) || [];
        const activeCount = rows.filter((r) => r.queueStatus === "WAITING" || r.queueStatus === "IN_CONSULTATION").length;
        const noShowCount = rows.filter((r) => r.status === "NO_SHOW").length;
        const subtitleParts = [
          branchName(branchSel.value),
          `${rows.length} appointment${rows.length === 1 ? "" : "s"}`,
          `${activeCount} in queue`,
        ];
        if (noShowCount > 0) subtitleParts.push(`${noShowCount} no-show`);
        return `
        <div class="card">
          <div class="card-header">
            <div>
              <h3>${esc(doctor.fullName)} · ${esc(doctor.specialization)}</h3>
              <p class="muted">${esc(subtitleParts.join(" · "))}</p>
            </div>
            ${statusPill(doctor.availabilityStatus)}
          </div>
          ${renderDayRows(rows, selectedDate)}
        </div>`;
      })
      .join("");

    rqCards.querySelectorAll("[data-prio]").forEach((b) =>
      b.addEventListener("click", () => openPriorityModal(b.dataset.prio, b.dataset.cur))
    );
    rqCards.querySelectorAll("[data-leave]").forEach((b) =>
      b.addEventListener("click", () => openLeaveQueueModal(b.dataset.leave))
    );
    rqCards.querySelectorAll("[data-rejoin]").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          const res = await api(`/api/queue/${encodeURIComponent(b.dataset.rejoin)}/rejoin`, {
            method: "POST",
          });
          showToast(`Rejoined at position #${res.queuePosition} (${res.estimatedWaitMins}m wait).`, "success");
          await loadQueue();
        } catch (err) {
          showToast(err.message, "error");
        }
      })
    );
    rqCards.querySelectorAll("[data-checkin]").forEach((b) =>
      b.addEventListener("click", async () => {
        try {
          const res = await api(`/api/appointments/${encodeURIComponent(b.dataset.checkin)}/check-in`, {
            method: "POST",
            body: { checkin_branch_id: branchSel.value },
          });
          showToast(`Checked in! Position #${res.queuePosition}, est. wait ${res.estimatedWaitMins} min.`, "success");
          await loadQueue();
        } catch (err) {
          showToast(err.message, "error");
        }
      })
    );
  }

  branchSel.addEventListener("change", loadQueue);
  docSel.addEventListener("change", loadQueue);
  dateInp.addEventListener("change", loadQueue);
  document.getElementById("rq-load").addEventListener("click", loadQueue);
  document.getElementById("rq-walkin").addEventListener("click", () => openWalkInModal(branchSel.value, docSel.value || state.doctors[0]?.doctorId || ""));
  document.getElementById("rq-emergency").addEventListener("click", () => openEmergencyModal(branchSel.value, docSel.value || state.doctors[0]?.doctorId || ""));
  document.getElementById("rq-transit").addEventListener("click", () => openTransitDelayModal(docSel.value || state.doctors[0]?.doctorId || "", branchSel.value));
  document.getElementById("rq-sweep").addEventListener("click", async () => {
    try {
      const res = await api("/api/admin/rules/no-show-sweep", {
        method: "POST",
        body: { branch_id: branchSel.value },
      });
      await loadQueue();
      showNoShowSweepModal(res);
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  await loadQueue();
}

function openWalkInModal(branchId, doctorId) {
  openModal(
    "Register Walk-In",
    `<form id="wi-form" class="stack-md">
      <div class="field"><label>Patient ID</label><input name="patient_id" placeholder="Paste Patient ID" required /></div>
      <div class="form-row">
        <div class="field"><label>Branch</label><select name="branch_id">${branchOptionsHtml(branchId, false, true)}</select></div>
        <div class="field"><label>Doctor</label><select name="doctor_id">${doctorOptionsHtml(doctorId)}</select></div>
      </div>
      <div class="field"><label>Follow-Up ID (optional)</label><input name="follow_up_id" placeholder="Link open follow-up if any" /></div>
      <div id="wi-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-primary">Add to Queue</button>
    </form>`,
    (body) => {
      body.querySelector("#wi-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          const res = await api("/api/queue/walk-in", {
            method: "POST",
            body: {
              patient_id: fd.get("patient_id").trim(),
              doctor_id: fd.get("doctor_id"),
              branch_id: fd.get("branch_id"),
              follow_up_id: fd.get("follow_up_id").trim() || null,
            },
          });
          closeModal();
          showToast(`Walk-in queued at #${res.queuePosition} (${res.estimatedWaitMins}m wait).`, "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#wi-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

function openEmergencyModal(branchId, doctorId) {
  const isRecep = state.user.role === "RECEPTIONIST";
  openModal(
    "Register Emergency Case",
    `<form id="emg-form" class="stack-md">
      <div class="alert alert-warn">Active consultations are never interrupted. Emergency enters position #1 of WAITING and auto-releases other branch bookings.</div>
      <div class="field"><label>Patient ID</label><input name="patient_id" placeholder="Paste Patient ID" required /></div>
      <div class="form-row">
        <div class="field"><label>Branch</label><select name="branch_id" id="emg-branch">${branchOptionsHtml(branchId, false, true)}</select></div>
        <div class="field"><label>Available Doctor</label><select name="doctor_id" id="emg-doctor" required><option value="">Loading available doctors...</option></select></div>
      </div>
      <p id="emg-doc-hint" class="muted" style="margin:0;font-size:12px;">Showing only active, AVAILABLE doctors with free slots today at the selected branch.</p>
      <div class="form-row">
        <div class="field"><label>Priority</label><select name="priority_level"><option value="EMERGENCY">EMERGENCY</option><option value="HIGH">HIGH</option></select></div>
        ${
          isRecep
            ? `<div class="field"><label>Confirmed By (Doctor / Admin)</label><select name="confirmed_by_staff_id" id="emg-confirmer" required><option value="">Loading staff...</option></select></div>`
            : `<div class="field"><label>Confirmed By</label><input value="${esc(state.user.name || state.user.role)} (you)" disabled /></div>`
        }
      </div>
      <div class="field"><label>Reason</label><input name="reason" placeholder="Acute chest pain" required /></div>
      <div id="emg-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-danger" id="emg-submit">Insert Emergency</button>
    </form>`,
    (body) => {
      const branchSel = body.querySelector("#emg-branch");
      const docSel = body.querySelector("#emg-doctor");
      const hint = body.querySelector("#emg-doc-hint");
      const submitBtn = body.querySelector("#emg-submit");
      const confirmerSel = body.querySelector("#emg-confirmer");

      if (confirmerSel) {
        api("/api/auth/clinical-confirmers")
          .then((staff) => {
            if (!staff.length) {
              confirmerSel.innerHTML = `<option value="">No active DOCTOR/ADMIN found</option>`;
              return;
            }
            confirmerSel.innerHTML = staff
              .map(
                (s) =>
                  `<option value="${esc(s.userId)}">${esc(s.name)} (${esc(s.role)})</option>`
              )
              .join("");
          })
          .catch(() => {
            confirmerSel.innerHTML = `<option value="">Failed to load staff</option>`;
          });
      }

      async function refreshEmergencyDoctors(preferredDocId = "") {
        const selectedBranch = branchSel.value;
        docSel.innerHTML = `<option value="">Checking availability...</option>`;
        submitBtn.disabled = true;
        if (!selectedBranch) {
          docSel.innerHTML = `<option value="">Select a branch first</option>`;
          return;
        }
        try {
          const today = todayIso();
          const now = new Date();
          const nowMins = now.getHours() * 60 + now.getMinutes();
          const docs = await api(
            `/api/doctors?available=true&branchId=${encodeURIComponent(selectedBranch)}`
          );
          const checks = await Promise.all(
            docs.map(async (d) => {
              const slotRes = await api(
                `/api/doctors/${encodeURIComponent(d.doctorId)}/slots?branchId=${encodeURIComponent(selectedBranch)}&date=${encodeURIComponent(today)}&forEmergency=true`
              );
              const slots = Array.isArray(slotRes.availableSlots) ? slotRes.availableSlots : [];
              const duration = Number(d.consultationDurationMins) || 15;
              const freeNow = slots.some((s) => {
                const [hh, mm] = s.split(":").map(Number);
                const start = hh * 60 + mm;
                return nowMins >= start && nowMins < start + duration;
              });
              const nextSlot = slots.find((s) => {
                const [hh, mm] = s.split(":").map(Number);
                return hh * 60 + mm >= nowMins;
              });
              return { doc: d, slots, freeNow, nextSlot };
            })
          );
          const eligible = checks.filter((c) => c.slots.length > 0 && (c.freeNow || Boolean(c.nextSlot)));
          if (!eligible.length) {
            docSel.innerHTML = `<option value="">No available doctors with free slots today</option>`;
            hint.textContent = "All doctors at this branch are busy, on leave, unavailable, or have no free slots left today. Try another branch.";
            submitBtn.disabled = true;
            return;
          }
          eligible.sort((a, b) => Number(b.freeNow) - Number(a.freeNow));
          docSel.innerHTML = eligible
            .map((item) => {
              const tag = item.freeNow ? "Free now" : `Next free: ${item.nextSlot}`;
              const sel = item.doc.doctorId === preferredDocId ? "selected" : "";
              return `<option value="${esc(item.doc.doctorId)}" ${sel}>${esc(item.doc.fullName)} — ${esc(item.doc.specialization)} (${esc(tag)})</option>`;
            })
            .join("");
          hint.textContent = `${eligible.length} available doctor(s) with free slots today at ${branchName(selectedBranch)}.`;
          submitBtn.disabled = false;
        } catch (err) {
          docSel.innerHTML = `<option value="">Failed to load doctors</option>`;
          hint.textContent = err.message;
          submitBtn.disabled = true;
        }
      }

      branchSel.addEventListener("change", () => refreshEmergencyDoctors(""));
      refreshEmergencyDoctors(doctorId || "");

      body.querySelector("#emg-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          const res = await api("/api/queue/emergency", {
            method: "POST",
            body: {
              patient_id: fd.get("patient_id").trim(),
              doctor_id: fd.get("doctor_id"),
              branch_id: fd.get("branch_id"),
              priority_level: fd.get("priority_level"),
              confirmed_by_staff_id: confirmerSel ? confirmerSel.value || null : null,
              reason: fd.get("reason"),
            },
          });
          closeModal();
          showToast(`Emergency queued at #${res.queuePosition}. Notified ${res.affectedPatientsNotified ?? 0} waiting patients.`, "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#emg-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

function openPriorityModal(queueEntryId, current) {
  const isRecep = state.user.role === "RECEPTIONIST";
  openModal(
    "Update Queue Priority",
    `<form id="prio-form" class="stack-md">
      <div class="field"><label>Priority Level</label><select name="priority_level">
        ${["EMERGENCY", "HIGH", "NORMAL", "WALK_IN"].map((p) => `<option value="${p}" ${p === current ? "selected" : ""}>${p}</option>`).join("")}
      </select></div>
      ${isRecep ? `<div class="field"><label>Confirmed By (for EMERGENCY)</label><select name="confirmed_by_staff_id" id="prio-confirmer"><option value="">Loading staff...</option></select></div>` : ""}
      <div class="field"><label>Audit Reason (min 3 chars)</label><input name="reason" minlength="3" required /></div>
      <div id="prio-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-primary">Update Priority</button>
    </form>`,
    (body) => {
      const prioLevelSel = body.querySelector("select[name='priority_level']");
      const prioConfSel = body.querySelector("#prio-confirmer");
      function syncEmergencyReq() {
        if (prioConfSel && prioLevelSel) {
          prioConfSel.required = prioLevelSel.value === "EMERGENCY";
        }
      }
      if (prioLevelSel) {
        prioLevelSel.addEventListener("change", syncEmergencyReq);
      }
      syncEmergencyReq();
      if (prioConfSel) {
        api("/api/auth/clinical-confirmers")
          .then((staff) => {
            prioConfSel.innerHTML = staff
              .map((s) => `<option value="${esc(s.userId)}">${esc(s.name)} (${esc(s.role)})</option>`)
              .join("");
          })
          .catch(() => {
            prioConfSel.innerHTML = `<option value="">Failed to load staff</option>`;
          });
      }
      body.querySelector("#prio-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          await api(`/api/queue/${queueEntryId}/priority`, {
            method: "PATCH",
            body: {
              priority_level: fd.get("priority_level"),
              confirmed_by_staff_id: (fd.get("confirmed_by_staff_id") || "").trim() || null,
              reason: fd.get("reason"),
            },
          });
          closeModal();
          showToast("Priority updated.", "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#prio-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

function openTransitDelayModal(doctorId, toBranchId) {
  openModal(
    "Record Cross-Branch Transit Delay",
    `<form id="td-form" class="stack-md">
      <p class="muted">Propagates doctor travel delay to all waiting patients at the destination branch.</p>
      <div class="field"><label>Doctor</label><select name="doctor_id">${doctorOptionsHtml(doctorId)}</select></div>
      <div class="form-row">
        <div class="field"><label>From Branch</label><select name="from_branch_id">${branchOptionsHtml(state.branches[0]?.branchId || "")}</select></div>
        <div class="field"><label>To Branch</label><select name="to_branch_id">${branchOptionsHtml(toBranchId || state.branches[1]?.branchId || "")}</select></div>
      </div>
      <div class="form-row">
        <div class="field"><label>Delay (mins)</label><input name="delay_mins" type="number" min="1" max="240" value="15" required /></div>
        <div class="field"><label>Reason</label><input name="reason" value="Traffic delay between branches" required /></div>
      </div>
      <div id="td-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-amber">Propagate Delay</button>
    </form>`,
    (body) => {
      body.querySelector("#td-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          const res = await api(`/api/doctors/${fd.get("doctor_id")}/transit-delay`, {
            method: "POST",
            body: {
              from_branch_id: fd.get("from_branch_id"),
              to_branch_id: fd.get("to_branch_id"),
              delay_mins: Number(fd.get("delay_mins")),
              reason: fd.get("reason"),
            },
          });
          closeModal();
          showToast(`Notified ${res.notifiedPatientsCount} waiting patients (+${res.delayMins}m).`, "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#td-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

async function renderReceptionCheckIn(container) {
  await loadDirectory();
  container.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3>Check In Appointment</h3></div>
        <form id="ci-form" class="stack-md">
          <div class="field"><label>Appointment ID</label><input name="appointment_id" placeholder="Paste Appointment ID" required /></div>
          <div class="field"><label>Arrival Branch</label><select name="checkin_branch_id">${branchOptionsHtml(state.selectedBranchId, false, true)}</select></div>
          <div id="ci-result"></div>
          <button type="submit" class="btn btn-primary">Check In Patient</button>
        </form>
      </div>

      <div class="card">
        <div class="card-header"><h3>Book Appointment for Patient</h3></div>
        <form id="rb-form" class="stack-md">
          <div class="field"><label>Patient ID</label><input name="patient_id" placeholder="Paste Patient ID" required /></div>
          <div class="form-row">
            <div class="field"><label>Branch</label><select name="branch_id">${branchOptionsHtml(state.selectedBranchId, false, true)}</select></div>
            <div class="field"><label>Doctor</label><select name="doctor_id">${doctorOptionsHtml(state.selectedDoctorId)}</select></div>
          </div>
          <div class="form-row">
            <div class="field"><label>Date</label><input name="appointment_date" type="date" min="${esc(todayIso())}" value="${esc(tomorrowIso())}" required /></div>
            <div class="field"><label>Time (HH:MM)</label><input name="appointment_time" type="time" value="10:00" required /></div>
          </div>
          <div id="rb-result"></div>
          <button type="submit" class="btn btn-primary">Create Booking</button>
        </form>
      </div>
    </div>`;

  document.getElementById("ci-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const apptId = fd.get("appointment_id").trim();
    const arrBranch = fd.get("checkin_branch_id");
    const resBox = document.getElementById("ci-result");
    try {
      const res = await api(`/api/appointments/${encodeURIComponent(apptId)}/check-in`, {
        method: "POST",
        body: {
          checkin_branch_id: arrBranch,
        },
      });
      resBox.innerHTML = `<div class="alert alert-info">Checked in! Position <strong>#${res.queuePosition}</strong>, est. wait <strong>${res.estimatedWaitMins} min</strong>${res.isLateArrival ? " (late within grace)" : ""}.</div>`;
      showToast("Patient checked in.", "success");
    } catch (err) {
      if (err.data?.errorCode === "BRANCH_MISMATCH") {
        const d = err.data.details || {};
        const slots = Array.isArray(d.suggestedAlternateBranchSlots) ? d.suggestedAlternateBranchSlots : [];
        resBox.innerHTML = `<div class="alert alert-warn stack-sm">
          <div><strong>BRANCH MISMATCH:</strong> ${esc(err.data.message)}</div>
          <div class="muted">Within 15-min grace period: <strong>${d.withinGracePeriod ? `Yes (${d.remainingGraceMins}m left)` : "No"}</strong></div>
          ${slots.length ? `<div class="muted">Doctor's split-shift slots at arrival branch today: <strong>${esc(slots.slice(0, 5).join(", "))}</strong></div>` : ""}
          <button type="button" class="btn btn-primary btn-sm" id="btn-transfer-mismatch">Transfer to ${esc(branchName(arrBranch))}</button>
        </div>`;
        resBox.querySelector("#btn-transfer-mismatch").addEventListener("click", () =>
          openTransferModal(apptId, arrBranch)
        );
      } else {
        resBox.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
      }
    }
  });

  document.getElementById("rb-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const box = document.getElementById("rb-result");
    try {
      const res = await api("/api/appointments", {
        method: "POST",
        body: {
          patient_id: fd.get("patient_id").trim(),
          doctor_id: fd.get("doctor_id"),
          branch_id: fd.get("branch_id"),
          appointment_date: fd.get("appointment_date"),
          appointment_time: fd.get("appointment_time"),
        },
      });
      box.innerHTML = `<div class="alert alert-info">Booked <strong>${esc(res.appointmentCode)}</strong><br/><span class="mono">ID: ${esc(res.appointmentId)}</span></div>`;
      showToast(`Booked ${res.appointmentCode}!`, "success");
    } catch (err) {
      box.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
    }
  });
}

function openTransferModal(apptId, targetBranchId) {
  openModal(
    "Atomic Cross-Branch Transfer",
    `<form id="trf-form" class="stack-md">
      <p class="muted">Marks original appointment <strong>TRANSFERRED_OUT</strong> (releasing its slot &amp; notifying Doctor A) and creates a new appointment/walk-in at the target branch.</p>
      <div class="field"><label>Target Branch</label><select name="target_branch_id">${branchOptionsHtml(targetBranchId, false, true)}</select></div>
      <div class="field"><label>Target Doctor (optional)</label><select name="target_doctor_id">${doctorOptionsHtml("", true)}</select></div>
      <label class="checkbox-line">
        <input type="checkbox" name="as_walk_in" checked />
        <span>Admit immediately as walk-in at target branch</span>
      </label>
      <div class="field"><label>Reason</label><input name="reason" value="Patient arrived at alternate branch" required /></div>
      <div id="trf-err" class="alert alert-error hidden"></div>
      <button type="submit" class="btn btn-primary">Confirm Transfer</button>
    </form>`,
    (body) => {
      body.querySelector("#trf-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          const res = await api(`/api/appointments/${apptId}/transfer-branch`, {
            method: "POST",
            body: {
              target_branch_id: fd.get("target_branch_id"),
              target_doctor_id: fd.get("target_doctor_id") || null,
              as_walk_in: Boolean(fd.get("as_walk_in")),
              reason: fd.get("reason"),
            },
          });
          closeModal();
          showToast(`Transferred! New appt ID: ${shortId(res.newAppointmentId)}`, "success");
          await renderCurrentView();
        } catch (err) {
          const box = body.querySelector("#trf-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

async function renderReceptionPatients(container) {
  container.innerHTML = `
    <div class="card">
      <div class="flex-between" style="align-items:flex-end;">
        <form id="ps-form" class="filter-bar" style="flex:1;">
          <div class="field" style="flex:1;"><label>Search Name, Phone, Email, or ID</label><input id="ps-query" placeholder="e.g., Meenakshi" /></div>
          <button type="submit" class="btn btn-secondary">Search</button>
        </form>
        <button type="button" class="btn btn-primary" id="btn-reg-patient">+ Register Walk-In Patient</button>
      </div>
    </div>
    <div class="card">
      <div class="card-header"><h3>Patients</h3></div>
      <div id="ps-results"></div>
    </div>`;

  async function doSearch(query) {
    const pts = await api(`/api/patients?query=${encodeURIComponent(query || "")}`);
    const box = document.getElementById("ps-results");
    if (!pts.length) {
      box.innerHTML = `<div class="empty-state">No matching patients found.</div>`;
      return;
    }
    box.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>Name</th><th>Age</th><th>Phone</th><th>Email</th><th>Patient ID</th><th>Action</th></tr></thead>
      <tbody>${pts
        .map(
          (p) => `<tr>
            <td><strong>${esc(p.fullName)}</strong></td>
            <td>${esc(p.age)}</td>
            <td>${esc(p.phone)}</td>
            <td>${esc(p.email || "—")}</td>
            <td class="mono">${esc(p.patientId)}</td>
            <td><button class="btn btn-secondary btn-xs" data-hist="${esc(p.patientId)}">View History</button></td>
          </tr>`
        )
        .join("")}</tbody>
    </table></div>`;
    box.querySelectorAll("[data-hist]").forEach((btn) =>
      btn.addEventListener("click", () => openPatientHistoryModal(btn.dataset.hist))
    );
  }

  document.getElementById("ps-form").addEventListener("submit", (e) => {
    e.preventDefault();
    doSearch(document.getElementById("ps-query").value);
  });
  document.getElementById("btn-reg-patient").addEventListener("click", () => {
    openModal(
      "Register Patient",
      `<form id="rp-form" class="stack-md">
        <div class="field"><label>Full Name</label><input name="full_name" required /></div>
        <div class="form-row">
          <div class="field"><label>Age</label><input name="age" type="number" min="0" max="130" required /></div>
          <div class="field"><label>Phone (10 digits or +91…)</label><input name="phone" required /></div>
        </div>
        <div class="field"><label>Email (optional)</label><input name="email" type="email" /></div>
        <div id="rp-err" class="alert alert-error hidden"></div>
        <button type="submit" class="btn btn-primary">Register Patient</button>
      </form>`,
      (body) => {
        body.querySelector("#rp-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            const p = await api("/api/patients", {
              method: "POST",
              body: {
                full_name: fd.get("full_name"),
                age: Number(fd.get("age")),
                phone: fd.get("phone"),
                email: fd.get("email") || null,
              },
            });
            closeModal();
            showToast(`Registered ${p.fullName}!`, "success");
            await doSearch(p.phone);
          } catch (err) {
            const box = body.querySelector("#rp-err");
            box.textContent = err.message;
            box.classList.remove("hidden");
          }
        });
      }
    );
  });

  await doSearch("");
}

async function openPatientHistoryModal(patientId) {
  try {
    const h = await api(`/api/patients/${patientId}/history`);
    openModal(
      `History — ${h.fullName}`,
      `<div class="stack-md">
        <div><h4>Appointments (${h.appointments.length})</h4>
          ${h.appointments.slice(0, 8).map((a) => `<div class="notif-item"><div class="flex-between"><span class="mono">${esc(a.appointmentCode)}</span>${statusPill(a.status)}</div><p class="muted">${esc(a.date)} ${esc(a.time)} · ${esc(doctorName(a.doctorId))} · ${esc(branchName(a.branchId))}</p></div>`).join("") || `<p class="muted">None</p>`}
        </div>
        <div><h4>Consultations (${h.consultations.length})</h4>
          ${h.consultations.slice(0, 5).map((c) => `<div class="notif-item"><div class="flex-between"><span>${esc(formatDateTime(c.startedAt))}</span>${statusPill(c.status)}</div><p>${esc(c.outcomeNotes || "No notes")}</p></div>`).join("") || `<p class="muted">None</p>`}
        </div>
        <div><h4>Follow-Ups (${h.followUps.length})</h4>
          ${h.followUps.slice(0, 5).map((f) => `<div class="notif-item"><div class="flex-between"><span>${esc(f.recommendedDate)}</span>${statusPill(f.status)}</div><p class="muted">Doctor: ${esc(doctorName(f.recommendedDoctorId))}</p></div>`).join("") || `<p class="muted">None</p>`}
        </div>
      </div>`
    );
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ===========================
   DOCTOR VIEWS
   =========================== */
async function renderDoctorQueue(container) {
  await loadDirectory();
  const docId = state.user.doctorId || state.selectedDoctorId;
  const branchId = state.selectedBranchId || state.branches[0]?.branchId || "";

  container.innerHTML = `
    <div class="card">
      <div class="filter-bar">
        <div class="field"><label>Active Branch</label><select id="dq-branch">${branchOptionsHtml(branchId)}</select></div>
        <button type="button" class="btn btn-primary" id="dq-start">▶ Start Next Consultation</button>
        <button type="button" class="btn btn-danger" id="dq-emg">+ Emergency</button>
        <button type="button" class="btn btn-amber" id="dq-transit">Transit Delay</button>
      </div>
    </div>
    <div id="dq-active"></div>
    <div class="card">
      <div class="card-header"><h3>Live Queue</h3></div>
      <div id="dq-list"></div>
    </div>`;

  const branchSel = document.getElementById("dq-branch");
  const activeBox = document.getElementById("dq-active");
  const listBox = document.getElementById("dq-list");

  function renderActiveConsultation() {
    const c = state.activeConsultation;
    if (!c) {
      activeBox.innerHTML = "";
      return;
    }
    activeBox.innerHTML = `
      <div class="card highlight stack-md">
        <div class="flex-between">
          <div>
            <p class="muted">Active Consultation</p>
            <h3>${esc(c.patientName || "Patient")} ${c.patientAge !== null && c.patientAge !== undefined ? `<span class="muted" style="font-weight:400;font-size:14px;">(${esc(c.patientAge)} yrs)</span>` : ""} · ${statusPill(c.status)}</h3>
            ${c.patientPhone ? `<p class="muted mono" style="font-size:12px;">${esc(c.patientPhone)}</p>` : ""}
          </div>
          <div class="flex-wrap">
            <button class="btn btn-amber btn-sm" id="ac-delay">Record Delay</button>
            <button class="btn btn-primary btn-sm" id="ac-complete">Complete</button>
          </div>
        </div>
        ${
          c.linkedFollowUpContext
            ? `<div class="alert alert-info"><strong>Linked Follow-Up:</strong> Recommended ${esc(c.linkedFollowUpContext.recommendedDate)} ${c.linkedFollowUpContext.isOutsideRecommendedWindow ? "(booked outside window)" : ""} — ${esc(c.linkedFollowUpContext.notes || "No notes")}</div>`
            : ""
        }
        ${
          c.previousConsultations?.length
            ? `<div class="stack-sm"><strong class="muted">Previous Consultations (${c.previousConsultations.length})</strong>
              ${c.previousConsultations.slice(0, 3).map((pc) => `<div class="notif-item"><div class="notif-meta"><span>${esc(formatDateTime(pc.startedAt))}</span><span>${esc(branchName(pc.branchId))}</span></div><p>${esc(pc.outcomeNotes || "No notes")}</p></div>`).join("")}
            </div>`
            : `<p class="muted">No previous consultations for this patient.</p>`
        }
      </div>`;

    document.getElementById("ac-delay").addEventListener("click", () => {
      openModal(
        "Record Consultation Delay",
        `<form id="cd-form" class="stack-md">
          <div class="field"><label>Extra Delay (mins)</label><input name="extra_delay_mins" type="number" min="1" max="240" value="10" required /></div>
          <div class="field"><label>Reason</label><input name="reason" value="Extended assessment" required /></div>
          <div id="cd-err" class="alert alert-error hidden"></div>
          <button type="submit" class="btn btn-amber">Apply Delay &amp; Notify Queue</button>
        </form>`,
        (body) => {
          body.querySelector("#cd-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            try {
              const res = await api(`/api/consultations/${c.consultationId}/delay`, {
                method: "PATCH",
                body: { extra_delay_mins: Number(fd.get("extra_delay_mins")), reason: fd.get("reason") },
              });
              state.activeConsultation.status = res.status;
              closeModal();
              showToast(`Delay recorded (${res.totalDelayMins}m total).`, "success");
              renderActiveConsultation();
              await loadQueue();
            } catch (err) {
              const box = body.querySelector("#cd-err");
              box.textContent = err.message;
              box.classList.remove("hidden");
            }
          });
        }
      );
    });

    document.getElementById("ac-complete").addEventListener("click", () => {
      openModal(
        "Complete Consultation",
        `<form id="cc-form" class="stack-md">
          <div class="field"><label>Outcome Notes</label><textarea name="outcome_notes" placeholder="Summary notes for patient record" required></textarea></div>
          <div class="field"><label>Actual Duration (mins, optional)</label><input name="actual_duration_mins" type="number" min="1" max="360" /></div>
          <div id="cc-err" class="alert alert-error hidden"></div>
          <button type="submit" class="btn btn-primary">Complete Consultation</button>
        </form>`,
        (body) => {
          body.querySelector("#cc-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            const dur = fd.get("actual_duration_mins");
            try {
              const completed = await api(`/api/consultations/${c.consultationId}/complete`, {
                method: "POST",
                body: { outcome_notes: fd.get("outcome_notes"), actual_duration_mins: dur ? Number(dur) : null },
              });
              state.activeConsultation = null;
              closeModal();
              showToast("Consultation completed!", "success");
              renderActiveConsultation();
              await loadQueue();
              openRecommendFollowUpModal(completed.consultationId, c.branchId);
            } catch (err) {
              const box = body.querySelector("#cc-err");
              box.textContent = err.message;
              box.classList.remove("hidden");
            }
          });
        }
      );
    });
  }

  async function loadQueue() {
    state.selectedBranchId = branchSel.value;
    const queue = await api(
      `/api/doctors/${encodeURIComponent(docId)}/queue?branchId=${encodeURIComponent(branchSel.value)}`
    );
    if (state.activeConsultation && !state.activeConsultation.patientName) {
      const match = queue.find((q) => q.patientId === state.activeConsultation.patientId);
      if (match && match.patientName) {
        state.activeConsultation.patientName = match.patientName;
        state.activeConsultation.patientPhone = match.patientPhone || "";
        renderActiveConsultation();
      }
    }
    if (!queue.length) {
      listBox.innerHTML = `<div class="empty-state">No patients currently waiting at ${esc(branchName(branchSel.value))}.</div>`;
      return;
    }
    listBox.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>Pos</th><th>Patient</th><th>Priority</th><th>Status</th><th>Est. Wait</th><th>Actions</th></tr></thead>
      <tbody>${queue
        .map(
          (q) => `<tr>
            <td><strong>${q.queueStatus === "IN_CONSULTATION" ? "IN" : "#" + q.queuePosition}</strong></td>
            <td><strong>${esc(q.patientName || "Unknown Patient")}</strong>${q.patientPhone ? `<div class="muted mono">${esc(q.patientPhone)}</div>` : ""}</td>
            <td>${statusPill(q.priorityLevel)}</td>
            <td>${statusPill(q.queueStatus)}</td>
            <td>${q.estimatedWaitMins} min</td>
            <td>
              ${
                q.queueStatus === "WAITING"
                  ? `<div class="flex-wrap">
                      <button class="btn btn-secondary btn-xs" data-prio="${esc(q.queueEntryId)}" data-cur="${esc(q.priorityLevel)}">Priority</button>
                      <button class="btn btn-ghost btn-xs" data-reorder="${esc(q.queueEntryId)}" data-pos="${q.queuePosition}">Reorder</button>
                      <button class="btn btn-secondary btn-xs" data-hist="${esc(q.patientId)}">History</button>
                    </div>`
                  : `<button class="btn btn-secondary btn-xs" data-hist="${esc(q.patientId)}">History</button>`
              }
            </td>
          </tr>`
        )
        .join("")}</tbody>
    </table></div>`;
    listBox.querySelectorAll("[data-prio]").forEach((b) =>
      b.addEventListener("click", () => openPriorityModal(b.dataset.prio, b.dataset.cur))
    );
    listBox.querySelectorAll("[data-hist]").forEach((b) =>
      b.addEventListener("click", () => openPatientHistoryModal(b.dataset.hist))
    );
    listBox.querySelectorAll("[data-reorder]").forEach((b) =>
      b.addEventListener("click", () => {
        openModal(
          "Manual Queue Reorder (Audited)",
          `<form id="ro-form" class="stack-md">
            <div class="field"><label>New Position (1-based)</label><input name="new_position" type="number" min="1" value="${esc(b.dataset.pos)}" required /></div>
            <div class="field"><label>Mandatory Audit Reason</label><input name="reason" minlength="3" placeholder="Clinical priority adjustment" required /></div>
            <div id="ro-err" class="alert alert-error hidden"></div>
            <button type="submit" class="btn btn-primary">Apply Reorder</button>
          </form>`,
          (body) => {
            body.querySelector("#ro-form").addEventListener("submit", async (e) => {
              e.preventDefault();
              const fd = new FormData(e.target);
              try {
                await api(`/api/queue/${b.dataset.reorder}/reorder`, {
                  method: "PATCH",
                  body: { new_position: Number(fd.get("new_position")), reason: fd.get("reason") },
                });
                closeModal();
                showToast("Queue reordered & logged.", "success");
                await loadQueue();
              } catch (err) {
                const box = body.querySelector("#ro-err");
                box.textContent = err.message;
                box.classList.remove("hidden");
              }
            });
          }
        );
      })
    );
  }

  document.getElementById("dq-start").addEventListener("click", async () => {
    try {
      state.activeConsultation = await api(`/api/doctors/${docId}/consultations/start`, {
        method: "POST",
        body: { branch_id: branchSel.value },
      });
      showToast("Consultation started.", "success");
      renderActiveConsultation();
      await loadQueue();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  branchSel.addEventListener("change", loadQueue);
  document.getElementById("dq-emg").addEventListener("click", () => openEmergencyModal(branchSel.value, docId));
  document.getElementById("dq-transit").addEventListener("click", () => openTransitDelayModal(docId, branchSel.value));

  renderActiveConsultation();
  await loadQueue();
}

function openRecommendFollowUpModal(consultationId, defaultBranchId) {
  openModal(
    "Recommend Follow-Up / Cross-Branch Referral",
    `<form id="recfu-form" class="stack-md">
      <p class="muted">Optional: skip if no follow-up is needed, or refer to another specialty/branch.</p>
      <div class="form-row">
        <div class="field"><label>Recommended Date</label><input name="recommended_date" type="date" min="${esc(todayIso())}" value="${esc(tomorrowIso())}" required /></div>
        <div class="field"><label>Preferred Branch</label><select name="preferred_branch_id">${branchOptionsHtml(defaultBranchId)}</select></div>
      </div>
      <div class="form-row">
        <div class="field"><label>Target Doctor (optional referral)</label><select name="recommended_doctor_id">${doctorOptionsHtml("", true)}</select></div>
        <div class="field"><label>Or Target Specialization</label><input name="target_specialization" placeholder="e.g., Endocrinology" /></div>
      </div>
      <div class="field"><label>Notes</label><textarea name="notes" placeholder="Follow-up instructions"></textarea></div>
      <div id="recfu-err" class="alert alert-error hidden"></div>
      <div class="flex-between">
        <button type="button" class="btn btn-ghost" id="recfu-skip">Skip</button>
        <button type="submit" class="btn btn-primary">Create Recommendation</button>
      </div>
    </form>`,
    (body) => {
      body.querySelector("#recfu-skip").addEventListener("click", closeModal);
      body.querySelector("#recfu-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        try {
          await api(`/api/consultations/${consultationId}/follow-up`, {
            method: "POST",
            body: {
              recommended_date: fd.get("recommended_date"),
              preferred_branch_id: fd.get("preferred_branch_id") || null,
              recommended_doctor_id: fd.get("recommended_doctor_id") || null,
              target_specialization: (fd.get("target_specialization") || "").trim() || null,
              notes: fd.get("notes") || "",
            },
          });
          closeModal();
          showToast("Follow-up recommendation created!", "success");
        } catch (err) {
          const box = body.querySelector("#recfu-err");
          box.textContent = err.message;
          box.classList.remove("hidden");
        }
      });
    }
  );
}

async function renderDoctorAvailability(container) {
  await loadDirectory();
  const docId = state.user.doctorId || state.selectedDoctorId;
  const doc = state.doctors.find((d) => d.doctorId === docId);
  const dayNames = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

  container.innerHTML = `
    <div class="grid-2">
      <div class="card">
        <div class="card-header">
          <h3>Update Availability Status</h3>
          ${doc ? statusPill(doc.availabilityStatus) : ""}
        </div>
        <form id="da-form" class="stack-md">
          <div class="field"><label>Status</label><select name="availability_status">
            ${["AVAILABLE", "ON_BREAK", "BUSY", "UNAVAILABLE"].map((s) => `<option value="${s}" ${doc?.availabilityStatus === s ? "selected" : ""}>${s}</option>`).join("")}
          </select></div>
          <div class="field"><label>Scope to Branch (optional)</label><select name="branch_id">${branchOptionsHtml("", true)}</select></div>
          <div class="field"><label>Reason</label><input name="reason" placeholder="Sudden leave / meeting" /></div>
          <button type="submit" class="btn btn-primary">Save Availability</button>
        </form>
      </div>

      <div class="card">
        <div class="card-header"><h3>Add Leave / Break</h3></div>
        <form id="db-form" class="stack-md">
          <div class="form-row">
            <div class="field"><label>Date</label><input name="leave_date" type="date" min="${esc(todayIso())}" value="${esc(tomorrowIso())}" required /></div>
            <div class="field"><label>Branch (blank = all)</label><select name="branch_id">${branchOptionsHtml("", true)}</select></div>
          </div>
          <div class="form-row">
            <div class="field"><label>Start (blank = full day)</label><input name="start_time" type="time" /></div>
            <div class="field"><label>End</label><input name="end_time" type="time" /></div>
          </div>
          <div class="field"><label>Reason</label><input name="reason" placeholder="Lunch / conference" /></div>
          <button type="submit" class="btn btn-secondary">Add Break / Leave</button>
        </form>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <h3>My Configured Shifts</h3>
        <select id="ds-day-filter" class="btn btn-secondary btn-sm" style="max-width:150px;text-align:left;">
          <option value="">All days</option>
          ${dayNames.map((d, i) => `<option value="${i}">${d}</option>`).join("")}
        </select>
      </div>
      <div id="ds-list"><div class="empty-state">Loading shifts...</div></div>
    </div>

    <div class="grid-2">
      <div class="card">
        <div class="card-header"><h3>One-Date Shift Override</h3></div>
        <p class="muted" style="margin:0 0 8px 0;font-size:12px;">Change hours for a single specific date (e.g., only next Monday) without altering your recurring weekly schedule.</p>
        <form id="do-form" class="stack-md">
          <div class="form-row">
            <div class="field"><label>Branch</label><select name="branch_id">${branchOptionsHtml(state.selectedBranchId, false, true)}</select></div>
            <div class="field"><label>Specific Date</label><input name="override_date" type="date" min="${esc(todayIso())}" value="${esc(tomorrowIso())}" required /></div>
          </div>
          <div class="field"><label><input type="checkbox" name="is_working_day" id="do-working" checked style="width:auto;margin-right:6px;" /> Working on this date (uncheck for day off at this branch)</label></div>
          <div class="form-row" id="do-time-row">
            <div class="field"><label>Start Time</label><input name="start_time" id="do-start" type="time" required /></div>
            <div class="field"><label>End Time</label><input name="end_time" id="do-end" type="time" required /></div>
          </div>
          <div class="field"><label>Reason (optional)</label><input name="reason" placeholder="e.g., Conference / special clinic" /></div>
          <div id="do-err" class="alert alert-error hidden"></div>
          <button type="submit" class="btn btn-primary">Save Date Override</button>
        </form>
      </div>

      <div class="card">
        <div class="card-header"><h3>Saved Date Overrides</h3></div>
        <div id="do-list"><div class="empty-state">Loading overrides...</div></div>
      </div>
    </div>`;

  let cachedShifts = [];
  function renderShiftsTable() {
    const listBox = document.getElementById("ds-list");
    const dayFilter = document.getElementById("ds-day-filter").value;
    const filtered = cachedShifts.filter(
      (s) => s.isWorkingDay && (dayFilter === "" || String(s.dayOfWeek) === dayFilter)
    );
    if (!filtered.length) {
      listBox.innerHTML = `<div class="empty-state">No shifts configured for this selection.</div>`;
      return;
    }
    filtered.sort((a, b) => a.dayOfWeek - b.dayOfWeek || a.startTime.localeCompare(b.startTime) || branchName(a.branchId).localeCompare(branchName(b.branchId)));
    listBox.innerHTML = `<table><thead><tr><th>Day</th><th>Branch</th><th>Shift</th></tr></thead><tbody>${filtered
      .map(
        (s) => `<tr><td><strong>${esc(dayNames[s.dayOfWeek] || s.dayOfWeek)}</strong></td><td>${esc(branchName(s.branchId))}</td><td>${esc(s.startTime)} &ndash; ${esc(s.endTime)}</td></tr>`
      )
      .join("")}</tbody></table>`;
  }

  async function loadShifts() {
    const listBox = document.getElementById("ds-list");
    try {
      cachedShifts = await api(`/api/doctors/${encodeURIComponent(docId)}/schedules`);
      renderShiftsTable();
    } catch (err) {
      listBox.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
    }
  }
  async function loadOverrides() {
    const box = document.getElementById("do-list");
    try {
      const rows = await api(`/api/doctors/${encodeURIComponent(docId)}/schedule-overrides`);
      if (!rows.length) {
        box.innerHTML = `<div class="empty-state">No one-day overrides saved. Your recurring weekly schedule applies to all dates.</div>`;
        return;
      }
      box.innerHTML = `<table><thead><tr><th>Date</th><th>Branch</th><th>Override</th><th>Action</th></tr></thead><tbody>${rows
        .map(
          (ov) => `<tr><td><strong>${esc(ov.overrideDate)}</strong></td><td>${esc(branchName(ov.branchId))}</td><td>${ov.isWorkingDay ? `${esc(ov.startTime)} &ndash; ${esc(ov.endTime)}` : `<span class="muted">Day off</span>`}</td><td><button type="button" class="btn btn-ghost btn-xs" data-del-ov="${esc(ov.overrideId)}">Remove</button></td></tr>`
        )
        .join("")}</tbody></table>`;
      box.querySelectorAll("[data-del-ov]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            await api(`/api/doctors/${encodeURIComponent(docId)}/schedule-overrides/${encodeURIComponent(btn.dataset.delOv)}`, {
              method: "DELETE",
            });
            showToast("Override removed — reverted to weekly shift.", "success");
            await loadOverrides();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      });
    } catch (err) {
      box.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
    }
  }

  document.getElementById("do-working").addEventListener("change", (ev) => {
    const working = ev.target.checked;
    document.getElementById("do-time-row").style.display = working ? "" : "none";
    document.getElementById("do-start").required = working;
    document.getElementById("do-end").required = working;
  });

  document.getElementById("do-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errBox = document.getElementById("do-err");
    errBox.classList.add("hidden");
    const fd = new FormData(e.target);
    const isWorking = document.getElementById("do-working").checked;
    try {
      const res = await api(`/api/doctors/${encodeURIComponent(docId)}/schedule-overrides`, {
        method: "POST",
        body: {
          branch_id: fd.get("branch_id"),
          override_date: fd.get("override_date"),
          is_working_day: isWorking,
          start_time: isWorking ? fd.get("start_time") : null,
          end_time: isWorking ? fd.get("end_time") : null,
          reason: fd.get("reason") || "",
        },
      });
      const flaggedNote = res.flaggedAppointments > 0 ? ` Flagged ${res.flaggedAppointments} appointment(s) for reassignment.` : "";
      showToast(`Override saved for ${res.overrideDate}!${flaggedNote}`, "success");
      await loadOverrides();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  });

  document.getElementById("ds-day-filter").addEventListener("change", renderShiftsTable);
  await loadShifts();
  await loadOverrides();

  document.getElementById("da-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const res = await api(`/api/doctors/${docId}/availability`, {
        method: "PATCH",
        body: {
          availability_status: fd.get("availability_status"),
          branch_id: fd.get("branch_id") || null,
          reason: fd.get("reason") || "",
        },
      });
      showToast(`Updated to ${res.availabilityStatus}. Flagged: ${res.flaggedAppointments}, Removed from queue: ${res.removedFromQueue}.`, "success");
      await renderCurrentView();
    } catch (err) {
      showToast(err.message, "error");
    }
  });

  document.getElementById("db-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      await api(`/api/doctors/${docId}/breaks`, {
        method: "POST",
        body: {
          leave_date: fd.get("leave_date"),
          branch_id: fd.get("branch_id") || null,
          start_time: fd.get("start_time") || null,
          end_time: fd.get("end_time") || null,
          reason: fd.get("reason") || "",
        },
      });
      showToast("Break / leave saved.", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  });
}

async function renderDoctorFollowUps(container) {
  container.innerHTML = `
    <div class="card">
      <form id="df-form" class="filter-bar">
        <div class="field" style="flex:1;"><label>Patient ID</label><input id="df-pid" placeholder="Paste Patient ID to manage follow-ups" required /></div>
        <button type="submit" class="btn btn-primary">Load Follow-Ups</button>
      </form>
    </div>
    <div id="df-results"></div>`;

  document.getElementById("df-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const pid = document.getElementById("df-pid").value.trim();
    const box = document.getElementById("df-results");
    try {
      const rows = await api(`/api/patients/${encodeURIComponent(pid)}/follow-ups`);
      if (!rows.length) {
        box.innerHTML = `<div class="empty-state">No follow-ups found for this patient.</div>`;
        return;
      }
      box.innerHTML = `<div class="grid-3">${rows
        .map(
          (fu) => `<div class="card stack-sm">
            <div class="flex-between"><strong>${esc(fu.recommendedDate)}</strong>${statusPill(fu.status)}</div>
            <p class="muted">Valid until: ${esc(fu.validUntilDate)}</p>
            <p>${esc(fu.notes || "—")}</p>
            ${
              !["COMPLETED", "NOT_REQUIRED", "CANCELLED"].includes(fu.status)
                ? `<div class="flex-wrap">
                    <button class="btn btn-secondary btn-xs" data-ext="${esc(fu.followUpId)}" data-cur="${esc(fu.validUntilDate)}">Extend</button>
                    <button class="btn btn-ghost btn-xs" data-nr="${esc(fu.followUpId)}">Mark Not Required</button>
                  </div>`
                : ""
            }
          </div>`
        )
        .join("")}</div>`;

      box.querySelectorAll("[data-ext]").forEach((btn) =>
        btn.addEventListener("click", () => {
          openModal(
            "Extend Follow-Up Validity",
            `<form id="ext-form" class="stack-md">
              <p class="muted">Current valid until: ${esc(btn.dataset.cur)}</p>
              <div class="field"><label>New Valid Until Date</label><input name="new_valid_until_date" type="date" min="${esc(todayIso())}" required /></div>
              <div class="field"><label>Reason</label><input name="reason" placeholder="Extended by doctor" /></div>
              <div id="ext-err" class="alert alert-error hidden"></div>
              <button type="submit" class="btn btn-primary">Extend Validity</button>
            </form>`,
            (body) => {
              body.querySelector("#ext-form").addEventListener("submit", async (ev) => {
                ev.preventDefault();
                const fd = new FormData(ev.target);
                try {
                  await api(`/api/follow-ups/${btn.dataset.ext}/extend`, {
                    method: "PATCH",
                    body: { new_valid_until_date: fd.get("new_valid_until_date"), reason: fd.get("reason") || "" },
                  });
                  closeModal();
                  showToast("Follow-up validity extended!", "success");
                  document.getElementById("df-form").dispatchEvent(new Event("submit"));
                } catch (err) {
                  const errBox = body.querySelector("#ext-err");
                  errBox.textContent = err.message;
                  errBox.classList.remove("hidden");
                }
              });
            }
          );
        })
      );

      box.querySelectorAll("[data-nr]").forEach((btn) =>
        btn.addEventListener("click", async () => {
          try {
            await api(`/api/follow-ups/${btn.dataset.nr}/status`, {
              method: "PATCH",
              body: { status: "NOT_REQUIRED", reason: "Closed by doctor" },
            });
            showToast("Marked NOT_REQUIRED.", "success");
            document.getElementById("df-form").dispatchEvent(new Event("submit"));
          } catch (err) {
            showToast(err.message, "error");
          }
        })
      );
    } catch (err) {
      box.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
    }
  });
}

/* ===========================
   ADMIN & SHARED REPORT VIEWS
   =========================== */
async function renderReportsView(container, isAdmin) {
  await loadDirectory();
  container.innerHTML = `
    <div class="card">
      <form id="rep-filter" class="filter-bar">
        <div class="field"><label>Daily Report Date</label><input id="rep-date" type="date" value="${esc(todayIso())}" /></div>
        <div class="field"><label>Branch</label><select id="rep-branch">${branchOptionsHtml("", true)}</select></div>
        <div class="field"><label>Follow-Up From</label><input id="rep-from" type="date" value="${esc(monthStartIso())}" /></div>
        <div class="field"><label>Follow-Up To</label><input id="rep-to" type="date" value="${esc(todayIso())}" /></div>
        <button type="submit" class="btn btn-primary">Run Reports</button>
      </form>
    </div>
    <div id="rep-daily" class="kpi-grid"></div>
    <div id="rep-followup" class="card"></div>
    ${isAdmin ? `<div id="rep-perf" class="card"></div>` : ""}`;

  async function loadReports() {
    const dt = document.getElementById("rep-date").value;
    const br = document.getElementById("rep-branch").value;
    const fromD = document.getElementById("rep-from").value;
    const toD = document.getElementById("rep-to").value;

    const [daily, fu] = await Promise.all([
      api(`/api/reports/daily?date=${encodeURIComponent(dt)}${br ? `&branchId=${encodeURIComponent(br)}` : ""}`),
      api(`/api/reports/follow-ups?${new URLSearchParams({ ...(fromD ? { from: fromD } : {}), ...(toD ? { to: toD } : {}) })}`),
    ]);

    document.getElementById("rep-daily").innerHTML = `
      <div class="kpi-card"><span class="kpi-label">Total Appointments</span><span class="kpi-value">${daily.totalAppointments}</span><span class="kpi-note">${esc(daily.date)}</span></div>
      <div class="kpi-card"><span class="kpi-label">Completed</span><span class="kpi-value">${daily.completed}</span><span class="kpi-note">Avg ${daily.avgConsultationDurationMins} min</span></div>
      <div class="kpi-card"><span class="kpi-label">No-Shows / Cancelled</span><span class="kpi-value">${daily.noShows} / ${daily.cancelled}</span><span class="kpi-note">Transferred: ${daily.transferredOut}</span></div>
      <div class="kpi-card"><span class="kpi-label">Emergencies / Walk-Ins</span><span class="kpi-value">${daily.emergencies} / ${daily.walkIns}</span><span class="kpi-note">Avg wait: ${daily.avgWaitMins} min · Delay: ${daily.avgRecordedDelayMins} min</span></div>`;

    document.getElementById("rep-followup").innerHTML = `
      <div class="card-header">
        <h3>Follow-Up Compliance (${fu.complianceRatePercent}%)</h3>
        <span class="muted">${esc(fu.fromDate || "All time")} → ${esc(fu.toDate || "Present")}</span>
      </div>
      <div class="progress-track" style="margin-bottom:14px;"><div class="progress-fill" style="width:${Math.min(100, Math.max(0, fu.complianceRatePercent))}%"></div></div>
      <div class="kpi-grid kpi-grid-6">
        <div class="kpi-card"><span class="kpi-label">Total</span><span class="kpi-value">${fu.totalRecommendations}</span></div>
        <div class="kpi-card"><span class="kpi-label">Pending / Rec</span><span class="kpi-value">${fu.pendingOrRecommended}</span></div>
        <div class="kpi-card"><span class="kpi-label">Booked</span><span class="kpi-value">${fu.booked}</span></div>
        <div class="kpi-card"><span class="kpi-label">Completed</span><span class="kpi-value">${fu.completed}</span></div>
        <div class="kpi-card"><span class="kpi-label">Missed</span><span class="kpi-value">${fu.missed}</span></div>
        <div class="kpi-card"><span class="kpi-label">Not Required</span><span class="kpi-value">${fu.notRequired}</span></div>
      </div>`;

    if (isAdmin) {
      const perf = await api("/api/reports/doctors/performance");
      document.getElementById("rep-perf").innerHTML = `
        <div class="card-header"><h3>Doctor Performance Summary</h3></div>
        <div class="table-wrap"><table>
          <thead><tr><th>Doctor</th><th>Specialization</th><th>Status</th><th>Completed</th><th>Delayed</th><th>Avg Duration</th></tr></thead>
          <tbody>${perf
            .map(
              (d) => `<tr>
                <td><strong>${esc(d.doctorName)}</strong></td>
                <td>${esc(d.specialization)}</td>
                <td>${d.isActive ? statusPill("AVAILABLE") : statusPill("UNAVAILABLE")}</td>
                <td>${d.completedConsultations}</td>
                <td>${d.delayedConsultations}</td>
                <td>${d.avgActualDurationMins} min</td>
              </tr>`
            )
            .join("")}</tbody>
        </table></div>`;
    }
  }

  document.getElementById("rep-filter").addEventListener("submit", (e) => {
    e.preventDefault();
    loadReports().catch((err) => showToast(err.message, "error"));
  });

  await loadReports();
}

async function renderAdminBranches(container) {
  await loadDirectory();
  container.innerHTML = `
    <div class="card">
      <div class="card-header">
        <h3>Hospital Branches (${state.branches.length})</h3>
        <button type="button" class="btn btn-primary btn-sm" id="btn-add-branch">+ New Branch</button>
      </div>
      <div class="grid-3">${state.branches
        .map(
          (b) => `<div class="card stack-sm">
            <div class="flex-between">
              <strong>${esc(b.branchName)}</strong>
              ${b.isActive ? statusPill("AVAILABLE") : statusPill("UNAVAILABLE")}
            </div>
            <p class="mono muted">${esc(b.branchCode)} · ${esc(shortId(b.branchId))}</p>
            <p class="muted">${esc(b.address)}</p>
            <div class="flex-wrap">
              <button class="btn btn-secondary btn-xs" data-cfg="${esc(b.branchId)}">Settings</button>
              ${b.isActive ? `<button class="btn btn-danger btn-xs" data-close-br="${esc(b.branchId)}">Close Branch</button>` : ""}
            </div>
          </div>`
        )
        .join("")}</div>
    </div>`;

  document.getElementById("btn-add-branch").addEventListener("click", () => {
    openModal(
      "Create Branch",
      `<form id="nb-form" class="stack-md">
        <div class="form-row">
          <div class="field"><label>Code</label><input name="branch_code" placeholder="BLR-NORTH" required /></div>
          <div class="field"><label>Name</label><input name="branch_name" placeholder="North Wing" required /></div>
        </div>
        <div class="field"><label>Address</label><input name="address" required /></div>
        <div id="nb-err" class="alert alert-error hidden"></div>
        <button type="submit" class="btn btn-primary">Create Branch</button>
      </form>`,
      (body) => {
        body.querySelector("#nb-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            await api("/api/branches", {
              method: "POST",
              body: { branch_code: fd.get("branch_code"), branch_name: fd.get("branch_name"), address: fd.get("address") },
            });
            closeModal();
            showToast("Branch created!", "success");
            await renderCurrentView();
          } catch (err) {
            const box = body.querySelector("#nb-err");
            box.textContent = err.message;
            box.classList.remove("hidden");
          }
        });
      }
    );
  });

  container.querySelectorAll("[data-cfg]").forEach((btn) =>
    btn.addEventListener("click", () => {
      openModal(
        "Update Branch Policy Settings",
        `<form id="cfg-form" class="stack-md">
          <div class="form-row">
            <div class="field"><label>No-Show Grace (mins)</label><input name="no_show_grace_mins" type="number" min="1" max="120" value="15" /></div>
            <div class="field"><label>Early Check-In (mins)</label><input name="early_checkin_window_mins" type="number" min="5" max="180" value="30" /></div>
          </div>
          <div class="form-row">
            <div class="field"><label>Cancel Cutoff (mins)</label><input name="cancel_cutoff_mins" type="number" min="0" max="1440" value="120" /></div>
            <div class="field"><label>Cross-Branch Buffer (mins)</label><input name="cross_branch_travel_buffer_mins" type="number" min="0" max="360" value="60" /></div>
          </div>
          <button type="submit" class="btn btn-primary">Save Settings</button>
        </form>`,
        (body) => {
          body.querySelector("#cfg-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            try {
              await api(`/api/branches/${btn.dataset.cfg}/settings`, {
                method: "PUT",
                body: {
                  no_show_grace_mins: Number(fd.get("no_show_grace_mins")),
                  early_checkin_window_mins: Number(fd.get("early_checkin_window_mins")),
                  cancel_cutoff_mins: Number(fd.get("cancel_cutoff_mins")),
                  cross_branch_travel_buffer_mins: Number(fd.get("cross_branch_travel_buffer_mins")),
                },
              });
              closeModal();
              showToast("Settings updated.", "success");
            } catch (err) {
              showToast(err.message, "error");
            }
          });
        }
      );
    })
  );

  container.querySelectorAll("[data-close-br]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const bid = btn.dataset.closeBr;
      openModal(
        "Unexpected Branch Closure",
        `<form id="cb-form" class="stack-md">
          <div class="alert alert-warn">Closes only <strong>${esc(branchName(bid))}</strong>, marks its active appointments <strong>REQUIRES_REASSIGNMENT</strong>, clears waiting entries, and notifies affected patients. Other branches stay untouched.</div>
          <div class="field"><label>Alternate Branch to Suggest</label><select name="target_branch_id">${branchOptionsHtml("", true, true)}</select></div>
          <div class="field"><label>Reason</label><input name="reason" value="Power outage" required /></div>
          <button type="submit" class="btn btn-danger">Close Branch</button>
        </form>`,
        (body) => {
          body.querySelector("#cb-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            const fd = new FormData(e.target);
            try {
              const res = await api(`/api/branches/${bid}/close`, {
                method: "POST",
                body: { target_branch_id: fd.get("target_branch_id") || null, reason: fd.get("reason") },
              });
              closeModal();
              showToast(`Closed branch. Flagged ${res.flaggedAppointments} appointments, removed ${res.removedFromQueue} from queue.`, "success");
              await renderCurrentView();
            } catch (err) {
              showToast(err.message, "error");
            }
          });
        }
      );
    })
  );
}

async function renderAdminStaff(container) {
  await loadDirectory();
  const [allDoctors, receptionists] = await Promise.all([
    api("/api/doctors?includeInactive=true"),
    api("/api/auth/users?role=RECEPTIONIST"),
  ]);
  const activeDocCount = allDoctors.filter((d) => d.isActive).length;
  container.innerHTML = `
    <div class="card">
      <div class="card-header">
        <h3>Doctors (${allDoctors.length} total · ${activeDocCount} active)</h3>
        <div class="flex-wrap">
          <button type="button" class="btn btn-secondary btn-sm" id="btn-add-recep">+ Register Receptionist</button>
          <button type="button" class="btn btn-primary btn-sm" id="btn-add-doc">+ Register Doctor</button>
        </div>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>Doctor</th><th>Specialization</th><th>Slot Duration</th><th>Status</th><th>Actions</th></tr></thead>
        <tbody>${allDoctors
          .map(
            (d) => `<tr>
              <td><strong>${esc(d.fullName)}</strong><br/><span class="mono muted">${esc(shortId(d.doctorId))}</span></td>
              <td>${esc(d.specialization)}</td>
              <td>${d.consultationDurationMins} min</td>
              <td>${d.isActive ? statusPill(d.availabilityStatus) : statusPill("UNAVAILABLE").replace("UNAVAILABLE", "INACTIVE")}</td>
              <td>
                <div class="flex-wrap">
                  ${
                    d.isActive
                      ? `<button class="btn btn-secondary btn-xs" data-sched="${esc(d.doctorId)}" data-doc-name="${esc(d.fullName)}">Edit Shift</button>
                         <button class="btn btn-danger btn-xs" data-deact="${esc(d.doctorId)}" data-doc-name="${esc(d.fullName)}">Deactivate</button>`
                      : `<button class="btn btn-primary btn-xs" data-react-doc="${esc(d.doctorId)}" data-doc-name="${esc(d.fullName)}">Reactivate</button>`
                  }
                </div>
              </td>
            </tr>`
          )
          .join("")}</tbody>
      </table></div>
    </div>

    <div class="card">
      <div class="card-header">
        <h3>Receptionists (${receptionists.length})</h3>
      </div>
      ${
        receptionists.length
          ? `<div class="table-wrap"><table>
              <thead><tr><th>Name</th><th>Email</th><th>Home Branch</th><th>Status</th><th>Actions</th></tr></thead>
              <tbody>${receptionists
                .map(
                  (r) => `<tr>
                    <td><strong>${esc(r.name)}</strong><br/><span class="mono muted">${esc(shortId(r.userId))}</span></td>
                    <td>${esc(r.email)}</td>
                    <td>${esc(r.homeBranchId ? branchName(r.homeBranchId) : "—")}</td>
                    <td>${r.isActive ? statusPill("AVAILABLE").replace("AVAILABLE", "ACTIVE") : statusPill("UNAVAILABLE").replace("UNAVAILABLE", "INACTIVE")}</td>
                    <td>
                      ${
                        r.isActive
                          ? `<button class="btn btn-danger btn-xs" data-deact-user="${esc(r.userId)}" data-user-name="${esc(r.name)}">Deactivate</button>`
                          : `<button class="btn btn-primary btn-xs" data-react-user="${esc(r.userId)}" data-user-name="${esc(r.name)}">Reactivate</button>`
                      }
                    </td>
                  </tr>`
                )
                .join("")}</tbody>
            </table></div>`
          : `<div class="empty-state">No receptionists registered yet.</div>`
      }
    </div>`;

  document.getElementById("btn-add-doc").addEventListener("click", () => {
    openModal(
      "Register Doctor",
      `<form id="nd-form" class="stack-md">
        <div class="form-row">
          <div class="field"><label>Name</label><input name="name" placeholder="Dr. Priya Sharma" required /></div>
          <div class="field"><label>Specialization</label><input name="specialization" placeholder="Endocrinology" required /></div>
        </div>
        <div class="form-row">
          <div class="field"><label>Email</label><input name="email" type="email" required /></div>
          <div class="field"><label>Password</label><input name="password" type="password" minlength="6" required /></div>
        </div>
        <div class="form-row-3">
          <div class="field"><label>Branch</label><select name="branch_id">${branchOptionsHtml(state.selectedBranchId, false, true)}</select></div>
          <div class="field"><label>Start (optional)</label><input name="start_time" type="time" /></div>
          <div class="field"><label>End (optional)</label><input name="end_time" type="time" /></div>
        </div>
        <p class="muted" style="margin:0;font-size:12px;">Leave Start &amp; End blank to add custom shifts later under Add Shift or from the doctor's Availability &amp; Schedule page.</p>
        <div class="field"><label>Consultation Duration (mins)</label><input name="consultation_duration_mins" type="number" min="5" max="180" value="15" /></div>
        <div id="nd-err" class="alert alert-error hidden"></div>
        <button type="submit" class="btn btn-primary">Register Doctor</button>
      </form>`,
      (body) => {
        body.querySelector("#nd-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            await api("/api/doctors", {
              method: "POST",
              body: {
                name: fd.get("name"),
                specialization: fd.get("specialization"),
                email: fd.get("email"),
                password: fd.get("password"),
                branch_id: fd.get("branch_id"),
                start_time: fd.get("start_time") || null,
                end_time: fd.get("end_time") || null,
                consultation_duration_mins: Number(fd.get("consultation_duration_mins")),
              },
            });
            closeModal();
            showToast("Doctor registered!", "success");
            await renderCurrentView();
          } catch (err) {
            const box = body.querySelector("#nd-err");
            box.textContent = err.message;
            box.classList.remove("hidden");
          }
        });
      }
    );
  });

  document.getElementById("btn-add-recep").addEventListener("click", () => {
    openModal(
      "Register Receptionist",
      `<form id="nr-form" class="stack-md">
        <div class="field"><label>Full Name</label><input name="name" required /></div>
        <div class="form-row">
          <div class="field"><label>Email</label><input name="email" type="email" required /></div>
          <div class="field"><label>Password</label><input name="password" type="password" minlength="6" required /></div>
        </div>
        <div class="field"><label>Home Branch</label><select name="home_branch_id">${branchOptionsHtml(state.selectedBranchId, false, true)}</select></div>
        <div id="nr-err" class="alert alert-error hidden"></div>
        <button type="submit" class="btn btn-primary">Register Receptionist</button>
      </form>`,
      (body) => {
        body.querySelector("#nr-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const fd = new FormData(e.target);
          try {
            await api("/api/auth/register", {
              method: "POST",
              body: {
                name: fd.get("name"),
                email: fd.get("email"),
                password: fd.get("password"),
                role: "RECEPTIONIST",
                home_branch_id: fd.get("home_branch_id"),
              },
            });
            closeModal();
            showToast("Receptionist registered!", "success");
            await renderCurrentView();
          } catch (err) {
            const box = body.querySelector("#nr-err");
            box.textContent = err.message;
            box.classList.remove("hidden");
          }
        });
      }
    );
  });

  container.querySelectorAll("[data-sched]").forEach((btn) =>
    btn.addEventListener("click", () => {
      const docId = btn.dataset.sched;
      const docLabel = btn.dataset.docName || doctorName(docId);
      const dayNames = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
      openModal(
        `Edit Shift — ${docLabel}`,
        `<div class="stack-md">
          <div class="stack-sm">
            <h4 style="margin:0;">Current Configured Shifts</h4>
            <div id="sc-existing"><div class="empty-state">Loading shifts...</div></div>
          </div>
          <form id="sc-form" class="stack-md" style="border-top:1px solid var(--border);padding-top:12px;">
            <p id="sc-mode-hint" class="muted" style="margin:0;font-size:12px;">Select a shift above to edit it, or pick a branch &amp; day below.</p>
            <div class="form-row">
              <div class="field"><label>Branch</label><select name="branch_id" id="sc-branch">${branchOptionsHtml("", false, true)}</select></div>
              <div class="field"><label>Day of Week</label><select name="day_of_week" id="sc-day">
                ${dayNames.map((d, i) => `<option value="${i}">${d}</option>`).join("")}
              </select></div>
            </div>
            <div class="field"><label>Status</label><select name="is_working_day" id="sc-working">
              <option value="true">Working Day</option>
              <option value="false">Day Off</option>
            </select></div>
            <div class="form-row">
              <div class="field"><label>Start Time</label><input name="start_time" id="sc-start" type="time" required /></div>
              <div class="field"><label>End Time</label><input name="end_time" id="sc-end" type="time" required /></div>
            </div>
            <div id="sc-err" class="alert alert-error hidden"></div>
            <button type="submit" class="btn btn-primary" id="sc-save-btn">Update Shift</button>
          </form>
        </div>`,
        (body) => {
          const existingBox = body.querySelector("#sc-existing");
          const branchSel = body.querySelector("#sc-branch");
          const daySel = body.querySelector("#sc-day");
          const workingSel = body.querySelector("#sc-working");
          const startInp = body.querySelector("#sc-start");
          const endInp = body.querySelector("#sc-end");
          const hint = body.querySelector("#sc-mode-hint");
          const errBox = body.querySelector("#sc-err");
          const saveBtn = body.querySelector("#sc-save-btn");
          let shifts = [];

          function syncWorkingState() {
            const working = workingSel.value === "true";
            startInp.disabled = !working;
            endInp.disabled = !working;
            startInp.required = working;
            endInp.required = working;
          }

          function renderShiftsTable() {
            if (!shifts.length) {
              existingBox.innerHTML = `<div class="empty-state">No shifts configured yet.</div>`;
              return;
            }
            const sorted = [...shifts].sort(
              (a, b) => Number(a.dayOfWeek) - Number(b.dayOfWeek) || (a.startTime || "").localeCompare(b.startTime || "")
            );
            const activeBranch = branchSel.value;
            const activeDay = Number(daySel.value);
            existingBox.innerHTML = `<div class="table-wrap" style="max-height:210px;overflow:auto;"><table>
              <thead><tr><th>Day</th><th>Branch</th><th>Shift</th></tr></thead>
              <tbody>${sorted
                .map((s) => {
                  const isSel = s.branchId === activeBranch && Number(s.dayOfWeek) === activeDay;
                  return `<tr data-pick-shift="${esc(s.branchId)}" data-pick-day="${esc(s.dayOfWeek)}" style="cursor:pointer;${isSel ? "background:var(--teal-50);" : ""}">
                    <td><strong>${esc(dayNames[Number(s.dayOfWeek)] || s.dayOfWeek)}</strong></td>
                    <td>${esc(branchName(s.branchId))}</td>
                    <td class="mono" style="white-space:nowrap;">${s.isWorkingDay ? `${esc(s.startTime)} – ${esc(s.endTime)}` : `<span class="muted">Day Off</span>`}</td>
                  </tr>`;
                })
                .join("")}</tbody>
            </table></div>`;

            existingBox.querySelectorAll("[data-pick-shift]").forEach((row) => {
              row.addEventListener("click", () => {
                branchSel.value = row.dataset.pickShift;
                daySel.value = row.dataset.pickDay;
                fillFromSelection();
                if (!startInp.disabled) startInp.focus();
              });
            });
          }

          function fillFromSelection() {
            const bId = branchSel.value;
            const dow = Number(daySel.value);
            const match = shifts.find((s) => s.branchId === bId && Number(s.dayOfWeek) === dow);
            errBox.classList.add("hidden");
            if (match) {
              workingSel.value = match.isWorkingDay ? "true" : "false";
              startInp.value = match.startTime || "";
              endInp.value = match.endTime || "";
              hint.textContent = `Editing ${dayNames[dow]} shift at ${branchName(bId)}.`;
              saveBtn.textContent = "Update Shift";
            } else {
              workingSel.value = "true";
              startInp.value = "";
              endInp.value = "";
              hint.textContent = `No shift saved yet for ${dayNames[dow]} at ${branchName(bId)} — saving will add it.`;
              saveBtn.textContent = "Save Shift";
            }
            syncWorkingState();
            renderShiftsTable();
          }

          async function loadShifts(keepSelection) {
            try {
              shifts = await api(`/api/doctors/${encodeURIComponent(docId)}/schedules`);
              const sorted = [...shifts].sort(
                (a, b) => Number(a.dayOfWeek) - Number(b.dayOfWeek) || (a.startTime || "").localeCompare(b.startTime || "")
              );
              if (!keepSelection && sorted.length) {
                branchSel.value = sorted[0].branchId;
                daySel.value = String(sorted[0].dayOfWeek);
              }
              fillFromSelection();
            } catch (err) {
              existingBox.innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
            }
          }

          branchSel.addEventListener("change", fillFromSelection);
          daySel.addEventListener("change", fillFromSelection);
          workingSel.addEventListener("change", syncWorkingState);

          body.querySelector("#sc-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            errBox.classList.add("hidden");
            const working = workingSel.value === "true";
            const startVal = working ? startInp.value : (startInp.value || "09:00");
            const endVal = working ? endInp.value : (endInp.value || "17:00");
            try {
              await api(`/api/doctors/${encodeURIComponent(docId)}/schedules`, {
                method: "POST",
                body: {
                  branch_id: branchSel.value,
                  day_of_week: Number(daySel.value),
                  start_time: startVal,
                  end_time: endVal,
                  is_working_day: working,
                },
              });
              showToast("Shift updated!", "success");
              await loadShifts(true);
            } catch (err) {
              errBox.textContent = err.message;
              errBox.classList.remove("hidden");
            }
          });

          loadShifts(false);
        }
      );
    })
  );

  container.querySelectorAll("[data-deact]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!confirm(`Deactivate ${btn.dataset.docName}? They will be removed from future bookings/login, existing upcoming appointments will be flagged for reassignment, and historical records will still show their name.`)) return;
      try {
        const res = await api(`/api/doctors/${btn.dataset.deact}`, { method: "DELETE" });
        const flagged = res.flaggedAppointments || 0;
        const removed = res.removedFromQueue || 0;
        showToast(
          flagged || removed
            ? `Doctor deactivated. ${flagged} appointment(s) flagged for reassignment, ${removed} removed from queue.`
            : "Doctor deactivated (historical records retained).",
          "success"
        );
        await renderCurrentView();
      } catch (err) {
        showToast(err.message, "error");
      }
    })
  );

  container.querySelectorAll("[data-react-doc]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!confirm(`Reactivate ${btn.dataset.docName}? They will be able to log in and receive new bookings again.`)) return;
      try {
        await api(`/api/doctors/${btn.dataset.reactDoc}/reactivate`, { method: "PATCH" });
        showToast("Doctor reactivated.", "success");
        await renderCurrentView();
      } catch (err) {
        showToast(err.message, "error");
      }
    })
  );

  container.querySelectorAll("[data-deact-user]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!confirm(`Deactivate receptionist ${btn.dataset.userName}? They will be blocked from logging in while history remains preserved.`)) return;
      try {
        await api(`/api/auth/users/${btn.dataset.deactUser}`, { method: "DELETE" });
        showToast("Receptionist deactivated.", "success");
        await renderCurrentView();
      } catch (err) {
        showToast(err.message, "error");
      }
    })
  );

  container.querySelectorAll("[data-react-user]").forEach((btn) =>
    btn.addEventListener("click", async () => {
      if (!confirm(`Reactivate receptionist ${btn.dataset.userName}? They will be able to log in again.`)) return;
      try {
        await api(`/api/auth/users/${btn.dataset.reactUser}/reactivate`, { method: "PATCH" });
        showToast("Receptionist reactivated.", "success");
        await renderCurrentView();
      } catch (err) {
        showToast(err.message, "error");
      }
    })
  );
}

async function renderAdminRules(container) {
  container.innerHTML = `
    <div class="card flex-between">
      <div>
        <h3>Automated Clinic Rules</h3>
        <p class="muted">Run idempotent sweeps across appointments, follow-ups, and active consultations.</p>
      </div>
      <div class="flex-wrap">
        <button type="button" class="btn btn-amber btn-sm" id="btn-run-sweep">Run No-Show Sweep</button>
        <button type="button" class="btn btn-secondary btn-sm" id="btn-run-delay">Detect Overtime Delays</button>
      </div>
    </div>
    <div class="card">
      <div class="card-header">
        <h3>Immutable Audit Logs</h3>
        <select id="audit-filter" style="padding:6px 10px;border:1px solid var(--border-strong);border-radius:8px;">
          <option value="">All entities</option>
          <option value="APPOINTMENT">APPOINTMENT</option>
          <option value="QUEUE">QUEUE</option>
          <option value="CONSULTATION">CONSULTATION</option>
          <option value="FOLLOW_UP">FOLLOW_UP</option>
          <option value="DOCTOR">DOCTOR</option>
          <option value="BRANCH">BRANCH</option>
          <option value="USER">USER</option>
        </select>
      </div>
      <div id="audit-body"></div>
    </div>`;

  async function loadAudit() {
    const et = document.getElementById("audit-filter").value;
    const logs = await api(`/api/audit-logs?limit=50${et ? `&entityType=${encodeURIComponent(et)}` : ""}`);
    const body = document.getElementById("audit-body");
    if (!logs.length) {
      body.innerHTML = `<div class="empty-state">No audit logs found.</div>`;
      return;
    }
    body.innerHTML = `<div class="table-wrap"><table>
      <thead><tr><th>Time</th><th>Action</th><th>By</th><th>Record</th><th>Details</th><th>Reason</th></tr></thead>
      <tbody>${logs
        .map(
          (l) => `<tr>
            <td class="muted" style="white-space:nowrap;">${esc(formatDateTime(l.createdAt))}</td>
            <td><strong>${esc(l.actionLabel || l.action)}</strong></td>
            <td>${esc(l.actorName || "System (Auto)")}<div class="muted" style="font-size:11px;">${esc(l.actorRole || "")}</div></td>
            <td>${esc(l.entityLabel || l.entityType)}<div class="muted" style="font-size:11px;">${esc(l.entityType)}</div></td>
            <td>${esc(l.changeSummary || l.newValue || "—")}</td>
            <td>${esc(l.reason || "—")}</td>
          </tr>`
        )
        .join("")}</tbody>
    </table></div>`;
  }

  document.getElementById("btn-run-sweep").addEventListener("click", async () => {
    try {
      const res = await api("/api/admin/rules/no-show-sweep", { method: "POST", body: {} });
      await loadAudit();
      showNoShowSweepModal(res);
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  document.getElementById("btn-run-delay").addEventListener("click", async () => {
    try {
      const res = await api("/api/admin/rules/detect-delays", { method: "POST" });
      showToast(`Auto-flagged ${res.autoDelayedConsultations.length} delayed consultations.`, "success");
      await loadAudit();
    } catch (err) {
      showToast(err.message, "error");
    }
  });
  document.getElementById("audit-filter").addEventListener("change", loadAudit);
  await loadAudit();
}

/* ===========================
   GLOBAL EVENT BINDINGS
   =========================== */
document.addEventListener("DOMContentLoaded", () => {
  // Auth tab switching
  document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.authTab;
      document.querySelectorAll("[data-auth-tab]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("auth-error").classList.add("hidden");
      document.getElementById("login-form").classList.toggle("hidden", tab !== "login");
      document.getElementById("signup-form").classList.toggle("hidden", tab !== "signup");
    });
  });

  // Login submit
  document.getElementById("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errBox = document.getElementById("auth-error");
    errBox.classList.add("hidden");
    try {
      const auth = await api("/api/auth/login", {
        method: "POST",
        body: {
          email: document.getElementById("login-email").value.trim(),
          password: document.getElementById("login-password").value,
        },
      });
      state.token = auth.token;
      localStorage.setItem("cq_token", auth.token);
      state.user = await api("/api/auth/me");
      await loadDirectory();
      await loadNotifications();
      showAppView();
      await renderCurrentView();
      showToast(`Welcome back, ${state.user.name}!`, "success");
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  });

  // Patient signup submit
  document.getElementById("signup-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errBox = document.getElementById("auth-error");
    errBox.classList.add("hidden");
    try {
      await api("/api/auth/register", {
        method: "POST",
        body: {
          name: document.getElementById("signup-name").value.trim(),
          email: document.getElementById("signup-email").value.trim(),
          password: document.getElementById("signup-password").value,
          role: "PATIENT",
          phone: document.getElementById("signup-phone").value.trim(),
          age: Number(document.getElementById("signup-age").value),
          home_branch_id: document.getElementById("signup-branch").value || null,
        },
      });
      showToast("Account created! Sign in with your new credentials.", "success");
      document.getElementById("login-email").value = document.getElementById("signup-email").value.trim();
      document.getElementById("tab-login").click();
    } catch (err) {
      errBox.textContent = err.message;
      errBox.classList.remove("hidden");
    }
  });

  // Shell controls
  document.getElementById("logout-btn").addEventListener("click", () => logout(true));
  document.getElementById("refresh-btn").addEventListener("click", () => renderCurrentView());
  document.getElementById("notif-btn").addEventListener("click", async () => {
    await loadNotifications();
    openDrawer();
  });
  document.getElementById("drawer-clear-all").addEventListener("click", async () => {
  if (!state.notifications.length) return;
  const clearBtn = document.getElementById("drawer-clear-all");
  clearBtn.disabled = true;
  try {
    await api("/api/notifications/me", { method: "DELETE" });
    state.notifications = [];
    renderNotificationsDrawer();
    showToast("All notifications cleared.", "success");
  } catch (err) {
    clearBtn.disabled = false;
    showToast(err.message, "error");
  }
});
document.getElementById("drawer-close").addEventListener("click", closeDrawer);
  document.getElementById("drawer-overlay").addEventListener("click", (e) => {
    if (e.target.id === "drawer-overlay") closeDrawer();
  });
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-overlay").addEventListener("click", (e) => {
    if (e.target.id === "modal-overlay") closeModal();
  });
  document.getElementById("menu-toggle").addEventListener("click", () => {
    document.getElementById("sidebar").classList.add("open");
  });
  document.getElementById("sidebar-close").addEventListener("click", () => {
    document.getElementById("sidebar").classList.remove("open");
  });

  bootstrapSession();
});
