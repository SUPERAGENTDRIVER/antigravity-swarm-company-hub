  // ---------------- On-demand worker transcript ----------------
  const taskDrawer = (() => {
    const drawer = document.getElementById("taskTranscriptDrawer");
    const backdrop = document.getElementById("taskTranscriptBackdrop");
    const title = document.getElementById("transcriptDrawerTitle");
    const pill = document.getElementById("transcriptStatusPill");
    const elapsed = document.getElementById("transcriptElapsedText");
    const cancelBtn = document.getElementById("transcriptCancelBtn");
    const metaLine = document.getElementById("transcriptMetaLine");
    const switcher = document.getElementById("transcriptTaskSwitcher");
    const chatBtn = document.getElementById("transcriptModeChatBtn");
    const rawBtn = document.getElementById("transcriptModeRawBtn");
    const autoScroll = document.getElementById("transcriptAutoScrollChk");
    const scrollWrap = document.getElementById("transcriptScrollWrap");
    const chat = document.getElementById("transcriptChatList");
    const raw = document.getElementById("transcriptRawPre");
    const hint = document.getElementById("transcriptFooterHint");
    let current = null;
    let requestSeq = 0;
    let pollTimer = null;

    function stopPolling() {
      clearTimeout(pollTimer);
      pollTimer = null;
      requestSeq++;
    }

    function updateCancel() {
      cancelBtn.disabled = current?.status !== "running" || current.cancelling || Boolean(window.__lanInfo?.client_read_only);
    }

    function renderSwitcher() {
      const tasks = latestSnapshot?.tasks || [];
      const choices = new Map();
      function add(task, running) {
        const id = task.task_id;
        if (!id || choices.has(id)) return;
        const active = id === current.id;
        choices.set(id, {
          id, active, running: active ? current.status === "running" : running,
          label: task.title || task.slot_label || id
        });
      }
      for (const worker of getLiveWorkers(latestSnapshot).workers) add(worker, true);
      for (const task of tasks) if (task.status === "running") add(task, true);
      add({ task_id: current.id, title: title.textContent }, false);
      const limit = choices.size + 4;
      for (const task of tasks) {
        if (choices.size >= limit) break;
        add(task, false);
      }
      const key = JSON.stringify([...choices.values()]);
      if (key === current.switchKey) return;
      current.switchKey = key;
      switcher.hidden = choices.size < 2;
      switcher.replaceChildren();
      if (switcher.hidden) return;
      for (const { id, active, running, label } of choices.values()) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn-sm";
        btn.dataset.taskTranscript = id;
        btn.setAttribute("aria-pressed", String(active));
        btn.title = label + " · " + id;
        btn.textContent = (running ? "● " : "") + label;
        switcher.appendChild(btn);
        if (active) btn.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }

    function renderHeader(data) {
      const task = data.task;
      const status = current.status;
      title.textContent = task.title || current.id;
      pill.textContent = status;
      pill.className = "pill " + (status === "running" ? "pill-amber" : status === "completed" ? "pill-green"
        : ["failed", "cancelled", "boundary_violation"].includes(status) ? "pill-red" : "pill-blue");
      elapsed.textContent = formatElapsed({ ...task, elapsed_seconds: data.elapsed_seconds ?? task.elapsed_seconds });
      const tokens = fmtTokens((task.in_tokens || 0) + (task.out_tokens || 0));
      metaLine.textContent = [current.id, "槽位 " + (task.slot_label || task.slot_id || "—"),
        "模型 " + (task.model || "—"), "思考 " + (task.reasoning_effort || "—"),
        "Token " + tokens, "改动 " + (task.changed_files?.length || 0) + " 个文件"].join(" · ");
      updateCancel();
      renderSwitcher();
    }

    function appendEvent({ kind, title, body, meta }) {
      const foldLabel = { prompt: "派工指令", exec: "命令执行", patch: "文件补丁" }[kind];
      const card = document.createElement(foldLabel ? "details" : "article");
      const content = document.createElement("div");
      if (foldLabel) {
        card.className = "chat-fold";
        const summary = document.createElement("summary");
        const detail = meta && typeof meta === "object" ? Object.entries(meta).map(([k, v]) => k + " " + v).join(" · ") : meta;
        summary.textContent = [foldLabel, title !== foldLabel && title].filter(Boolean).join(" · ");
        if (detail) {
          const info = document.createElement("small");
          info.textContent = detail;
          summary.appendChild(info);
        }
        card.appendChild(summary);
        content.textContent = body || "";
      } else {
        card.className = kind === "error" ? "chat-error" : kind === "final" ? "chat-final" : "chat-bubble";
        const heading = document.createElement("strong");
        heading.textContent = kind === "final" ? "最终交付回执" : kind === "error" ? "执行异常" : "工蜂";
        card.appendChild(heading);
        content.textContent = body || title || "";
      }
      card.appendChild(content);
      chat.appendChild(card);
    }

    function followTail() {
      if (autoScroll.checked) scrollWrap.scrollTop = scrollWrap.scrollHeight;
    }

    function setMode(showRaw) {
      chat.hidden = showRaw;
      raw.hidden = !showRaw;
      chatBtn.setAttribute("aria-pressed", String(!showRaw));
      rawBtn.setAttribute("aria-pressed", String(showRaw));
      followTail();
    }

    async function readTranscript() {
      const seq = ++requestSeq;
      pollTimer = null;
      try {
        // Drain truncated pages even for historical tasks. Only live tails use a timer.
        while (true) {
          const offset = current.offset;
          const data = await callServerTool("app_manage_task_or_lock", {
            action: "get_task_transcript", target_id: current.id, offset, max_bytes: 65536
          });
          if (seq !== requestSeq) return;
          if (!data?.ok || data.task_id !== current.id || !data.task) {
            throw new Error(data?.error || data?.operation?.error || "任务进展不可用");
          }
          current.status = data.status;
          renderHeader(data);
          if (!Number.isSafeInteger(data.next_offset) || data.next_offset < offset ||
              (data.truncated && data.next_offset === offset)) {
            throw new Error("日志偏移量异常");
          }
          current.offset = data.next_offset;
          if (data.raw_chunk) raw.appendChild(document.createTextNode(data.raw_chunk));
          for (const event of data.events || []) appendEvent(event);
          const running = current.status === "running";
          if (!running && !data.truncated && data.final_text && !chat.lastElementChild?.classList.contains("chat-final")) {
            appendEvent({ kind: "final", body: data.final_text });
          }
          if (data.raw_chunk || data.events?.length || !running) followTail();
          if (data.truncated) {
            hint.textContent = "正在载入日志…";
            continue;
          }
          hint.textContent = running ? (current.offset ? "正在跟踪实时进展" : "等待工蜂输出…")
            : data.task.error || (chat.childElementCount || current.offset ? "任务已结束" : "该任务暂无日志");
          break;
        }
      } catch (error) {
        if (seq !== requestSeq) return;
        hint.textContent = "读取失败：" + error.message;
        if (!current.status) pill.textContent = "读取失败";
      }
      if (current.status === "running") pollTimer = setTimeout(readTranscript, 1500);
    }

    function syncDashboard() {
      const task = latestSnapshot.tasks?.find(t => t.task_id === current.id);
      if (current.status === "running" && task?.status && task.status !== "running") {
        // Fetch the last page immediately when the dashboard sees completion first.
        stopPolling();
        current.status = task.status;
        updateCancel();
        void readTranscript();
      }
      renderSwitcher();
    }

    function open(id) {
      if (!id || current?.id === id) return;
      stopPolling();
      current = { id, offset: 0, status: "", cancelling: false };
      chat.replaceChildren();
      raw.replaceChildren();
      title.textContent = id;
      metaLine.textContent = elapsed.textContent = "";
      pill.className = "pill";
      pill.textContent = "读取中";
      hint.textContent = "正在读取任务进展…";
      updateCancel();
      if (!drawer.open) {
        drawer.hidden = backdrop.hidden = false;
        drawer.showModal();
        setMode(false);
      }
      scrollWrap.scrollTop = 0;
      renderSwitcher();
      void readTranscript();
    }

    function close() {
      stopPolling();
      current = null;
      drawer.close();
      drawer.hidden = backdrop.hidden = true;
      chat.replaceChildren();
      raw.replaceChildren();
      switcher.replaceChildren();
      updateCancel();
    }

    cancelBtn.addEventListener("click", async () => {
      if (cancelBtn.disabled || current?.status !== "running" || window.__lanInfo?.client_read_only) return;
      const task = current;
      task.cancelling = true;
      updateCancel();
      const cancelled = await cancelTask(task.id);
      if (task !== current) return;
      task.cancelling = false;
      if (cancelled && task.status === "running") {
        stopPolling();
        task.status = "cancelled";
        void readTranscript();
      }
      updateCancel();
    });
    switcher.addEventListener("click", event => open(event.target.closest("[data-task-transcript]")?.dataset.taskTranscript));
    chatBtn.addEventListener("click", () => setMode(false));
    rawBtn.addEventListener("click", () => setMode(true));
    autoScroll.addEventListener("change", followTail);
    document.getElementById("transcriptCloseBtn").addEventListener("click", close);
    backdrop.addEventListener("click", close);
    drawer.addEventListener("cancel", event => {
      event.preventDefault();
      close();
    });
    return { open, close, syncDashboard, isOpen: () => drawer.open };
  })();
