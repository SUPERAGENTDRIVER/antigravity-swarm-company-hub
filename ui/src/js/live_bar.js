  function getLiveWorkers(snap) {
    const live = snap?.live_status;
    const workers = live?.workers?.length
      ? live.workers
      : (snap?.tasks || []).filter(task => task.status === "running");
    return {
      workers,
      busy: Boolean(live?.is_busy || workers.length),
      count: Math.max(live?.running_count || 0, workers.length)
    };
  }

  let dashboardPollTimer = null;
  let dashboardPollDelay = 0;
  let dashboardPollInFlight = false;

  function scheduleDashboardPoll() {
    if (dashboardPollInFlight || !["mcp_app", "http"].includes(transportMode)) return;
    const pendingLogin = latestSnapshot?.slots?.some(slot => !slot.logged_in && slot.pending_auth_url);
    const delay = asyncFolderPicking ? 600 : (getLiveWorkers(latestSnapshot).busy || pendingLogin ? 1500 : 5000);
    if (dashboardPollTimer !== null && dashboardPollDelay === delay) return;
    clearTimeout(dashboardPollTimer);
    dashboardPollDelay = delay;
    dashboardPollTimer = setTimeout(pollDashboard, delay);
  }

  async function pollDashboard() {
    dashboardPollTimer = null;
    dashboardPollInFlight = true;
    const previous = latestSnapshot;
    try {
      const snap = await callServerTool("app_get_dashboard", { known_state_mtime_ns: knownStateMtimeNs });
      if (latestSnapshot === previous ||
          snap?.live_status?.server_time >= latestSnapshot?.live_status?.server_time) {
        renderDashboard(snap, { silent: true });
      } else {
        consumeFolderPickFromSnapshot(snap);
      }
    } catch (_) {
      // Keep the last successful snapshot visible while the next poll retries.
    } finally {
      dashboardPollInFlight = false;
      scheduleDashboardPoll();
    }
  }

  function formatElapsed(task) {
    const end = task.status === "running" ? Date.now() / 1000 : task.finished_at;
    const value = Number(task.elapsed_seconds ?? (task.started_at > 0 ? end - task.started_at : 0));
    return (Number.isFinite(value) ? Math.max(0, value) : 0).toFixed(1) + "s";
  }

  function workerLog(task) {
    return task.live_tail?.trim() || "等待模型首包响应...";
  }

  function renderLiveStatus(live) {
    document.getElementById("liveStatusBar").classList.toggle("is-busy", live.busy);
    document.getElementById("liveIdle").hidden = live.busy;
    document.getElementById("liveActive").hidden = !live.busy;
    const heading = document.getElementById("liveHeadingText");
    const title = live.busy ? `GPT 蜂群实时运行中 · ${live.count} 个工蜂执行中` : "";
    if (heading.textContent !== title) heading.textContent = title;

    const list = document.getElementById("liveWorkers");
    const existing = new Map(Array.from(list.children, row => [row.dataset.taskId, row]));
    live.workers.forEach((worker, index) => {
      let row = existing.get(worker.task_id);
      if (!row) {
        row = document.createElement("article");
        row.className = "worker-row";
        row.dataset.taskId = worker.task_id;
        row.innerHTML = `
          <div class="worker-head">
            <div class="worker-info">
              <strong></strong>
              <span class="code-chip"></span>
              <div class="worker-meta"></div>
            </div>
            <div class="worker-actions">
              <span class="elapsed"></span>
              <button type="button" class="btn-sm" data-live-monitor>查看监控</button>
              <button type="button" class="btn-danger btn-sm" data-task-cancel>终止</button>
            </div>
          </div>
          <div class="log-tail truncate"></div>
        `;
        row.querySelector("[data-task-cancel]").dataset.taskCancel = worker.task_id;
      }
      existing.delete(worker.task_id);
      row.querySelector("strong").textContent = worker.title || worker.task_id;
      row.querySelector(".code-chip").textContent = worker.mode || "—";
      row.querySelector(".worker-meta").textContent = `槽位 ${worker.slot_label || worker.slot_id || "—"} · 模型 ${worker.model || "—"} · 思考 ${worker.reasoning_effort || "—"}`;
      row.querySelector(".elapsed").textContent = formatElapsed(worker);
      const log = row.querySelector(".log-tail");
      log.textContent = workerLog(worker);
      log.title = log.textContent;
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
    });
    existing.forEach(row => row.remove());
  }

  function renderSystemStatus(snap, live, connected) {
    const verEl = document.getElementById("footerVersionText");
    if (verEl && snap.server_meta?.version) verEl.textContent = "v" + snap.server_meta.version;
    const isStale = Boolean(snap.server_meta?.stale_process);
    document.getElementById("staleProcessBanner").hidden = !isStale;
    if (isStale) {
      document.getElementById("staleProcessText").textContent =
        `⚠️ 后端代码已更新（当前 MCP 进程启动于 ${snap.server_meta.boot_time_str || "较早"}），请重载插件以使新服务端生效。`;
    }
    const systemDot = document.getElementById("systemDot");
    systemDot.classList.toggle("online", connected && !live.busy);
    systemDot.classList.toggle("busy", live.busy);
    document.getElementById("systemState").textContent = live.busy
      ? `${live.count} 个工蜂运行中`
      : connected ? "System Healthy" : "System Offline";
    const time = document.getElementById("lastUpdated");
    if (!connected) {
      time.textContent = "--:--:--";
      return;
    }
    const serverTime = snap.live_status?.server_time;
    const stamp = snap.live_status?.updated_at_str?.match(/\d{2}:\d{2}:\d{2}/)?.[0];
    time.textContent = stamp || new Date(serverTime ? serverTime * 1000 : Date.now())
      .toLocaleTimeString("en-GB", { hour12: false });
  }
