/* Derived from AFangTeam/TriBody-Agents (MIT License, Copyright (c) 2026 AFangTeam) */
function createOrbitController({ canvas, detailEl, pauseBtn, resetBtn, onSelectTask, onOpenTranscript } = {}) {
  const ctx = canvas && canvas.getContext && canvas.getContext("2d");
  const bases = { hub: [0, -42, 8], executor: [112, 0, -34], advisor: [-62, 105, 24] };
  const fallback = { hub: "#5489ff", executor: "#22b898", advisor: "#d78051" };
  let nodes = [], links = [], events = [], theme = "dark", yaw = -.22, pitch = -.12, zoom = 1;
  let paused = false, frame = 0, lastFrame = 0, reset = null, width = 0, height = 0;
  let hits = [], selected = null, observer = null, dragging = null;
  const oldTouchAction = canvas && canvas.style ? canvas.style.touchAction : "";
  const now = () => typeof performance !== "undefined" ? performance.now() : Date.now();
  const escText = value => {
    const text = String(value == null ? "" : value);
    if (typeof esc === "function") { try { return esc(text); } catch (_) {} }
    return text.replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]);
  };
  const visible = () => !!canvas && !document.hidden && canvas.offsetParent !== null;
  const nodeById = id => nodes.find(node => node.id === id);
  const animating = () => !!reset || (nodes.length > 0 && (!paused ||
    nodes.some(node => node.active || (node.satellites || []).length) ||
    links.some(link => link.active) || events.some(event => event.active)));
  function wake() {
    if (!ctx || !visible()) return;
    if (!frame) frame = requestAnimationFrame(tick);
  }
  function project(point) {
    const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
    const x = point[0] * cy + point[2] * sy;
    const z = -point[0] * sy + point[2] * cy;
    const y = point[1] * cp - z * sp;
    const depth = point[1] * sp + z * cp;
    const scale = Math.min(width, height) / 440 * zoom * 440 / (440 + depth);
    return { x: width / 2 + x * scale, y: height * .53 - y * scale, z: depth, scale };
  }
  function color(node) { return node.color || fallback[node.id] || "#6688aa"; }
  function baseOf(node) { return bases[node.id] || [0, 0, 0]; }
  function nodePoint(node) { return project(baseOf(node)); }
  function drawSky() {
    ctx.clearRect(0, 0, width, height);
    const x = width / 2, y = height * .53, r = Math.min(width, height) * .5;
    const halo = ctx.createRadialGradient(x, y, 0, x, y, r);
    halo.addColorStop(0, theme === "light" ? "rgba(52,100,214,0.05)" : "rgba(65,118,237,0.09)");
    halo.addColorStop(1, "rgba(52,100,214,0)");
    ctx.fillStyle = halo;
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fill();
  }
  function drawStandby() {
    ctx.save();
    ctx.translate(width / 2, height / 2);
    const r = Math.min(width * .43, height * .61);
    ctx.strokeStyle = theme === "light" ? "#5273a1" : "#97b9e8";
    ctx.lineWidth = .85;
    ctx.setLineDash([3, 5]);
    for (let i = -1; i <= 1; i++) {
      ctx.globalAlpha = .23 - Math.abs(i) * .06;
      ctx.beginPath();
      ctx.ellipse(0, 0, r * (.89 + i * .11), r * (.49 - i * .08), i * .38, 0, Math.PI * 2);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
    ctx.font = "500 13px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = theme === "light" ? "#526886" : "#adbed5";
    ctx.fillText("天体星象仪待命 · 等待三体协同信号", 0, 0, Math.max(1, width - 18));
    ctx.restore();
  }
  function drawCompass() {
    const rx = Math.min(width * .43, height * .59) * zoom;
    const ry = rx * (.51 - Math.sin(pitch) * .19);
    ctx.save();
    ctx.translate(width / 2, height * .53);
    ctx.strokeStyle = theme === "light" ? "#496b99" : "#94b6e4";
    ctx.fillStyle = theme === "light" ? "#4a607d" : "#adc0d9";
    ctx.font = "10px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.lineWidth = .8;
    ctx.globalAlpha = .24;
    ctx.beginPath();
    ctx.ellipse(0, 0, rx, ry, 0, 0, Math.PI * 2);
    ctx.stroke();
    for (let deg = 0; deg < 360; deg += 15) {
      const a = deg * Math.PI / 180 - yaw, x = Math.cos(a), y = Math.sin(a);
      const major = deg % 90 === 0;
      const len = major ? 8 : 3.5;
      ctx.globalAlpha = major ? .78 : .42;
      ctx.beginPath();
      ctx.moveTo(rx * x, ry * y);
      ctx.lineTo((rx - len) * x, (ry - len) * y);
      ctx.stroke();
      if (major) ctx.fillText(deg + "°", (rx + 16) * x, (ry + 11) * y);
    }
    ctx.restore();
  }
  function orbitRing(center, radius, colorValue, alpha, dashed = false) {
    ctx.save();
    ctx.lineWidth = .85;
    if (dashed) ctx.setLineDash([3, 4]);
    ctx.beginPath();
    for (let i = 0; i <= 72; i++) {
      const a = i / 72 * Math.PI * 2;
      const p = project([center[0] + Math.cos(a) * radius, center[1] + Math.sin(a) * radius * .72, center[2] + Math.sin(a) * (dashed ? 5 : 19)]);
      if (!i) ctx.moveTo(p.x, p.y); else ctx.lineTo(p.x, p.y);
    }
    ctx.strokeStyle = colorValue;
    ctx.globalAlpha = alpha;
    ctx.stroke();
    ctx.restore();
  }
  function satellitePoint(node, sat, index, time) {
    const center = baseOf(node), total = Math.max(1, node.satellites.length);
    const angle = index / total * Math.PI * 2 + time * .00028;
    const orbit = 52 + Math.max(0, Number(node.radius) || 1) * 7;
    return [center[0] + Math.cos(angle) * orbit, center[1] + Math.sin(angle) * orbit * .72,
      center[2] + Math.sin(angle) * 19];
  }
  function arcFor(source, target, offset) {
    const sourceNode = nodeById(source), targetNode = nodeById(target);
    if (!sourceNode || !targetNode) return null;
    const a = nodePoint(sourceNode), b = nodePoint(targetNode);
    return { a, b, c: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 - 35 - offset } };
  }
  function arcColor(event) {
    const light = theme === "light";
    if (event.kind === "receipt" || event.target === "hub") return light ? "#118374" : "#62d3af";
    if (event.kind === "consult" || event.kind === "gate" || event.target === "advisor") return light ? "#b77727" : "#ecb771";
    return light ? "#356cc4" : "#79b8f5";
  }
  function arcPoint({ a, b, c }, t) {
    const u = 1 - t;
    return {
      x: u * u * a.x + 2 * u * t * c.x + t * t * b.x,
      y: u * u * a.y + 2 * u * t * c.y + t * t * b.y
    };
  }
  function drawArc(arc, colorValue, active, time, alpha) {
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(arc.a.x, arc.a.y);
    ctx.quadraticCurveTo(arc.c.x, arc.c.y, arc.b.x, arc.b.y);
    ctx.strokeStyle = colorValue;
    ctx.globalAlpha = alpha;
    ctx.lineWidth = active ? 1.3 : .85;
    ctx.stroke();
    if (active) {
      const t = (time / 1500) % 1;
      const head = arcPoint(arc, t);
      let prev = head;
      ctx.lineCap = "round";
      for (let i = 1; i <= 5 && t > (i - 1) * .032; i++) {
        const tail = arcPoint(arc, Math.max(0, t - i * .032));
        ctx.beginPath();
        ctx.moveTo(prev.x, prev.y);
        ctx.lineTo(tail.x, tail.y);
        ctx.globalAlpha = (6 - i) * .15;
        ctx.lineWidth = (6 - i) * .6;
        ctx.stroke();
        prev = tail;
      }
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(head.x, head.y, 2.6, 0, Math.PI * 2);
      ctx.fillStyle = colorValue;
      ctx.shadowColor = colorValue;
      ctx.shadowBlur = 6;
      ctx.fill();
    }
    ctx.restore();
  }
  function drawLinks(time) {
    links.forEach(link => {
      const arc = arcFor(link.source, link.target, 0);
      if (arc) drawArc(arc, arcColor(link), !!link.active, time, link.active ? .28 : .14);
    });
    events.forEach((event, index) => {
      const arc = arcFor(event.source, event.target, index * 7);
      if (arc) drawArc(arc, arcColor(event), !!event.active, time + index * 183, event.active ? .62 : .2);
    });
  }
  function drawPlanet(node, point, radius, time) {
    const colorValue = color(node), accent = node.accent || colorValue;
    ctx.save();
    const breath = .5 + .5 * Math.sin(time * .002 + baseOf(node)[0]);
    ctx.beginPath();
    ctx.arc(point.x, point.y, radius + 3 + breath * 3, 0, Math.PI * 2);
    ctx.strokeStyle = colorValue;
    ctx.lineWidth = .9;
    ctx.globalAlpha = .18 + .19 * breath;
    ctx.stroke();
    ctx.globalAlpha = 1;
    if (node.active) {
      for (let i = 0; i < 2; i++) {
        const phase = (time / 1700 + i * .5) % 1;
        ctx.beginPath();
        ctx.ellipse(point.x, point.y, radius * (1.35 + phase), radius * (.7 + phase), -.16, 0, Math.PI * 2);
        ctx.strokeStyle = colorValue;
        ctx.globalAlpha = (1 - phase) * .42;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }
    ctx.beginPath();
    ctx.arc(point.x, point.y, radius, 0, Math.PI * 2);
    const gradient = ctx.createRadialGradient(point.x - radius * .34, point.y - radius * .42, radius * .05,
      point.x, point.y, radius * 1.12);
    gradient.addColorStop(0, "#e6f1ff");
    gradient.addColorStop(.26, accent);
    gradient.addColorStop(.58, colorValue);
    gradient.addColorStop(1, theme === "light" ? "#395373" : "#223248");
    ctx.fillStyle = gradient;
    ctx.shadowColor = colorValue;
    ctx.shadowBlur = 8;
    ctx.fill();
    ctx.shadowBlur = 0;
    ctx.beginPath();
    ctx.arc(point.x, point.y, radius * .98, 0, Math.PI * 2);
    ctx.clip();
    ctx.strokeStyle = "rgba(235,246,255,.23)";
    ctx.lineWidth = .65;
    for (let lat = -2; lat <= 2; lat++) {
      ctx.beginPath();
      ctx.ellipse(point.x, point.y + lat * radius * .31, radius * Math.sqrt(1 - lat * lat * .0961), radius * .14,
        0, 0, Math.PI * 2);
      ctx.stroke();
    }
    for (let lon = 1; lon <= 2; lon++) {
      ctx.beginPath();
      ctx.ellipse(point.x, point.y, radius * lon * .36, radius,
        0, 0, Math.PI * 2);
      ctx.stroke();
    }
    ctx.beginPath();
    ctx.ellipse(point.x - radius * .21, point.y - radius * .36, radius * .23, radius * .1, -.55, 0, Math.PI * 2);
    ctx.fillStyle = "rgba(255,255,255,.26)";
    ctx.fill();
    ctx.restore();
  }
  function drawLabel({ node, point, radius }, labels) {
    const label = node.role_zh || node.name || node.id;
    const light = theme === "light";
    ctx.save();
    ctx.font = "600 12px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const half = Math.min(ctx.measureText(label).width / 2 + 10, Math.max(11, width / 2 - 4));
    const x = Math.max(half + 3, Math.min(width - half - 3, point.x));
    const below = point.y + radius + 19, above = point.y - radius - 19;
    const overlaps = y => labels.some(other => Math.abs(x - other.x) < half + other.half + 3 && Math.abs(y - other.y) < 25)
      || hits.some(hit => hit.type === "planet" && hit.node !== node &&
        Math.abs(x - hit.point.x) < half + hit.radius && Math.abs(y - hit.point.y) < 11 + hit.radius);
    const y = below + 11 > height || (above > 11 && overlaps(below) && !overlaps(above)) ? above : below;
    labels.push({ x, y, half });
    ctx.beginPath();
    ctx.arc(x + half - 11, y, 11, -Math.PI / 2, Math.PI / 2);
    ctx.arc(x - half + 11, y, 11, Math.PI / 2, Math.PI * 1.5);
    ctx.closePath();
    ctx.fillStyle = light ? "rgba(255,255,255,.91)" : "rgba(31,35,43,.9)";
    ctx.fill();
    ctx.strokeStyle = light ? "rgba(70,89,115,.25)" : "rgba(212,228,250,.27)";
    ctx.lineWidth = .85;
    ctx.stroke();
    ctx.fillStyle = light ? "#223448" : "#edf3fb";
    ctx.fillText(label, x, y, 2 * half - 18);
    ctx.restore();
  }
  function draw(time) {
    if (!ctx || !width || !height) return;
    ctx.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0);
    drawSky();
    hits = [];
    if (!nodes.length) return drawStandby();
    drawCompass();
    nodes.forEach(node => orbitRing(baseOf(node), 67 + (Number(node.radius) || 1) * 5, color(node), .31, true));
    nodes.forEach(node => (node.satellites || []).length && orbitRing(baseOf(node), 52 + (Number(node.radius) || 1) * 7, color(node), .38));
    drawLinks(time);
    const objects = [];
    nodes.forEach(node => {
      const point = nodePoint(node), radius = Math.max(15, 30 * (Number(node.radius) || 1) * point.scale);
      objects.push({ type: "planet", node, point, radius, z: point.z });
      (node.satellites || []).forEach((sat, index) => {
        const pos = satellitePoint(node, sat, index, time), p = project(pos);
        objects.push({ type: "sat", node, sat, point: p, radius: Math.max(3, 4.6 * p.scale), z: p.z });
      });
    });
    objects.sort((a, b) => b.z - a.z);
    objects.forEach(item => {
      const chosen = selected && selected.nodeId === item.node.id && (item.type === "planet"
        ? !selected.taskId : selected.taskId === (item.sat.task_id || item.sat.id));
      if (item.type === "planet") {
        drawPlanet(item.node, item.point, item.radius, time);
        hits.push({ ...item, hitRadius: item.radius + 8 });
      } else {
        ctx.beginPath();
        ctx.arc(item.point.x, item.point.y, item.radius, 0, Math.PI * 2);
        ctx.fillStyle = item.node.accent || color(item.node);
        ctx.shadowColor = color(item.node);
        ctx.shadowBlur = 5;
        ctx.fill();
        ctx.shadowBlur = 0;
        hits.push({ ...item, hitRadius: Math.max(9, item.radius + 4) });
      }
      if (chosen) {
        ctx.beginPath();
        ctx.arc(item.point.x, item.point.y, item.radius + 5, 0, Math.PI * 2);
        ctx.strokeStyle = item.node.accent || color(item.node);
        ctx.lineWidth = 2;
        ctx.stroke();
      }
    });
    const labels = [];
    objects.forEach(item => { if (item.type === "planet") drawLabel(item, labels); });
  }
  function stepReset(time) {
    if (!reset) return;
    const t = Math.min(1, (time - reset.start) / 520), eased = 1 - Math.pow(1 - t, 3);
    yaw = reset.yaw + (reset.fromYaw - reset.yaw) * (1 - eased);
    pitch = reset.pitch + (reset.fromPitch - reset.pitch) * (1 - eased);
    zoom = reset.zoom + (reset.fromZoom - reset.zoom) * (1 - eased);
    if (t >= 1) reset = null;
  }
  function tick(time) {
    frame = 0;
    if (!visible()) return;
    const delta = lastFrame ? Math.min(50, time - lastFrame) : 16;
    lastFrame = time;
    stepReset(time);
    if (!paused && !reset) yaw += delta * .00012;
    draw(time);
    if (animating()) frame = requestAnimationFrame(tick);
    else lastFrame = 0;
  }
  function resize() {
    if (!canvas || !ctx) return;
    const rect = canvas.getBoundingClientRect();
    width = rect.width;
    height = rect.height;
    const dpr = Math.min(2, Math.max(1, window.devicePixelRatio || 1));
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    if (visible()) { draw(now()); wake(); }
  }
  function syncPause() {
    if (!pauseBtn) return;
    pauseBtn.setAttribute("aria-pressed", String(paused));
    pauseBtn.setAttribute("aria-label", paused ? "继续星盘旋转" : "暂停星盘旋转");
    pauseBtn.title = paused ? "继续旋转" : "暂停旋转";
  }
  function setPaused(flag) { paused = !!flag; syncPause(); if (visible()) { draw(now()); wake(); } }
  function resetView() {
    reset = { start: now(), fromYaw: yaw, fromPitch: pitch, fromZoom: zoom, yaw: -.22, pitch: -.12, zoom: 1 };
    wake();
  }
  function formatTime(seconds) {
    const value = Math.max(0, Math.floor(Number(seconds) || 0));
    return value < 60 ? `${value} 秒` : value < 3600 ? `${Math.floor(value / 60)} 分钟` : `${Math.floor(value / 3600)} 小时`;
  }
  function renderDetail() {
    if (!detailEl) return;
    const node = nodeById(selected?.nodeId);
    const all = node?.satellites || [];
    const sats = selected?.taskId ? all.filter(s => (s.task_id || s.id) === selected.taskId) : all;
    if (!selected || !node || (selected.taskId && !sats.length)) {
      selected = null;
      detailEl.innerHTML = "";
      detailEl.hidden = true;
      return;
    }
    detailEl.hidden = false;
    const pct = Number.isFinite(node.remaining_pct) ? `${Math.round(node.remaining_pct)}%` : "未知";
    const rows = sats.map(s => `<div class="orbit-task-row">
      <button type="button" class="orbit-task" data-task-id="${escText(s.task_id || s.id)}">${escText(s.label || s.task_id || s.id)} <small>${escText(s.mode || "运行中")}·${formatTime(s.elapsed_seconds)}</small></button>
      <button type="button" class="btn-sm" data-orbit-transcript="${escText(s.task_id || s.id)}">看进展</button>
    </div>`).join("");
    const title = selected.taskId ? sats[0].label || selected.taskId : node.name || node.role_zh || node.id;
    detailEl.innerHTML = `<strong>${escText(title)}</strong> <button type="button" data-orbit-close>关闭</button><div>${escText(node.role_zh)} · ${escText(node.provider)} · 剩余额度 ${pct}</div>${rows || "当前没有活跃卫星"}`;
  }
  function onPointerDown(event) {
    dragging = { id: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
    if (canvas.setPointerCapture) canvas.setPointerCapture(event.pointerId);
  }
  function onPointerMove(event) {
    if (!dragging || dragging.id !== event.pointerId) return;
    const dx = event.clientX - dragging.x, dy = event.clientY - dragging.y;
    if (Math.abs(dx) + Math.abs(dy) > 2) dragging.moved = true;
    if (dragging.moved) {
      yaw += dx * .008;
      pitch = Math.max(-1.2, Math.min(1.2, pitch + dy * .008));
      dragging.x = event.clientX; dragging.y = event.clientY;
      draw(now()); wake();
    }
  }
  function onPointerUp(event) {
    if (!dragging || dragging.id !== event.pointerId) return;
    if (!dragging.moved) {
      const rect = canvas.getBoundingClientRect(), x = event.clientX - rect.left, y = event.clientY - rect.top;
      const hit = hits.findLast(h => Math.hypot(x - h.point.x, y - h.point.y) <= h.hitRadius);
      selected = hit && { nodeId: hit.node.id, taskId: hit.sat?.task_id || hit.sat?.id };
      renderDetail();
      draw(now());
      if (hit && event.type !== "pointercancel") {
        window.SwarmParticlesFX?.burst(event.clientX, event.clientY, { preset: "spark", count: 16 });
      }
    }
    dragging = null;
  }
  function onWheel(event) {
    event.preventDefault();
    zoom = Math.max(.6, Math.min(2, zoom * Math.exp(-event.deltaY * .001)));
    draw(now()); wake();
  }
  function onVisibility() { if (visible()) { resize(); wake(); } else if (frame) { cancelAnimationFrame(frame); frame = 0; } }
  function onDetailClick(event) {
    const tid = event.target.closest("[data-orbit-transcript]")?.dataset.orbitTranscript;
    if (tid) {
      onOpenTranscript?.(tid);
      return;
    }
    if (event.target.closest("[data-orbit-close]")) {
      selected = null;
      renderDetail();
      draw(now());
    }
    const task = event.target.closest("[data-task-id]");
    if (task) onSelectTask?.(task.dataset.taskId);
  }
  function onPauseClick() { setPaused(!paused); }
  if (canvas && ctx) {
    canvas.style.touchAction = "none";
    canvas.addEventListener("pointerdown", onPointerDown);
    canvas.addEventListener("pointermove", onPointerMove);
    canvas.addEventListener("pointerup", onPointerUp);
    canvas.addEventListener("pointercancel", onPointerUp);
    canvas.addEventListener("wheel", onWheel, { passive: false });
    canvas.addEventListener("dblclick", resetView);
    if (typeof ResizeObserver !== "undefined") { observer = new ResizeObserver(resize); observer.observe(canvas); }
    window.addEventListener("resize", resize);
    document.addEventListener("visibilitychange", onVisibility);
    resize();
    wake();
  }
  if (pauseBtn) pauseBtn.addEventListener("click", onPauseClick);
  if (resetBtn) resetBtn.addEventListener("click", resetView);
  if (detailEl) detailEl.addEventListener("click", onDetailClick);
  syncPause();
  return {
    update(orbitData, nextTheme) {
      const data = orbitData || {};
      nodes = Array.isArray(data.nodes) ? data.nodes : [];
      links = Array.isArray(data.links) ? data.links : [];
      events = Array.isArray(data.events) ? data.events : [];
      theme = nextTheme === "light" ? "light" : "dark";
      renderDetail();
      if (visible()) { draw(now()); wake(); }
    },
    setPaused,
    resetView,
    resize,
    destroy() {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      if (observer) observer.disconnect();
      window.removeEventListener("resize", resize);
      document.removeEventListener("visibilitychange", onVisibility);
      if (canvas) {
        canvas.removeEventListener("pointerdown", onPointerDown);
        canvas.removeEventListener("pointermove", onPointerMove);
        canvas.removeEventListener("pointerup", onPointerUp);
        canvas.removeEventListener("pointercancel", onPointerUp);
        canvas.removeEventListener("wheel", onWheel);
        canvas.removeEventListener("dblclick", resetView);
        canvas.style.touchAction = oldTouchAction;
      }
      if (pauseBtn) pauseBtn.removeEventListener("click", onPauseClick);
      if (resetBtn) resetBtn.removeEventListener("click", resetView);
      if (detailEl) detailEl.removeEventListener("click", onDetailClick);
    }
  };
}
window.SwarmOrbit = { create: createOrbitController };
