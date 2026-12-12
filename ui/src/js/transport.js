  // ---------------- Transport Layer: SEP-1865 MCP App -> Local HTTP ----------------
  let transportMode = "detecting";
  const view = /\/(orbit|widget)\/?$/.exec(location.pathname)?.[1] || new URLSearchParams(location.search).get("view");
  if (view === "orbit" || view === "widget") document.body.classList.add("view-" + view);
  let rpcSeq = 1;
  const pendingRpc = new Map();
  let latestSnapshot = null;
  let knownStateMtimeNs = 0;
  let cachedStateDoc = { workspace_dir: "", mtime_ns: 0, content: "", preview: "" };
  let pendingFolderPickWaiters = [];
  let asyncFolderPicking = false;
  let fetchedApiModelsCache = [];
  let dashboardControlsReady = false;
  let editedBeforeFirstSync = false;
  const formControls = "input, select, textarea";

  function trackEarlyEdit(event) {
    if (!dashboardControlsReady && event.target.matches(formControls)) editedBeforeFirstSync = true;
  }
  document.addEventListener("input", trackEarlyEdit);
  document.addEventListener("change", trackEarlyEdit);

  function hydrateSnapshotStateDoc(snap) {
    if (!snap || !snap.project_state) return snap;
    const ps = snap.project_state;
    if (ps.unchanged && ps.mtime_ns > 0 && ps.mtime_ns === cachedStateDoc.mtime_ns &&
        ps.workspace_dir === cachedStateDoc.workspace_dir) {
      ps.content = cachedStateDoc.content;
      ps.preview = cachedStateDoc.preview;
    } else if (ps.exists && ps.mtime_ns > 0) {
      knownStateMtimeNs = ps.mtime_ns;
      cachedStateDoc = {
        workspace_dir: ps.workspace_dir || "", mtime_ns: ps.mtime_ns,
        content: ps.content || "", preview: ps.preview || ""
      };
    } else if (!ps.exists) {
      knownStateMtimeNs = 0;
      cachedStateDoc = { workspace_dir: "", mtime_ns: 0, content: "", preview: "" };
    }
    return snap;
  }

  function makeEmptyState(reason) {
    return {
      codex_binary: "",
      codex_installed: false,
      settings: {
        codex_enabled: true,
        service_tier: "fast",
        work_model: "",
        work_slot_id: "",
        work_reasoning_effort: "auto",
        review_model: "",
        review_slot_id: "",
        review_reasoning_effort: "auto",
        advisor_slot_id: "",
        advisor_model: "",
        advisor_max_calls_per_5h: 3,
        auto_advisor_enabled: true,
        must_consult_projects: [],
        use_cli_default_model: true,
        reasoning_effort: "auto",
        max_parallel_workers: 0,
        allow_nested_subagents: false,
        inject_guardrails: true,
        active_workspace_dir: "",
        recent_workspaces: []
      },
      summary: {
        total_slots: 0,
        connected_slots: 0,
        active_tasks: 0,
        session_total_tokens: 0,
        session_in_tokens: 0,
        session_out_tokens: 0,
        today_tokens: 0,
        week_tokens: 0,
        lifetime_tokens: 0
      },
      slots: [],
      agy_status: { installed: false, logged_in: false, models: [], gemini: {}, claude: {}, error: "" },
      tribody: {
        quotas: {}, routing: {},
        gates: { limit: 3, used: 0, remaining: 3, window_hours: 5, recent: [] },
        decisions: [], orbit: { nodes: [], links: [], events: [] }
      },
      model_options: [],
      locks: [],
      tasks: [],
      ide_workspaces: [],
      newly_opened_workspaces: [],
      server_meta: { version: "{{PLUGIN_VERSION}}", stale_process: false },
      operation: reason ? { ok: false, error: reason } : undefined
    };
  }

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.style.display = "block";
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => { el.style.display = "none"; }, 3400);
  }

  function fmtTokens(n) {
    const num = Number(n || 0);
    if (num >= 1e9) return (num / 1e9).toFixed(2) + "B";
    if (num >= 1e6) return (num / 1e6).toFixed(2) + "M";
    if (num >= 1e3) return (num / 1e3).toFixed(1) + "K";
    return String(num);
  }

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  async function copyText(text) {
    if (!text) return false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      (document.querySelector("dialog[open]") || document.body).appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  window.addEventListener("message", (ev) => {
    const data = ev.data;
    if (!data || typeof data !== "object") return;
    if (data.id != null && data.method === "ping") {
      window.parent.postMessage({ jsonrpc: "2.0", id: data.id, result: {} }, "*");
    } else if (data.id && pendingRpc.has(data.id)) {
      const { resolve, reject } = pendingRpc.get(data.id);
      pendingRpc.delete(data.id);
      if (data.error) reject(new Error(data.error.message || "RPC Error"));
      else resolve(data.result);
    } else if (data.method === "ui/notifications/host-context-changed") {
      if (ev.source === window.parent && window.parent !== window) syncHostTheme(data.params?.theme);
    } else if (data.method === "ui/notifications/tool-result" && data.params) {
      transportMode = "mcp_app";
      const sc = data.params.structuredContent;
      if (sc && sc.summary) renderDashboard(sc);
    }
  });

  function sendPostMessageRpc(method, params, timeoutMs = 5000) {
    return new Promise((resolve, reject) => {
      if (window.parent === window) {
        reject(new Error("Not in iframe"));
        return;
      }
      const id = rpcSeq++;
      const timer = setTimeout(() => {
        pendingRpc.delete(id);
        reject(new Error("MCP App handshake timeout"));
      }, timeoutMs);
      pendingRpc.set(id, {
        resolve: (val) => { clearTimeout(timer); resolve(val); },
        reject: (err) => { clearTimeout(timer); reject(err); }
      });
      window.parent.postMessage({ jsonrpc: "2.0", id, method, params }, "*");
    });
  }

  function syncHostTheme(theme) {
    if ((theme === "light" || theme === "dark") && !manualTheme) applyTheme(theme, false);
  }

  function applyReadOnlyLanGuards() {
    if (window.__lanInfo?.client_read_only !== true) return;
    document.body.classList.add("lan-readonly");
    document.getElementById("readOnlyLanBadge").hidden = false;
    document.querySelectorAll(`[data-write-action], #codexEnabledChk,
      #autoAdvisorChk, #advisorModelSelect, #mustConsultProjectsInput,
      #saveStrategyBtn, #resetAutoModelsBtn, [data-preset], #runDirectBtn, #clearAllLocksBtn,
      #pickWorkspaceBtn, #bindWorkspaceBtn, #clearWorkspaceBtn, #tabPickWorkspaceBtn,
      #inspectStateBtn, #scanAndInitStateBtn, #switchNewWorkspaceBtn, #dismissNewWorkspaceBtn,
      #recentWorkspaceSelect, #resumeByStateBtn, #addSlotBtn, #addAndCopyLinkBtn, #addAndLoginSlotBtn,
      #saveApiSlotBtn, #fetchApiModelsBtn, #letGeminiDispatchBtn, [data-slot-act],
      [data-slot-model-select], [data-lock-release], [data-task-cancel]`).forEach(el => {
      el.disabled = true;
      el.title = "局域网只读模式禁止修改操作";
    });
  }

  async function loadLanInfo() {
    document.getElementById("lanHintBtn").hidden = false;
    try {
      const resp = await fetch("/api/lan-info");
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const info = await resp.json();
      window.__lanInfo = info;
      applyReadOnlyLanGuards();
    } catch (_) {
      window.__lanInfo = null;
    }
    if (document.getElementById("lanDialog").open) renderLanInfo();
  }

  async function initTransport() {
    if (window.parent !== window) {
      try {
        const initRes = await sendPostMessageRpc("ui/initialize", {
          protocolVersion: "2026-01-26",
          appInfo: { name: "gpt-swarm-console", version: "{{PLUGIN_VERSION}}" },
          appCapabilities: { availableDisplayModes: ["inline"] }
        }, 5000);
        syncHostTheme(initRes?.hostContext?.theme);
        window.parent.postMessage({ jsonrpc: "2.0", method: "ui/notifications/initialized", params: {} }, "*");
        transportMode = "mcp_app";
        try {
          const res = await callServerTool("app_get_dashboard", { known_state_mtime_ns: knownStateMtimeNs });
          if (res && res.summary) renderDashboard(res);
        } catch (_) {
          if (!latestSnapshot) {
            document.getElementById("subStatusText").textContent = "已连接宿主，正在等待面板数据（可点右上角『刷新全部』重试）...";
          }
        }
        scheduleDashboardPoll();
        return;
      } catch (err) {
        transportMode = "disconnected";
        renderDashboard(makeEmptyState("未能与 Antigravity MCP 宿主完成握手：" + (err && err.message ? err.message : "超时")));
        return;
      }
    }

    if (location.protocol.startsWith("http")) {
      try {
        const resp = await fetch("/api/tool", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: "app_get_dashboard", arguments: { known_state_mtime_ns: knownStateMtimeNs } })
        });
        if (resp.ok) {
          const json = await resp.json();
          transportMode = "http";
          void loadLanInfo();
          renderDashboard(json.structuredContent);
          scheduleDashboardPoll();
          return;
        }
      } catch (_) {}
    }

    transportMode = "disconnected";
    renderDashboard(makeEmptyState("当前未连接 MCP 或本地控制台服务，请通过 Antigravity 或 install.py --preview 打开。"));
  }

  function readOnlyLanFailure(msg) {
    showToast("⚠️ " + msg);
    return { ...(latestSnapshot || makeEmptyState()), operation: { ok: false, error_code: "READ_ONLY_LAN", error: msg } };
  }

  async function callServerTool(name, args, timeoutMs = 30000) {
    const readOnlyAction = name === "app_get_dashboard" ||
      (name === "app_manage_task_or_lock" && args?.action === "get_task_transcript");
    if (window.__lanInfo?.client_read_only === true && !readOnlyAction) {
      return readOnlyLanFailure("当前为局域网只读监工模式，远端设备禁止修改或派发");
    }
    if (transportMode === "mcp_app") {
      const res = await sendPostMessageRpc("tools/call", { name, arguments: args || {} }, timeoutMs);
      if (res && res.structuredContent) return res.structuredContent;
      return res;
    }
    if (transportMode === "http") {
      const resp = await fetch("/api/tool", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, arguments: args || {} })
      });
      if (resp.status === 403) {
        const json = await resp.json().catch(() => ({}));
        return readOnlyLanFailure(json?.error || "局域网只读模式禁止修改操作");
      }
      const json = await resp.json();
      return json.structuredContent || json;
    }
    showToast("⚠️ 当前未连接后端服务，无法执行操作");
    return latestSnapshot || makeEmptyState("未连接后端服务");
  }
