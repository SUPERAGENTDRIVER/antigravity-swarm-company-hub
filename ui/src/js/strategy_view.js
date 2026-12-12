  // ---------------- Helper: Build Grouped "<model>-<slotId>" Select Options ----------------
  const NATIVE_IQC_TIER_OPTIONS = [
    { value: "antigravity::gemini-inherit", label: "iqc-auditor · inherit (跟随当前主对话模型)", model: "gemini-inherit" },
    { value: "antigravity::gemini-pro", label: "iqc-auditor · pro (宿主 Pro 档位)", model: "gemini-pro" },
    { value: "antigravity::gemini-flash", label: "iqc-auditor · flash (宿主 Flash 档位)", model: "gemini-flash" },
    { value: "antigravity::gemini-flash-lite", label: "iqc-auditor · flash_lite (宿主极轻档位)", model: "gemini-flash-lite" }
  ];
  let lastModelOptionsKey = "";

  function groupModelOptions(modelOptions) {
    const groups = new Map();
    (modelOptions || []).forEach(opt => {
      const g = opt.group || "可用模型";
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(opt);
    });
    return groups;
  }

  function renderModelSelect(selectEl, customWrapEl, customInputEl, modelOptions, pinnedSlotId, modelName, useDefault, includeGeminiNative) {
    const groups = groupModelOptions(modelOptions);
    const isGeminiPinned = includeGeminiNative && pinnedSlotId === "antigravity";
    const isAgyPinned = pinnedSlotId === "agy";
    const isAutoPoolPinned = pinnedSlotId === "auto";
    const effectiveDefault = useDefault && !isGeminiPinned && !isAgyPinned && !isAutoPoolPinned;
    const targetValue = effectiveDefault
      ? "__auto__"
      : (pinnedSlotId && modelName ? `${pinnedSlotId}::${modelName}` : "");

    let matched = effectiveDefault;
    let html = "";
    const groupEntries = [...groups.entries()];
    if (includeGeminiNative) {
      const rank = label => label.startsWith("Antigravity CLI · Gemini") ? 0
        : label.startsWith("Antigravity CLI · Claude") ? 1
        : label.startsWith("GPT 模型池") ? 2 : 3;
      groupEntries.sort((a, b) => rank(a[0]) - rank(b[0]));
    } else {
      const rank = label => label.startsWith("GPT 模型池") ? 0 : 1;
      groupEntries.sort((a, b) => rank(a[0]) - rank(b[0]));
    }

    groupEntries.forEach(([groupLabel, opts]) => {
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

    if (includeGeminiNative) {
      html += '<optgroup label="内置只读子代理（iqc-auditor · 4 档位）">';
      NATIVE_IQC_TIER_OPTIONS.forEach(opt => {
        const isSel = isGeminiPinned && (opt.value === targetValue || (!modelName && opt.model === "gemini-inherit"));
        if (isSel) matched = true;
        html += `<option value="${esc(opt.value)}" ${isSel ? "selected" : ""}>${esc(opt.label)}</option>`;
      });
      html += "</optgroup>";
    }

    html += `<option value="__auto__" ${effectiveDefault ? "selected" : ""}>自动跟随各槽位 / 本机默认</option>`;

    if (isAgyPinned && !matched) {
      // Discovery can be empty during startup. Preserve the configured route on save.
      html += `<option selected value="agy::${esc(modelName)}">${esc(modelName || "默认")} [Agy]</option>`;
      matched = true;
    }
    if (isAutoPoolPinned && !matched && modelName) {
      html += `<option selected value="auto::${esc(modelName)}">${esc(modelName)} · 自动选有额度账号</option>`;
      matched = true;
    }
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
    if (slotId === "auto" && modelName) return `${modelName} (自动路由有额度账号)`;
    if (slotId === "agy") return `${modelName || "默认"} [Agy]`;
    if (slotId === "antigravity") {
      if (modelName === "gemini-pro") return "iqc-auditor · pro";
      if (modelName === "gemini-flash") return "iqc-auditor · flash";
      if (modelName === "gemini-flash-lite") return "iqc-auditor · flash_lite";
      return "iqc-auditor · inherit";
    }
    if (useDefault || !modelName) return "跟随槽位默认";
    return slotId ? `${modelName}-${slotId}` : modelName;
  }

  function renderAdvisorModelSelect(modelOptions, cfg) {
    const select = document.getElementById("advisorModelSelect");
    const groups = groupModelOptions((modelOptions || []).filter(opt => opt.slot_id !== "auto"));
    const isClaude = group => group.startsWith("Antigravity CLI · Claude");
    const labels = [...groups.keys()].sort((a, b) => Number(isClaude(b)) - Number(isClaude(a)));
    let html = '<option value="">-- 请选择顾问模型（如 Agy Claude） --</option>';
    for (const label of labels) {
      html += `<optgroup label="${esc(label)}">`;
      for (const opt of groups.get(label)) {
        html += `<option value="${esc(opt.value)}">${esc(opt.label)}</option>`;
      }
      html += "</optgroup>";
    }
    select.innerHTML = html;
    if (cfg.advisor_slot_id && cfg.advisor_model) {
      const pinned = `${cfg.advisor_slot_id}::${cfg.advisor_model}`;
      if (!(modelOptions || []).some(opt => opt.value === pinned)) {
        select.add(new Option(`${cfg.advisor_model} [${cfg.advisor_slot_id}] · 已保存`, pinned));
      }
      select.value = pinned;
    }
  }

  function renderAdvisorGatePanel(snap) {
    const g = snap.tribody?.gates || {};
    const used = Number.isFinite(g.used) ? g.used : 0;
    const advisor = snap.tribody?.quotas?.advisor || {};
    const rem = advisor.remaining_pct;
    const status = document.getElementById("advisorGateStatus");
    if (Number.isFinite(rem)) {
      const remPct = Math.round(rem);
      const usedPct = Math.max(0, Math.min(100, 100 - remPct));
      status.textContent = `已调用 ${used} 次 · 已用额度 ${usedPct}%（余 ${remPct}%）`;
    } else {
      status.textContent = `已调用 ${used} 次 · 额度待同步`;
    }
    status.classList.toggle("pill-red", g.mode === "circuit_breaker");
    status.classList.toggle("pill-amber", g.mode === "unknown_quota");
    status.classList.toggle("pill-green", g.mode === "normal");
    const gateNames = new Map(Array.from(document.getElementById("advisorGateType").options, opt => [opt.value, opt.text]));
    document.getElementById("advisorGatesList").innerHTML = (g.recent || []).slice(0, 6).map(record => {
      const at = new Date(record.at);
      const time = Number.isFinite(at.getTime()) ? at.toLocaleString("zh-CN", { hour12: false }) : "—";
      return `<div><strong>${esc(gateNames.get(record.gate) || record.gate)}</strong>
        ${record.override ? '<span class="pill pill-amber">override=true</span>' : ""}
        <time class="card-meta">${esc(time)}</time><div>${esc((record.reason || "").slice(0, 120))}</div></div>`;
    }).join("") || '<div class="card-meta">暂无关口记录</div>';
  }

  function updateAdvisorAutoStatus(cfg) {
    const el = document.getElementById("advisorAutoStatus");
    if (!el) return;
    const settings = cfg || {};
    if (settings.auto_advisor_enabled === false) {
      el.textContent = "○ 自动顾问已关闭（仅支持在下方手动请示顾问）";
      el.style.color = "";
      return;
    }
    const model = String(settings.advisor_model || "").trim();
    if (!model) {
      el.textContent = "⚠ 自动顾问已开启，但尚未选定顾问模型——请在下方下拉框选择 Agy Claude 模型后即自动生效";
      el.style.color = "var(--amber)";
      return;
    }
    const maxCalls = settings.advisor_max_calls_per_5h ?? 3;
    el.textContent = `✓ 全自动顾问已就绪 · 遇关键关口将自动调用 ${model}（每项目 5h 上限 ${maxCalls} 次 · 防烧护栏生效中）`;
    el.style.color = "var(--green)";
  }

  function parseMustConsultProjects(raw) {
    const seen = new Set();
    const list = [];
    for (const part of String(raw || "").split(/[,，]/)) {
      const item = part.trim();
      if (!item || seen.has(item)) continue;
      seen.add(item);
      list.push(item);
    }
    return list;
  }

  function restoreWriteControlState(el) {
    if (document.body.classList.contains("lan-readonly") || window.__lanInfo?.client_read_only === true) {
      if (typeof applyReadOnlyLanGuards === "function") applyReadOnlyLanGuards();
    } else {
      el.disabled = false;
    }
  }

  function renderStrategy(snap, updateControls) {
    renderTribodyQuotaStrip(snap);
    renderAdvisorGatePanel(snap);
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
    updateAdvisorAutoStatus(cfg);
    const maxCallsEl = document.getElementById("advisorMaxCallsInput");
    if (document.activeElement !== maxCallsEl) {
      maxCallsEl.value = String(cfg.advisor_max_calls_per_5h ?? 3);
    }
    const codexChk = document.getElementById("codexEnabledChk");
    if (codexChk && !codexChk.disabled) {
      codexChk.checked = cfg.codex_enabled !== false;
    }
    const modelOptsKey = JSON.stringify((snap.model_options || []).map(o => o.value));
    const modelOptionsChanged = modelOptsKey !== lastModelOptionsKey;
    if (!updateControls) {
      if (modelOptionsChanged) {
        const workSel = document.getElementById("workModelSelect");
        const revSel = document.getElementById("reviewModelSelect");
        const advSel = document.getElementById("advisorModelSelect");
        const focused = document.activeElement;
        if (focused !== workSel && focused !== revSel && focused !== advSel) {
          lastModelOptionsKey = modelOptsKey;
          const curWork = parseModelSelection("workModelSelect", "workCustomInput");
          const curRev = parseModelSelection("reviewModelSelect", "reviewCustomInput");
          const curAdv = parseModelSelection("advisorModelSelect");
          renderModelSelect(workSel, document.getElementById("workCustomWrap"), document.getElementById("workCustomInput"),
            snap.model_options, curWork.slotId, curWork.model, curWork.isAuto, false);
          renderModelSelect(revSel, document.getElementById("reviewCustomWrap"), document.getElementById("reviewCustomInput"),
            snap.model_options, curRev.slotId, curRev.model, curRev.isAuto, true);
          renderAdvisorModelSelect(snap.model_options, curAdv.model ? { advisor_slot_id: curAdv.slotId, advisor_model: curAdv.model } : cfg);
        }
      }
      return summaryText;
    }
    lastModelOptionsKey = modelOptsKey;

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
    renderAdvisorModelSelect(snap.model_options, cfg);
    document.getElementById("autoAdvisorChk").checked = cfg.auto_advisor_enabled !== false;
    const mustConsultEl = document.getElementById("mustConsultProjectsInput");
    if (document.activeElement !== mustConsultEl) {
      mustConsultEl.value = (cfg.must_consult_projects || []).join(", ");
    }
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
    const el = ev.target;
    const next = el.checked;
    const previous = !next;
    el.disabled = true;
    try {
      const snap = await callServerTool("app_update_settings", { settings: { codex_enabled: next } });
      if (!snap?.summary || snap === latestSnapshot || snap.operation?.ok === false || snap?.isError === true) {
        throw new Error(snap?.operation?.error || snap?.error || "未收到设置保存结果");
      }
      renderDashboard(snap, { syncControls: true });
      showToast(next ? "已开启外部 Codex / API 蜂群引擎" : "已切换为纯 Antigravity 原生蜂群模式");
    } catch (err) {
      el.checked = previous;
      showToast("⚠️ 保存 Codex 引擎开关失败" + (err?.message ? "：" + err.message : ""));
    } finally {
      restoreWriteControlState(el);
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

  document.getElementById("autoAdvisorChk").addEventListener("change", async (ev) => {
    const el = ev.target;
    const next = el.checked;
    const previous = !next;
    el.disabled = true;
    try {
      const snap = await callServerTool("app_update_settings", { settings: { auto_advisor_enabled: next } });
      if (!snap?.summary || snap === latestSnapshot || snap.operation?.ok === false || snap?.isError === true) {
        throw new Error(snap?.operation?.error || snap?.error || "未收到设置保存结果");
      }
      renderDashboard(snap, { syncControls: true });
      showToast(next ? "✓ 已开启自动顾问把关" : "✓ 已关闭自动顾问把关（仅保留手动请示）");
    } catch (err) {
      el.checked = previous;
      updateAdvisorAutoStatus(latestSnapshot?.settings || { auto_advisor_enabled: previous });
      showToast("⚠️ 保存自动顾问开关失败" + (err?.message ? "：" + err.message : ""));
    } finally {
      restoreWriteControlState(el);
    }
  });

  function parseAdvisorMaxCalls(raw) {
    const val = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isInteger(val) || val < 1 || val > 50) {
      showToast("⚠️ 每项目 5h 调用上限必须为 1 到 50 之间的整数");
      return null;
    }
    return val;
  }

  document.getElementById("advisorMaxCallsInput").addEventListener("change", async (ev) => {
    const el = ev.target;
    const previous = String(latestSnapshot?.settings?.advisor_max_calls_per_5h ?? 3);
    const val = parseAdvisorMaxCalls(el.value);
    if (val === null) {
      el.value = previous;
      return;
    }
    el.disabled = true;
    try {
      const snap = await callServerTool("app_update_settings", { settings: { advisor_max_calls_per_5h: val } });
      if (!snap?.summary || snap === latestSnapshot || snap.operation?.ok === false || snap?.isError === true) {
        throw new Error(snap?.operation?.error || snap?.error || "未收到设置保存结果");
      }
      renderDashboard(snap, { syncControls: true });
      showToast(`✓ 顾问每项目 5h 调用上限已设为 ${val} 次`);
    } catch (err) {
      el.value = previous;
      showToast("⚠️ 保存顾问调用上限失败" + (err?.message ? "：" + err.message : ""));
    } finally {
      restoreWriteControlState(el);
    }
  });

  document.getElementById("advisorModelSelect").addEventListener("change", async (ev) => {
    const el = ev.target;
    const advisor = parseModelSelection("advisorModelSelect");
    el.disabled = true;
    try {
      const snap = await callServerTool("app_update_settings", {
        settings: { advisor_slot_id: advisor.slotId, advisor_model: advisor.model }
      });
      if (!snap?.summary || snap === latestSnapshot || snap.operation?.ok === false || snap?.isError === true) {
        throw new Error(snap?.operation?.error || snap?.error || "未收到设置保存结果");
      }
      renderDashboard(snap, { syncControls: true });
      showToast(advisor.model ? `✓ 已选定顾问模型：${advisor.model}` : "✓ 已清空顾问模型");
    } catch (err) {
      renderAdvisorModelSelect(latestSnapshot?.model_options, latestSnapshot?.settings || {});
      updateAdvisorAutoStatus(latestSnapshot?.settings || {});
      showToast("⚠️ 保存顾问模型失败" + (err?.message ? "：" + err.message : ""));
    } finally {
      restoreWriteControlState(el);
    }
  });

  document.getElementById("saveStrategyBtn").addEventListener("click", async () => {
    const maxCalls = parseAdvisorMaxCalls(document.getElementById("advisorMaxCallsInput").value);
    if (maxCalls === null) return;
    const w = parseModelSelection("workModelSelect", "workCustomInput");
    const r = parseModelSelection("reviewModelSelect", "reviewCustomInput");
    const advisor = parseModelSelection("advisorModelSelect");
    const useDefaultForCodex = w.isAuto && (r.isAuto || r.slotId === "antigravity" || r.slotId === "agy");
    const wEffort = document.getElementById("workEffortSelect").value;
    const rEffort = document.getElementById("reviewEffortSelect").value;
    const rawPar = parseInt(document.getElementById("maxParallelSelect").value, 10);
    const maxPar = Number.isFinite(rawPar) && rawPar >= 0 ? rawPar : 0;
    const mustConsultProjects = parseMustConsultProjects(document.getElementById("mustConsultProjectsInput").value);

    const patch = {
      use_cli_default_model: useDefaultForCodex,
      work_slot_id: w.slotId,
      work_model: w.model || (latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.work_model : ""),
      work_reasoning_effort: wEffort,
      review_slot_id: r.slotId,
      review_model: r.model || (latestSnapshot && latestSnapshot.settings ? latestSnapshot.settings.review_model : ""),
      review_reasoning_effort: rEffort,
      advisor_slot_id: advisor.slotId,
      advisor_model: advisor.model,
      advisor_max_calls_per_5h: maxCalls,
      must_consult_projects: mustConsultProjects,
      service_tier: document.getElementById("serviceTierSelect").value,
      max_parallel_workers: maxPar,
      require_state_doc: document.getElementById("requireStateDocChk").checked,
      allow_nested_subagents: document.getElementById("allowNestedChk").checked,
      inject_guardrails: document.getElementById("injectGuardrailsChk").checked
    };
    const snap = await callServerTool("app_update_settings", { settings: patch });
    if (!snap?.summary || snap === latestSnapshot || snap.operation?.ok === false || snap?.isError === true) {
      showToast("⚠️ " + (snap?.operation?.error || snap?.error || "模型路由保存失败"));
      return;
    }
    renderDashboard(snap, { syncControls: true });
    showToast("✓ 全部模型路由与蜂群策略已保存生效");
  });

  document.getElementById("resetAutoModelsBtn").addEventListener("click", async () => {
    const snap = await callServerTool("app_update_settings", {
      settings: { use_cli_default_model: true, work_slot_id: "", review_slot_id: "" }
    });
    renderDashboard(snap, { syncControls: true });
    if (snap?.operation?.ok === false || snap?.isError === true) return;
    showToast("✓ 已恢复为自动跟随各槽位默认模型");
  });

  document.getElementById("refreshStrategyModelsBtn").addEventListener("click", async () => {
    const btn = document.getElementById("refreshStrategyModelsBtn");
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "刷新模型中...";
    try {
      const snap = await callServerTool("app_refresh_all", {});
      if (!snap || snap === latestSnapshot || snap?.isError === true) {
        showToast("⚠️ 刷新模型失败" + (snap?.operation?.error ? "：" + snap.operation.error : ""));
        return;
      }
      renderDashboard(snap, { syncControls: true });
      const count = Array.isArray(snap.model_options) ? snap.model_options.length : 0;
      showToast(`✓ 已刷新全部槽位与本机默认模型（共 ${count} 项可选）`);
    } catch (err) {
      showToast("⚠️ 刷新模型失败：" + (err?.message || "未知错误"));
    } finally {
      btn.textContent = orig;
      restoreWriteControlState(btn);
    }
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
      if (snap?.operation?.ok === false || snap?.isError === true) return;
      showToast("✓ 已切换预设：" + label);
    });
  });

  function selectedAgyModel(selectId) {
    const value = document.getElementById(selectId).value;
    return value.startsWith("agy::") ? value.slice(5) : "";
  }

  async function consultAdvisor(execute) {
    const userGoal = document.getElementById("advisorGoalInput").value.trim();
    if (!userGoal) {
      showToast("⚠️ 请先填写顾问需要把关的目标");
      return;
    }
    const modelId = selectedAgyModel("advisorModelSelect");
    if (execute && !modelId) {
      showToast("⚠️ 请先在上方选择要使用的 Agy 顾问模型");
      return;
    }
    const consultBtn = document.getElementById("advisorConsultBtn");
    const copyBtn = document.getElementById("advisorCopyBriefBtn");
    consultBtn.disabled = copyBtn.disabled = true;
    try {
      const snap = await callServerTool("app_manage_tribody", {
        action: "consult_advisor", gate: document.getElementById("advisorGateType").value,
        user_goal: userGoal, verified_facts: document.getElementById("advisorFactsInput").value.trim(),
        option_a: document.getElementById("advisorOptAInput").value.trim(),
        option_b: document.getElementById("advisorOptBInput").value.trim(),
        override: document.getElementById("advisorOverrideChk").checked,
        execute, model_id: modelId, workspace_dir: getActiveWorkspacePath()
      });
      const op = snap?.operation;
      renderDashboard(snap, { silent: true });
      if (!op?.ok) {
        showToast("⚠️ " + (op?.error || op?.message || snap?.error || "未收到顾问关口操作结果"));
      } else if (op.skipped) {
        showToast("✓ 智能自判免把关（0 扣额）：" + (op.message || "常规任务无需请示顾问，勾选强制直请可覆盖"));
      } else if (execute) {
        showToast("✓ " + (op.message || "顾问简报已派发，可前往『账本与监控』查看"));
      } else if (op.brief) {
        const copied = await copyText(op.brief);
        showToast(copied ? "✓ " + (op.message || "已预留关口并复制极简简报") : "已预留关口，但复制极简简报失败");
      } else {
        showToast("⚠️ 已预留关口，但未收到极简简报");
      }
    } catch (err) {
      showToast("⚠️ " + (err?.message || "顾问关口请求失败"));
    } finally {
      consultBtn.disabled = copyBtn.disabled = false;
    }
  }

  document.getElementById("advisorConsultBtn").addEventListener("click", () => consultAdvisor(true));
  document.getElementById("advisorCopyBriefBtn").addEventListener("click", () => consultAdvisor(false));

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
    if (payload.slot_id === "agy") {
      const roleSelect = mode === "review" ? "reviewModelSelect" : "workModelSelect";
      const model = selectedAgyModel(roleSelect) || selectedAgyModel("advisorModelSelect");
      if (model) payload.model_override = model;
    }
    const snap = await callServerTool("app_run_direct_task", { payload });
    if (payload.slot_id === "agy" && !snap?.operation?.ok) {
      const message = snap?.operation?.error || snap?.error || "未收到 Agy 任务提交结果";
      document.getElementById("directRunHint").textContent = message;
      renderDashboard(snap, { silent: true });
      showToast("⚠️ " + message);
      return;
    }
    document.getElementById("directRunHint").textContent = "已提交，可在『账本与监控』查看详情";
    renderDashboard(snap);
    switchMainTab("tab-monitor");
  });
