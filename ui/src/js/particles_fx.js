;(function () {
  "use strict";
  if (window.SwarmParticlesFX) return;

  const TAU = 2 * Math.PI;
  const random = (lo, hi) => lo + Math.random() * (hi - lo);
  const controls = 'button, .tab-btn, .seg-btn, .switch, input[type="checkbox"]';
  const cards = ".card, .tri-ring-card, .kpi-box, .slot-card, .route-group, .workspace-bar, .tri-strip";
  const disabled = ':disabled, [disabled], [aria-disabled="true"], .disabled';
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const palettes = {
    light: {
      dust: ["#586a98", "#328c89", "#b48742"],
      spark: ["#3667ce", "#128c89", "#cd8d2d"],
      warm: ["#b96328", "#d99531", "#b97936"],
      ink: ["#242d3a", "#374253", "#426ba6"]
    },
    dark: {
      dust: ["#d9e3ed", "#759df2", "#62caba"],
      spark: ["#7aa6ff", "#53cebd", "#f0b962"],
      warm: ["#ed935c", "#e7b46b", "#f5ca89"],
      ink: ["#edf1f6", "#c5cfdd", "#85b8ef"]
    }
  };
  let enabled = true;
  try { enabled = localStorage.getItem("swarm_particles_on") !== "0"; } catch (_) {}
  let theme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
  let canvas, ctx, width = 0, height = 0, frame = 0, last = 0, awakeUntil = 0;
  let pointer = false, mouseX = 0, mouseY = 0, pointerDirty = false;
  let magnet = null, corner = 0, live = 0;
  const dust = [], pool = [], motes = [];
  const running = () => enabled && !document.hidden && !motion.matches && !!ctx;

  function wake() {
    if (!running()) return;
    awakeUntil = performance.now() + 4000;
    if (!frame) frame = requestAnimationFrame(tick);
  }

  function resize() {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    width = Math.max(1, window.innerWidth);
    height = Math.max(1, window.innerHeight);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    ctx.setTransform(canvas.width / width, 0, 0, canvas.height / height, 0, 0);
    pointerDirty = pointer;
    wake();
  }

  function syncActivity() {
    if (running()) {
      resize();
      return;
    }
    if (frame) cancelAnimationFrame(frame);
    frame = last = live = motes.length = 0;
    magnet = null;
    pointer = pointerDirty = false;
    for (const p of dust) p.tx = p.ty = 0;
    ctx?.clearRect(0, 0, width, height);
  }

  function setEnabled(on) {
    enabled = !!on;
    try { localStorage.setItem("swarm_particles_on", enabled ? "1" : "0"); } catch (_) {}
    syncActivity();
  }

  function syncTheme(next) {
    theme = next === "light" ? "light" : "dark";
    wake();
  }

  function dot(x, y, radius, color, alpha) {
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, TAU);
    ctx.fill();
  }

  function drawDust(dt, palette) {
    const low = theme === "light" ? .14 : .16;
    const amplitude = theme === "light" ? .12 : .13;
    for (const p of dust) {
      p.x = (1 + p.x + p.vx * dt / width) % 1;
      p.y = (1 + p.y + p.vy * dt / height) % 1;
      p.phase += p.rate * dt;
      const x = p.x * width, y = p.y * height;
      const dx = mouseX - x, dy = mouseY - y;
      const pull = pointer ? 1 / (p.magnetism * (1 + (dx * dx + dy * dy) / 40000)) : 0;
      p.tx += (dx * pull - p.tx) * dt / p.ease;
      p.ty += (dy * pull - p.ty) * dt / p.ease;
      dot(x + p.tx, y + p.ty, p.r, palette.dust[p.tint], low + amplitude * (1 + Math.sin(p.phase)));
    }
  }

  // Reuse a bounded pool, including one expanding wave per burst.
  function burst(x, y, opts = {}) {
    if (!running() || !Number.isFinite(x) || !Number.isFinite(y)) return;
    const preset = opts?.preset === "spark" || opts?.preset === "warm" ? opts.preset : "ink";
    const count = Number.isFinite(opts?.count) ? Math.min(26, Math.max(1, Math.floor(opts.count))) : Math.floor(random(18, 27));
    if (live + count > 208) {
      const drop = live + count - 208;
      pool.push(...pool.splice(0, drop));
      live -= drop;
    }
    for (let i = 0; i < count; i++) {
      const p = pool[live] || (pool[live] = {});
      live++;
      const angle = random(-Math.PI - .38, .38), speed = random(2.2, 6.8);
      p.x = x;
      p.y = y;
      p.vx = Math.cos(angle) * speed;
      p.vy = Math.sin(angle) * speed;
      p.ring = i === 0;
      p.star = i % (preset === "ink" ? 8 : 3) === 1;
      p.r = p.star ? random(3, 5.4) : random(1.2, 2.6);
      p.angle = random(0, TAU);
      p.spin = random(-.15, .15);
      p.age = 0;
      p.life = Math.floor(random(34, 53));
      p.preset = preset;
      p.tint = preset === "ink" && Math.random() < .86 ? i % 2 : i % 3;
    }
    wake();
  }

  function sparkle(p, radius, color, alpha) {
    ctx.save();
    ctx.translate(p.x, p.y);
    ctx.rotate(p.angle);
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.moveTo(0, -radius);
    const k = radius * .14;
    ctx.quadraticCurveTo(k, -k, radius, 0);
    ctx.quadraticCurveTo(k, k, 0, radius);
    ctx.quadraticCurveTo(-k, k, -radius, 0);
    ctx.quadraticCurveTo(-k, -k, 0, -radius);
    ctx.fill();
    ctx.restore();
  }

  function drawBursts(dt, palette) {
    for (let i = live - 1; i >= 0; i--) {
      const p = pool[i];
      const before = Math.floor(p.age);
      p.age += dt;
      if (p.age >= p.life) {
        pool[i] = pool[--live];
        pool[live] = p;
        continue;
      }
      const fade = (1 - p.age / p.life) ** 3;
      const color = palette[p.preset][p.tint];
      if (p.ring) {
        ctx.globalAlpha = .52 * fade;
        ctx.strokeStyle = color;
        ctx.lineWidth = .8;
        ctx.beginPath();
        ctx.arc(p.x, p.y, 3 + 38 * (1 - fade), 0, TAU);
        ctx.stroke();
        continue;
      }
      // Integrate in 60 Hz units, independent of display refresh rate.
      for (let step = before; step < Math.floor(p.age); step++) {
        p.x += p.vx;
        p.y += p.vy;
        p.vx *= .93;
        p.vy *= .93;
        p.vy += .13;
        p.angle += p.spin;
      }
      const radius = p.r * (.25 + .75 * fade);
      if (p.star) sparkle(p, radius, color, fade);
      else dot(p.x, p.y, radius, color, fade);
    }
  }

  function setMagnet(next) {
    if (next === magnet) return;
    for (const p of motes) p.leaving = true;
    magnet = next;
    if (!magnet) return;
    corner = parseFloat(getComputedStyle(magnet).borderTopLeftRadius) || 0;
    const count = Math.floor(random(10, 13));
    for (let i = 0; i < count; i++) {
      motes.push({
        progress: (i + Math.random() * .6) / count, phase: random(0, TAU),
        gap: random(26, 42), speed: random(.14, .26), r: random(.9, 1.8),
        alpha: .12, tint: i % 3, leaving: false
      });
    }
  }

  // Walk two symmetric halves of the rounded perimeter at a uniform speed.
  function followEdge(p, box, dt) {
    const r = Math.min(corner, box.width / 2, box.height / 2);
    const w = box.width - 2 * r, h = box.height - 2 * r;
    const arc = Math.PI / 2 * (r + 7), half = w + h + 2 * arc;
    p.progress = (p.progress + p.speed * dt / (2 * half)) % 1;
    const side = p.progress < .5 ? 1 : -1;
    const s = p.progress * 2 * half % half;
    let x, y, angle;
    if (s < w) {
      x = s - w / 2; y = -h / 2; angle = -Math.PI / 2;
    } else if (s < w + arc) {
      x = w / 2; y = -h / 2; angle = (s - w - arc) / arc * Math.PI / 2;
    } else if (s < w + arc + h) {
      x = w / 2; y = s - w - arc - h / 2; angle = 0;
    } else {
      x = w / 2; y = h / 2; angle = (s - w - arc - h) / arc * Math.PI / 2;
    }
    p.nx = side * Math.cos(angle);
    p.ny = side * Math.sin(angle);
    p.x = box.left + box.width / 2 + side * x + p.nx * (r + p.gap);
    p.y = box.top + box.height / 2 + side * y + p.ny * (r + p.gap);
    p.phase += .036 * dt;
    p.gap += (7 + 3 * Math.sin(p.phase) - p.gap) * .095 * dt;
    p.alpha += (.62 - p.alpha) * .13 * dt;
  }

  function drawMagnets(dt, palette) {
    const box = magnet?.getBoundingClientRect();
    if (magnet && (!box.width || !box.height || magnet.closest(disabled))) setMagnet(null);
    for (let i = motes.length - 1; i >= 0; i--) {
      const p = motes[i];
      if (p.leaving) {
        p.alpha *= .9 ** dt;
        if (p.alpha < .015 || p.x == null) {
          motes.splice(i, 1);
          continue;
        }
        p.x += p.nx * dt * (.5 + p.alpha);
        p.y += p.ny * dt * (.5 + p.alpha);
      } else {
        followEdge(p, box, dt);
      }
      dot(p.x, p.y, p.r, palette.spark[p.tint], p.alpha);
    }
  }

  function refreshMagnets() {
    if (!running() || !pointer) return;
    pointerDirty = true;
    wake();
  }

  function updatePointer() {
    pointerDirty = false;
    const el = document.elementFromPoint(mouseX, mouseY);
    const button = el?.closest(".btn-primary, [data-magnet]");
    setMagnet(button && !button.closest(disabled) ? button : null);
    return el?.closest(cards);
  }

  function tick(time) {
    frame = 0;
    if (!running()) return syncActivity();
    const dt = last ? Math.min(3, (time - last) * .06) : 1;
    last = time;
    const card = pointerDirty && updatePointer();
    ctx.clearRect(0, 0, width, height);
    const palette = palettes[theme];
    drawDust(dt, palette);
    if (live) drawBursts(dt, palette);
    if (motes.length) drawMagnets(dt, palette);
    ctx.globalAlpha = 1;
    if (card) {
      const rect = card.getBoundingClientRect();
      card.style.setProperty("--spot-x", (mouseX - rect.left) + "px");
      card.style.setProperty("--spot-y", (mouseY - rect.top) + "px");
    }
    if (live || motes.length || time < awakeUntil) frame = requestAnimationFrame(tick);
    else last = 0;
  }

  function onMove(event) {
    if (!running() || event.pointerType === "touch") return;
    pointer = true;
    mouseX = event.clientX;
    mouseY = event.clientY;
    refreshMagnets();
  }

  function leave() {
    if (!pointer) return;
    pointer = pointerDirty = false;
    setMagnet(null);
    wake();
  }

  function onClick(event) {
    if (!running()) return;
    const button = event.target.closest?.(controls);
    if (!button) return wake();
    if (button.closest(disabled)) return;
    // A label forwards its click to the checkbox. Emit only on the forwarded event.
    if (button.matches("label.switch") && button.control?.type === "checkbox") return;
    if (button.matches(".switch") && button.querySelector('input[type="checkbox"]:disabled')) return;
    const preset = button.matches(".btn-danger, .btn-amber, .btn-warning, .danger, .amber") ? "warm"
      : button.matches('.btn-primary, [preset="spark"], [data-preset="spark"]') ? "spark" : "ink";
    let x = event.clientX, y = event.clientY;
    if (!event.detail && !x && !y) {
      const rect = button.getBoundingClientRect();
      x = rect.left + rect.width / 2;
      y = rect.top + rect.height / 2;
    }
    burst(x, y, { preset });
  }

  function init() {
    if (canvas || !document.body) return;
    canvas = document.querySelector(".particles-canvas") || document.createElement("canvas");
    canvas.id = "swarmParticlesCanvas";
    canvas.className = "particles-canvas";
    canvas.setAttribute("aria-hidden", "true");
    Object.assign(canvas.style, {
      position: "fixed", inset: "0", pointerEvents: "none", zIndex: "0",
      width: "100%", height: "100%"
    });
    if (!canvas.isConnected) document.body.appendChild(canvas);
    ctx = canvas.getContext("2d");
    if (!ctx) return;
    for (let i = 0; i < 56; i++) {
      dust.push({
        x: Math.random(), y: Math.random(), tx: 0, ty: 0,
        vx: random(-.09, .09), vy: random(-.08, .08),
        magnetism: random(4, 12), ease: random(14, 32),
        r: random(.8, 2.2), phase: random(0, TAU), rate: random(.008, .024), tint: i % 3
      });
    }
    document.addEventListener("pointermove", onMove, { passive: true, capture: true });
    document.addEventListener("pointerover", onMove, { passive: true, capture: true });
    document.addEventListener("pointerout", event => { if (!event.relatedTarget) leave(); }, true);
    document.addEventListener("click", onClick, true);
    document.addEventListener("scroll", refreshMagnets, { passive: true, capture: true });
    document.addEventListener("visibilitychange", syncActivity);
    window.addEventListener("blur", leave);
    window.addEventListener("resize", () => { if (running()) resize(); });
    motion.addEventListener("change", syncActivity);
    const root = document.documentElement;
    new MutationObserver(() => syncTheme(root.dataset.theme)).observe(root, {
      attributes: true, attributeFilter: ["data-theme"]
    });
    syncActivity();
  }

  window.SwarmParticlesFX = { init, burst, syncTheme, setEnabled, isEnabled: () => enabled, refreshMagnets };
  if (document.body) init();
  else document.addEventListener("DOMContentLoaded", init, { once: true });
})();
