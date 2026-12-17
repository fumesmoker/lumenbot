/* fx.js: small interaction kit shared by fumy's sites (LumenHub, Trace, LumenBot, Lumen).
 *
 *   FX.init({
 *     squash:   '.switch',                         1  toggle squash (thumb stretches toward where it travels)
 *     hold:     '.danger' | [{ sel, ms }],         2  hold to confirm (fills, then clicks; native confirm() skipped)
 *     magnetic: '.cta',                            3  magnetic button (pulled toward the pointer)
 *     glide:    [{ bar, item, active }],           4  tap pill glide (a pill slides to the tapped item)
 *     skeleton: 'img.cover',                       5  skeleton handoff (shimmer until loaded, then a soft reveal)
 *                                                  6  button to progress: FX.progress(button, promise)
 *     menus:    '.menu',                           7  origin-aware menu (grows out of where you clicked)
 *     search:   '.search',                         8  search expand (the field grows while focused)
 *     tilt:     '.card',                           9  velocity tilt (leans with how fast the pointer moves)
 *     heart:    (button) => boolean,              10  liquid heart (fills like liquid when liked)
 *   })
 *
 * Everything works by event delegation and a MutationObserver, so it keeps working when a page
 * re-renders its own markup. Reduced-motion users get the plain behaviour.
 */
