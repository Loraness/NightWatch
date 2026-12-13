(() => {
  "use strict";

  const state = {
    activeView: "incidents",
    incidentFilter: "open",
    liveEnabled: true,
    pollHandle: null,
    selectedIncidentId: null,
    selectedIncidentDetail: null,
    drawerTab: "diagnosis",
    scenarios: [],
    incidents: [],
    counts: { open: 0, queued: 0, investigating: 0, resolved: 0, closed: 0, failed: 0, total: 0 },
    documents: [],
    system: null,
  };

  function escapeHtml(value) {
    if (value === null || value === undefined) return "";
    return String(value)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function formatRelativeTime(isoString) {
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) return "-";
    const diffSec = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
    if (diffSec < 10) return "just now";
    if (diffSec < 60) return `${diffSec}s ago`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr}h ago`;
    return parsed.toLocaleDateString();
  }

  function showToast(message) {
    const region = document.getElementById("toast-region");
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = message;
    region.appendChild(toast);
    setTimeout(() => toast.remove(), 3400);
  }

  async function apiJson(url, options = {}) {
    const response = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    if (!response.ok) {
      let detail = `HTTP ${response.status}`;
      try {
        const body = await response.json();
        if (body && body.detail) detail = body.detail;
      } catch (_) {
        // ignore JSON parse errors
      }
      throw new Error(detail);
    }
    return response.json();
  }

  function statusDotClass(statusValue) {
    switch (statusValue) {
      case "RESOLVED":
      case "READY":
        return "dot-emerald";
      case "QUEUED":
      case "INVESTIGATING":
      case "PENDING":
      case "PROCESSING":
        return "dot-amber";
      case "FAILED":
        return "dot-crimson";
      default:
        return "dot-slate";
    }
  }

  function renderSystemStatus() {
    if (!state.system) return;
    const tgDot = document.getElementById("dot-telegram");
    const tgLabel = document.getElementById("label-telegram");
    if (state.system.telegram_configured) {
      tgDot.className = "dot dot-emerald";
      tgLabel.textContent = "Telegram Push";
    } else {
      tgDot.className = "dot dot-slate";
      tgLabel.textContent = "Telegram Off";
    }
  }

  function renderScenarios() {
    const container = document.getElementById("scenario-list");
    if (!state.scenarios.length) {
      container.innerHTML = '<div class="empty-inline">Chaos simulator disabled in config.</div>';
      return;
    }

    container.innerHTML = state.scenarios
      .map(
        (sc) => `
      <div class="scenario-card">
        <div class="scenario-top">
          <span class="service-tag">${escapeHtml(sc.service_name)}</span>
          <span class="category-label">${escapeHtml(sc.category)}</span>
        </div>
        <h3 class="scenario-title">${escapeHtml(sc.title)}</h3>
        <p class="scenario-desc">${escapeHtml(sc.short_description)}</p>
        <div class="scenario-actions">
          <button class="btn btn-primary btn-sm" data-action="trigger" data-key="${escapeHtml(sc.key)}" type="button">
            Trigger failure
          </button>
          <button class="btn btn-secondary btn-sm" data-action="storm" data-key="${escapeHtml(sc.key)}" type="button">
            Storm &times;20
          </button>
        </div>
      </div>`
      )
      .join("");
  }

  function renderSimFeedback(mode, data) {
    const el = document.getElementById("sim-feedback");
    el.classList.remove("is-hidden");

    if (mode === "single") {
      const isQueued = data.status === "queued";
      const title = isQueued ? "Incident queued for AI triage" : "Deduplicated by Redis (5m window)";
      const detail = isQueued
        ? `Fingerprint ${escapeHtml(data.fingerprint.slice(0, 12))}... accepted. Worker investigating.`
        : `Duplicate alert dropped in <1 ms without touching PostgreSQL or LLM.`;
      el.innerHTML = `
        <div class="sim-feedback-title">${title}</div>
        <div class="sim-feedback-meta">${detail}</div>
      `;
      return;
    }

    if (mode === "storm") {
      const savedPct = Math.round((data.deduplicated / Math.max(1, data.total_sent)) * 100);
      const queuedPct = Math.max(3, Math.round((data.queued / Math.max(1, data.total_sent)) * 100));
      el.innerHTML = `
        <div class="sim-feedback-title">Error Storm: ${escapeHtml(data.service_name)}</div>
        <div class="sim-feedback-meta">
          ${data.total_sent} sent &middot; ${data.queued} queued &middot; ${data.deduplicated} blocked by Redis (${savedPct}% saved) &middot; ${data.elapsed_ms} ms
        </div>
        <div class="storm-bar" title="Queued vs Deduplicated">
          <div class="storm-bar-queued" style="width: ${queuedPct}%"></div>
          <div class="storm-bar-dedup" style="width: ${100 - queuedPct}%"></div>
        </div>
      `;
    }
  }

  function renderIncidents() {
    document.getElementById("nav-open-count").textContent = String(state.counts.open);
    document.getElementById("cnt-open").textContent = String(state.counts.open);
    document.getElementById("cnt-resolved").textContent = String(state.counts.resolved);
    document.getElementById("cnt-closed").textContent = String(state.counts.closed);

    const list = document.getElementById("incident-list");
    if (!state.incidents.length) {
      const emptyLabel =
        state.incidentFilter === "closed"
          ? "No closed incidents yet."
          : "All clear - no active incidents.";
      const emptyHint =
        state.incidentFilter === "closed"
          ? "Resolved incidents appear here after you close them."
          : "Trigger a failure scenario on the left to watch live RAG + MCP triage.";
      list.innerHTML = `
        <div class="empty-state">
          <p class="empty-title">${emptyLabel}</p>
          <p class="empty-desc">${emptyHint}</p>
        </div>
      `;
      return;
    }

    list.innerHTML = state.incidents
      .map((inc) => {
        const report = inc.ai_report && typeof inc.ai_report === "object" ? inc.ai_report : null;
        const headline = report && report.summary ? report.summary : `${inc.exception_type}: ${inc.error_message}`;
        const confidence = report && report.confidence ? report.confidence : null;
        const selectedClass = state.selectedIncidentId === inc.id ? " is-selected" : "";

        return `
        <button class="incident-row${selectedClass}" data-incident-id="${escapeHtml(inc.id)}" type="button">
          <span class="status-pill-tag status-${escapeHtml(inc.status)}">
            <span class="dot ${statusDotClass(inc.status)}"></span>
            ${escapeHtml(inc.status)}
          </span>
          <div class="incident-main">
            <div class="incident-topline">
              <span class="service-tag">${escapeHtml(inc.service_name)}</span>
              <span class="incident-exception">${escapeHtml(inc.exception_type)}</span>
            </div>
            <p class="incident-summary">${escapeHtml(headline)}</p>
          </div>
          <div class="incident-right">
            ${confidence ? `<span class="confidence-tag">${escapeHtml(confidence)}</span>` : ""}
            <span>${escapeHtml(formatRelativeTime(inc.created_at))}</span>
          </div>
        </button>`;
      })
      .join("");
  }

  function renderRunbooks() {
    document.getElementById("nav-runbook-count").textContent = String(state.documents.length);
    const tbody = document.getElementById("runbook-table-body");
    if (!state.documents.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="table-empty">No runbooks indexed yet.</td></tr>';
      return;
    }

    tbody.innerHTML = state.documents
      .map(
        (doc) => `
      <tr>
        <td><strong>${escapeHtml(doc.title)}</strong></td>
        <td><span class="service-tag">${escapeHtml(doc.source_type)}</span></td>
        <td class="num mono">${doc.chunk_count}</td>
        <td>
          <span class="status-pill-tag status-${escapeHtml(doc.status)}">
            <span class="dot ${statusDotClass(doc.status)}"></span>
            ${escapeHtml(doc.status)}
          </span>
        </td>
        <td class="num">${escapeHtml(formatRelativeTime(doc.created_at))}</td>
      </tr>`
      )
      .join("");
  }

  function renderDrawer() {
    const inc = state.selectedIncidentDetail;
    const backdrop = document.getElementById("drawer-backdrop");
    if (!inc) {
      backdrop.classList.add("is-hidden");
      return;
    }
    backdrop.classList.remove("is-hidden");

    const report = inc.ai_report && typeof inc.ai_report === "object" ? inc.ai_report : null;
    const trace = report && report.trace && typeof report.trace === "object" ? report.trace : null;

    document.getElementById("drawer-title").textContent =
      report && report.summary ? report.summary : `${inc.exception_type}: ${inc.error_message}`;

    const badges = [
      `<span class="status-pill-tag status-${escapeHtml(inc.status)}"><span class="dot ${statusDotClass(inc.status)}"></span>${escapeHtml(inc.status)}</span>`,
      `<span class="service-tag">${escapeHtml(inc.service_name)}</span>`,
    ];
    if (report && report.confidence) {
      badges.push(`<span class="confidence-tag">Confidence: ${escapeHtml(report.confidence)}</span>`);
    }
    document.getElementById("drawer-badges").innerHTML = badges.join("");

    document.getElementById("drawer-meta").innerHTML = `
      <span>Exception: <code class="mono">${escapeHtml(inc.exception_type)}</code></span>
      <span>Request ID: <code class="mono">${escapeHtml(inc.request_id || "N/A")}</code></span>
      <span>Created: ${escapeHtml(formatRelativeTime(inc.created_at))}</span>
    `;

    const closeBtn = document.getElementById("btn-drawer-close-incident");
    closeBtn.classList.toggle("is-hidden", inc.status === "CLOSED");

    document.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.drawerTab === state.drawerTab);
    });

    const body = document.getElementById("drawer-body");

    if (state.drawerTab === "diagnosis") {
      if (!report) {
        body.innerHTML = `
          <div class="callout-box">
            <strong>Status: ${escapeHtml(inc.status)}</strong><br>
            ${
              inc.status === "FAILED"
                ? "Worker failed to complete AI investigation. Inspect raw logs &amp; traceback."
                : "ARQ worker is executing Hybrid RAG, MCP diagnostics, and Gemini synthesis..."
            }
          </div>
          <div class="detail-block" style="margin-top: 18px;">
            <h3 class="detail-label">Error Message</h3>
            <p class="detail-text mono">${escapeHtml(inc.error_message)}</p>
          </div>
        `;
        return;
      }

      const stepsHtml = (report.remediation_steps || [])
        .map((step) => `<li>${escapeHtml(step)}</li>`)
        .join("");

      const runbookHtml = report.runbook_reference
        ? `<div class="detail-block"><h3 class="detail-label">Matched Runbook Section</h3><span class="service-tag">${escapeHtml(report.runbook_reference)}</span></div>`
        : "";

      body.innerHTML = `
        <div class="detail-block">
          <h3 class="detail-label">Root Cause</h3>
          <div class="callout-box">${escapeHtml(report.root_cause)}</div>
        </div>
        ${runbookHtml}
        <div class="detail-block">
          <h3 class="detail-label">Remediation Steps</h3>
          <ol class="step-list">${stepsHtml || "<li>No automated remediation steps returned.</li>"}</ol>
        </div>
        <div class="detail-block">
          <h3 class="detail-label">Cited Evidence</h3>
          <pre class="code-block">${escapeHtml((report.evidence_logs || []).join("\n") || "No cited evidence lines.")}</pre>
        </div>
      `;
      return;
    }

    if (state.drawerTab === "trace") {
      if (!trace) {
        body.innerHTML = `
          <div class="callout-box">
            ${
              report
                ? "Detailed X-Ray trace was not captured for this earlier incident."
                : "Waiting for worker to finish investigation trace..."
            }
          </div>
        `;
        return;
      }

      const ragChunks = Array.isArray(trace.rag_chunks) ? trace.rag_chunks : [];
      const mcpCalls = Array.isArray(trace.mcp_calls) ? trace.mcp_calls : [];

      const ragHtml = ragChunks.length
        ? ragChunks
            .map(
              (ch, i) => `
          <div class="trace-item">
            <div class="trace-item-head">
              <strong>#${i + 1} ${escapeHtml(ch.section_header)}</strong>
              <span class="mono">rerank ${escapeHtml(ch.score)}</span>
            </div>
            <p class="trace-preview">${escapeHtml(ch.preview)}</p>
          </div>`
            )
            .join("")
        : '<p class="trace-preview" style="margin-top:6px;">Graceful degradation: 0 runbook chunks matched; diagnosis relied on live MCP evidence.</p>';

      const mcpHtml = mcpCalls.length
        ? mcpCalls
            .map(
              (call) => `
          <div class="trace-item">
            <div class="trace-item-head">
              <strong class="mono">${escapeHtml(call.tool)}(${escapeHtml(JSON.stringify(call.args))})</strong>
              <span class="mono">step ${escapeHtml(call.step)}</span>
            </div>
            <pre class="code-block">${escapeHtml(call.result)}</pre>
          </div>`
            )
            .join("")
        : '<p class="trace-preview" style="margin-top:6px;">No MCP tool calls were invoked by the model.</p>';

      body.innerHTML = `
        <div class="trace-stage">
          <div class="trace-stage-head">
            <span class="trace-stage-title">1. Hybrid RAG (pgvector + FTS RRF + Cross-Encoder)</span>
            <span class="service-tag">${ragChunks.length} chunk(s)</span>
          </div>
          ${ragHtml}
        </div>
        <div class="trace-stage">
          <div class="trace-stage-head">
            <span class="trace-stage-title">2. MCP Diagnostic Tool Calls</span>
            <span class="service-tag">${mcpCalls.length} call(s)</span>
          </div>
          ${mcpHtml}
        </div>
        <div class="trace-stage">
          <div class="trace-stage-head">
            <span class="trace-stage-title">3. Structured Synthesis (Gemini)</span>
            <span class="service-tag mono">${escapeHtml(trace.duration_ms)} ms</span>
          </div>
          <p class="trace-preview">Completed in ${escapeHtml(trace.iterations)} tool-calling iteration(s) with validated RootCauseReport JSON output.</p>
        </div>
      `;
      return;
    }

    // Logs & Traceback tab
    const logsHtml = inc.logs && inc.logs.length
      ? inc.logs
          .map(
            (entry) => `
        <div class="log-row">
          <span class="log-level lvl-${escapeHtml(entry.level)}">${escapeHtml(entry.level)}</span>
          <div>
            <div>${escapeHtml(entry.message)}</div>
          </div>
        </div>`
          )
          .join("")
      : '<div class="empty-inline" style="padding:12px;">No correlated service logs recorded for this request_id.</div>';

    body.innerHTML = `
      <div class="detail-block">
        <h3 class="detail-label">Correlated Service Logs (${escapeHtml(inc.request_id || "none")})</h3>
        <div class="panel" style="overflow:hidden;">${logsHtml}</div>
      </div>
      <div class="detail-block">
        <h3 class="detail-label">Raw Traceback</h3>
        <pre class="code-block">${escapeHtml(inc.traceback_text)}</pre>
      </div>
    `;
  }

  async function refreshSystem() {
    try {
      state.system = await apiJson("/api/v1/system/status");
      renderSystemStatus();
    } catch (_) {
      // ignore transient status errors
    }
  }

  async function refreshScenarios() {
    try {
      state.scenarios = await apiJson("/chaos/scenarios");
    } catch (_) {
      state.scenarios = [];
    }
    renderScenarios();
  }

  async function refreshIncidents() {
    const data = await apiJson(`/api/v1/incidents?status=${encodeURIComponent(state.incidentFilter)}&limit=30`);
    state.incidents = data.items;
    state.counts = data.counts;
    renderIncidents();

    if (state.selectedIncidentId) {
      try {
        state.selectedIncidentDetail = await apiJson(`/api/v1/incidents/${state.selectedIncidentId}`);
        renderDrawer();
      } catch (_) {
        // ignore if closed externally
      }
    }
  }

  async function refreshDocuments() {
    state.documents = await apiJson("/api/v1/documents");
    renderRunbooks();
  }

  async function refreshActiveData() {
    try {
      await Promise.all([refreshIncidents(), refreshDocuments()]);
    } catch (_) {
      // keep polling resilient
    }
  }

  function startPolling() {
    if (state.pollHandle) clearInterval(state.pollHandle);
    state.pollHandle = setInterval(() => {
      if (state.liveEnabled) refreshActiveData();
    }, 2000);
  }

  async function openIncidentDrawer(incidentId) {
    state.selectedIncidentId = incidentId;
    renderIncidents();
    try {
      state.selectedIncidentDetail = await apiJson(`/api/v1/incidents/${incidentId}`);
      renderDrawer();
    } catch (err) {
      showToast(`Failed to load incident: ${err.message}`);
    }
  }

  // Event Wiring
  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.activeView = tab.dataset.view;
      document.querySelectorAll(".nav-tab").forEach((t) => t.classList.toggle("is-active", t === tab));
      document.querySelectorAll(".view").forEach((v) => v.classList.toggle("is-active", v.id === `view-${state.activeView}`));
      if (state.activeView === "runbooks") refreshDocuments().catch(() => {});
    });
  });

  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.incidentFilter = btn.dataset.filter;
      document.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("is-active", b === btn));
      refreshIncidents().catch((err) => showToast(err.message));
    });
  });

  document.getElementById("btn-live-toggle").addEventListener("click", () => {
    state.liveEnabled = !state.liveEnabled;
    document.getElementById("dot-live").className = state.liveEnabled ? "dot dot-emerald" : "dot dot-slate";
    document.getElementById("label-live").textContent = state.liveEnabled ? "Live 2s" : "Paused";
  });

  document.getElementById("scenario-list").addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    const key = button.dataset.key;
    button.disabled = true;
    try {
      if (action === "trigger") {
        const res = await apiJson(`/chaos/${encodeURIComponent(key)}`, { method: "POST" });
        renderSimFeedback("single", res);
      } else if (action === "storm") {
        const res = await apiJson(`/chaos/storm/${encodeURIComponent(key)}?count=20`, { method: "POST" });
        renderSimFeedback("storm", res);
      }
      await refreshIncidents();
    } catch (err) {
      showToast(`Simulation failed: ${err.message}`);
    } finally {
      button.disabled = false;
    }
  });

  document.getElementById("btn-reset-dedup").addEventListener("click", async () => {
    try {
      const res = await apiJson("/chaos/reset-dedup", { method: "POST" });
      showToast(`Cleared ${res.cleared} deduplication key(s) from Redis.`);
    } catch (err) {
      showToast(`Reset failed: ${err.message}`);
    }
  });

  document.getElementById("incident-list").addEventListener("click", (event) => {
    const row = event.target.closest("[data-incident-id]");
    if (!row) return;
    openIncidentDrawer(row.dataset.incidentId);
  });

  document.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.drawerTab = btn.dataset.drawerTab;
      renderDrawer();
    });
  });

  document.getElementById("btn-drawer-dismiss").addEventListener("click", () => {
    state.selectedIncidentId = null;
    state.selectedIncidentDetail = null;
    renderDrawer();
    renderIncidents();
  });

  document.getElementById("drawer-backdrop").addEventListener("click", (event) => {
    if (event.target.id === "drawer-backdrop") {
      state.selectedIncidentId = null;
      state.selectedIncidentDetail = null;
      renderDrawer();
      renderIncidents();
    }
  });

  document.getElementById("btn-drawer-close-incident").addEventListener("click", async () => {
    if (!state.selectedIncidentId) return;
    try {
      await apiJson(`/api/v1/incidents/${state.selectedIncidentId}/close`, { method: "POST" });
      showToast("Incident marked CLOSED.");
      await refreshIncidents();
    } catch (err) {
      showToast(`Failed to close: ${err.message}`);
    }
  });

  // Modals
  document.getElementById("btn-open-custom-modal").addEventListener("click", () => {
    document.getElementById("custom-modal-backdrop").classList.remove("is-hidden");
  });

  document.getElementById("btn-open-runbook-modal").addEventListener("click", () => {
    document.getElementById("runbook-modal-backdrop").classList.remove("is-hidden");
  });

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.closeModal).classList.add("is-hidden");
    });
  });

  document.getElementById("custom-alert-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submitBtn = document.getElementById("btn-submit-custom");
    submitBtn.disabled = true;
    try {
      const payload = {
        service_name: document.getElementById("custom-service").value.trim(),
        request_id: `web-${Math.random().toString(16).slice(2, 10)}`,
        exception_type: document.getElementById("custom-exception").value.trim(),
        error_message: document.getElementById("custom-message").value.trim(),
        traceback_text: document.getElementById("custom-traceback").value,
      };
      const res = await apiJson("/api/v1/webhooks/incident", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      document.getElementById("custom-modal-backdrop").classList.add("is-hidden");
      renderSimFeedback("single", res);
      await refreshIncidents();
    } catch (err) {
      showToast(`Webhook failed: ${err.message}`);
    } finally {
      submitBtn.disabled = false;
    }
  });

  document.getElementById("runbook-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submitBtn = document.getElementById("btn-submit-runbook");
    submitBtn.disabled = true;
    try {
      const payload = {
        title: document.getElementById("rb-title").value.trim(),
        source_type: document.getElementById("rb-type").value,
        raw_content: document.getElementById("rb-content").value,
      };
      const res = await apiJson("/api/v1/documents", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      document.getElementById("runbook-modal-backdrop").classList.add("is-hidden");
      document.getElementById("runbook-form").reset();
      showToast(`Runbook queued (status: ${res.status}).`);
      await refreshDocuments();
    } catch (err) {
      showToast(`Indexing failed: ${err.message}`);
    } finally {
      submitBtn.disabled = false;
    }
  });

  // Initial Load
  Promise.all([refreshSystem(), refreshScenarios(), refreshActiveData()]).finally(startPolling);
})();
