  const workspaceInputIds = ["globalWorkspaceInput", "stateWorkspaceInput", "directWorkspaceInput"];
  let lastRenderedWorkspacePath;
  let folderPicking = false;
  let lastAutoInitedPath = "";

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

  function renderNewWorkspaceBanner(snap, boundWs) {
    const newly = Array.isArray(snap.newly_opened_workspaces)
      ? snap.newly_opened_workspaces.filter(p => p && !samePath(p, boundWs)) : [];
    const banner = document.getElementById("newWorkspaceBanner");
    banner.hidden = !boundWs || !newly.length;
    banner.dataset.targetWs = banner.hidden ? "" : newly[0];
    if (!banner.hidden) {
      const names = newly.map(p => p.split(/[\\/]/).filter(Boolean).pop() || p);
      document.getElementById("newWorkspaceText").textContent = `IDE 新打开了 ${names.join("、")}，可在下拉框切换`;
    }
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
    renderNewWorkspaceBanner(snap, boundWs);
    if (!samePath(boundWs, lastAutoInitedPath) || ps.status === "ready") lastAutoInitedPath = "";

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
      stMeta.textContent = "账本骨架等待补全项目目标、架构与进度";
      stPrev.textContent = ps.content || ps.preview || "";
    } else if (ps.status === "missing") {
      stBadge.className = "pill pill-amber";
      stBadge.textContent = "未建立账本";
      stMeta.textContent = `目录内尚无 ${ps.state_doc_path || "docs/STATE.md"}`;
      stPrev.textContent = "";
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

  const updatingDecisions = new Set();

  function renderPendingDecision(d, compact = false) {
    const id = esc(d.decision_id);
    const disabled = updatingDecisions.has(d.decision_id) ? " disabled" : "";
    const buttons = d.options.map(option => `
      <button type="button" class="btn-sm${option === d.recommended ? " btn-primary" : ""}"
        data-dec-id="${id}" data-choice="${esc(option)}" data-write-action${disabled}>${esc(option)}</button>`).join("");
    return `<div class="decision-card">
      <strong>${esc(d.question)}</strong>
      ${compact ? "" : `<time class="card-meta">${esc(d.created_at)}</time>`}
      <div class="decision-opts">${buttons}
        <button type="button" class="btn-sm" data-dec-dismiss="${id}" data-write-action${disabled}>忽略</button>
      </div>
    </div>`;
  }

  function renderDecisions(snap) {
    const decisions = Array.isArray(snap?.tribody?.decisions) ? snap.tribody.decisions : [];
    const pending = decisions.filter(d => d.status === "pending");
    const count = document.getElementById("decisionsPendingCount");
    if (count) {
      count.textContent = `${pending.length} 项待定`;
      count.className = pending.length ? "pill pill-amber" : "pill";
    }
    const list = document.getElementById("decisionsList");
    if (list) {
      const resolved = decisions.filter(d => d.status === "resolved").map(d => `
        <div class="decision-card">
          <strong>${esc(d.question)}</strong> <span>✓ 已拍板：${esc(d.chosen)}</span>
          <button type="button" class="btn-sm" data-dec-notify data-question="${esc(d.question)}"
            data-choice="${esc(d.chosen)}" data-write-action>通知 Gemini 按此执行</button>
        </div>`);
      list.innerHTML = [...pending.map(d => renderPendingDecision(d)), ...resolved].join("") ||
        "暂无待拍板事项；遇到关键分叉时可在此记录选项并一键拍板";
    }
    const popover = document.getElementById("triPopoverDecisions");
    if (popover) {
      popover.innerHTML = pending.slice(0, 2).map(d => renderPendingDecision(d, true)).join("") || "无待拍板事项";
    }
  }

  async function saveDecision(args) {
    const snap = await callServerTool("app_manage_tribody", args);
    if (!snap?.operation?.ok) throw new Error(snap?.operation?.error || "更新待拍板事项失败");
    renderDashboard(snap, { silent: true });
  }

  async function handleDecisionClick(event) {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    const { decNotify, question, choice, decId, decDismiss } = button.dataset;
    if (decNotify !== undefined) {
      await sendToGemini(`关于「${question}」，已拍板选择「${choice}」，请按此执行。`);
      return;
    }
    const id = decId || decDismiss;
    if (!id || updatingDecisions.has(id)) return;
    updatingDecisions.add(id);
    try {
      await saveDecision(decDismiss
        ? { action: "dismiss_decision", decision_id: id }
        : { action: "resolve_decision", decision_id: id, chosen: choice });
      showToast(decDismiss ? "已忽略该事项" : `已拍板：${choice}`);
    } catch (error) {
      showToast("⚠️ " + error.message);
    } finally {
      updatingDecisions.delete(id);
      if (latestSnapshot) renderDecisions(latestSnapshot);
    }
  }

  for (const id of ["decisionsList", "triPopoverDecisions"]) {
    document.getElementById(id)?.addEventListener("click", handleDecisionClick);
  }
  const decisionDialog = document.getElementById("decisionDialog");
  document.getElementById("newDecisionBtn")?.addEventListener("click", () => decisionDialog.showModal());
  const decisionSubmit = document.getElementById("decSubmitBtn");
  async function submitDecision(event) {
    event.preventDefault();
    if (decisionSubmit.disabled) return;
    const question = document.getElementById("decQuestionInput").value.trim();
    const options = document.getElementById("decOptionsInput").value.split(/[,，\r\n]/).map(s => s.trim()).filter(Boolean);
    const recommended = document.getElementById("decRecInput").value.trim();
    if (!question || options.length < 1 || options.length > 6) {
      showToast("请填写问题，并输入 1 至 6 个备选项");
      return;
    }
    decisionSubmit.disabled = true;
    try {
      await saveDecision({ action: "create_decision", question, options, recommended });
      decisionDialog.close();
      decisionSubmit.form.reset();
      showToast("已创建待拍板事项");
    } catch (error) {
      showToast("⚠️ " + error.message);
    } finally {
      decisionSubmit.disabled = false;
    }
  }
  decisionSubmit?.addEventListener("click", submitDecision);
  decisionSubmit?.form?.addEventListener("submit", submitDecision);

  function renderTaskStageCharge(t) {
    const stages = ["接单", "施工", "审计", "完工"];
    let active = -1;
    if (t.status === "completed") active = stages.length;
    else if (t.status === "queued") active = 0;
    else if (["failed", "cancelled", "boundary_violation"].includes(t.status)) active = 2;
    else if (["running", "native_delegated"].includes(t.status)) active = t.mode === "review" ? 2 : 1;
    const label = stages[active] || (active === stages.length ? "已完工" : "未知");
    return `<div class="stage-charge" role="img" aria-label="任务阶段：${label}" title="阶段：接单 / 施工 / 审计 / 完工">
      ${stages.map((_, i) => `<span class="${i < active ? "done" : i === active ? "active" : ""}"></span>`).join("")}
    </div>`;
  }

  let highlightedTaskId = null;
  let highlightTimer;
  function focusTaskCard(taskId) {
    if (typeof switchMainTab === "function") switchMainTab("tab-monitor");
    const cards = document.querySelectorAll("#tasksFeedContainer [data-task-id]");
    const card = Array.from(cards).find(el => el.dataset.taskId === taskId);
    clearTimeout(highlightTimer);
    for (const el of cards) {
      if (el.dataset.taskId === highlightedTaskId) el.style.removeProperty("border-color");
    }
    highlightedTaskId = card ? taskId : null;
    (card || document.getElementById("taskQueueCard"))?.scrollIntoView({ behavior: "smooth", block: "center" });
    if (card) {
      card.style.borderColor = "var(--hub)";
      highlightTimer = setTimeout(() => {
        document.querySelector(`#tasksFeedContainer #queue-${CSS.escape(taskId)}`)?.style.removeProperty("border-color");
        highlightedTaskId = null;
      }, 1800);
    }
  }

  function renderMonitor(snap) {
    renderDecisions(snap);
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
    const popover = document.getElementById("triPopoverTasks");
    if (popover) {
      popover.innerHTML = getLiveWorkers(snap).workers.map(worker => {
        const t = { ...worker, status: "running" };
        return `<div><strong>${esc(t.title)}</strong>
          <span class="card-meta">${esc(t.model)} · ${formatElapsed(t)}</span>
          ${renderTaskStageCharge(t)}</div>`;
      }).join("") || "当前无活跃工蜂";
    }
    if (!tasks.length) {
      feedEl.innerHTML = '<div style="color:var(--text-dim);text-align:center;padding:14px 0;">暂无蜂群任务记录</div>';
    } else {
      const expanded = new Set(Array.from(feedEl.querySelectorAll("details[open]"),
        el => el.closest("[data-task-id]").dataset.taskId));
      feedEl.innerHTML = tasks.map(t => {
        let badgeCls = "";
        if (t.status === "running") badgeCls = "pill-amber";
        else if (t.status === "completed") badgeCls = "pill-green";
        else if (t.status === "native_delegated") badgeCls = "pill-blue";
        else if (["failed", "cancelled", "boundary_violation"].includes(t.status)) badgeCls = "pill-red";

        const violHtml = (t.boundary_violations && t.boundary_violations.length)
          ? `<div style="margin-top:6px;color:var(--red-text);font-weight:600;">越界修改告警：${t.boundary_violations.map(esc).join(", ")}</div>`
          : "";
        const changedHtml = (t.changed_files && t.changed_files.length)
          ? `<div style="margin-top:5px;">改动文件：${t.changed_files.map(f => `<span class="code-chip">${esc(f)}</span>`).join("")}</div>`
          : '<div>改动文件：无记录</div>';

        return `
          <div class="task-box" id="queue-${esc(t.task_id)}" data-task-id="${esc(t.task_id)}"${highlightedTaskId === t.task_id ? ' style="border-color:var(--hub)"' : ""}>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;">
                <strong>${esc(t.title)}</strong>
                <span class="pill ${badgeCls}">${esc(t.status)}</span>
                <span class="code-chip">${esc(t.mode)}</span>
                <span class="card-meta">槽位 ${esc(t.slot_label || t.slot_id)} · 模型 ${esc(t.model)} · 思考 ${esc(t.reasoning_effort)}</span>
              </div>
              <div class="card-actions">
                <span class="card-meta">Token: ${fmtTokens((t.in_tokens || 0) + (t.out_tokens || 0))}</span>
                <span class="elapsed">${formatElapsed(t)}</span>
                <button type="button" class="btn-sm" data-task-transcript="${esc(t.task_id)}">看进展</button>
                ${t.status === "running" ? `<button class="btn-danger btn-sm" data-task-cancel="${esc(t.task_id)}">终止</button>` : ""}
              </div>
            </div>
            ${t.status === "running" ? `<div class="log-tail truncate" title="${esc(workerLog(t))}">${esc(workerLog(t))}</div>` : ""}
            ${renderTaskStageCharge(t)}
            ${violHtml}
            ${t.error ? `<div style="margin-top:6px;color:var(--red-text);white-space:pre-wrap;font-size:11.5px;">${esc(t.error)}</div>` : ""}
            <details${expanded.has(t.task_id) ? " open" : ""}>
              <summary>展开详情${t.summary ? ` · ${esc(t.summary.slice(0, 80))}${t.summary.length > 80 ? "…" : ""}` : ""}</summary>
              <div>引擎 <span class="code-chip">${esc(t.engine || "—")}</span> · 会话 ID <span class="code-chip">${esc(t.session_id || "—")}</span></div>
              ${changedHtml}
              ${t.summary ? `<div style="white-space:pre-wrap;">${esc(t.summary)}</div>` : ""}
            </details>
          </div>
        `;
      }).join("");
    }
  }

  // ---------------- Workspace Binding & Project STATE.md Ledger Actions ----------------
  async function autoInitLedgerIfMissing(ws, ps) {
    if (!ws || !["missing", "template"].includes(ps?.status) || samePath(ws, lastAutoInitedPath)) return;
    lastAutoInitedPath = ws;
    try {
      const initSnap = await callServerTool("app_manage_state_doc", { action: "scan_init", workspace_dir: ws });
      renderDashboard(initSnap, { syncLedger: true });
      if (initSnap?.operation?.ok === false) {
        if (samePath(ws, lastAutoInitedPath)) lastAutoInitedPath = "";
        return;
      }
      await sendToGemini(
        `请作为项目总指挥通读目标项目 \`${ws}\` 的核心源码与刚自动生成的 \`docs/STATE.md\` 骨架，补全项目的真实业务目标、核心架构、跨模块接口契约与当前进度并保存到 \`${ws}/docs/STATE.md\`（旧记录归入 <!-- ARCHIVE_START -->），完成后向我汇报账本摘要。`,
        "✓ 检测到项目尚无有效账本，已自动生成骨架并通知 Gemini 通读代码补全"
      );
    } catch (err) {
      if (samePath(ws, lastAutoInitedPath)) lastAutoInitedPath = "";
      showToast("⚠️ 自动建档失败：" + err.message);
    }
  }

  async function bindWorkspacePath(ws, { quiet = false, autoInit = true } = {}) {
    ws = (ws || "").trim();
    if (!ws) {
      if (!quiet) showToast("请先输入项目根目录路径");
      return { ok: false, error: "空路径" };
    }
    try {
      const snap = await callServerTool("app_manage_state_doc", { action: "inspect", workspace_dir: ws });
      const op = snap?.operation;
      if (op?.status === "invalid_workspace" || op?.ok === false) {
        for (const id of ["globalWorkspaceBadge", "stateStatusBadge"]) {
          const badge = document.getElementById(id);
          badge.className = "pill pill-red";
          badge.textContent = "目录不存在";
        }
        document.getElementById("stateMetaStats").textContent = op.error || "项目目录不存在";
        document.getElementById("statePreviewBox").textContent = "";
        if (!quiet) showToast("⚠️ " + (op.error || "目录不存在"));
        return { ok: false, invalid: true, snap };
      }
      if (!op?.ok) throw new Error("项目目录绑定失败，请检查目标项目路径");
      renderDashboard(snap, { syncLedger: true, silent: quiet });
      if (!quiet) showToast("✓ 已绑定项目目录并同步账本状态：" + (op.status_label || ""));
      ws = op.workspace_dir || ws;
      if (autoInit) await autoInitLedgerIfMissing(ws, snap.project_state);
      return { ok: true, ws, snap };
    } catch (err) {
      if (!quiet) showToast("⚠️ " + err.message);
      return { ok: false, error: err.message };
    }
  }

  function consumeFolderPickFromSnapshot(snap) {
    const fp = snap?.folder_pick;
    if (fp && fp.picking === false && fp.done && pendingFolderPickWaiters.length) {
      asyncFolderPicking = false;
      for (const waiter of pendingFolderPickWaiters.splice(0)) {
        waiter.resolve({ snap, result: fp.result || {} });
      }
    }
  }

  async function pickWorkspaceFolder({ autoInit = true } = {}) {
    if (folderPicking) return null;
    folderPicking = true;
    asyncFolderPicking = true;
    const buttons = ["pickWorkspaceBtn", "tabPickWorkspaceBtn"]
      .map(id => document.getElementById(id))
      .filter(Boolean)
      .map(btn => ({ btn, content: btn.innerHTML }));
    for (const { btn } of buttons) {
      btn.disabled = true;
      btn.textContent = "选择中...";
    }
    // A poll or the start response itself can carry the one-shot completion.
    const completion = new Promise(resolve => pendingFolderPickWaiters.push({ resolve }));
    let timeout;
    try {
      const startSnap = await callServerTool("app_manage_state_doc", {
        action: "pick_folder_async",
        workspace_dir: getActiveWorkspacePath()
      });
      if (!startSnap?.operation || startSnap.operation.ok === false) {
        showToast("⚠️ " + (startSnap?.operation?.error || "无法启动文件夹选择"));
        return { cancelled: false, ws: "" };
      }
      consumeFolderPickFromSnapshot(startSnap);
      scheduleDashboardPoll();
      timeout = setTimeout(() => {
        for (const waiter of pendingFolderPickWaiters.splice(0)) {
          waiter.resolve({ result: { error: "选择文件夹超时" } });
        }
      }, 185000);
      const { snap, result } = await completion;
      if (result.cancelled) {
        showToast("已取消");
        return { cancelled: true, ws: "" };
      }
      if (result.selected && result.workspace_dir && result.ok !== false) {
        renderDashboard(snap, { syncLedger: true });
        if (autoInit) await autoInitLedgerIfMissing(result.workspace_dir, snap.project_state);
        return { cancelled: false, ws: result.workspace_dir, snap };
      }
      showToast("⚠️ " + (result.error || "选择文件夹失败"));
      return { cancelled: false, ws: "" };
    } catch (err) {
      showToast("⚠️ 选择文件夹失败：" + err.message);
      return { cancelled: false, ws: "" };
    } finally {
      clearTimeout(timeout);
      pendingFolderPickWaiters.length = 0;
      asyncFolderPicking = false;
      folderPicking = false;
      scheduleDashboardPoll();
      for (const { btn, content } of buttons) {
        btn.disabled = false;
        btn.innerHTML = content;
      }
    }
  }

  async function ensureWorkspaceForAction() {
    const inputWs = getActiveWorkspacePath();
    const boundWs = latestSnapshot?.settings?.active_workspace_dir || "";
    if (!inputWs && !boundWs) {
      const picked = await pickWorkspaceFolder({ autoInit: false });
      if (!picked || picked.cancelled || !picked.ws) return null;
      return { ws: picked.ws, cfg: (picked.snap || latestSnapshot)?.settings || {} };
    }
    if (inputWs && !samePath(inputWs, boundWs)) {
      const res = await bindWorkspacePath(inputWs, { quiet: true, autoInit: false });
      if (!res?.ok) {
        showToast("⚠️ " + (res?.snap?.operation?.error || res?.error || "项目目录绑定失败"));
        return null;
      }
      return { ws: res.ws, cfg: (res.snap || latestSnapshot)?.settings || {} };
    }
    return { ws: boundWs || inputWs, cfg: latestSnapshot?.settings || {} };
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
    document.getElementById(id)?.addEventListener("click", () => pickWorkspaceFolder());
  }
  for (const id of ["bindWorkspaceBtn", "inspectStateBtn"]) {
    document.getElementById(id)?.addEventListener("click", () => bindWorkspacePath(getActiveWorkspacePath()));
  }
  document.getElementById("clearWorkspaceBtn")?.addEventListener("click", clearWorkspaceBinding);
  document.getElementById("switchNewWorkspaceBtn").addEventListener("click", () => {
    const banner = document.getElementById("newWorkspaceBanner");
    if (banner.dataset.targetWs) return bindWorkspacePath(banner.dataset.targetWs);
  });
  document.getElementById("dismissNewWorkspaceBtn").addEventListener("click", async () => {
    try {
      const snap = await callServerTool("app_manage_state_doc", { action: "dismiss_new_ws" });
      renderDashboard(snap, { silent: true });
      if (snap?.operation?.ok === false) showToast("⚠️ " + (snap.operation.error || "关闭提示失败"));
    } catch (err) {
      showToast("⚠️ " + err.message);
    }
  });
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
      const ready = await ensureWorkspaceForAction();
      if (!ready) return;
      const ws = ready.ws;
      btn.textContent = "扫描中...";
      const snap = await callServerTool("app_manage_state_doc", { action: "scan_init", workspace_dir: ws });
      renderDashboard(snap, { syncLedger: Boolean(snap?.operation?.ok) });
      if (snap && snap.operation && snap.operation.ok) {
        const promptText =
          `请作为项目总指挥，先读取 \`${ws}/docs/STATE.md\` 的账本骨架，再完整通读项目目录 \`${ws}\` 的核心源码，` +
          `把项目的真实业务目标、核心架构、已锁死的跨模块接口契约（路由/数据结构/错误码）以及当前进度补全并保存回该账本（旧记录统一放进 <!-- ARCHIVE_START --> 归档区）。` +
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
    const ready = await ensureWorkspaceForAction();
    if (!ready) return;
    const readInstruction = `请先读取目标项目 \`${ready.ws}\` 的账本 \`${ready.ws}/docs/STATE.md\` 活跃区。`;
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
    if (snap?.operation?.ok === false || snap?.isError === true) return;
    showToast("已释放指定文件领地锁");
  });

  document.getElementById("clearAllLocksBtn").addEventListener("click", async () => {
    const snap = await callServerTool("app_manage_task_or_lock", { action: "clear_locks", target_id: "" });
    renderDashboard(snap);
    if (snap?.operation?.ok === false || snap?.isError === true) return;
    showToast("已清空所有残留领地锁");
  });

  async function cancelTask(taskId) {
    try {
      const snap = await callServerTool("app_manage_task_or_lock", { action: "cancel_task", target_id: taskId });
      renderDashboard(snap);
      if (snap?.operation?.ok) showToast("已终止该任务并释放锁");
      return Boolean(snap?.operation?.ok);
    } catch (error) {
      showToast("终止任务失败：" + error.message);
      return false;
    }
  }

  async function handleTaskAction(ev) {
    const tid = ev.target.closest("button[data-task-transcript]")?.dataset.taskTranscript;
    if (tid) return taskDrawer.open(tid);
    const btn = ev.target.closest("button[data-task-cancel]");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    try {
      await cancelTask(btn.dataset.taskCancel);
    } finally {
      btn.disabled = Boolean(window.__lanInfo?.client_read_only);
    }
  }

  document.getElementById("tasksFeedContainer").addEventListener("click", handleTaskAction);
  const liveWorkers = document.getElementById("liveWorkers");
  liveWorkers.addEventListener("click", handleTaskAction);
  liveWorkers.addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-live-monitor]");
    if (!btn) return;
    switchMainTab("tab-monitor");
    const queue = document.getElementById("taskQueueCard");
    queue.focus({ preventScroll: true });
    const task = queue.querySelector(`#queue-${CSS.escape(btn.closest(".worker-row").dataset.taskId)}`);
    (task || queue).scrollIntoView({ block: "nearest" });
  });

