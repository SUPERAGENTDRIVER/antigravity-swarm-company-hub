  function renderLedger(snap) {
    const cfg = snap.settings || {};
    const ps = snap.project_state || {};
    const boundWs = cfg.active_workspace_dir || ps.workspace_dir || "";
    const stateWsInp = document.getElementById("stateWorkspaceInput");
    const directWsInp = document.getElementById("directWorkspaceInput");
    if (boundWs && document.activeElement !== stateWsInp) stateWsInp.value = boundWs;
    if (boundWs && !directWsInp.value.trim()) directWsInp.value = boundWs;

    const stBadge = document.getElementById("stateStatusBadge");
    const stMeta = document.getElementById("stateMetaStats");
    const stPrev = document.getElementById("statePreviewBox");
    if (ps.status === "ready") {
      stBadge.className = "pill pill-green";
      stBadge.textContent = "账本已就绪";
      stMeta.textContent = `活跃区 ${ps.active_chars} 字 (约 ${ps.est_active_tokens} Token) · 归档省流 ${ps.archive_chars} 字 · 更新于 ${ps.updated_at || "刚刚"}`;
      stPrev.textContent = ps.content || ps.preview || "";
    } else if (ps.status === "template") {
      stBadge.className = "pill pill-amber";
      stBadge.textContent = "仅空白模板";
      stMeta.textContent = "检测到未填充的空白模板，请点击下方『扫描代码库生成 / 完善 STATE.md』";
      stPrev.textContent = ps.content || ps.preview || "";
    } else if (ps.status === "missing") {
      stBadge.className = "pill pill-amber";
      stBadge.textContent = "未建立账本";
      stMeta.textContent = `目录内尚无 ${ps.state_doc_path || "docs/STATE.md"}，开工护栏将先拦截并引导建档`;
      stPrev.textContent = "（尚无内容，点击『扫描代码库生成 / 完善 STATE.md』一键建档）";
    } else if (ps.status === "invalid_workspace") {
      stBadge.className = "pill pill-red";
      stBadge.textContent = "目录不存在";
      stMeta.textContent = ps.error || "请检查输入的项目路径";
      stPrev.textContent = "";
    } else {
      stBadge.className = "pill";
      stBadge.textContent = "未设置目录";
      stMeta.textContent = "绑定项目根目录后可一键扫描代码建档、预览账本与仅凭账本续接";
      stPrev.textContent = "";
    }
  }

  function renderMonitor(snap) {
    // Render Locks Table
    const locksBody = document.getElementById("locksTableBody");
    const locks = snap.locks || [];
    if (!locks.length) {
      locksBody.innerHTML = '<tr><td colspan="7" style="color:var(--text-dim);text-align:center;">当前无活跃文件领地锁</td></tr>';
    } else {
      locksBody.innerHTML = locks.map(l => `
        <tr>
          <td><span class="code-chip">${esc(l.task_id)}</span></td>
          <td><span class="pill ${l.engine === 'codex' ? 'pill-green' : 'pill-blue'}">${esc(l.engine)}</span></td>
          <td>${esc(l.worker_name)}</td>
          <td>${(l.owned_paths || []).map(p => `<span class="code-chip">${esc(p)}</span>`).join("")}</td>
          <td><span class="code-chip">${esc(l.state_doc_path)}</span></td>
          <td>${esc(String(l.held_seconds || 0))}s</td>
          <td><button class="btn-sm" data-lock-release="${esc(l.task_id)}">释放锁</button></td>
        </tr>
      `).join("");
    }

    // Render Tasks Feed
    const feedEl = document.getElementById("tasksFeedContainer");
    const tasks = snap.tasks || [];
    if (!tasks.length) {
      feedEl.innerHTML = '<div style="color:var(--text-dim);text-align:center;padding:14px 0;">暂无蜂群任务记录</div>';
    } else {
      feedEl.innerHTML = tasks.map(t => {
        let badgeCls = "";
        if (t.status === "running") badgeCls = "pill-amber";
        else if (t.status === "completed") badgeCls = "pill-green";
        else if (t.status === "native_delegated") badgeCls = "pill-blue";
        else if (t.status === "failed" || t.status === "boundary_violation") badgeCls = "pill-red";

        const violHtml = (t.boundary_violations && t.boundary_violations.length)
          ? `<div style="margin-top:6px;color:var(--red-text);font-weight:600;">越界修改告警：${t.boundary_violations.map(esc).join(", ")}</div>`
          : "";
        const changedHtml = (t.changed_files && t.changed_files.length)
          ? `<div style="margin-top:5px;">改动文件：${t.changed_files.map(f => `<span class="code-chip">${esc(f)}</span>`).join("")}</div>`
          : "";

        return `
          <div class="task-box" id="queue-${esc(t.task_id)}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
                <strong>${esc(t.title)}</strong>
                <span class="pill ${badgeCls}">${esc(t.status)}</span>
                <span class="code-chip">${esc(t.mode)}</span>
                <span class="card-meta">槽位 ${esc(t.slot_label || t.slot_id)} · 模型 ${esc(t.model)} · 思考 ${esc(t.reasoning_effort)}</span>
              </div>
              <div style="display:flex;align-items:center;gap:8px;">
                <span class="card-meta">Token: ${fmtTokens((t.in_tokens || 0) + (t.out_tokens || 0))}</span>
                <span class="elapsed">${formatElapsed(t)}</span>
                ${t.status === "running" ? `<button class="btn-danger btn-sm" data-task-cancel="${esc(t.task_id)}">终止</button>` : ""}
              </div>
            </div>
            ${t.status === "running" ? `<div class="log-tail truncate" title="${esc(workerLog(t))}">${esc(workerLog(t))}</div>` : ""}
            ${changedHtml}
            ${violHtml}
            ${t.error ? `<div style="margin-top:6px;color:var(--red-text);white-space:pre-wrap;font-size:11.5px;">${esc(t.error)}</div>` : ""}
            ${t.summary ? `<div style="margin-top:6px;color:var(--text-sec);white-space:pre-wrap;font-size:12px;">${esc(t.summary.slice(0, 600))}</div>` : ""}
          </div>
        `;
      }).join("");
    }
  }

  // ---------------- Tab 3: Project STATE.md Ledger Actions ----------------
  document.getElementById("inspectStateBtn").addEventListener("click", async () => {
    const ws = document.getElementById("stateWorkspaceInput").value.trim();
    if (!ws) {
      showToast("请先输入项目根目录路径");
      return;
    }
    const snap = await callServerTool("app_manage_state_doc", { action: "inspect", workspace_dir: ws });
    document.getElementById("directWorkspaceInput").value = ws;
    renderDashboard(snap, { syncLedger: true });
    if (snap && snap.project_state && snap.project_state.ok !== false) {
      showToast("✓ 已绑定项目目录并同步账本状态：" + (snap.project_state.status_label || ""));
    }
  });

  document.getElementById("scanAndInitStateBtn").addEventListener("click", async () => {
    const ws = document.getElementById("stateWorkspaceInput").value.trim() ||
      (latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.active_workspace_dir : "");
    if (!ws) {
      showToast("请先在上方输入框填写目标项目目录路径");
      return;
    }
    const btn = document.getElementById("scanAndInitStateBtn");
    btn.disabled = true;
    btn.textContent = "扫描中...";
    try {
      const snap = await callServerTool("app_manage_state_doc", { action: "scan_init", workspace_dir: ws });
      document.getElementById("directWorkspaceInput").value = ws;
      renderDashboard(snap, { syncLedger: true });
      if (snap && snap.operation && snap.operation.ok) {
        const promptText =
          `请作为项目总指挥，先完整通读项目目录 \`${ws}\` 的核心源码与刚生成的 \`docs/STATE.md\` 骨架，` +
          `把项目的真实业务目标、核心架构、已锁死的跨模块接口契约（路由/数据结构/错误码）以及当前进度补全并保存到 \`docs/STATE.md\`（旧记录统一放进 <!-- ARCHIVE_START --> 归档区）。` +
          `完成建档后先向我汇报文档摘要，等待我确认后再开工。`;
        await sendToGemini(promptText, "✓ 已扫描生成账本骨架，并通知左侧 Gemini 通读代码补全契约");
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "扫描代码库生成 / 完善 STATE.md";
    }
  });

  document.getElementById("resumeByStateBtn").addEventListener("click", async () => {
    const ws = document.getElementById("stateWorkspaceInput").value.trim() ||
      (latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.active_workspace_dir : "");
    const targetDesc = ws ? `项目 \`${ws}\` 中的 \`docs/STATE.md\`` : "当前项目中的 `docs/STATE.md`";
    const promptText =
      `【仅凭账本无缝续接】请直接读取 ${targetDesc} 的活跃区（不要回翻冗长历史对话废话），` +
      `用 3 句话确认当前项目进度与锁死契约，然后告诉我下一步计划，等我拍板或直接按三档路由推进下一个里程碑。`;
    await sendToGemini(promptText, "✓ 已发送『仅凭账本续接』指令至左侧 Gemini");
  });

  document.getElementById("toggleStatePreviewBtn").addEventListener("click", () => {
    const box = document.getElementById("statePreviewBox");
    const btn = document.getElementById("toggleStatePreviewBtn");
    const isOpen = box.style.display === "block";
    box.style.display = isOpen ? "none" : "block";
    btn.textContent = isOpen ? "展开预览" : "收起预览";
  });

  // ---------------- Monitor & Direct Task Actions ----------------
  document.getElementById("locksTableBody").addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-lock-release]");
    if (!btn) return;
    const snap = await callServerTool("app_manage_task_or_lock", { action: "release_lock", target_id: btn.dataset.lockRelease });
    renderDashboard(snap);
    showToast("已释放指定文件领地锁");
  });

  document.getElementById("clearAllLocksBtn").addEventListener("click", async () => {
    const snap = await callServerTool("app_manage_task_or_lock", { action: "clear_locks", target_id: "" });
    renderDashboard(snap);
    showToast("已清空所有残留领地锁");
  });

  async function handleTaskCancel(ev) {
    const btn = ev.target.closest("button[data-task-cancel]");
    if (!btn) return;
    btn.disabled = true;
    try {
      const snap = await callServerTool("app_manage_task_or_lock", { action: "cancel_task", target_id: btn.dataset.taskCancel });
      renderDashboard(snap);
      if (snap?.operation?.ok) showToast("已终止该任务并释放锁");
    } catch (error) {
      showToast("终止任务失败：" + error.message);
    } finally {
      btn.disabled = false;
    }
  }

  document.getElementById("tasksFeedContainer").addEventListener("click", handleTaskCancel);
  const liveWorkers = document.getElementById("liveWorkers");
  liveWorkers.addEventListener("click", handleTaskCancel);
  liveWorkers.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-live-monitor]");
    if (!btn) return;
    switchMainTab("tab-monitor");
    const queue = document.getElementById("taskQueueCard");
    queue.focus({ preventScroll: true });
    const task = document.getElementById(`queue-${btn.closest(".worker-row").dataset.taskId}`);
    (task || queue).scrollIntoView({ block: "nearest" });
  });

