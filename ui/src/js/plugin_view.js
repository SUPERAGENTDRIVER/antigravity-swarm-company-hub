  // Plugin inventory is loaded on first use. Only a running operation needs polling.
  (() => {
    const list = document.getElementById("skillPacksList");
    const status = document.getElementById("skillPacksStatus");
    const refresh = document.getElementById("refreshSkillPacksBtn");
    const readOnlyHint = document.getElementById("skillPacksReadOnly");
    const readOnlyMessage = "当前为局域网只读监工模式，插件与技能管理仅限本机操作。";
    const expanded = new Map();
    let active = false;
    let busy = false;
    let categories = null;
    let operationId = null;
    let pollTimer = null;

    function isReadOnly() {
      return window.__lanInfo?.client_read_only === true || document.body.classList.contains("lan-readonly");
    }

    async function callPluginApi(args, timeoutMs = 8000) {
      if (transportMode === "mcp_app") {
        return callServerTool("app_manage_tribody", args, timeoutMs);
      }
      if (transportMode !== "http") throw new Error("尚未连接后端，请稍后刷新状态。");

      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), timeoutMs);
      try {
        const response = await fetch("/api/tool", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: "app_manage_tribody", arguments: args }),
          signal: controller.signal
        });
        const json = await response.json();
        const result = json.structuredContent || json;
        if (!response.ok) throw new Error(result.error || "HTTP " + response.status);
        return result;
      } finally {
        clearTimeout(timeout);
      }
    }

    function updateControls() {
      const readOnly = isReadOnly();
      readOnlyHint.classList.toggle("visible", readOnly);
      refresh.disabled = readOnly || busy || !!operationId;
      list.querySelectorAll("[data-write-action]").forEach(button => {
        button.disabled = readOnly || busy || !!operationId;
      });
    }

    function showStatus(message, error = false) {
      status.textContent = message;
      status.classList.toggle("error", error);
    }

    function writeButton(label, enabled, title) {
      return `<button type="button" data-write-action data-enable="${enabled}"
        class="${enabled ? "pack-enable" : "btn-danger"}" aria-label="${esc(label)} · ${esc(title)}">${esc(label)}</button>`;
    }

    function groupControls(category) {
      if (category.locked) return '<span class="pill pill-blue">🔒 常开保护</span>';
      if (category.state === "partial") {
        return writeButton("全部开启", true, category.title) + writeButton("全部关闭", false, category.title);
      }
      if (category.state === "on") return writeButton("一键关闭整组", false, category.title);
      if (category.state === "off") {
        return '<span class="pill">已休眠</span>' + writeButton("一键开启整组", true, category.title);
      }
      return "";
    }

    function foldLabel(open, count) {
      return `${open ? "▴ 收起细分" : "▾ 展开细分"} (${count})`;
    }

    function renderItem(item, index, locked) {
      const control = locked || item.locked
        ? '<span class="pill pill-blue">🔒 外部托管/保护</span>'
        : writeButton(item.enabled ? "关闭" : "开启", !item.enabled, item.title);
      const desc = item.desc === item.title ? "可单独切换，也可随分类一起开关" : item.desc;
      return `<div class="pack-row" data-item="${index}">
        <div class="pack-summary">
          <div class="pack-heading"><strong>${esc(item.title)}</strong>
            <span class="pill">${esc(item.skill_count)} 个技能</span>
          </div>
          <p>${esc(desc)}</p>
        </div>
        <div class="pack-actions">
          <span class="pill ${item.enabled ? "pill-green" : ""}">${item.enabled ? "已开启" : "已关闭"}</span>
          ${control}
        </div>
      </div>`;
    }

    function renderCategories() {
      list.innerHTML = categories.map((category, index) => {
        const open = expanded.get(category.id) ?? (category.expanded_by_default === true);
        const items = category.items;
        const partial = category.state === "partial";
        const on = category.state === "on";
        const label = partial ? "部分开启" : on ? "已开启" : "已关闭";
        const tone = partial ? "pill-amber" : on ? "pill-green" : "";
        return `<section class="card" data-category="${index}">
          <div class="pack-row">
            <div class="pack-summary">
              <div class="pack-heading"><strong>${esc(category.icon)} ${esc(category.title)}</strong>
                <span class="pill pack-count ${tone}">${esc(category.enabled_count)}/${esc(category.total_count)} ${label}</span>
              </div>
              <p>${esc(category.subtitle)}</p>
            </div>
            <div class="pack-actions">
              ${groupControls(category)}
              <button type="button" class="pack-fold" aria-expanded="${open}" aria-controls="pack-items-${index}">
                ${foldLabel(open, items.length)}
              </button>
            </div>
          </div>
          <div class="pack-items" id="pack-items-${index}" ${open ? "" : "hidden"}>
            ${items.map((item, i) => renderItem(item, i, category.locked)).join("") || "暂无细分项"}
          </div>
        </section>`;
      }).join("") || "暂无插件与技能";
    }

    list.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button || button.disabled) return;
      const card = button.closest("[data-category]");
      const category = categories[card.dataset.category];
      if (button.classList.contains("pack-fold")) {
        const items = card.querySelector(".pack-items");
        const open = items.hidden;
        expanded.set(category.id, open);
        items.hidden = !open;
        button.setAttribute("aria-expanded", String(open));
        button.textContent = foldLabel(open, category.items.length);
        return;
      }
      const row = button.closest("[data-item]");
      const target = row ? category.items[row.dataset.item] : category;
      if (!target.locked) applyPack(target.id, button.dataset.enable === "true", category);
    });

    async function runRequest(request) {
      if (!active || busy) return;
      busy = true;
      updateControls();
      try {
        const result = await request();
        if (!result?.ok) throw new Error(result?.error || result?.operation?.error || "请求失败，请刷新状态。");
        if (result.status === "running" && result.operation_id) {
          operationId = result.operation_id;
          const progress = result.total_count == null ? "" : ` · ${result.completed_count}/${result.total_count}`;
          showStatus((result.message || "正在切换插件与技能") + progress);
          if (active) pollTimer = setTimeout(pollStatus, 1000);
          return;
        }
        if (!["completed", "failed"].includes(result.status) || !Array.isArray(result.categories)) {
          throw new Error("未收到插件分类，请刷新状态。");
        }
        operationId = null;
        categories = result.categories;
        renderCategories();
        const failed = result.status === "failed";
        const message = result.updated_at
          ? "状态更新于 " + new Date(result.updated_at * 1000).toLocaleTimeString("zh-CN")
          : result.message;
        showStatus(result.error || message || (failed ? "切换失败" : "状态已更新"), failed);
      } catch (error) {
        operationId = null;
        showStatus(error.name === "AbortError" ? "请求超时，请刷新状态。" : error.message, true);
      } finally {
        busy = false;
        updateControls();
      }
    }

    function loadInventory(forceRefresh) {
      if (isReadOnly()) {
        updateControls();
        return showStatus(readOnlyMessage, false);
      }
      if (busy || operationId || !active) return;
      showStatus("正在读取插件与技能状态…");
      runRequest(() => callPluginApi({ action: "pack_inventory", override: forceRefresh }));
    }

    function pollStatus() {
      pollTimer = null;
      if (!active || !operationId) return;
      runRequest(() => callPluginApi({ action: "pack_status", operation_id: operationId }));
    }

    function applyPack(targetId, enabled, category) {
      if (!active || busy || operationId || isReadOnly() || category.locked) return;
      if (!enabled && category.confirm_hint && !window.confirm(category.confirm_hint)) return;
      showStatus("正在提交切换请求…");
      runRequest(() => callPluginApi({ action: "pack_apply", target_id: targetId, enabled }));
    }

    refresh.addEventListener("click", () => loadInventory(true));
    window.onPluginTabActivated = () => {
      if (active) return;
      active = true;
      updateControls();
      if (isReadOnly()) return showStatus(readOnlyMessage, false);
      if (busy) return;
      if (operationId) pollStatus();
      else if (!categories) loadInventory(false);
    };
    window.onPluginTabDeactivated = () => {
      active = false;
      clearTimeout(pollTimer);
      pollTimer = null;
    };
  })();
