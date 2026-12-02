// Allow HTMX to swap error fragments (our 502 toasts) instead of dropping them.
document.addEventListener("htmx:beforeSwap", (e) => {
  if (e.detail.xhr.status === 502) { e.detail.shouldSwap = true; e.detail.isError = false; }
});

// Live preview: reload the proxied snapshot ~1/s, never overlapping loads, paused when the tab is hidden.
(() => {
  const img = document.getElementById("preview");
  if (!img) return;
  let busy = false;
  const tick = () => {
    if (busy || document.hidden) return;
    busy = true;
    const next = new Image();
    next.onload = () => { img.src = next.src; busy = false; };
    next.onerror = () => { busy = false; };
    next.src = "/snapshot.jpg?t=" + Date.now();
  };
  setInterval(tick, 1000);
})();

// Stress timeline (uPlot).
(() => {
  const el = document.getElementById("chart");
  if (!el || typeof uPlot === "undefined") return;
  const dayInput = document.getElementById("day");
  let plot = null, data = null;

  const hooks = {
    drawClear: [(u) => {   // shade away periods
      const { ctx } = u, { top, height } = u.bbox;
      ctx.save(); ctx.fillStyle = "rgba(139,148,158,0.12)";
      const xs = data.ts, pr = data.present;
      for (let i = 0; i < xs.length; i++) {
        if (pr[i] !== 0) continue;
        const x0 = u.valToPos(xs[i], "x", true), x1 = u.valToPos(xs[i] + (xs[1] - xs[0] || 60), "x", true);
        ctx.fillRect(x0, top, Math.max(1, x1 - x0), height);
      }
      ctx.restore();
    }],
    draw: [(u) => {        // nudge markers
      const { ctx } = u, { top, height } = u.bbox;
      ctx.save(); ctx.strokeStyle = "rgba(88,166,255,0.8)"; ctx.setLineDash([4, 4]);
      for (const n of data.nudges) {
        const x = Math.round(u.valToPos(n.ts, "x", true));
        ctx.beginPath(); ctx.moveTo(x, top); ctx.lineTo(x, top + height); ctx.stroke();
      }
      ctx.restore();
    }],
  };

  const render = () => {
    const cols = [data.ts, data.stress, data.hr];
    if (plot) { plot.setData(cols); return; }
    const axis = { stroke: "#8b949e", grid: { stroke: "#222a35" }, ticks: { stroke: "#222a35" } };
    plot = new uPlot({
      width: el.clientWidth, height: Math.min(300, Math.max(180, el.clientWidth * 0.4)), hooks,
      scales: { y: { range: [0, 100] }, hr: { range: [40, 160] } },
      axes: [axis, { ...axis, scale: "y" }],
      series: [{}, { stroke: "#f0883e", width: 2, spanGaps: false, scale: "y" },
                   { stroke: "#58a6ff", width: 1, spanGaps: false, scale: "hr" }],
      cursor: { show: false },
    }, cols, el);
  };

  const load = async () => {
    try {
      const r = await fetch(`/api/memory/timeline?day=${dayInput.value}&res=minute`);
      if (!r.ok) return;
      data = await r.json();
      render();
    } catch (_) { /* dashboard itself unreachable: keep the last chart */ }
  };
  dayInput.addEventListener("change", load);
  window.addEventListener("resize", () => plot && plot.setSize({ width: el.clientWidth, height: plot.height }));
  load(); setInterval(load, 60000);
})();