(() => {
  if (window.FX) return;
  const RM = matchMedia('(prefers-reduced-motion: reduce)');
  const FINE = matchMedia('(hover: hover) and (pointer: fine)');
  const still = () => false; // small effects always play
  const big = () => RM.matches; // large motion (tilt, magnetic) respects reduced motion
  const sel = (s) => (Array.isArray(s) ? s.map((x) => (typeof x === 'string' ? x : x.sel)).join(',') : s) || '';
  const springy = 'cubic-bezier(.34,1.56,.64,1)', smooth = 'cubic-bezier(.2,.8,.2,1)';
  let cfg = {}, last = { x: innerWidth / 2, y: innerHeight / 2, t: 0 };

  const css = `
  .fx-hold { position: relative; overflow: hidden; isolation: isolate; -webkit-user-select: none; user-select: none; -webkit-touch-callout: none; touch-action: manipulation; }
  .fx-hold::before { content: ''; position: absolute; inset: 0; z-index: -1; pointer-events: none; border-radius: inherit;
    background: currentColor; opacity: .22; transform-origin: left center; transform: scaleX(var(--fx-hold, 0)); }
  .fx-hold.fx-armed::before { opacity: .38; }
  .fx-tip { position: fixed; z-index: 2147483000; pointer-events: none; padding: 6px 10px; border-radius: 8px; font: 500 12px/1.2 system-ui, sans-serif;
    color: #f5f5f5; background: rgba(12,12,12,.92); border: 1px solid rgba(255,255,255,.14); transform: translate(-50%, -100%); white-space: nowrap; }
  .fx-skel { background: linear-gradient(100deg, rgba(255,255,255,.04) 30%, rgba(255,255,255,.11) 50%, rgba(255,255,255,.04) 70%) 0 0 / 300% 100% !important;
    animation: fx-shimmer 1.3s linear infinite; color: transparent; }
  img.fx-skel { opacity: 1; }
  @keyframes fx-shimmer { to { background-position: -150% 0; } }
  .fx-reveal { animation: fx-reveal .5s ${smooth} both; }
  @keyframes fx-reveal { from { opacity: 0; filter: blur(8px); transform: scale(1.02); } }
  .fx-glide-pill { position: fixed; z-index: 2147482000; pointer-events: none; }
  .fx-prog { position: relative; overflow: hidden; pointer-events: none; }
  .fx-prog > .fx-bar { position: absolute; left: 0; bottom: 0; height: 2px; width: 100%; background: currentColor; opacity: .85;
    transform-origin: left; transform: scaleX(var(--fx-p, 0)); transition: transform .25s ${smooth}; }
  .fx-prog.fx-indet > .fx-bar { width: 40%; transform: none; animation: fx-indet 1s ${smooth} infinite; }
  @keyframes fx-indet { from { translate: -100% 0; } to { translate: 250% 0; } }
  .fx-heart { position: fixed; z-index: 2147483000; pointer-events: none; width: 64px; height: 64px; margin: -32px 0 0 -32px; }
  .fx-heart-dot { position: fixed; z-index: 2147483000; pointer-events: none; width: 6px; height: 6px; margin: -3px 0 0 -3px; border-radius: 50%; }
`;
  const style = document.createElement('style'); style.id = 'fx-css'; style.textContent = css;
  (document.head || document.documentElement).appendChild(style);

  addEventListener('pointerdown', (e) => { last = { x: e.clientX, y: e.clientY, t: performance.now() }; }, true);

  /* ---------- 1. toggle squash ---------- */
  function squash(el, dir) {
    if (still()) return;
    const thumb = (cfg.squashThumb && el.querySelector(cfg.squashThumb)) || el;
    const sx = 1.3, sy = .78, shift = (dir || 1) * 3;
    const kf = [
      { transform: 'translateX(0) scale(1, 1)' },
      { transform: `translateX(${shift}px) scale(${sx}, ${sy})`, offset: .35 },
      { transform: `translateX(${-shift / 3}px) scale(.94, 1.06)`, offset: .7 },
      { transform: 'translateX(0) scale(1, 1)' },
    ];
    const o = { duration: 420, easing: 'ease-out', composite: 'add' };
    if (cfg.squashPseudo) o.pseudoElement = cfg.squashPseudo;
    try { thumb.animate(kf, o); } catch { thumb.animate(kf, { duration: 420, easing: 'ease-out' }); }
  }
  addEventListener('click', (e) => {
    if (!cfg.squash) return;
    const el = e.target.closest(cfg.squash); if (!el) return;
    const input = el.matches('input') ? el : el.querySelector('input[type=checkbox]');
    requestAnimationFrame(() => {
      const on = input ? input.checked : el.classList.contains('on') || el.getAttribute('aria-pressed') === 'true';
      squash(el.matches('input') ? el.parentElement : el, on ? 1 : -1);
    });
  }, true);

  /* ---------- 2. hold to confirm ---------- */
  let holdRun = null, bypass = false;
  const holdMs = (el) => { for (const h of [].concat(cfg.hold || [])) { const s = typeof h === 'string' ? h : h.sel; if (s && el.matches(s)) return (h && h.ms) || 900; } return 900; };
  function tip(el, text) {
    const r = el.getBoundingClientRect(), t = document.createElement('div');
    t.className = 'fx-tip'; t.textContent = text; t.style.left = r.left + r.width / 2 + 'px'; t.style.top = r.top - 8 + 'px';
    document.body.appendChild(t);
    t.animate([{ opacity: 0, transform: 'translate(-50%,-80%)' }, { opacity: 1, transform: 'translate(-50%,-100%)' }], { duration: 160, easing: smooth });
    setTimeout(() => t.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200 }).onfinish = () => t.remove(), 1100);
  }
  addEventListener('pointerdown', (e) => {
    if (!cfg.hold || e.button) return;
    const el = e.target.closest(sel(cfg.hold)); if (!el || el.disabled) return;
    el.classList.add('fx-hold');
    const ms = holdMs(el), t0 = performance.now();
    const run = { el, done: false, raf: 0 };
    const step = () => {
      const p = Math.min(1, (performance.now() - t0) / ms);
      el.style.setProperty('--fx-hold', p);
      if (p < 1) { run.raf = requestAnimationFrame(step); return; }
      run.done = true; el.classList.add('fx-armed');
      if (navigator.vibrate) navigator.vibrate(12);
      if (!still()) el.animate([{ transform: 'scale(1)' }, { transform: 'scale(.95)' }, { transform: 'scale(1)' }], { duration: 220, easing: springy });
      bypass = true; const nativeConfirm = window.confirm; window.confirm = () => true;
      try { el.click(); } finally { window.confirm = nativeConfirm; bypass = false; }
      setTimeout(() => { el.classList.remove('fx-armed'); el.style.setProperty('--fx-hold', 0); }, 350);
    };
    holdRun = run; run.raf = requestAnimationFrame(step);
  }, true);
  const holdEnd = () => {
    if (!holdRun) return; const { el, done, raf } = holdRun; holdRun = null; cancelAnimationFrame(raf);
    if (!done) el.style.setProperty('--fx-hold', 0);
  };
  addEventListener('pointerup', holdEnd, true); addEventListener('pointercancel', holdEnd, true);
  addEventListener('click', (e) => {
    if (!cfg.hold || bypass) return;
    const el = e.target.closest(sel(cfg.hold)); if (!el) return;
    if (e.detail === 0) return; // keyboard: keep the normal path (and its confirm dialog)
    e.preventDefault(); e.stopImmediatePropagation();
    tip(el, 'Hold to confirm');
  }, true);

  /* ---------- 3. magnetic ---------- */
  const mag = new Map();
  addEventListener('pointermove', (e) => {
    if (!cfg.magnetic || !FINE.matches || big()) return;
    document.querySelectorAll(cfg.magnetic).forEach((el) => {
      const r = el.getBoundingClientRect(); if (!r.width) return;
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2, dx = e.clientX - cx, dy = e.clientY - cy;
      const reach = Math.max(r.width, r.height) * .5 + 40, d = Math.hypot(dx, dy);
      const was = mag.get(el);
      if (d < reach) {
        const k = .32 * (1 - d / reach) + .08;
        el.style.transition = 'transform .15s ease-out';
        el.style.transform = `translate(${dx * k}px, ${dy * k}px)`;
        mag.set(el, true);
      } else if (was) {
        el.style.transition = `transform .5s ${springy}`; el.style.transform = ''; mag.delete(el);
      }
    });
  }, { passive: true });

  /* ---------- 4. tap pill glide ---------- */
  addEventListener('pointerdown', (e) => {
    if (!cfg.glide || still()) return;
    for (const g of cfg.glide) {
      const item = e.target.closest(g.item); if (!item) continue;
      const bar = item.closest(g.bar); if (!bar) continue;
      const from = [...bar.querySelectorAll(g.item)].find((x) => x.matches(g.active));
      if (!from || from === item) return;
      const a = from.getBoundingClientRect(), b = item.getBoundingClientRect(), cs = getComputedStyle(from);
      const pill = document.createElement('div'); pill.className = 'fx-glide-pill';
      Object.assign(pill.style, { left: a.left + 'px', top: a.top + 'px', width: a.width + 'px', height: a.height + 'px',
        background: cs.backgroundColor, borderRadius: cs.borderRadius, boxShadow: cs.boxShadow });
      pill.style.transformOrigin = '0 0';
      document.body.appendChild(pill);
      const dx = b.left - a.left, dy = b.top - a.top;
      // Hide the real highlight while the pill travels (works even if the page redraws the bar).
      const hide = document.createElement('style');
      hide.textContent = `${g.bar} ${g.item}${g.active} { background: transparent !important; box-shadow: none !important; }`;
      document.head.appendChild(hide);
      pill.animate([
        { transform: 'translate(0,0) scale(1,1)' },
        { transform: `translate(${dx * .55}px, ${dy * .55}px) scale(${Math.abs(dx) > Math.abs(dy) ? 1.12 : 1}, ${Math.abs(dy) > Math.abs(dx) ? 1.12 : .9})`, offset: .5 },
        { transform: `translate(${dx}px, ${dy}px) scale(${b.width / a.width}, ${b.height / a.height})` },
      ], { duration: 320, easing: smooth, fill: 'forwards' }).onfinish = () => { hide.remove(); pill.remove(); };
      return;
    }
  }, true);

  /* ---------- 5. skeleton handoff ---------- */
  function skel(img) {
    if (img.dataset.fxSkel) return; img.dataset.fxSkel = '1';
    if (img.complete) return;
    img.classList.add('fx-skel');
    const done = () => { img.classList.remove('fx-skel'); if (!still() && img.naturalWidth) { img.classList.add('fx-reveal'); setTimeout(() => img.classList.remove('fx-reveal'), 600); } };
    img.addEventListener('load', done, { once: true }); img.addEventListener('error', () => img.classList.remove('fx-skel'), { once: true });
  }
  /* Swap a skeleton placeholder for real content with a soft reveal. */
  function handoff(box, nodes) {
    box.replaceChildren(...[].concat(nodes));
    if (still()) return;
    [...box.children].forEach((n, i) => n.animate([{ opacity: 0, transform: 'translateY(6px)', filter: 'blur(4px)' }, { opacity: 1, transform: 'none', filter: 'none' }],
      { duration: 420, delay: Math.min(i, 10) * 35, easing: smooth, fill: 'backwards' }));
  }
  function skeleton(lines = 6) {
    const f = document.createDocumentFragment();
    for (let i = 0; i < lines; i++) { const d = document.createElement('div'); d.className = 'fx-skel';
      Object.assign(d.style, { height: i ? '12px' : '22px', width: i ? (60 + ((i * 37) % 38)) + '%' : '40%', borderRadius: '6px', margin: i ? '0 0 10px' : '0 0 18px' }); f.appendChild(d); }
    return f;
  }

  /* ---------- 6. button to progress ---------- */
  async function progress(btn, work, opts = {}) {
    if (!btn || btn.classList.contains('fx-prog')) return typeof work === 'function' ? work() : work;
    const label = btn.innerHTML, w = btn.offsetWidth;
    btn.classList.add('fx-prog', 'fx-indet'); btn.setAttribute('aria-busy', 'true');
    btn.style.minWidth = w + 'px';
    const bar = document.createElement('i'); bar.className = 'fx-bar'; btn.appendChild(bar);
    const setP = (p) => { btn.classList.remove('fx-indet'); btn.style.setProperty('--fx-p', Math.max(0, Math.min(1, p))); };
    let ok = true, out;
    try { out = await (typeof work === 'function' ? work(setP) : work); } catch (err) { ok = false; throw err; }
    finally {
      setP(1);
      await new Promise((r) => setTimeout(r, still() ? 0 : 260));
      btn.innerHTML = ok ? (opts.done || '✓') : (opts.fail || '✕');
      if (!still()) btn.animate([{ transform: 'scale(.92)' }, { transform: 'scale(1)' }], { duration: 300, easing: springy });
      setTimeout(() => { btn.classList.remove('fx-prog', 'fx-indet'); btn.removeAttribute('aria-busy'); btn.style.minWidth = ''; btn.style.removeProperty('--fx-p'); btn.innerHTML = label; }, ok ? 900 : 1400);
    }
    return out;
  }

  /* Auto progress: buttons matching cfg.progress show a loading bar until the requests they start finish. */
  const inflight = new Set();
  if (window.fetch) {
    const f0 = window.fetch;
    window.fetch = function (...a) { const p = f0.apply(this, a); inflight.add(p); p.finally(() => setTimeout(() => inflight.delete(p), 0)).catch(() => {}); return p; };
  }
  addEventListener('click', (e) => {
    if (!cfg.progress || bypass) return;
    const btn = e.target.closest(cfg.progress); if (!btn || btn.classList.contains('fx-prog')) return;
    const before = new Set(inflight);
    setTimeout(() => {
      const mine = [...inflight].filter((p) => !before.has(p));
      if (!mine.length || !btn.isConnected) return;
      progress(btn, Promise.all(mine).then((rs) => { if (rs.some((r) => r && r.ok === false)) throw new Error('failed'); })).catch(() => {});
    }, 30);
  });

  /* ---------- 7. origin-aware menus + skeleton images (watch new nodes) ---------- */
  function grow(m) {
    if (still() || m.dataset.fxGrow) return; m.dataset.fxGrow = '1';
    m.style.animation = 'none';
    const r = m.getBoundingClientRect();
    const ox = Math.max(0, Math.min(r.width, last.x - r.left)), oy = Math.max(0, Math.min(r.height, last.y - r.top));
    m.style.transformOrigin = `${ox}px ${oy}px`;
    m.animate([{ opacity: 0, transform: 'scale(.6)', filter: 'blur(2px)' }, { opacity: 1, transform: 'scale(1)', filter: 'none' }], { duration: 260, easing: springy });
    [...m.children].forEach((c, i) => c.animate([{ opacity: 0, transform: `translateY(${oy > r.height / 2 ? 6 : -6}px)` }, { opacity: 1, transform: 'none' }],
      { duration: 220, delay: 40 + i * 18, easing: smooth, fill: 'backwards' }));
  }
  function scan(root) {
    if (root.nodeType !== 1) return;
    if (cfg.menus) { if (root.matches(cfg.menus)) grow(root); root.querySelectorAll?.(cfg.menus).forEach(grow); }
    if (cfg.skeleton) { if (root.matches(cfg.skeleton)) skel(root); root.querySelectorAll?.(cfg.skeleton).forEach(skel); }
  }
  /* Skeleton handoff: when a container's placeholder (cfg.skelClass, default .skeleton) is replaced, fade the new content in. */
  function handoffMut(m) {
    if (!cfg.handoff || m.target.nodeType !== 1 || !m.target.matches(cfg.handoff)) return;
    const sk = cfg.skelClass || '.skeleton, .fx-skel';
    if (![...m.removedNodes].some((n) => n.nodeType === 1 && (n.matches(sk) || n.querySelector?.(sk)))) return;
    [...m.addedNodes].filter((n) => n.nodeType === 1).slice(0, 24).forEach((n, i) => n.animate(
      [{ opacity: 0, transform: 'translateY(6px)', filter: 'blur(4px)' }, { opacity: 1, transform: 'none', filter: 'none' }],
      { duration: 420, delay: i * 35, easing: smooth, fill: 'backwards' }));
  }
  new MutationObserver((ms) => { for (const m of ms) { m.addedNodes.forEach(scan); handoffMut(m); } }).observe(document.documentElement, { childList: true, subtree: true });

  /* ---------- 8. search expand ---------- */
  addEventListener('focusin', (e) => {
    if (!cfg.search || still()) return; const el = e.target.closest(cfg.search); if (!el) return;
    const box = el.closest('[data-fx-search-box]') || el;
    box.animate([{ transform: 'scaleX(.96)', opacity: .85 }, { transform: 'scaleX(1.015)', offset: .6 }, { transform: 'none', opacity: 1 }], { duration: 380, easing: smooth });
    box.classList.add('fx-search-open');
  });
  addEventListener('focusout', (e) => { if (!cfg.search) return; const el = e.target.closest(cfg.search); if (el) (el.closest('[data-fx-search-box]') || el).classList.remove('fx-search-open'); });

  /* ---------- 9. velocity tilt ---------- */
  const tilt = new WeakMap();
  addEventListener('pointermove', (e) => {
    if (!cfg.tilt || !FINE.matches || big()) return;
    const el = e.target.closest(cfg.tilt); if (!el) return;
    let s = tilt.get(el);
    if (!s) { s = { x: e.clientX, y: e.clientY, t: performance.now(), rx: 0, ry: 0, raf: 0 }; tilt.set(el, s); }
    const now = performance.now(), dt = Math.max(8, now - s.t);
    const vx = (e.clientX - s.x) / dt, vy = (e.clientY - s.y) / dt;
    s.x = e.clientX; s.y = e.clientY; s.t = now;
    s.ry = Math.max(-9, Math.min(9, s.ry + vx * 6)); s.rx = Math.max(-9, Math.min(9, s.rx - vy * 6));
    if (!s.raf) {
      const loop = () => {
        s.rx *= .88; s.ry *= .88;
        el.style.transform = `perspective(700px) rotateX(${s.rx.toFixed(2)}deg) rotateY(${s.ry.toFixed(2)}deg)`;
        if (Math.abs(s.rx) + Math.abs(s.ry) > .05) s.raf = requestAnimationFrame(loop); else { s.raf = 0; el.style.transform = ''; }
      };
      s.raf = requestAnimationFrame(loop);
    }
  }, { passive: true });

  /* ---------- 10. liquid heart ---------- */
  let hn = 0;
  function heartBurst(x, y, color) {
    if (still()) return;
    const id = 'fxh' + (++hn), c = color || '#ff4d6d';
    const w = document.createElement('div'); w.className = 'fx-heart'; w.style.left = x + 'px'; w.style.top = y + 'px';
    w.innerHTML = `<svg viewBox="0 0 64 64" width="64" height="64"><defs><clipPath id="${id}"><path d="M32 55S8 40.5 8 23.5C8 15 14.5 9 22 9c4.6 0 8 2.3 10 6 2-3.7 5.4-6 10-6 7.5 0 14 6 14 14.5C56 40.5 32 55 32 55z"/></clipPath></defs>
      <path d="M32 55S8 40.5 8 23.5C8 15 14.5 9 22 9c4.6 0 8 2.3 10 6 2-3.7 5.4-6 10-6 7.5 0 14 6 14 14.5C56 40.5 32 55 32 55z" fill="none" stroke="${c}" stroke-width="2.5"/>
      <g clip-path="url(#${id})"><path class="lq" fill="${c}" d="M-64 40 Q-56 34 -48 40 T-32 40 T-16 40 T0 40 T16 40 T32 40 T48 40 T64 40 T80 40 T96 40 T112 40 T128 40 V80 H-64 Z"/></g></svg>`;
    document.body.appendChild(w);
    const lq = w.querySelector('.lq');
    lq.animate([{ transform: 'translate(0,24px)' }, { transform: 'translate(32px,-6px)', offset: .55 }, { transform: 'translate(64px,-40px)' }], { duration: 700, easing: smooth, fill: 'forwards' });
    w.animate([{ transform: 'scale(.3)', opacity: 0 }, { transform: 'scale(1.15)', opacity: 1, offset: .35 }, { transform: 'scale(1)', opacity: 1, offset: .75 }, { transform: 'scale(.9) translateY(-14px)', opacity: 0 }],
      { duration: 1000, easing: 'ease-out' }).onfinish = () => w.remove();
    for (let i = 0; i < 7; i++) {
      const d = document.createElement('div'); d.className = 'fx-heart-dot'; d.style.background = c; d.style.left = x + 'px'; d.style.top = y + 'px';
      document.body.appendChild(d);
      const a = (i / 7) * Math.PI * 2 - Math.PI / 2, r = 30 + (i % 3) * 8;
      d.animate([{ transform: 'translate(0,0) scale(1)', opacity: 1 }, { transform: `translate(${Math.cos(a) * r}px, ${Math.sin(a) * r}px) scale(.2)`, opacity: 0 }],
        { duration: 650, delay: 180, easing: smooth, fill: 'backwards' }).onfinish = () => d.remove();
    }
  }
  addEventListener('click', (e) => {
    if (!cfg.heart) return;
    const btn = e.target.closest('button, [role=button]'); if (!btn) return;
    const res = cfg.heart(btn); if (!res) return;
    const r = btn.getBoundingClientRect();
    heartBurst(r.left + r.width / 2, r.top + r.height / 2, typeof res === 'string' ? res : undefined);
  }, true);

  window.FX = {
    init(c) { cfg = Object.assign(cfg, c || {}); scan(document.documentElement); return this; },
    progress, squash, skeleton, handoff, heartBurst, tip,
  };
})();
