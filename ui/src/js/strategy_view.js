  // ---------------- Helper: Build Grouped "<model>-<slotId>" Select Options ----------------
  const GEMINI_REVIEW_OPTIONS = [
    { value: "antigravity::gemini-inherit", label: "Gemini 本身 (Antigravity 当前主模型 · iqc-auditor)", slot_id: "antigravity", model: "gemini-inherit" },
    { value: "antigravity::gemini-pro", label: "Gemini Pro (Antigravity 高配只读 IQC)", slot_id: "antigravity", model: "gemini-pro" },
    { value: "antigravity::gemini-flash", label: "Gemini Flash (Antigravity 轻量省额 IQC)", slot_id: "antigravity", model: "gemini-flash" }
  ];

  function renderModelSelect(selectEl, customWrapEl, customInputEl, modelOptions, pinnedSlotId, modelName, useDefault, includeGeminiNative) {
    const groups = new Map();
    (modelOptions || []).forEach(opt => {
      const g = opt.group || "可用模型";
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(opt);
    });

    const isGeminiPinned = includeGeminiNative && pinnedSlotId === "antigravity";
    const effectiveDefault = useDefault && !isGeminiPinned;
    const targetValue = effectiveDefault
      ? "__auto__"
      : (pinnedSlotId && modelName ? `${pinnedSlotId}::${modelName}` : "");

    let matched = effectiveDefault;
    let html = "";

    if (includeGeminiNative) {
      html += '<optgroup label="Antigravity 原生终审（Gemini 本身）">';
      GEMINI_REVIEW_OPTIONS.forEach(gOpt => {
        const isSel = isGeminiPinned && (gOpt.value === targetValue || (!modelName && gOpt.model === "gemini-inherit"));
        if (isSel) matched = true;
        html += `<option value="${esc(gOpt.value)}" ${isSel ? "selected" : ""}>${esc(gOpt.label)}</option>`;
      });
      html += "</optgroup>";
    }

    html += `<option value="__auto__" ${effectiveDefault ? "selected" : ""}>自动跟随各槽位 / 本机默认</option>`;

    groups.forEach((opts, groupLabel) => {
      html += `<optgroup label="${esc(groupLabel)}">`;
      opts.forEach(o => {
        const isExact = !effectiveDefault && !isGeminiPinned && (
          (targetValue && o.value === targetValue) ||
          (!pinnedSlotId && modelName && o.model === modelName && !matched)
        );
        if (isExact) matched = true;
        html += `<option value="${esc(o.value)}" ${isExact ? "selected" : ""}>${esc(o.label)}</option>`;
      });
      html += "</optgroup>";
    });

    const useCustom = !effectiveDefault && !isGeminiPinned && Boolean(modelName) && !matched;
    html += `<option value="__custom__" ${useCustom ? "selected" : ""}>自定义模型名...</option>`;
    selectEl.innerHTML = html;

    if (useCustom) {
      customWrapEl.style.display = "block";
      customInputEl.value = modelName;
    } else {
      customWrapEl.style.display = "none";
      customInputEl.value = "";
    }
  }

  function formatModelDisplay(useDefault, modelName, slotId) {
    if (slotId === "antigravity") {
      if (modelName === "gemini-pro") return "Gemini Pro (原生 IQC)";
      if (modelName === "gemini-flash") return "Gemini Flash (原生 IQC)";
      return "Gemini 本身 (原生 IQC)";
    }
    if (useDefault || !modelName) return "跟随槽位默认";
    return slotId ? `${modelName}-${slotId}` : modelName;
  }

  function renderStrategy(snap, updateControls) {
    const cfg = snap.settings || {};
    const useDef = cfg.use_cli_default_model !== false;
    const wEffort = cfg.work_reasoning_effort || cfg.reasoning_effort || "auto";
    const rEffort = cfg.review_reasoning_effort || cfg.reasoning_effort || "auto";
    const maxParNum = Number(cfg.max_parallel_workers ?? 0);
    const maxPar = String(Number.isFinite(maxParNum) && maxParNum >= 0 ? maxParNum : 0);
    const maxParLabel = maxPar === "0" ? "不限制" : `${maxPar} 路`;
    const nestedOn = Boolean(cfg.allow_nested_subagents);
    const reqState = cfg.require_state_doc !== false;
    const workDisp = formatModelDisplay(useDef, cfg.work_model, cfg.work_slot_id);
    const revDisp = formatModelDisplay(useDef, cfg.review_model, cfg.review_slot_id);
    const summaryText = `写码 ${workDisp} (${wEffort}) · 终审 ${revDisp} (${rEffort}) · 并发 ${maxParLabel} · 账本护栏 ${reqState ? "开" : "关"} · 递进 ${nestedOn ? "开" : "关"}`;
    if (!updateControls) return summaryText;

    document.getElementById("strategyActiveNote").textContent = `当前生效 · ${summaryText}`;
    renderModelSelect(
      document.getElementById("workModelSelect"),
      document.getElementById("workCustomWrap"),
      document.getElementById("workCustomInput"),
      snap.model_options,
      cfg.work_slot_id || "",
      cfg.work_model || "",
      useDef,
      false
    );
    renderModelSelect(
      document.getElementById("reviewModelSelect"),
      document.getElementById("reviewCustomWrap"),
      document.getElementById("reviewCustomInput"),
      snap.model_options,
      cfg.review_slot_id || "",
      cfg.review_model || "",
      useDef,
      true
    );
    document.getElementById("workEffortSelect").value = wEffort;
    document.getElementById("reviewEffortSelect").value = rEffort;
    document.getElementById("serviceTierSelect").value = cfg.service_tier || "fast";
    document.getElementById("maxParallelSelect").value = maxPar;
    document.getElementById("codexEnabledChk").checked = cfg.codex_enabled !== false;
    document.getElementById("requireStateDocChk").checked = reqState;
    document.getElementById("allowNestedChk").checked = nestedOn;
    document.getElementById("injectGuardrailsChk").checked = cfg.inject_guardrails !== false;
    return summaryText;
  }

  // ---------------- Tab 2: Strategy & Model Routing ----------------
  document.getElementById("workModelSelect").addEventListener("change", (ev) => {
    document.getElementById("workCustomWrap").style.display = ev.target.value === "__custom__" ? "block" : "none";
  });

  document.getElementById("reviewModelSelect").addEventListener("change", (ev) => {
    document.getElementById("reviewCustomWrap").style.display = ev.target.value === "__custom__" ? "block" : "none";
  });

  document.getElementById("codexEnabledChk").addEventListener("change", async (ev) => {
    const previous = !ev.target.checked;
    ev.target.disabled = true;
    try {
      const next = ev.target.checked;
      const snap = await callServerTool("app_update_settings", { settings: { codex_enabled: next } });
      if (!snap?.summary || snap.operation?.ok === false) {
        throw new Error(snap?.operation?.error || snap?.error || "未收到设置保存结果");
      }
      renderDashboard(snap, { syncControls: true });
      showToast(next ? "已开启外部 Codex / API 蜂群引擎" : "已切换为纯 Antigravity 原生蜂群模式");
    } catch (err) {
      ev.target.checked = previous;
      showToast("⚠️ 保存 Codex 引擎开关失败" + (err?.message ? "：" + err.message : ""));
    } finally {
      ev.target.disabled = false;
    }
  });

  function parseModelSelection(selectId, customInputId) {
    const val = document.getElementById(selectId).value;
    if (!val || val === "__auto__") return { isAuto: true, slotId: "", model: "" };
    if (val === "__custom__") {
      const m = document.getElementById(customInputId).value.trim();
      return { isAuto: !m, slotId: "", model: m };
    }
    const idx = val.indexOf("::");
    if (idx > 0) {
      return { isAuto: false, slotId: val.slice(0, idx), model: val.slice(idx + 2) };
    }
    return { isAuto: false, slotId: "", model: val };
  }

  document.getElementById("saveStrategyBtn").addEventListener("click", async () => {
    const w = parseModelSelection("workModelSelect", "workCustomInput");
    const r = parseModelSelection("reviewModelSelect", "reviewCustomInput");
    const useDefaultForCodex = w.isAuto && (r.isAuto || r.slotId === "antigravity");
    const wEffort = document.getElementById("workEffortSelect").value;
    const rEffort = document.getElementById("reviewEffortSelect").value;
    const rawPar = parseInt(document.getElementById("maxParallelSelect").value, 10);
    const maxPar = Number.isFinite(rawPar) && rawPar >= 0 ? rawPar : 0;

    const patch = {
      use_cli_default_model: useDefaultForCodex,
      work_slot_id: w.slotId,
      work_model: w.model || (latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.work_model : ""),
      work_reasoning_effort: wEffort,
      review_slot_id: r.slotId,
      review_model: r.model || (latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.review_model : ""),
      review_reasoning_effort: rEffort,
      service_tier: document.getElementById("serviceTierSelect").value,
      max_parallel_workers: maxPar,
      require_state_doc: document.getElementById("requireStateDocChk").checked,
      allow_nested_subagents: document.getElementById("allowNestedChk").checked,
      inject_guardrails: document.getElementById("injectGuardrailsChk").checked
    };
    const snap = await callServerTool("app_update_settings", { settings: patch });
    renderDashboard(snap, { syncControls: true });
    showToast("✓ 全部模型路由与蜂群策略已保存生效");
  });

  document.getElementById("resetAutoModelsBtn").addEventListener("click", async () => {
    const snap = await callServerTool("app_update_settings", {
      settings: { use_cli_default_model: true, work_slot_id: "", review_slot_id: "" }
    });
    renderDashboard(snap, { syncControls: true });
    showToast("✓ 已恢复为自动跟随各槽位默认模型");
  });

  document.querySelectorAll("button[data-preset]").forEach(btn => {
    btn.addEventListener("click", async () => {
      const p = btn.dataset.preset;
      let patch = {
        work_reasoning_effort: "auto",
        review_reasoning_effort: "auto",
        max_parallel_workers: 0,
        allow_nested_subagents: false
      };
      let label = "省额平衡 (写码/终审 auto · 并发不限制 · 扁平两层)";
      if (p === "economy") {
        patch = {
          work_reasoning_effort: "low",
          review_reasoning_effort: "medium",
          service_tier: "default",
          max_parallel_workers: 2,
          allow_nested_subagents: false
        };
        label = "极限省钱 (写码 low / 终审 medium · 并发 2 路)";
      } else if (p === "max") {
        patch = {
          work_reasoning_effort: "high",
          review_reasoning_effort: "high",
          service_tier: "fast",
          max_parallel_workers: 0,
          allow_nested_subagents: true
        };
        label = "强力全开 (写码/终审 high · 快速通道 · 允许子子递进)";
      }
      const snap = await callServerTool("app_update_settings", { settings: patch });
      renderDashboard(snap, { syncControls: true });
      showToast("✓ 已切换预设：" + label);
    });
  });

  document.getElementById("runDirectBtn").addEventListener("click", async () => {
    const mode = document.getElementById("directModeSelect").value;
    const owned = document.getElementById("directOwnedInput").value.trim();
    if (mode === "work" && !owned) {
      showToast("写代码模式必须填写专属可写文件领地");
      return;
    }
    const boundWs = latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.active_workspace_dir : "";
    const wsDir = document.getElementById("directWorkspaceInput").value.trim() || boundWs || ".";
    document.getElementById("directRunHint").textContent = "执行中，请稍候...";
    const payload = {
      slot_id: document.getElementById("directSlotSelect").value,
      mode,
      workspace_dir: wsDir,
      owned_paths: owned,
      prompt: document.getElementById("directPromptInput").value.trim() || "只回复这一句: GPT 已接通",
      wait: mode === "check"
    };
    const snap = await callServerTool("app_run_direct_task", { payload });
    document.getElementById("directRunHint").textContent = "已提交，可在『账本与监控』查看详情";
    renderDashboard(snap);
    switchMainTab("tab-monitor");
  });
