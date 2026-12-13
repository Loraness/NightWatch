(() => {
  "use strict";

  const STATUS_LABELS = {
    QUEUED: "В очереди",
    INVESTIGATING: "Расследуется",
    RESOLVED: "Разобрано",
    CLOSED: "Закрыто",
    FAILED: "Ошибка",
    PENDING: "В очереди",
    PROCESSING: "Индексация",
    READY: "Готов",
  };

  const CONFIDENCE_LABELS = {
    HIGH: "Высокая",
    MEDIUM: "Средняя",
    LOW: "Низкая",
  };

  const SOURCE_TYPE_LABELS = {
    runbook: "Runbook",
    postmortem: "Postmortem",
  };

  const state = {
    activeView: "incidents",
    incidentFilter: "open",
    liveEnabled: true,
    pollHandle: null,
    selectedIncidentId: null,
    selectedIncidentDetail: null,
    drawerTab: "diagnosis",
    selectedDocumentDetail: null,
    highlightChunkId: null,
    docDrawerTab: "chunks",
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

  function parseUtcDate(isoString) {
    if (!isoString) return null;
    const raw = String(isoString).trim();
    const hasTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw);
    const parsed = new Date(hasTz ? raw : `${raw}Z`);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
  }

  function formatRelativeTime(isoString) {
    const parsed = parseUtcDate(isoString);
    if (!parsed) return "-";
    const diffSec = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
    if (diffSec < 10) return "только что";
    if (diffSec < 60) return `${diffSec} сек назад`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin} мин назад`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr} ч назад`;
    return parsed.toLocaleDateString("ru-RU");
  }

  function formatLocalTime(isoString) {
    const parsed = parseUtcDate(isoString);
    if (!parsed) return "--:--:--";
    return parsed.toLocaleTimeString("ru-RU", { hour12: false });
  }

  function statusLabel(statusValue) {
    return STATUS_LABELS[statusValue] || statusValue;
  }

  function confidenceLabel(confValue) {
    return CONFIDENCE_LABELS[confValue] || confValue;
  }

  function showToast(message) {
    const region = document.getElementById("toast-region");
    const toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = message;
    region.appendChild(toast);
    setTimeout(() => toast.remove(), 3600);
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
    if (response.status === 204) return null;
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

  function switchView(viewName) {
    state.activeView = viewName;
    document.querySelectorAll(".nav-tab").forEach((t) => {
      t.classList.toggle("is-active", t.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("is-active", v.id === `view-${viewName}`);
    });
    if (viewName === "runbooks") {
      refreshDocuments().catch(() => {});
    }
  }

  function renderSystemStatus() {
    if (!state.system) return;
    const tgPill = document.getElementById("pill-telegram");
    const tgDot = document.getElementById("dot-telegram");
    const tgLabel = document.getElementById("label-telegram");
    if (state.system.telegram_configured) {
      tgDot.className = "dot dot-emerald";
      tgLabel.textContent = "Telegram Push";
      tgPill.title = "Автоотправка карточек инцидентов в Telegram включена";
    } else {
      tgDot.className = "dot dot-slate";
      tgLabel.textContent = "Telegram выкл.";
      tgPill.title = "Задайте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID в .env и перезапустите сервер";
    }
  }

  function renderScenarios() {
    const container = document.getElementById("scenario-list");
    if (!state.scenarios.length) {
      container.innerHTML = '<div class="empty-inline">Симулятор отключён в настройках (ENABLE_CHAOS=False).</div>';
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
            Вызвать сбой
          </button>
          <button class="btn btn-secondary btn-sm" data-action="storm" data-key="${escapeHtml(sc.key)}" type="button">
            Шторм &times;20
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
      const title = isQueued ? "Инцидент поставлен в очередь ARQ" : "Дубликат отсечён Redis (окно 5 мин)";
      const detail = isQueued
        ? `Отпечаток ${escapeHtml(data.fingerprint.slice(0, 12))}... принят. Воркер начал расследование.`
        : `Повторный алерт отброшен за <1 мс без нагрузки на PostgreSQL и лимиты LLM.`;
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
        <div class="sim-feedback-title">Шторм ошибок: ${escapeHtml(data.service_name)}</div>
        <div class="sim-feedback-meta">
          Отправлено ${data.total_sent} &middot; В очередь: ${data.queued} &middot; Отсечено Redis: ${data.deduplicated} (${savedPct}%) &middot; ${data.elapsed_ms} мс
        </div>
        <div class="storm-bar" title="В очередь vs Отсечено Redis">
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
          ? "Закрытых инцидентов пока нет."
          : "Всё спокойно — активных инцидентов нет.";
      const emptyHint =
        state.incidentFilter === "closed"
          ? "После закрытия разобранные инциденты переместятся в этот раздел."
          : "Запустите любой сценарий сбоя слева, чтобы увидеть живую работу RAG + MCP + Gemini.";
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
            ${escapeHtml(statusLabel(inc.status))}
          </span>
          <div class="incident-main">
            <div class="incident-topline">
              <span class="service-tag">${escapeHtml(inc.service_name)}</span>
              <span class="incident-exception">${escapeHtml(inc.exception_type)}</span>
            </div>
            <p class="incident-summary">${escapeHtml(headline)}</p>
          </div>
          <div class="incident-right">
            ${confidence ? `<span class="confidence-tag conf-${escapeHtml(confidence)}">${escapeHtml(confidenceLabel(confidence))}</span>` : ""}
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
      tbody.innerHTML = '<tr><td colspan="6" class="table-empty">В базе знаний пока нет документов.</td></tr>';
      return;
    }

    tbody.innerHTML = state.documents
      .map((doc) => {
        const typeLabel = SOURCE_TYPE_LABELS[doc.source_type] || doc.source_type;
        const typeClass = doc.source_type === "postmortem" ? "type-tag-postmortem" : "type-tag-runbook";
        return `
      <tr class="doc-row" data-doc-id="${escapeHtml(doc.id)}">
        <td><strong>${escapeHtml(doc.title)}</strong></td>
        <td><span class="service-tag ${typeClass}">${escapeHtml(typeLabel)}</span></td>
        <td class="num mono">${doc.chunk_count}</td>
        <td>
          <span class="status-pill-tag status-${escapeHtml(doc.status)}">
            <span class="dot ${statusDotClass(doc.status)}"></span>
            ${escapeHtml(statusLabel(doc.status))}
          </span>
        </td>
        <td class="num">${escapeHtml(formatRelativeTime(doc.created_at))}</td>
        <td class="num">
          <button class="btn-danger-ghost" data-delete-doc="${escapeHtml(doc.id)}" type="button" title="Удалить документ">
            Удалить
          </button>
        </td>
      </tr>`;
      })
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
      `<span class="status-pill-tag status-${escapeHtml(inc.status)}"><span class="dot ${statusDotClass(inc.status)}"></span>${escapeHtml(statusLabel(inc.status))}</span>`,
      `<span class="service-tag">${escapeHtml(inc.service_name)}</span>`,
    ];
    if (report && report.confidence) {
      badges.push(
        `<span class="confidence-tag conf-${escapeHtml(report.confidence)}">Уверенность: ${escapeHtml(confidenceLabel(report.confidence))}</span>`
      );
    }
    document.getElementById("drawer-badges").innerHTML = badges.join("");

    document.getElementById("drawer-meta").innerHTML = `
      <span>Исключение: <code class="mono">${escapeHtml(inc.exception_type)}</code></span>
      <span>Request ID: <code class="mono">${escapeHtml(inc.request_id || "N/A")}</code></span>
      <span>Создан: ${escapeHtml(formatRelativeTime(inc.created_at))} (${escapeHtml(formatLocalTime(inc.created_at))})</span>
    `;

    document.getElementById("btn-drawer-postmortem").classList.toggle("is-hidden", !report);
    document.getElementById("btn-drawer-close-incident").classList.toggle("is-hidden", inc.status === "CLOSED");

    document.querySelectorAll("[data-drawer-tab]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.drawerTab === state.drawerTab);
    });

    const body = document.getElementById("drawer-body");

    if (state.drawerTab === "diagnosis") {
      if (!report) {
        body.innerHTML = `
          <div class="callout-box">
            <strong>Статус: ${escapeHtml(statusLabel(inc.status))}</strong><br>
            ${
              inc.status === "FAILED"
                ? "Воркер не смог завершить расследование. Проверьте вкладку «Логи и стектрейс»."
                : "Воркер ARQ выполняет гибридный поиск в БЗ, опрос MCP-инструментов и синтез отчёта..."
            }
          </div>
          <div class="detail-block" style="margin-top: 18px;">
            <h3 class="detail-label">Текст ошибки</h3>
            <p class="detail-text mono">${escapeHtml(inc.error_message)}</p>
          </div>
        `;
        return;
      }

      const stepsHtml = (report.remediation_steps || [])
        .map((step) => `<li>${escapeHtml(step)}</li>`)
        .join("");

      const ragChunks = trace && Array.isArray(trace.rag_chunks) ? trace.rag_chunks : [];
      const topSource = ragChunks.length ? ragChunks[0] : null;
      let sourceBlockHtml = "";
      if (topSource && topSource.document_id) {
        const srcType = SOURCE_TYPE_LABELS[topSource.source_type] || "Runbook";
        sourceBlockHtml = `
          <div class="detail-block">
            <h3 class="detail-label">Использованный источник из Базы знаний</h3>
            <button
              class="source-link-card"
              type="button"
              data-open-doc="${escapeHtml(topSource.document_id)}"
              data-open-chunk="${escapeHtml(topSource.chunk_id)}"
            >
              <div class="source-link-meta">
                <span class="source-link-title">${escapeHtml(srcType)}: ${escapeHtml(topSource.document_title || report.runbook_reference || "Документ")}</span>
                <span class="source-link-sub">Раздел: ${escapeHtml(topSource.section_header)} &middot; реранк ${escapeHtml(topSource.score)}</span>
              </div>
              <span class="source-link-cta">Открыть фрагмент в БЗ &rarr;</span>
            </button>
          </div>`;
      } else if (report.runbook_reference) {
        sourceBlockHtml = `
          <div class="detail-block">
            <h3 class="detail-label">Использованный источник из Базы знаний</h3>
            <span class="service-tag">${escapeHtml(report.runbook_reference)}</span>
          </div>`;
      }

      body.innerHTML = `
        <div class="detail-block">
          <h3 class="detail-label">Причина сбоя</h3>
          <div class="callout-box">${escapeHtml(report.root_cause)}</div>
        </div>
        ${sourceBlockHtml}
        <div class="detail-block">
          <h3 class="detail-label">Шаги по устранению</h3>
          <ol class="step-list">${stepsHtml || "<li>Шаги не указаны.</li>"}</ol>
        </div>
        <div class="detail-block">
          <h3 class="detail-label">Подтверждающие строки логов</h3>
          <pre class="code-block">${escapeHtml((report.evidence_logs || []).join("\n") || "Нет цитат из логов.")}</pre>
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
                ? "Подробная трассировка не сохранена для этого более раннего инцидента."
                : "Ожидание завершения трассировки воркером..."
            }
          </div>
        `;
        return;
      }

      const ragChunks = Array.isArray(trace.rag_chunks) ? trace.rag_chunks : [];
      const mcpCalls = Array.isArray(trace.mcp_calls) ? trace.mcp_calls : [];
      const toolCallsCount = trace.tool_call_count !== undefined ? trace.tool_call_count : mcpCalls.length;

      const ragHtml = ragChunks.length
        ? ragChunks
            .map((ch, i) => {
              const typeBadge = SOURCE_TYPE_LABELS[ch.source_type] || "Runbook";
              const openBtn = ch.document_id
                ? `<button class="btn-link btn-xs" type="button" data-open-doc="${escapeHtml(ch.document_id)}" data-open-chunk="${escapeHtml(ch.chunk_id)}">Показать в документе &rarr;</button>`
                : "";
              return `
          <div class="trace-item">
            <div class="trace-item-head">
              <div>
                <strong>#${i + 1} ${escapeHtml(ch.section_header)}</strong>
                <span class="service-tag" style="margin-left:6px;">${escapeHtml(typeBadge)}</span>
              </div>
              <span class="mono">реранк ${escapeHtml(ch.score)}</span>
            </div>
            ${ch.document_title ? `<div class="source-link-sub" style="margin-bottom:5px;">Документ: ${escapeHtml(ch.document_title)}</div>` : ""}
            <p class="trace-preview">${escapeHtml(ch.preview)}</p>
            ${openBtn ? `<div class="trace-item-foot"><span></span>${openBtn}</div>` : ""}
          </div>`;
            })
            .join("")
        : '<p class="trace-preview" style="margin-top:6px;">Релевантных фрагментов в БЗ не найдено (режим Graceful Degradation): диагноз поставлен только по живым логам и стектрейсу.</p>';

      const mcpHtml = mcpCalls.length
        ? mcpCalls
            .map(
              (call) => `
          <div class="trace-item">
            <div class="trace-item-head">
              <strong class="mono">${escapeHtml(call.tool)}(${escapeHtml(JSON.stringify(call.args))})</strong>
              <span class="mono">раунд ${escapeHtml(call.step)}</span>
            </div>
            <pre class="code-block">${escapeHtml(call.result)}</pre>
          </div>`
            )
            .join("")
        : '<p class="trace-preview" style="margin-top:6px;">Модель не вызывала MCP-инструменты.</p>';

      const confText = report && report.confidence ? confidenceLabel(report.confidence) : "-";

      body.innerHTML = `
        <div class="trace-stage">
          <div class="trace-stage-head">
            <span class="trace-stage-title">1. Гибридный поиск (pgvector + FTS RRF + Cross-Encoder)</span>
            <span class="service-tag">${ragChunks.length} фрагм.</span>
          </div>
          ${ragHtml}
        </div>
        <div class="trace-stage">
          <div class="trace-stage-head">
            <span class="trace-stage-title">2. Вызовы MCP-инструментов</span>
            <span class="service-tag">${toolCallsCount} вызов(ов) &middot; ${escapeHtml(trace.iterations)} раунд(а)</span>
          </div>
          ${mcpHtml}
        </div>
        <div class="trace-stage">
          <div class="trace-stage-head">
            <span class="trace-stage-title">3. Синтез отчёта (Gemini)</span>
            <span class="service-tag mono">${escapeHtml(trace.duration_ms)} мс</span>
          </div>
          <p class="trace-preview">Выполнено ${toolCallsCount} вызов(ов) MCP-инструментов за ${escapeHtml(trace.iterations)} раунд(а) &middot; Уверенность: ${escapeHtml(confText)}.</p>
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
          <span class="log-time">${escapeHtml(formatLocalTime(entry.created_at))}</span>
          <span class="log-level lvl-${escapeHtml(entry.level)}">${escapeHtml(entry.level)}</span>
          <div>${escapeHtml(entry.message)}</div>
        </div>`
          )
          .join("")
      : '<div class="empty-inline" style="padding:12px;">Логи для этого request_id не найдены (телеметрия отсутствует).</div>';

    body.innerHTML = `
      <div class="detail-block">
        <h3 class="detail-label">Коррелированные логи сервиса (${escapeHtml(inc.request_id || "нет")})</h3>
        <div class="panel" style="overflow:hidden;">${logsHtml}</div>
      </div>
      <div class="detail-block">
        <h3 class="detail-label">Исходный стектрейс (Traceback)</h3>
        <pre class="code-block">${escapeHtml(inc.traceback_text)}</pre>
      </div>
    `;
  }

  function renderDocDrawer() {
    const doc = state.selectedDocumentDetail;
    const backdrop = document.getElementById("doc-drawer-backdrop");
    if (!doc) {
      backdrop.classList.add("is-hidden");
      return;
    }
    backdrop.classList.remove("is-hidden");

    const typeLabel = SOURCE_TYPE_LABELS[doc.source_type] || doc.source_type;
    const typeClass = doc.source_type === "postmortem" ? "type-tag-postmortem" : "type-tag-runbook";
    document.getElementById("doc-drawer-title").textContent = doc.title;
    document.getElementById("doc-drawer-badges").innerHTML = `
      <span class="service-tag ${typeClass}">${escapeHtml(typeLabel)}</span>
      <span class="status-pill-tag status-${escapeHtml(doc.status)}"><span class="dot ${statusDotClass(doc.status)}"></span>${escapeHtml(statusLabel(doc.status))}</span>
    `;
    document.getElementById("doc-drawer-meta").innerHTML = `
      <span>Фрагментов: <strong class="mono">${doc.chunks.length}</strong></span>
      <span>Добавлен: ${escapeHtml(formatRelativeTime(doc.created_at))} (${escapeHtml(formatLocalTime(doc.created_at))})</span>
    `;

    document.querySelectorAll("[data-doc-tab]").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.docTab === state.docDrawerTab);
    });

    const body = document.getElementById("doc-drawer-body");
    if (state.docDrawerTab === "raw") {
      body.innerHTML = `<pre class="code-block">${escapeHtml(doc.raw_content)}</pre>`;
      return;
    }

    if (!doc.chunks.length) {
      body.innerHTML = '<div class="callout-box">Документ ещё не разбит на фрагменты или ожидает воркера ARQ.</div>';
      return;
    }

    body.innerHTML = doc.chunks
      .map((chunk) => {
        const isHit = state.highlightChunkId && String(chunk.id) === String(state.highlightChunkId);
        return `
        <div class="doc-chunk-card${isHit ? " is-highlighted" : ""}" id="doc-chunk-${escapeHtml(chunk.id)}">
          <div class="doc-chunk-head">
            <div>
              <strong>#${chunk.chunk_index + 1} ${escapeHtml(chunk.section_header || "Общий раздел")}</strong>
            </div>
            ${isHit ? '<span class="chunk-hit-badge">Использовано ИИ в расследовании</span>' : ""}
          </div>
          <p class="trace-preview">${escapeHtml(chunk.content)}</p>
        </div>`;
      })
      .join("");

    if (state.highlightChunkId) {
      const target = document.getElementById(`doc-chunk-${state.highlightChunkId}`);
      if (target) {
        requestAnimationFrame(() => target.scrollIntoView({ behavior: "smooth", block: "center" }));
      }
    }
  }

  async function openDocumentReader(docId, highlightChunkId = null) {
    try {
      const doc = await apiJson(`/api/v1/documents/${encodeURIComponent(docId)}`);
      state.selectedDocumentDetail = doc;
      state.highlightChunkId = highlightChunkId;
      state.docDrawerTab = "chunks";

      // Close incident drawer if open and switch to Knowledge Base tab so the source context is clear.
      state.selectedIncidentId = null;
      state.selectedIncidentDetail = null;
      renderDrawer();
      renderIncidents();
      switchView("runbooks");
      renderDocDrawer();
    } catch (err) {
      showToast(`Не удалось открыть документ: ${err.message}`);
    }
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
      showToast(`Не удалось загрузить инцидент: ${err.message}`);
    }
  }

  // Event Wiring
  document.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.addEventListener("click", () => switchView(tab.dataset.view));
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
    document.getElementById("label-live").textContent = state.liveEnabled ? "Авто 2с" : "Пауза";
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
      showToast(`Ошибка симуляции: ${err.message}`);
    } finally {
      button.disabled = false;
    }
  });

  document.getElementById("btn-reset-dedup").addEventListener("click", async () => {
    try {
      const res = await apiJson("/chaos/reset-dedup", { method: "POST" });
      showToast(`Сброшено ключей дедупликации в Redis: ${res.cleared}.`);
    } catch (err) {
      showToast(`Ошибка сброса: ${err.message}`);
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

  document.getElementById("drawer-body").addEventListener("click", (event) => {
    const sourceBtn = event.target.closest("[data-open-doc]");
    if (!sourceBtn) return;
    openDocumentReader(sourceBtn.dataset.openDoc, sourceBtn.dataset.openChunk || null);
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
      showToast("Инцидент переведён в статус «Закрыто».");
      await refreshIncidents();
    } catch (err) {
      showToast(`Не удалось закрыть: ${err.message}`);
    }
  });

  document.getElementById("btn-drawer-postmortem").addEventListener("click", async () => {
    if (!state.selectedIncidentId) return;
    const btn = document.getElementById("btn-drawer-postmortem");
    btn.disabled = true;
    try {
      const res = await apiJson(`/api/v1/incidents/${state.selectedIncidentId}/postmortem`, {
        method: "POST",
      });
      state.selectedIncidentId = null;
      state.selectedIncidentDetail = null;
      renderDrawer();
      renderIncidents();
      switchView("runbooks");
      await refreshDocuments();
      showToast(`Postmortem поставлен в очередь ARQ (статус: ${statusLabel(res.status)}).`);
    } catch (err) {
      showToast(`Не удалось создать Postmortem: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  });

  // Knowledge Base Table & Document Reader Drawer
  document.getElementById("runbook-table-body").addEventListener("click", async (event) => {
    const deleteBtn = event.target.closest("[data-delete-doc]");
    if (deleteBtn) {
      event.stopPropagation();
      const docId = deleteBtn.dataset.deleteDoc;
      deleteBtn.disabled = true;
      try {
        await apiJson(`/api/v1/documents/${encodeURIComponent(docId)}`, { method: "DELETE" });
        showToast("Документ удалён из базы знаний.");
        await refreshDocuments();
      } catch (err) {
        showToast(`Не удалось удалить: ${err.message}`);
        deleteBtn.disabled = false;
      }
      return;
    }

    const row = event.target.closest("tr[data-doc-id]");
    if (!row) return;
    openDocumentReader(row.dataset.docId, null);
  });

  document.querySelectorAll("[data-doc-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.docDrawerTab = btn.dataset.docTab;
      renderDocDrawer();
    });
  });

  document.getElementById("btn-doc-drawer-dismiss").addEventListener("click", () => {
    state.selectedDocumentDetail = null;
    state.highlightChunkId = null;
    renderDocDrawer();
  });

  document.getElementById("doc-drawer-backdrop").addEventListener("click", (event) => {
    if (event.target.id === "doc-drawer-backdrop") {
      state.selectedDocumentDetail = null;
      state.highlightChunkId = null;
      renderDocDrawer();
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
      showToast(`Ошибка вебхука: ${err.message}`);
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
      showToast(`Документ поставлен в очередь ARQ (статус: ${statusLabel(res.status)}).`);
      await refreshDocuments();
    } catch (err) {
      showToast(`Ошибка индексации: ${err.message}`);
    } finally {
      submitBtn.disabled = false;
    }
  });

  // Initial Load
  Promise.all([refreshSystem(), refreshScenarios(), refreshActiveData()]).finally(startPolling);
})();
