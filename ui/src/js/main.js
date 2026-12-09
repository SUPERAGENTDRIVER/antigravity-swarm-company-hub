  // ---------------- UI Rendering ----------------
  function renderDashboard(snap, { syncControls = false, syncLedger = false, silent = false } = {}) {
    if (!snap || !snap.summary) return;
    const operation = snap.operation;
    if (snap.live_status?.server_time < latestSnapshot?.live_status?.server_time) {
      if (!syncControls && !syncLedger) return;
      snap = latestSnapshot;
    }
    latestSnapshot = snap;
    const sum = snap.summary;
    const cfg = snap.settings || {};
    const codexOn = cfg.codex_enabled !== false;
    const connected = transportMode === "mcp_app" || transportMode === "http";
    const live = getLiveWorkers(snap);
    const updateControls = connected && (syncControls || (
      !dashboardControlsReady && !editedBeforeFirstSync && !document.activeElement?.matches(formControls)
    ));
    const needInitialPanels = connected && !dashboardControlsReady;

    const connBadge = document.getElementById("connBadge");
    const accountReady = connected && (!codexOn || sum.connected_slots > 0);
    connBadge.classList.toggle("pill-green", accountReady);
    connBadge.classList.toggle("pill-red", !connected);
    document.getElementById("connDot").classList.toggle("online", accountReady);
    document.getElementById("connText").textContent = !connected ? "未连接后端"
      : !codexOn ? "纯原生模式" : accountReady ? "已连接" : "待接入账号";
    const quickBtn = document.getElementById("quickToggleEngineBtn");
    quickBtn.textContent = codexOn ? "Codex 引擎 · 开启" : "Codex 引擎 · 关闭";
    quickBtn.setAttribute("aria-pressed", String(codexOn));
    document.getElementById("letGeminiDispatchBtn").title = codexOn ? "让 Gemini 调度 GPT 蜂群" : "让 Gemini 调度原生蜂群";

    const connectionSummary = connected
      ? `${codexOn ? `槽位 ${sum.connected_slots}/${sum.total_slots} 已接入` : "纯 Antigravity 原生模式"} · ${snap.codex_installed ? "CLI 就绪" : "未检测到 CLI"} · 活跃任务 ${sum.active_tasks}`
      : "未连接 MCP 或本地控制台服务";
    document.getElementById("subStatusText").textContent = connectionSummary;
    const policySummary = renderStrategy(snap, updateControls);
    document.getElementById("policySummaryLine").textContent = connected ? policySummary : "";
    document.getElementById("policyDivider").hidden = !connected;
    document.getElementById("liveIdleInfo").title = connected ? `${connectionSummary} · ${policySummary}` : connectionSummary;
    renderLiveStatus(live);
    renderSystemStatus(snap, live, connected);

    // The recurring updates leave editable fields and their option lists intact.
    if (updateControls || needInitialPanels) {
      renderLedger(snap);
      renderSlots(snap.slots || []);
      dashboardControlsReady = true;
    } else {
      if (syncLedger) renderLedger(snap);
      syncOAuthCards(snap.slots || []);
    }
    renderKpis(sum);
    renderMonitor(snap);
    scheduleDashboardPoll();

    if (!silent && operation?.error) {
      showToast("⚠️ " + operation.error);
    } else if (!silent && operation?.message) {
      showToast(operation.message);
    }
  }

  // ---------------- Tab & Sub-tab Switching ----------------
  function switchMainTab(tabId) {
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === tabId));
  }

  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => switchMainTab(btn.dataset.tab));
  });

  document.getElementById("jumpToPolicyBtn").addEventListener("click", () => switchMainTab("tab-strategy"));

  function switchSubTab(subId) {
    document.querySelectorAll(".seg-btn").forEach(b => b.classList.toggle("active", b.dataset.subtab === subId));
    document.querySelectorAll(".sub-pane").forEach(p => p.classList.toggle("active", p.id === subId));
  }

  document.querySelectorAll(".seg-btn").forEach(btn => {
    btn.addEventListener("click", () => switchSubTab(btn.dataset.subtab));
  });

  // ---------------- Header Actions ----------------
  document.getElementById("quickToggleEngineBtn").addEventListener("click", async () => {
    const cur = latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.codex_enabled !== false : true;
    const next = !cur;
    const snap = await callServerTool("app_update_settings", { settings: { codex_enabled: next } });
    renderDashboard(snap, { syncControls: true });
    showToast(next ? "已开启外部 Codex / API 蜂群引擎" : "已切换为纯 Antigravity 原生蜂群模式");
  });

  document.getElementById("refreshAllBtn").addEventListener("click", async () => {
    showToast("正在刷新全部槽位状态与模型列表...");
    const snap = await callServerTool("app_refresh_all", {});
    renderDashboard(snap, { syncControls: true });
    showToast("全部槽位状态已刷新");
  });

  // ---------------- Unified Send-to-Gemini Helper ----------------
  async function sendToGemini(promptText, okToast) {
    if (transportMode === "mcp_app") {
      try {
        await sendPostMessageRpc("ui/message", {
          role: "user",
          content: [{ type: "text", text: promptText }]
        }, 2000);
        showToast(okToast || "✓ 指令已发送至左侧 Gemini 会话");
        return;
      } catch (_) {}
    }
    const ok = await copyText(promptText);
    showToast(ok ? "指令已复制到剪贴板，可直接粘贴给左侧 Gemini" : promptText);
  }

  document.getElementById("letGeminiDispatchBtn").addEventListener("click", async () => {
    const cfg = latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings : {};
    const codexOn = cfg.codex_enabled !== false;
    const wsHint = cfg.active_workspace_dir ? `项目 \`${cfg.active_workspace_dir}\` 的 ` : "";
    const revIsGemini = cfg.review_slot_id === "antigravity";
    const iqcPart = revIsGemini
      ? "完工后唤醒内置只读 iqc-auditor（Gemini 原生）巡检"
      : "完工后按控制台终审配置执行独立只读 IQC 巡检";
    const promptText = codexOn
      ? `请作为总指挥先读取（若无则扫描代码初始化）${wsHint}docs/STATE.md 项目状态主文档，把接下来的工作按互不重叠的 owned_paths 文件领地拆单，使用 gpt-prompt-architect 规范转译后调用 dispatch_swarm_tasks 派发给 GPT 蜂群并行施工；${iqcPart}，通过后由你更新 docs/STATE.md 并把旧记录折叠进归档区向我汇报。`
      : `当前已关闭外部 Codex 开关（纯原生蜂群模式）。请作为总指挥先读取（若无则扫描代码初始化）${wsHint}docs/STATE.md，按互不重叠的 owned_paths 申请文件领地锁并委派内置 native-worker 子代理并行施工；${iqcPart}，通过后由你更新 docs/STATE.md 向我汇报。`;
    await sendToGemini(promptText, "✓ 已将总指挥调度指令发送至左侧 Gemini 会话");
  });

  initTransport();
