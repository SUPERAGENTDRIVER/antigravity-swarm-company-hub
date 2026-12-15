  // ---------------- UI Rendering ----------------
  function markBootReady() {
    if (document.documentElement.dataset.boot !== "ready") {
      document.documentElement.dataset.boot = "ready";
    }
  }
  setTimeout(markBootReady, 900);

  let lastLedgerSyncKey = "";
  const orbitCtrl = typeof createOrbitController === "function" ? createOrbitController({
    canvas: document.getElementById("orbitCanvas"),
    detailEl: document.getElementById("orbitDetailCard"),
    pauseBtn: document.getElementById("orbitPauseBtn"),
    resetBtn: document.getElementById("orbitResetBtn"),
    onSelectTask: tid => typeof focusTaskCard === "function" && focusTaskCard(tid),
    onOpenTranscript: tid => taskDrawer.open(tid)
  }) : null;

  const themeToggleBtn = document.getElementById("themeToggleBtn");
  let manualTheme;
  try { manualTheme = localStorage.getItem("swarm_theme"); } catch (_) {}
  if (!["light", "dark"].includes(manualTheme)) manualTheme = null;

  function applyTheme(theme, persist = false) {
    theme = theme === "light" ? "light" : "dark";
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]').content = theme === "light" ? "#F7F8FA" : "#111216";
    themeToggleBtn.title = theme === "light" ? "切换至哑光石墨主题" : "切换至清透白昼主题";
    themeToggleBtn.setAttribute("aria-label", themeToggleBtn.title);
    window.SwarmParticlesFX?.syncTheme(theme);
    if (persist) {
      manualTheme = theme;
      try { localStorage.setItem("swarm_theme", theme); } catch (_) {}
    }
    orbitCtrl?.update(latestSnapshot?.tribody?.orbit, theme);
  }

  function toggleTheme() {
    applyTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light", true);
  }
  applyTheme(manualTheme || document.documentElement.dataset.theme);
  themeToggleBtn.addEventListener("click", toggleTheme);

  const particlesToggleBtn = document.getElementById("particlesToggleBtn");
  function syncParticlesToggle() {
    const enabled = window.SwarmParticlesFX?.isEnabled() ?? false;
    particlesToggleBtn.classList.toggle("btn-particle-active", enabled);
    particlesToggleBtn.setAttribute("aria-pressed", String(enabled));
    document.getElementById("particlesToggleText").textContent = enabled ? "粒子" : "粒子关";
  }

  function toggleParticles() {
    const next = !window.SwarmParticlesFX?.isEnabled();
    window.SwarmParticlesFX?.setEnabled(next);
    syncParticlesToggle();
    if (next) {
      const rect = particlesToggleBtn.getBoundingClientRect();
      const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
      window.SwarmParticlesFX?.burst(cx, cy, { preset: "spark", count: 22 });
    }
  }
  syncParticlesToggle();
  particlesToggleBtn.addEventListener("click", toggleParticles);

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
      renderSlots(snap.slots || [], snap.agy_status);
      dashboardControlsReady = true;
    } else {
      syncOAuthCards(snap.slots || []);
    }
    renderKpis(sum);
    renderMonitor(snap);
    if (taskDrawer.isOpen()) taskDrawer.syncDashboard();
    if (typeof renderTribodyQuotaStrip === "function") renderTribodyQuotaStrip(snap);
    if (typeof renderAdvisorGatePanel === "function") renderAdvisorGatePanel(snap);
    if (typeof renderDecisions === "function") renderDecisions(snap);
    if (orbitCtrl && snap.tribody?.orbit) orbitCtrl.update(snap.tribody.orbit, document.documentElement.dataset.theme || "light");
    scheduleDashboardPoll();

    if (!silent && operation?.error) {
      showToast("⚠️ " + operation.error);
    } else if (!silent && operation?.message) {
      showToast(operation.message);
    }
    if (document.body.classList.contains("lan-readonly") && typeof applyReadOnlyLanGuards === "function") {
      applyReadOnlyLanGuards();
    }
    markBootReady();
  }

  // ---------------- Tab & Sub-tab Switching ----------------
  function switchMainTab(tabId) {
    if (tabId !== "tab-plugins" && document.getElementById("tab-plugins").classList.contains("active")) {
      window.onPluginTabDeactivated?.();
    }
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tabId));
    document.querySelectorAll(".tab-pane").forEach(p => p.classList.toggle("active", p.id === tabId));
    if (tabId === "tab-monitor") requestAnimationFrame(() => orbitCtrl?.resize());
    if (tabId === "tab-plugins") window.onPluginTabActivated?.();
    window.SwarmParticlesFX?.refreshMagnets?.();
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
  const triPill = document.getElementById("triPillBtn");
  const triPopover = document.getElementById("triPopover");
  function setTriPopover(open) {
    triPopover.hidden = !open;
    triPill.setAttribute("aria-expanded", String(open));
  }
  triPill.addEventListener("click", () => setTriPopover(triPopover.hidden));
  document.addEventListener("click", event => {
    if (!triPopover.hidden && !triPopover.contains(event.target) && !triPill.contains(event.target) &&
        !cmdDialog.contains(event.target)) setTriPopover(false);
  });

  const orbitCard = document.getElementById("orbitCard");
  function focusOrbit() {
    setTriPopover(false);
    if (document.body.classList.contains("view-widget") && transportMode === "http") {
      window.open("/orbit", "_blank", "noopener");
      return;
    }
    switchMainTab("tab-monitor");
    orbitCard.scrollIntoView({ block: "start" });
  }
  document.getElementById("triPopoverOrbitBtn").addEventListener("click", focusOrbit);
  document.getElementById("orbitFullscreenBtn").addEventListener("click", async () => {
    if (transportMode === "http" && !document.body.classList.contains("view-orbit")) {
      window.open("/orbit", "_blank", "noopener");
      return;
    }
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await orbitCard.requestFullscreen();
    } catch (_) {
      focusOrbit();
      showToast("当前宿主未开放全屏，可在独立浏览器打开预览服务的 /orbit 页面");
    }
  });

  document.getElementById("triPopoverRefreshBtn").addEventListener("click", () => document.getElementById("refreshAllBtn").click());
  document.getElementById("refreshAgyBtn").addEventListener("click", async () => {
    try {
      const snap = await callServerTool("app_manage_tribody", { action: "refresh_agy" });
      if (!snap || snap === latestSnapshot) return;
      renderDashboard(snap, { syncControls: true });
    } catch (error) {
      showToast("⚠️ 刷新 Agy 额度失败：" + error.message);
    }
  });

  document.getElementById("refreshAllBtn").addEventListener("click", async () => {
    showToast("正在刷新全部槽位状态与模型列表...");
    try {
      const readOnly = window.__lanInfo?.client_read_only;
      const snap = await callServerTool(readOnly ? "app_get_dashboard" : "app_refresh_all", {});
      if (!snap || snap === latestSnapshot) return;
      renderDashboard(snap, { syncControls: true });
      if (!snap.operation?.error) showToast(readOnly ? "已更新只读面板" : "全部槽位状态已刷新");
    } catch (error) {
      showToast("⚠️ 刷新失败：" + error.message);
    }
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

  const lanDialog = document.getElementById("lanDialog");
  const lanInfoBody = document.getElementById("lanInfoBody");
  function renderLanInfo() {
    const info = window.__lanInfo;
    lanInfoBody.replaceChildren();
    const status = document.createElement("p");
    if (info) status.textContent = info.client_read_only ? "当前设备为局域网只读模式" : "当前设备可执行写操作";
    else if (transportMode !== "http") status.textContent = "在独立浏览器打开 HTTP 预览后可查看副屏地址。";
    else status.textContent = info === null ? "无法读取局域网地址" : "正在读取局域网地址…";
    lanInfoBody.append(status);

    function addAddress(label, address) {
      let url;
      try { url = new URL(address); } catch (_) { return; }
      if (!["http:", "https:"].includes(url.protocol)) return;
      const heading = document.createElement("strong");
      heading.textContent = label;
      lanInfoBody.append(heading);
      for (const [title, path] of [["控制台", "/"], ["独立星盘", "/orbit"], ["监工小窗", "/widget"]]) {
        const row = document.createElement("p");
        const link = document.createElement("a");
        link.href = new URL(path, url).href;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = title + " · " + link.href;
        const copy = document.createElement("button");
        copy.type = "button";
        copy.className = "btn-sm";
        copy.textContent = "复制";
        copy.addEventListener("click", async () => {
          copy.textContent = (await copyText(link.href)) ? "已复制" : "请手动复制链接";
        });
        row.append(link, " ", copy);
        lanInfoBody.append(row);
      }
    }
    if (info?.local_url) addAddress("本机地址", info.local_url);
    for (const url of info?.lan_urls || []) addAddress("局域网地址", url);
    const hint = document.createElement("p");
    hint.textContent = "启用局域网只读副屏：python install.py --preview --lan --read-only-lan";
    lanInfoBody.append(hint);
  }

  function openLanDialog() {
    renderLanInfo();
    lanDialog.showModal();
  }
  document.getElementById("lanHintBtn").addEventListener("click", openLanDialog);

  const cmdDialog = document.getElementById("cmdPaletteDialog");
  const cmdInput = document.getElementById("cmdSearchInput");
  const cmdList = document.getElementById("cmdList");
  const commands = [
    ["账号与接入", () => switchMainTab("tab-pool"), false, ".view-orbit, .view-widget"],
    ["调度策略", () => switchMainTab("tab-strategy"), false, ".view-orbit, .view-widget"],
    ["账本与监控", () => switchMainTab("tab-monitor")],
    ["插件与技能", () => switchMainTab("tab-plugins"), false, ".view-orbit, .view-widget"],
    ["刷新全部", () => document.getElementById("refreshAllBtn").click()],
    ["刷新 Agy 额度", () => document.getElementById("refreshAgyBtn").click(), true, ".view-widget"],
    ["开关三体速览浮层", () => setTriPopover(triPopover.hidden), false, ".view-orbit"],
    ["切换深色 / 浅色主题", toggleTheme],
    ["开关粒子特效", toggleParticles],
    ["定位 3D 星盘", focusOrbit],
    ["新建待拍板", () => document.getElementById("newDecisionBtn").click(), true, ".view-orbit, .view-widget"],
    ["打开副屏 / LAN 信息", openLanDialog]
  ];
  let selectedCommand = 0;
  function highlightCommand(index) {
    const buttons = cmdList.querySelectorAll("button");
    if (!buttons.length) return;
    selectedCommand = (index + buttons.length) % buttons.length;
    buttons.forEach((button, i) => button.classList.toggle("active", i === selectedCommand));
    const active = buttons[selectedCommand];
    cmdInput.setAttribute("aria-activedescendant", active.id);
    active.scrollIntoView({ block: "nearest" });
  }

  function filterCommands() {
    cmdList.replaceChildren();
    cmdInput.removeAttribute("aria-activedescendant");
    const query = cmdInput.value.trim().toLowerCase();
    for (const [label, run, writes, hiddenViews] of commands) {
      if (hiddenViews && document.body.matches(hiddenViews)) continue;
      if (!label.toLowerCase().includes(query) || (writes && window.__lanInfo?.client_read_only)) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.id = "cmd-option-" + cmdList.childElementCount;
      button.setAttribute("role", "option");
      button.tabIndex = -1;
      button.textContent = label;
      button.addEventListener("click", () => {
        cmdDialog.close();
        run();
      });
      cmdList.append(button);
    }
    if (cmdList.childElementCount) highlightCommand(0);
    else cmdList.textContent = "无匹配指令";
  }

  cmdList.setAttribute("role", "listbox");
  cmdInput.setAttribute("role", "combobox");
  cmdInput.setAttribute("aria-controls", "cmdList");
  cmdInput.setAttribute("aria-expanded", "true");
  function openCommands() {
    if (document.querySelector("dialog[open]") && !cmdDialog.open) return;
    if (!cmdDialog.open) cmdDialog.showModal();
    cmdInput.value = "";
    filterCommands();
    cmdInput.focus();
  }
  document.getElementById("cmdPaletteBtn").addEventListener("click", openCommands);
  cmdInput.addEventListener("input", filterCommands);
  cmdInput.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      highlightCommand(selectedCommand + (event.key === "ArrowUp" ? -1 : 1));
    } else if (event.key === "Enter") {
      event.preventDefault();
      cmdList.children[selectedCommand]?.click();
    }
  });
  document.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      openCommands();
    } else if (event.key === "Escape") {
      if (taskDrawer.isOpen()) {
        event.preventDefault();
        taskDrawer.close();
        return;
      }
      setTriPopover(false);
    } else if (event.key.toLowerCase() === "m" && !event.repeat && !event.ctrlKey && !event.metaKey && !event.altKey &&
        !document.activeElement?.matches(formControls) && !document.activeElement?.isContentEditable &&
        !document.querySelector("dialog[open]")) {
      setTriPopover(triPopover.hidden);
    }
  });

  if (document.body.classList.contains("view-orbit")) switchMainTab("tab-monitor");
  initTransport();
