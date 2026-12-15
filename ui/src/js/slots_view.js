  const lastRawSession = { inTok: 0, outTok: 0 };
  let baseIn = 0, baseOut = 0;
  try {
    const saved = JSON.parse(sessionStorage.getItem("swarm_session_tok_base"));
    if (Number.isSafeInteger(saved?.baseIn) && saved.baseIn >= 0 &&
        Number.isSafeInteger(saved.baseOut) && saved.baseOut >= 0) {
      baseIn = saved.baseIn;
      baseOut = saved.baseOut;
    }
  } catch (_) {} // 存储不可用或数据损坏时使用内存基线。

  function setSessionBase(inTok, outTok) {
    baseIn = inTok;
    baseOut = outTok;
    try {
      sessionStorage.setItem("swarm_session_tok_base", JSON.stringify({ baseIn, baseOut }));
    } catch (_) {}
  }

  const reduceKpiMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  function updateKpi(element, value) {
    const text = fmtTokens(value);
    if (element.textContent === text) return;
    element.textContent = text;
    if (!reduceKpiMotion?.matches) {
      element.animate?.({
        opacity: [0.55, 1],
        transform: ["translateY(3px)", "translateY(0)"]
      }, { duration: 200, easing: "ease-out" });
    }
  }

  const resetBtn = document.getElementById("resetSessionTokensBtn");
  function sessionResetReadOnly() {
    return document.body.classList.contains("lan-readonly") ||
      (typeof isReadOnlyLan !== "undefined" && isReadOnlyLan);
  }

  resetBtn.disabled = sessionResetReadOnly();
  resetBtn.addEventListener("click", () => {
    if (sessionResetReadOnly()) return;
    setSessionBase(lastRawSession.inTok, lastRawSession.outTok);
    updateKpi(document.getElementById("kpiSessionTotal"), 0);
    document.getElementById("kpiSessionInOut").textContent = "入 0 · 出 0";
    const rect = resetBtn.getBoundingClientRect();
    const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
    window.SwarmParticlesFX?.burst(cx, cy, { preset: "spark", count: 18 });
    if (typeof showToast === "function") showToast("已清零本轮实时 Token 计数");
  });

  function renderKpis(sum) {
    const rawIn = Number(sum.session_in_tokens) || 0;
    const rawOut = Number(sum.session_out_tokens) || 0;
    lastRawSession.inTok = rawIn;
    lastRawSession.outTok = rawOut;
    if (rawIn < baseIn || rawOut < baseOut) setSessionBase(0, 0);
    const dispIn = Math.max(0, rawIn - baseIn);
    const dispOut = Math.max(0, rawOut - baseOut);
    const dispTotal = dispIn + dispOut;
    resetBtn.disabled = sessionResetReadOnly();
    document.getElementById("aggCountLabel").textContent = `已汇总 ${sum.connected_slots}/${sum.total_slots} 个可用账号`;
    updateKpi(document.getElementById("kpiSessionTotal"), dispTotal);
    document.getElementById("kpiSessionInOut").textContent = `入 ${fmtTokens(dispIn)} · 出 ${fmtTokens(dispOut)}`;
    updateKpi(document.getElementById("kpiToday"), sum.today_tokens);
    updateKpi(document.getElementById("kpiWeek"), sum.week_tokens);
    updateKpi(document.getElementById("kpiLife"), sum.lifetime_tokens);
  }

  function fmtBalanceNum(val) {
    const num = Number(val);
    if (!Number.isFinite(num)) return "—";
    return num.toLocaleString("en-US", {
      useGrouping: false,
      minimumFractionDigits: Number.isInteger(num) ? 0 : 2,
      maximumFractionDigits: 4
    });
  }

  function fmtBalanceTime(ts) {
    return ts > 0
      ? new Date(ts * 1000).toLocaleTimeString("en-GB", { hour12: false })
      : "未查询";
  }

  function fmtResetCountdown(isoStr) {
    if (!isoStr) return "—";
    if (!/^\d{4}-\d{2}-\d{2}T/.test(isoStr)) return isoStr;
    const reset = Date.parse(isoStr);
    if (!Number.isFinite(reset)) return "—";
    const minutes = Math.max(0, Math.ceil((reset - Date.now()) / 60000));
    const hours = Math.floor(minutes / 60);
    if (hours >= 24) return `${Math.floor(hours / 24)}d ${hours % 24}h`;
    return hours ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
  }

  function renderTribodyQuotaStrip(snap) {
    const tb = snap.tribody || {};
    const qs = tb.quotas || {};
    const rt = tb.routing || {};
    const gates = tb.gates || {};
    document.getElementById("triRoutingText").textContent = rt.summary || "等待同步三体真实额度...";
    const badge = document.getElementById("triRoutingBadge");
    badge.textContent = (rt.tier || "sync").toUpperCase();
    badge.classList.toggle("pill-green", rt.tier === "standard_3track");
    badge.classList.toggle("pill-amber", ["executor_recovery", "hub_thin", "advisor_breaker"].includes(rt.tier));

    const hub = qs.hub || {};
    const executor = qs.executor || {};
    const advisor = qs.advisor || {};
    const advUsed = Number.isFinite(gates.used) ? gates.used : 0;
    const advUsedPct = Number.isFinite(advisor.remaining_pct)
      ? `${Math.max(0, Math.min(100, 100 - Math.round(advisor.remaining_pct)))}%` : "--%";
    const pctText = pct => Number.isFinite(pct) ? `${Math.round(pct)}%` : "--%";
    const agyHint = q => {
      if (q.status === "unauthenticated") return "未登录 agy，请终端运行 agy 登录";
      if (q.status === "unavailable") return "未检测到 agy CLI";
      return "";
    };
    const windows = q => `5h ${pctText(q.five_hour_remaining_pct)} · 周 ${pctText(q.weekly_remaining_pct)}`;
    const rings = [
      { role: "Hub", name: "Gemini", quota: hub, hint: agyHint(hub),
        detail: windows(hub), foot: `重置 ${fmtResetCountdown(hub.resets_at)}` },
      { role: "Executor", name: "施工蜂群", quota: executor,
        detail: `槽位 ${executor.connected_slots ?? "--"}/${executor.total_slots ?? "--"} · 活跃 ${executor.active_tasks ?? "--"}`,
        foot: executor.remaining_pct == null ? "API 按量 / 待刷新"
          : `周余量 ${pctText(executor.remaining_pct)} · 重置 ${fmtResetCountdown(executor.resets_at)}` },
      { role: "Advisor", name: "Claude", quota: advisor, hint: agyHint(advisor),
        detail: windows(advisor),
        foot: `已调用 ${advUsed} 次 · 已用额度 ${advUsedPct}${gates.mode === "circuit_breaker" ? " · 低额熔断" : ""}` }
    ];
    const readings = document.querySelectorAll("#triPillBtn .tri-reading");
    const cards = rings.map(({ role, name, quota, hint, detail, foot }, i) => {
      const pct = hint ? null : quota.remaining_pct;
      const known = Number.isFinite(pct);
      const label = pctText(pct);
      const offset = 131.95 * (1 - (known ? pct : 0) / 100);
      readings[i].textContent = label;
      readings[i].setAttribute("aria-label", `${role} 额度 ${label}`);
      return `<div class="tri-ring-card">
        <svg viewBox="0 0 52 52" aria-hidden="true">
          <circle cx="26" cy="26" r="21" />
          <circle cx="26" cy="26" r="21" transform="rotate(-90 26 26)" stroke-dasharray="131.95" stroke-dashoffset="${offset}"${known && pct > 0 ? "" : ' visibility="hidden"'} />
          <text x="26" y="29" text-anchor="middle" font-size="11" font-weight="700">${label}</text>
        </svg>
        <div><strong>${role} · ${name}</strong><div class="card-meta">${esc(hint || detail)}</div>
          ${hint ? "" : `<div class="card-meta">${esc(foot)}</div>`}</div>
      </div>`;
    }).join("");
    document.getElementById("triRingsGrid").innerHTML = cards;
    document.getElementById("triPopoverRings").innerHTML = cards;
  }

  function renderSlots(slots, agyStatus = latestSnapshot?.agy_status) {
    const slotsEl = document.getElementById("slotsContainer");
    const slotSelect = document.getElementById("directSlotSelect");
    const prevSel = slotSelect.value;
    slotSelect.innerHTML = '<option value="auto">自动按策略 / 剩余配额最优分配</option>';

    for (const s of slots) {
      const isApiSlot = s.auth_mode === "openai_api" || s.auth_mode === "custom_api";
      const opt = document.createElement("option");
      opt.value = s.slot_id;
      if (isApiSlot) {
        let balanceSummary = {
          unlimited: "无限额",
          unsupported: "余额接口未开放",
          error: s.balance_text || "查询失败"
        }[s.balance_status] || "待刷新查询";
        if (s.balance_status === "ok") {
          const remVal = Number(s.balance_remaining ?? 0);
          const totVal = s.balance_total != null ? Number(s.balance_total) : null;
          const unit = s.balance_unit ? " " + s.balance_unit : "";
          balanceSummary = `余额 ${fmtBalanceNum(remVal)}${totVal != null && totVal > 0 ? " / " + fmtBalanceNum(totVal) : ""}${unit}`;
        }
        opt.textContent = `${s.display_name} (${s.plan_type || "API"}${s.api_model ? " · " + s.api_model : ""} · ${balanceSummary}${s.logged_in && s.balance_low ? " · 余额偏低" : ""})`;
      } else {
        opt.textContent = s.logged_in
          ? `${s.display_name} (${s.api_model ? s.api_model + " · " : ""}${s.weekly_remaining_pct}% 剩余)`
          : `${s.display_name} (未登录)`;
      }
      slotSelect.appendChild(opt);
    }
    const agyOpt = document.createElement("option");
    agyOpt.value = "agy";
    const agyLabel = agyStatus?.logged_in ? `${agyStatus.models?.length ?? 0} 个模型` : "未登录 agy";
    agyOpt.textContent = `Antigravity CLI · 本机 Agy 额度 (${agyLabel})`;
    slotSelect.appendChild(agyOpt);
    if (prevSel === "agy" || slots.some(slot => slot.slot_id === prevSel)) slotSelect.value = prevSel;
    slotsEl.innerHTML = slots.map(renderSlotCard).join("");
  }

  function syncOAuthCards(slots) {
    // Authorization completes outside the panel. Refresh only its OAuth card.
    for (const slot of slots) {
      const card = document.getElementById(`slot-${slot.slot_id}`);
      if (!card?.hasAttribute("data-oauth-connected")) continue;
      if (card.contains(document.activeElement) && document.activeElement?.matches(formControls)) continue;
      const displayedUrl = card.querySelector(".oauth-link-input")?.value || "";
      const pendingUrl = slot.logged_in ? "" : slot.pending_auth_url || "";
      if (card.dataset.oauthConnected !== String(Boolean(slot.logged_in)) || displayedUrl !== pendingUrl) {
        card.outerHTML = renderSlotCard(slot);
      }
    }
  }

  function renderSlotCard(s) {
    const isLoggedIn = Boolean(s.logged_in);
    const isApiSlot = s.auth_mode === "openai_api" || s.auth_mode === "custom_api";
    const isLow = Boolean(isApiSlot && isLoggedIn && s.balance_low);
    const rem = isLoggedIn ? Number(s.weekly_remaining_pct) || 0 : 0;
    const used = isLoggedIn ? Number(s.weekly_used_pct || 0) : 0;
    let apiBarPct = 100;
    let barCls = "";
    const titleSuffix = isLoggedIn && s.email ? ` (${esc(s.email)})` : "";
    let quotaLine;
    if (isApiSlot) {
      let balancePart;
      switch (s.balance_status) {
        case "ok": {
          const remVal = Number(s.balance_remaining ?? 0);
          const totVal = s.balance_total != null ? Number(s.balance_total) : null;
          const unit = s.balance_unit ? " " + esc(s.balance_unit) : "";
          balancePart = totVal != null && totVal > 0
            ? `余额 <strong>${fmtBalanceNum(remVal)}</strong> / ${fmtBalanceNum(totVal)}${unit}`
            : `余额 <strong>${fmtBalanceNum(remVal)}</strong>${unit}`;
          apiBarPct = totVal != null && totVal > 0
            ? Math.max(0, Math.min(100, Math.round((remVal / totVal) * 1000) / 10))
            : (remVal > 0 ? 100 : 0);
          break;
        }
        case "unlimited":
          balancePart = "额度 <strong>无限额</strong>";
          break;
        case "unsupported":
          balancePart = "额度 <span>余额接口未开放</span>";
          barCls = "muted";
          break;
        case "error":
          balancePart = `额度 <span style="color:var(--amber);">${esc(s.balance_text || "查询失败")}</span>`;
          barCls = "muted";
          break;
        default:
          balancePart = "额度 <span>待刷新查询</span>";
          barCls = "muted";
      }
      const checkedTimeStr = fmtBalanceTime(s.balance_updated_at || s.last_checked_at);
      const modelsCnt = (s.available_models || []).length;
      quotaLine = `端点 <span class="code-chip">${esc(s.api_base_url || "https://api.openai.com/v1")}</span> · Key <span class="code-chip">${esc(s.api_key_masked || "未设置")}</span> · 可用模型 <strong>${modelsCnt}</strong> 个${isLoggedIn ? " · API 按量计费" : ""} · ${balancePart} · 查询于 ${esc(checkedTimeStr)}${s.last_error ? ` · <span style="color:var(--red-text);">异常：${esc(s.last_error)}</span>` : ""}`;
    } else {
      const oauthModelsCnt = (s.available_models || []).length;
      quotaLine = isLoggedIn
        ? `${esc(s.email || s.codex_home)} · 可用模型 <strong>${oauthModelsCnt}</strong> 个 · 周配额剩余 <strong>${rem}%</strong> (已用 ${used}%) · 重置 ${esc(s.weekly_resets_at || "未知")}`
        : `尚未登录 ChatGPT / Codex 账号 · 目录 <span class="code-chip">${esc(s.codex_home)}</span>`;
    }
    const barWidth = isApiSlot ? apiBarPct : Math.max(0, Math.min(100, rem));
    const sessTot = Number(s.session_in_tokens || 0) + Number(s.session_out_tokens || 0);
    const pendingUrl = (!isApiSlot && !isLoggedIn) ? (s.pending_auth_url || "") : "";
    const apiModelList = Array.from(new Set([s.api_model, ...(s.available_models || [])].filter(m => m && m !== "cli-default")));
    const apiModelBarHtml = isApiSlot ? `
      <div class="api-model-bar">
        <label class="card-meta" for="slot-model-${esc(s.slot_id)}">默认模型</label>
        <select id="slot-model-${esc(s.slot_id)}" data-slot-model-select="${esc(s.slot_id)}">
          ${apiModelList.length
            ? apiModelList.map(m => `<option value="${esc(m)}" ${m === s.api_model ? "selected" : ""}>${esc(m)}</option>`).join("")
            : '<option value="">点击「刷新模型」拉取</option>'}
        </select>
        <button class="btn-sm" data-slot-act="fetch_models" data-sid="${esc(s.slot_id)}">刷新模型</button>
        <button class="btn-sm" data-edit-api-slot="${esc(s.slot_id)}">编辑配置</button>
      </div>
    ` : (isLoggedIn ? `
      <div class="api-model-bar">
        <label class="card-meta" for="slot-model-${esc(s.slot_id)}">默认模型</label>
        <select id="slot-model-${esc(s.slot_id)}" data-slot-model-select="${esc(s.slot_id)}">
          <option value="cli-default" ${!s.api_model || s.api_model === "cli-default" ? "selected" : ""}>跟随 CLI 默认${apiModelList.length ? "" : "（点右侧刷新模型）"}</option>
          ${apiModelList.map(m => `<option value="${esc(m)}" ${m === s.api_model ? "selected" : ""}>${esc(m)}</option>`).join("")}
        </select>
        <button class="btn-sm" data-slot-act="fetch_models" data-sid="${esc(s.slot_id)}">刷新模型</button>
      </div>
    ` : "");

    const oauthBoxHtml = pendingUrl ? `
      <div class="oauth-link-box">
        <span class="pill pill-blue">等待指纹浏览器授权 · 本地回调 127.0.0.1:1455 已就绪</span>
        <div class="oauth-link-row">
          <input type="text" class="oauth-link-input" aria-label="OAuth 登录链接" readonly value="${esc(pendingUrl)}" onclick="this.select()" />
          <button class="btn-primary" data-copy-url="${esc(pendingUrl)}"><svg class="icon" aria-hidden="true"><use href="#icon-copy"/></svg>Copy Link</button>
          <button data-slot-act="cancel_login" data-sid="${esc(s.slot_id)}">取消</button>
        </div>
      </div>
    ` : "";
    const status = isApiSlot ? (isLoggedIn ? "已接入" : "未配置") : (isLoggedIn ? "已登录" : "未登录");

    return `
      <div class="slot-card${isLow ? " low-balance" : ""}" id="slot-${esc(s.slot_id)}" ${isApiSlot ? "" : `data-oauth-connected="${isLoggedIn}"`}>
        <div class="slot-top">
          <span class="slot-icon ${isApiSlot ? "api" : ""}"><svg class="icon" aria-hidden="true"><use href="#icon-${isApiSlot ? "api" : "user"}"/></svg></span>
          <span class="slot-name">${esc(s.display_name)}${titleSuffix}</span>
          <span class="pill">${esc(s.plan_type || (isApiSlot ? "API" : "OAuth"))}</span>
          ${s.is_default ? '<span class="pill">默认</span>' : ""}
          ${s.active_tasks > 0 ? `<span class="pill pill-amber">运行中 ${s.active_tasks}</span>` : ""}
          ${isLow ? '<span class="pill pill-red">余额偏低</span>' : ""}
          <span class="slot-status"><span class="status-dot ${isLoggedIn ? "online" : ""}" aria-hidden="true"></span>${status}</span>
        </div>
        <div class="slot-quota-text">${quotaLine}</div>
        <div class="progress-track" role="progressbar" aria-label="${isApiSlot ? "API 余额剩余" : "周配额剩余"}" aria-valuenow="${barWidth}">
          <div class="progress-fill${barCls ? " " + barCls : ""}${isLow ? " low" : ""}" style="width:${barWidth}%${isLow && apiBarPct === 0 ? ";min-width:3px" : ""}"></div>
        </div>
        <div class="slot-bottom">
          <div class="slot-btns">
            ${!s.is_default ? `<button data-slot-act="set_default" data-sid="${esc(s.slot_id)}">设为默认</button>` : ""}
            ${isApiSlot
              ? `<button data-slot-act="refresh" data-sid="${esc(s.slot_id)}">刷新 / 查余额</button>`
              : isLoggedIn
                ? `<button data-slot-act="logout" data-sid="${esc(s.slot_id)}">退出登录</button>`
                : `<button data-slot-act="login_link" data-sid="${esc(s.slot_id)}"><svg class="icon" aria-hidden="true"><use href="#icon-copy"/></svg>复制登录链接</button>
                   <button data-slot-act="login" data-sid="${esc(s.slot_id)}">浏览器登录</button>`}
            ${isApiSlot ? "" : `<button data-slot-act="refresh" data-sid="${esc(s.slot_id)}">刷新配额</button>`}
            ${!s.is_builtin_default ? `<button class="btn-danger" data-slot-act="remove" data-sid="${esc(s.slot_id)}">移除槽位</button>` : ""}
          </div>
          <div class="slot-metrics">实时 ${fmtTokens(sessTot)} · 7 天 ${fmtTokens(s.week_tokens)} · 今日 ${fmtTokens(s.today_tokens)} · 累计 ${fmtTokens(s.lifetime_tokens)}</div>
        </div>
        ${apiModelBarHtml}
        ${oauthBoxHtml}
      </div>
    `;
  }

  // ---------------- Tab 1: API & OAuth Onboarding ----------------
  function populateFetchedModelsSelect(models, preferModel) {
    fetchedApiModelsCache = Array.isArray(models) ? models : [];
    const sel = document.getElementById("apiFetchedModelSelect");
    document.getElementById("apiModelsCountLabel").textContent = `${fetchedApiModelsCache.length} 个`;
    if (!fetchedApiModelsCache.length) {
      sel.innerHTML = '<option value="">-- 暂未获取到模型，可在右侧手填 --</option>';
      return;
    }
    sel.innerHTML = fetchedApiModelsCache.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
    const chosen = (preferModel && fetchedApiModelsCache.includes(preferModel)) ? preferModel : fetchedApiModelsCache[0];
    sel.value = chosen;
    document.getElementById("apiModelInput").value = chosen;
  }

  document.getElementById("apiAuthMode").addEventListener("change", (ev) => {
    const mode = ev.target.value;
    const baseInput = document.getElementById("apiBaseUrl");
    if (mode === "openai_api") {
      if (!baseInput.value.trim()) baseInput.value = "https://api.openai.com/v1";
      baseInput.placeholder = "https://api.openai.com/v1";
    } else {
      if (baseInput.value.trim() === "https://api.openai.com/v1") baseInput.value = "";
      baseInput.placeholder = "例如: https://your-relay.com/v1";
    }
  });

  document.getElementById("toggleApiKeyVisBtn").addEventListener("click", () => {
    const inp = document.getElementById("apiKeyInput");
    const btn = document.getElementById("toggleApiKeyVisBtn");
    inp.type = inp.type === "password" ? "text" : "password";
    btn.textContent = inp.type === "password" ? "显示" : "隐藏";
  });

  document.getElementById("apiFetchedModelSelect").addEventListener("change", (ev) => {
    if (ev.target.value) document.getElementById("apiModelInput").value = ev.target.value;
  });

  document.getElementById("fetchApiModelsBtn").addEventListener("click", async () => {
    const btn = document.getElementById("fetchApiModelsBtn");
    const hint = document.getElementById("apiFetchHint");
    const authMode = document.getElementById("apiAuthMode").value;
    const baseUrl = document.getElementById("apiBaseUrl").value.trim() || (authMode === "openai_api" ? "https://api.openai.com/v1" : "");
    const apiKey = document.getElementById("apiKeyInput").value.trim();
    const slotId = document.getElementById("apiSlotId").value.trim().toLowerCase();

    btn.disabled = true;
    btn.textContent = "拉取中...";
    hint.textContent = "正在请求 /models 端点...";
    try {
      const snap = await callServerTool("app_fetch_api_models", {
        auth_mode: authMode,
        base_url: baseUrl,
        api_key: apiKey,
        slot_id: slotId
      });
      renderDashboard(snap);
      const op = snap && snap.operation ? snap.operation : {};
      if (op.ok && Array.isArray(op.models)) {
        populateFetchedModelsSelect(op.models, document.getElementById("apiModelInput").value.trim());
        hint.textContent = `✓ 已获取 ${op.models.length} 个模型`;
      } else {
        hint.textContent = `⚠️ ${op.error || "获取失败"}`;
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "获取对应模型";
    }
  });

  document.getElementById("saveApiSlotBtn").addEventListener("click", async () => {
    const authMode = document.getElementById("apiAuthMode").value;
    const slotId = document.getElementById("apiSlotId").value.trim().toLowerCase();
    const displayName = document.getElementById("apiDisplayName").value.trim();
    const apiBaseUrl = document.getElementById("apiBaseUrl").value.trim() || (authMode === "openai_api" ? "https://api.openai.com/v1" : "");
    const apiKey = document.getElementById("apiKeyInput").value.trim();
    const apiModel = document.getElementById("apiModelInput").value.trim();

    if (!slotId) {
      showToast("请填写槽位 ID（如 relay-api 或 openai-api）");
      return;
    }
    const payload = {
      slot_id: slotId,
      display_name: displayName,
      auth_mode: authMode,
      api_base_url: apiBaseUrl,
      api_key: apiKey,
      api_model: apiModel
    };
    if (fetchedApiModelsCache.length) payload.available_models = fetchedApiModelsCache;
    const snap = await callServerTool("app_save_api_slot", payload);
    renderDashboard(snap, { syncControls: true });
    if (snap && snap.operation && snap.operation.ok) {
      document.getElementById("apiKeyInput").value = "";
      document.getElementById("apiKeyHint").textContent = "（已保存，再次编辑留空即可沿用）";
    }
  });

  async function handleAddOAuthSlot(loginMode) {
    const sid = document.getElementById("newSlotId").value.trim().toLowerCase();
    const sname = document.getElementById("newSlotName").value.trim();
    if (!sid) {
      showToast("请先填写账号槽位 ID（如 pro-slot-2）");
      return;
    }
    let snap = await callServerTool("app_manage_slot", { action: "add", slot_id: sid, display_name: sname });
    document.getElementById("newSlotId").value = "";
    document.getElementById("newSlotName").value = "";
    if (loginMode && !(snap.operation && snap.operation.error)) {
      snap = await callServerTool("app_manage_slot", { action: loginMode, slot_id: sid });
    }
    renderDashboard(snap, { syncControls: true });
    if (snap && snap.operation && snap.operation.auth_url) {
      const copied = await copyText(snap.operation.auth_url);
      if (copied) showToast("✓ OAuth 登录链接已复制到剪贴板，请粘贴到指纹浏览器打开");
    }
  }

  document.getElementById("addSlotBtn").addEventListener("click", () => handleAddOAuthSlot(""));
  document.getElementById("addAndCopyLinkBtn").addEventListener("click", () => handleAddOAuthSlot("login_link"));
  document.getElementById("addAndLoginSlotBtn").addEventListener("click", () => handleAddOAuthSlot("login"));

  // ---------------- Slot List Interactions ----------------
  document.getElementById("slotsContainer").addEventListener("change", async (ev) => {
    const sel = ev.target.closest("select[data-slot-model-select]");
    if (!sel || !sel.value) return;
    const snap = await callServerTool("app_manage_slot", {
      action: "update_model",
      slot_id: sel.dataset.slotModelSelect,
      model: sel.value
    });
    renderDashboard(snap, { syncControls: true });
  });

  document.getElementById("slotsContainer").addEventListener("click", async (ev) => {
    const editBtn = ev.target.closest("button[data-edit-api-slot]");
    if (editBtn) {
      const sid = editBtn.dataset.editApiSlot;
      const slot = latestSnapshot && (latestSnapshot.slots || []).find(x => x.slot_id === sid);
      if (slot) {
        switchSubTab("sub-api");
        document.getElementById("apiAuthMode").value = slot.auth_mode === "openai_api" ? "openai_api" : "custom_api";
        document.getElementById("apiSlotId").value = slot.slot_id;
        document.getElementById("apiDisplayName").value = slot.display_name || "";
        document.getElementById("apiBaseUrl").value = slot.api_base_url || "";
        document.getElementById("apiKeyInput").value = "";
        document.getElementById("apiKeyHint").textContent = slot.has_api_key ? `（已存 ${slot.api_key_masked}，留空沿用）` : "";
        populateFetchedModelsSelect(slot.available_models || [], slot.api_model || "");
        if (slot.api_model) document.getElementById("apiModelInput").value = slot.api_model;
        document.getElementById("onboardCard").scrollIntoView({ behavior: "smooth", block: "center" });
        showToast(`已载入槽位 '${slot.display_name}' 到下方配置区`);
      }
      return;
    }
    const copyBtn = ev.target.closest("button[data-copy-url]");
    if (copyBtn) {
      const ok = await copyText(copyBtn.dataset.copyUrl);
      showToast(ok ? "✓ OAuth 登录链接已复制到剪贴板，请粘贴到指纹浏览器打开" : "请点击左侧输入框按 Ctrl+C 复制");
      return;
    }
    const btn = ev.target.closest("button[data-slot-act]");
    if (!btn) return;
    const act = btn.dataset.slotAct;
    const sid = btn.dataset.sid;
    const originalContent = btn.innerHTML;
    if (act === "login_link" || act === "login") {
      btn.disabled = true;
      btn.textContent = "生成链接中...";
    } else if (act === "fetch_models" || act === "refresh") {
      btn.disabled = true;
      btn.textContent = act === "fetch_models" ? "刷新模型中..." : "刷新中...";
    }
    try {
      const snap = await callServerTool("app_manage_slot", { action: act, slot_id: sid });
      renderDashboard(snap, { syncControls: true });
      if (snap && snap.operation && snap.operation.auth_url) {
        const ok = await copyText(snap.operation.auth_url);
        showToast(ok
          ? "✓ OAuth 登录链接已复制到剪贴板（未弹本机浏览器），请粘贴到指纹浏览器打开"
          : "已生成登录链接，请点下方『Copy Link』复制");
      }
    } finally {
      btn.disabled = false;
      if (act === "login_link" || act === "login" || act === "fetch_models" || act === "refresh") {
        btn.innerHTML = originalContent;
      }
    }
  });

