  const workspaceInputIds = ["globalWorkspaceInput", "stateWorkspaceInput", "directWorkspaceInput"];
  let lastRenderedWorkspacePath;
  let folderPicking = false;

  function samePath(a, b) {
    if (!a || !b) return a === b;
    const windowsPath = /^[\\/]*[a-z]:|\\/i;
    const normalize = p => p.replace(/\\/g, "/").replace(/^\/+|\/+$/g, "");
    const left = normalize(a);
    const right = normalize(b);
    return windowsPath.test(a) || windowsPath.test(b)
      ? left.toLowerCase() === right.toLowerCase()
      : left === right;
  }

  function shortDirLabel(p) {
    const name = p.split(/[\\/]/).filter(Boolean).pop() || p;
    return `${name} · ${p}`;
  }

  function syncWorkspaceInputs(path, source) {
    for (const id of workspaceInputIds) {
      const el = document.getElementById(id);
      if (el && el !== source && el.value !== path) el.value = path;
    }
  }

  function getActiveWorkspacePath() {
    const globalInp = document.getElementById("globalWorkspaceInput");
    if (globalInp) return globalInp.value.trim();
    const stateInp = document.getElementById("stateWorkspaceInput");
    if (stateInp) return stateInp.value.trim();
    return latestSnapshot?.settings?.active_workspace_dir || "";
  }

  function renderWorkspaceChoices(snap, boundWs) {
    const select = document.getElementById("recentWorkspaceSelect");
    if (!select || document.activeElement === select) return;

    const uniquePaths = paths => {
      const unique = [];
      for (const path of paths || []) {
        if (path && !unique.some(other => samePath(path, other))) unique.push(path);
      }
      return unique;
    };
    const openPaths = uniquePaths(snap.ide_workspaces);
    const recentPaths = uniquePaths(snap.settings?.recent_workspaces).filter(path =>
      !openPaths.some(open => samePath(open, path))
    );
    const group = (label, paths) => {
      if (!paths.length) return "";
      const options = paths.map(path => {
        const prefix = samePath(path, boundWs) ? "✓ " : "";
        return `<option value="${esc(path)}">${prefix}${esc(shortDirLabel(path))}</option>`;
      }).join("");
      return `<optgroup label="${label}">${options}</optgroup>`;
    };
    const placeholder = openPaths.length || recentPaths.length ? "切换工作区 / 最近项目..." : "暂无打开或最近项目";
    select.innerHTML = `<option value="">${placeholder}</option>` +
      group("当前打开的工作区", openPaths) + group("最近管理过的项目", recentPaths);
  }

  function renderLedger(snap, { forceInputSync = false } = {}) {
    const cfg = snap.settings || {};
    const ps = snap.project_state || {};
    const boundWs = cfg.active_workspace_dir ?? ps.workspace_dir ?? "";
    if (forceInputSync || boundWs !== lastRenderedWorkspacePath) {
      const hasDraft = lastRenderedWorkspacePath === undefined &&
        workspaceInputIds.some(id => document.getElementById(id)?.value);
      if (forceInputSync || !hasDraft) syncWorkspaceInputs(boundWs);
      lastRenderedWorkspacePath = boundWs;
    }
    renderWorkspaceChoices(snap, boundWs);

    const clearBtn = document.getElementById("clearWorkspaceBtn");
    if (clearBtn) clearBtn.disabled = !boundWs;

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
      stBadge.textContent = "未选择项目";
      stMeta.textContent = "绑定项目根目录后可一键扫描代码建档、预览账本与仅凭账本续接";
      stPrev.textContent = "";
    }
    const globalBadge = document.getElementById("globalWorkspaceBadge");
    if (globalBadge) {
      globalBadge.className = stBadge.className;
      globalBadge.textContent = stBadge.textContent;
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

  // ---------------- Workspace Binding & Project STATE.md Ledger Actions ----------------
  async function bindWorkspacePath(ws, { quiet = false } = {}) {
    if (!ws) {
      if (!quiet) showToast("请先输入项目根目录路径");
      return null;
    }
    let snap;
    let error;
    try {
      snap = await callServerTool("app_manage_state_doc", { action: "inspect", workspace_dir: ws });
      if (snap?.operation?.ok) {
        renderDashboard(snap, { syncLedger: true, silent: quiet });
        if (!quiet) showToast("✓ 已绑定项目目录并同步账本状态：" + (snap.operation.status_label || ""));
        return snap;
      }
      error = snap?.operation?.error || "项目目录绑定失败，请检查目标项目路径";
    } catch (err) {
      error = err.message;
    }
    if (!quiet) showToast("⚠️ " + error);
    // The dispatch caller checks project_state for the outcome of this binding attempt.
    return { ...snap, project_state: { ...snap?.operation, ok: false, error } };
  }

  async function pickWorkspaceFolder() {
    if (folderPicking) return "";
    folderPicking = true;
    const buttons = ["pickWorkspaceBtn", "tabPickWorkspaceBtn"]
      .map(id => document.getElementById(id))
      .filter(Boolean)
      .map(btn => ({ btn, content: btn.innerHTML }));
    for (const { btn } of buttons) {
      btn.disabled = true;
      btn.textContent = "选择中...";
    }
    try {
      const snap = await callServerTool("app_manage_state_doc", {
        action: "pick_folder",
        workspace_dir: getActiveWorkspacePath()
      }, 180000);
      const op = snap?.operation;
      const selected = op?.ok && op.selected;
      renderDashboard(snap, { syncLedger: Boolean(selected) });
      return selected ? (snap.settings?.active_workspace_dir || op.workspace_dir) : "";
    } catch (err) {
      showToast("⚠️ 选择文件夹失败：" + err.message);
      return "";
    } finally {
      folderPicking = false;
      for (const { btn, content } of buttons) {
        btn.disabled = false;
        btn.innerHTML = content;
      }
    }
  }

  async function clearWorkspaceBinding() {
    try {
      const snap = await callServerTool("app_manage_state_doc", { action: "clear" });
      renderDashboard(snap, { syncLedger: Boolean(snap?.operation?.ok) });
    } catch (err) {
      showToast("⚠️ 解绑项目失败：" + err.message);
    }
  }

  for (const id of ["pickWorkspaceBtn", "tabPickWorkspaceBtn"]) {
    document.getElementById(id)?.addEventListener("click", pickWorkspaceFolder);
  }
  for (const id of ["bindWorkspaceBtn", "inspectStateBtn"]) {
    document.getElementById(id)?.addEventListener("click", () => bindWorkspacePath(getActiveWorkspacePath()));
  }
  document.getElementById("clearWorkspaceBtn")?.addEventListener("click", clearWorkspaceBinding);
  document.getElementById("jumpToLedgerBtn")?.addEventListener("click", () => {
    switchMainTab("tab-monitor");
    const box = document.getElementById("statePreviewBox");
    box.style.display = "block";
    document.getElementById("toggleStatePreviewBtn").textContent = "收起预览";
    box.scrollIntoView({ block: "nearest" });
  });

  const recentWorkspaceSelect = document.getElementById("recentWorkspaceSelect");
  recentWorkspaceSelect?.addEventListener("change", () => {
    const ws = recentWorkspaceSelect.value;
    if (ws) {
      recentWorkspaceSelect.value = "";
      recentWorkspaceSelect.blur();
      return bindWorkspacePath(ws);
    }
  });
  recentWorkspaceSelect?.addEventListener("blur", () => {
    if (latestSnapshot) renderWorkspaceChoices(latestSnapshot, lastRenderedWorkspacePath);
  });

  for (const id of workspaceInputIds) {
    const el = document.getElementById(id);
    if (!el) continue;
    el.addEventListener("input", () => syncWorkspaceInputs(el.value, el));
    if (id !== "directWorkspaceInput") {
      el.addEventListener("keydown", event => {
        if (event.key !== "Enter" || event.isComposing) return;
        event.preventDefault();
        return bindWorkspacePath(getActiveWorkspacePath());
      });
    }
  }

  document.getElementById("scanAndInitStateBtn").addEventListener("click", async () => {
    const btn = document.getElementById("scanAndInitStateBtn");
    btn.disabled = true;
    try {
      const ws = getActiveWorkspacePath() || await pickWorkspaceFolder();
      if (!ws) return;
      btn.textContent = "扫描中...";
      const snap = await callServerTool("app_manage_state_doc", { action: "scan_init", workspace_dir: ws });
      renderDashboard(snap, { syncLedger: Boolean(snap?.operation?.ok) });
      if (snap && snap.operation && snap.operation.ok) {
        const promptText =
          `请作为项目总指挥，先完整通读项目目录 \`${ws}\` 的核心源码与刚生成的 \`docs/STATE.md\` 骨架，` +
          `把项目的真实业务目标、核心架构、已锁死的跨模块接口契约（路由/数据结构/错误码）以及当前进度补全并保存到 \`docs/STATE.md\`（旧记录统一放进 <!-- ARCHIVE_START --> 归档区）。` +
          `完成建档后先向我汇报文档摘要，等待我确认后再开工。`;
        await sendToGemini(promptText, "✓ 已扫描生成账本骨架，并通知左侧 Gemini 通读代码补全契约");
      }
    } catch (err) {
      showToast("⚠️ 扫描项目失败：" + err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "扫描代码库生成 / 完善 STATE.md";
    }
  });

  document.getElementById("resumeByStateBtn").addEventListener("click", async () => {
    const ws = getActiveWorkspacePath();
    const readInstruction = ws
      ? `请直接读取项目 \`${ws}\` 中的 \`docs/STATE.md\` 活跃区。`
      : "请先等待我提供目标项目的文件夹路径。收到后调用 `sync_project_workspace` 同步控制台，并读取该项目的 `docs/STATE.md` 活跃区。";
    const promptText =
      `【仅凭账本无缝续接】${readInstruction}` +
      `请仅凭账本活跃区，用 3 句话确认当前项目进度与锁死契约，然后告诉我下一步计划，等我拍板或直接按三档路由推进下一个里程碑。`;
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

