  // ---------------- UI Rendering ----------------
  let lastLedgerSyncKey = "";

  function renderDashboard(snap, { syncControls = false, syncLedger = false, silent = false } = {}) {
    if (typeof consumeFolderPickFromSnapshot === "function") consumeFolderPickFromSnapshot(snap);
    if (!snap || !snap.summary) return;
    const operation = snap.operation;
    if (snap.live_status?.server_time < latestSnapshot?.live_status?.server_time) {
      if (!syncControls && !syncLedger) return;
      snap = latestSnapshot;
    }
    latestSnapshot = hydrateSnapshotStateDoc(snap);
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
    const boundWs = cfg.active_workspace_dir || (snap.project_state && snap.project_state.workspace_dir) || "";
    const ledgerSyncKey = [
      boundWs,
      JSON.stringify(snap.ide_workspaces || []),
      JSON.stringify(snap.newly_opened_workspaces || []),
      JSON.stringify(cfg.recent_workspaces || []),
      snap.project_state?.status,
      snap.project_state?.updated_at,
      snap.project_state?.mtime_ns
    ].join("\0");
    const wsKeyChanged = ledgerSyncKey !== lastLedgerSyncKey;
    lastLedgerSyncKey = ledgerSyncKey;
    const projName = (snap.project_state && snap.project_state.project_name) || (boundWs ? boundWs.split(/[\\/]/).filter(Boolean).pop() : "");
    document.getElementById("letGeminiDispatchBtn").title = projName
      ? `目标项目：${projName} · 让 Gemini 调度${codexOn ? " GPT " : "原生"}蜂群`
      : `选择项目文件夹后，让 Gemini 调度${codexOn ? " GPT " : "原生"}蜂群`;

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

    if (syncLedger) renderLedger(snap, { forceInputSync: true });
    else if (updateControls || needInitialPanels || wsKeyChanged) renderLedger(snap);

    if (updateControls || needInitialPanels) {
      renderSlots(snap.slots || []);
      dashboardControlsReady = true;
    } else {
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
    const btn = document.getElementById("letGeminiDispatchBtn");
    if (btn.disabled) return;
    btn.disabled = true;
    try {
      const ready = await ensureWorkspaceForAction();
      if (!ready) return;
      const { ws, cfg } = ready;
      const codexOn = cfg.codex_enabled !== false;
      const revIsGemini = cfg.review_slot_id === "antigravity";
      const iqcPart = revIsGemini
        ? "完工后唤醒内置只读 iqc-auditor（Gemini 原生）巡检"
        : "完工后调用 `codex_review_changes` 执行独立只读 IQC 巡检";
      const dispatch = codexOn
        ? "经 `gpt-prompt-architect` 转译后调用 `dispatch_swarm_tasks`，派发给 GPT 蜂群并行施工"
        : "调用 `manage_territory_lock` 申请领地，委派内置 `native-worker` 并行施工，完工后校验并释放领地";
      const promptText = `请作为总指挥对接目标项目 \`${ws}\`，先读取 \`${ws}/docs/STATE.md\`。若账本缺失或仅为空白模板，请先扫描核心源码并补全账本。` +
        `按互不重叠的 \`owned_paths\` 拆单，${dispatch}。${iqcPart}，通过后更新该账本、归档旧记录并向我汇报。`;
      await sendToGemini(promptText, "✓ 已将目标项目调度指令发送至左侧 Gemini 会话");
    } finally {
      btn.disabled = false;
    }
  });

  initTransport();
