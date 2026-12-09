/*
 * Lastmanager-Karte
 * Lovelace-Karte für die Integration "Lastmanager" (Peak Shaving).
 *
 *   type: custom:lastmanager-card
 *   layout: cockpit | timeline | compact     (Standard: cockpit)
 *   entity: sensor.lastmanager_dashboard_daten   (optional, wird sonst gesucht)
 *   title: Lastmanager                       (optional)
 */
const VERSION = "0.7.0";

const STATUS = {
  start: ["Startet", "info", "Der Lastmanager sammelt die ersten Messwerte."],
  ok: ["Alles im grünen Bereich", "ok", "Der Netzbezug liegt innerhalb des Budgets."],
  begrenzt: ["Verbraucher begrenzt", "warn", "Einzelne Geräte sind gedrosselt oder abgeschaltet."],
  ueberlast: ["Über dem Budget", "bad", "Der Netzbezug ist höher als erlaubt, der Regler greift ein."],
  keine_messung: ["Keine Netzmessung", "bad", "Es kommen keine aktuellen Messwerte vom Zähler."],
  aus: ["Regelung aus", "idle", "Die Regelung ist ausgeschaltet."],
  netzausfall: ["Netzausfall", "bad", "Der Wechselrichter läuft im Batteriebetrieb."],
};

const ICONS = {
  power: '<path d="M12 3v9M6.5 6.5a8 8 0 1 0 11 0"/>',
  down: '<path d="M12 5v14M6 13l6 6 6-6"/>',
  up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
  tune: '<path d="M4 8h10M18 8h2M4 16h2M10 16h10"/><circle cx="16" cy="8" r="2"/><circle cx="8" cy="16" r="2"/>',
  battery: '<rect x="3" y="8" width="16" height="9" rx="2"/><path d="M21 11v3"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  bolt: '<path d="M13 3L6 13h5l-1 8 7-10h-5z"/>',
  warn: '<path d="M12 3l10 18H2z"/><path d="M12 10v5M12 18v.5"/>',
  pause: '<path d="M9 5v14M15 5v14"/>',
  cal: '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M4 10h16M9 3v4M15 3v4"/>',
  flask: '<path d="M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3"/>',
  car: '<path d="M4 15v-3l2-5h12l2 5v3zM4 15v3M20 15v3"/><circle cx="8" cy="14" r="1"/><circle cx="16" cy="14" r="1"/>',
  plug: '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"/>',
  thermo: '<path d="M10 14V5a2 2 0 0 1 4 0v9a4 4 0 1 1-4 0z"/><path d="M12 9v7"/>',
  home: '<path d="M4 11l8-7 8 7M6 10v10h12V10"/>',
};

const ico = (n, cls = "") =>
  `<svg class="ico ${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[n] || ICONS.bolt}</svg>`;

const esc = (s) =>
  String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

const fmtW = (w) => {
  if (w == null) return "–";
  const a = Math.abs(w);
  return a >= 1000 ? (w / 1000).toFixed(2).replace(".", ",") + " kW" : Math.round(w) + " W";
};
const kw = (w) => (w == null ? "–" : (w / 1000).toFixed(1).replace(".", ","));
const pad = (n) => String(n).padStart(2, "0");
const clock = (ms, sec = false) => {
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}${sec ? ":" + pad(d.getSeconds()) : ""}`;
};
const dur = (s) => {
  s = Math.max(0, Math.round(s));
  if (s >= 3600) return `${Math.floor(s / 3600)} h ${pad(Math.floor((s % 3600) / 60))} min`;
  return `${Math.floor(s / 60)}:${pad(s % 60)}`;
};

function logKind(e) {
  if (e.cmd === "error") return ["warn", "bad"];
  if (e.cmd === "off") return ["power", "warn"];
  if (e.cmd === "on") return ["power", "ok"];
  if (e.cmd === "amps") return ["tune", "info"];
  if (e.cmd === "bat") return ["battery", "warn"];
  if (e.cmd === "bat_stop" || e.cmd === "charge_on") return ["battery", "ok"];
  if (e.cmd === "charge_off") return ["plug", "warn"];
  return ["bolt", "info"];
}
const upIcon = { window: "cal", outage: "bolt", restore: "up", failsafe: "warn", battery: "battery" };

const STYLE = `
:host { display:block; }
ha-card { padding:16px; overflow:hidden; height:auto; min-width:0; }
.cols > div, .tiles, .tile, .row .x { min-width:0; }
* { box-sizing:border-box; }
.ok { --c: var(--success-color,#43a047); }
.warn { --c: var(--warning-color,#fb8c00); }
.bad { --c: var(--error-color,#e53935); }
.info { --c: var(--info-color,#039be5); }
.idle { --c: var(--disabled-text-color,#9e9e9e); }
.muted { color: var(--secondary-text-color); }
.ico { width:18px; height:18px; flex:none; }
.head { display:flex; align-items:center; gap:12px; margin-bottom:12px; }
.pill { display:inline-flex; align-items:center; gap:6px; padding:4px 12px; border-radius:999px;
  background: color-mix(in srgb, var(--c) 18%, transparent); color: var(--c); font-weight:600; font-size:14px; }
.pill .dot { width:8px; height:8px; border-radius:50%; background:var(--c); }
.pill.pulse .dot { animation: pulse 1.4s infinite; }
@keyframes pulse { 50% { opacity:.25; } }
.title { font-size:16px; font-weight:500; flex:1; }
.badge { font-size:11px; padding:2px 8px; border-radius:6px; background:color-mix(in srgb, var(--c) 18%, transparent); color:var(--c); font-weight:600; }
.sub { color:var(--secondary-text-color); font-size:13px; margin:-6px 0 12px; }
h3 { font-size:12px; text-transform:uppercase; letter-spacing:.06em; color:var(--secondary-text-color); margin:16px 0 8px; font-weight:600; }
.banner { display:flex; gap:8px; align-items:center; padding:8px 12px; border-radius:10px; margin-bottom:8px; font-size:13px;
  background:color-mix(in srgb, var(--c) 14%, transparent); color:var(--primary-text-color); border-left:4px solid var(--c); }
.banner .ico { color:var(--c); }
.cols { display:grid; grid-template-columns:1fr 1fr; gap:16px; }
@media (max-width:640px){ .cols { grid-template-columns:1fr; } ha-card { padding:12px; } .tiles { grid-template-columns:repeat(auto-fill,minmax(130px,1fr)); } .row .x { overflow-wrap:anywhere; } }
:host { contain:layout; }
.kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(110px,1fr)); gap:8px; margin-bottom:8px; }
.kpi { padding:10px 12px; border-radius:12px; background:var(--secondary-background-color,rgba(127,127,127,.1)); }
.cols .kpis { grid-template-columns:1fr; }
.kpi b { display:block; font-size:20px; font-weight:600; }
.kpi b span { font-size:inherit; color:inherit; }
.kpi span { font-size:12px; color:var(--secondary-text-color); }
.gauge { display:flex; justify-content:center; }
.gauge svg { width:100%; max-width:260px; }
svg text { fill: var(--secondary-text-color); font-size:10px; font-family:inherit; }
svg text.big { fill: var(--primary-text-color); font-size:26px; font-weight:600; }
.chart { width:100%; height:auto; display:block; }
.legend { display:flex; gap:14px; flex-wrap:wrap; font-size:12px; color:var(--secondary-text-color); margin-top:4px; }
.legend i { display:inline-block; width:14px; height:3px; border-radius:2px; margin-right:5px; vertical-align:middle; }
.tiles { display:grid; grid-template-columns:repeat(auto-fill,minmax(150px,1fr)); gap:8px; }
.tile { padding:10px 12px; border-radius:12px; background:var(--secondary-background-color,rgba(127,127,127,.1)); border-left:4px solid var(--c); min-width:0; }
.tile .n { font-weight:600; font-size:14px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; display:flex; gap:6px; align-items:center; }
.tile .n .ico { width:16px; height:16px; color:var(--c); }
.tile .p { font-size:20px; font-weight:600; margin-top:2px; }
.tile .d { font-size:12px; color:var(--secondary-text-color); }
.list { display:flex; flex-direction:column; gap:2px; }
.row { display:flex; gap:10px; align-items:flex-start; padding:6px 0; border-bottom:1px solid var(--divider-color,rgba(127,127,127,.2)); font-size:13px; }
.row:last-child { border-bottom:none; }
.row .ico { color:var(--c); margin-top:1px; }
.row .t { color:var(--secondary-text-color); font-variant-numeric:tabular-nums; min-width:46px; font-size:12px; margin-top:2px; }
.row .x { flex:1; min-width:0; }
.cd { font-variant-numeric:tabular-nums; font-weight:600; color:var(--primary-text-color); white-space:nowrap; font-size:13px; }
.empty { color:var(--secondary-text-color); font-size:13px; padding:6px 0; }
/* Zeitstrahl */
.tl { position:relative; margin:4px 0 4px 18px; padding-left:22px; border-left:2px solid var(--divider-color,rgba(127,127,127,.3)); }
.ev { position:relative; padding:5px 0 9px; font-size:13px; }
.ev::before { content:""; position:absolute; left:-31px; top:7px; width:14px; height:14px; border-radius:50%;
  background:var(--card-background-color,#fff); border:3px solid var(--c); }
.ev.future::before { border-style:dashed; background:transparent; }
.ev .when { font-size:12px; color:var(--secondary-text-color); display:flex; gap:8px; align-items:center; }
.ev .what { margin-top:1px; }
.now { position:relative; margin:8px 0; padding:6px 12px; border-radius:10px; font-weight:600; font-size:13px;
  background:color-mix(in srgb, var(--primary-color) 16%, transparent); color:var(--primary-color); display:flex; justify-content:space-between; }
.now::before { content:""; position:absolute; left:-31px; top:50%; width:18px; height:18px; margin-top:-9px; border-radius:50%; background:var(--primary-color); }
/* Kompakt */
.cmp { display:flex; flex-direction:column; gap:10px; }
.cmp .line { display:flex; align-items:center; gap:10px; font-size:13px; min-width:0; }
.cmp .line .x { flex:1; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.chips { display:flex; flex-wrap:wrap; gap:6px; }
.chip { display:inline-flex; align-items:center; gap:6px; padding:4px 10px; border-radius:999px; font-size:12px;
  background:color-mix(in srgb, var(--c) 16%, transparent); }
.chip i { width:8px; height:8px; border-radius:50%; background:var(--c); }
.bar { position:relative; height:10px; border-radius:6px; background:var(--secondary-background-color,rgba(127,127,127,.15)); overflow:hidden; }
.bar > div { height:100%; border-radius:6px; background:var(--c); transition:width .6s; }
.bar > em { position:absolute; top:0; bottom:0; width:2px; background:var(--primary-text-color); opacity:.6; }
`;

class LastmanagerCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._off = 0;
    this._timer = null;
  }

  static getStubConfig() {
    return { layout: "cockpit" };
  }

  static getConfigElement() {
    return undefined;
  }

  setConfig(config) {
    const layout = config.layout || "cockpit";
    if (!["cockpit", "timeline", "compact"].includes(layout)) {
      throw new Error("layout muss cockpit, timeline oder compact sein");
    }
    this._config = { ...config, layout };
    this._last = null;
    this._render();
  }

  getCardSize() {
    const a = this._state?.attributes;
    const n = Math.ceil((a?.devices?.length || 4) / 2);
    return { cockpit: 12 + n, timeline: 10 + n, compact: 3 }[this._config?.layout] || 6;
  }

  getGridOptions() {
    // Keine feste Zeilenzahl: Die Höhe richtet sich nach dem Inhalt
    return { columns: 12, min_columns: 4 };
  }

  set hass(hass) {
    this._hass = hass;
    const st = this._find(hass);
    this._state = st;
    const a = st?.attributes;
    if (a?.now) this._off = a.now * 1000 - Date.now();
    const sig = st ? st.last_updated + st.entity_id : "none";
    if (sig !== this._sig) {
      this._sig = sig;
      this._render();
    }
  }

  connectedCallback() {
    this._timer = setInterval(() => this._tick(), 1000);
  }

  disconnectedCallback() {
    clearInterval(this._timer);
  }

  _find(hass) {
    const c = this._config || {};
    if (c.entity) return hass.states[c.entity];
    if (this._eid && hass.states[this._eid]) return hass.states[this._eid];
    for (const [id, s] of Object.entries(hass.states)) {
      const a = s.attributes;
      if (id.startsWith("sensor.") && a && a.upcoming && a.devices && "allowed_w" in a) {
        this._eid = id;
        return s;
      }
    }
    return undefined;
  }

  _now() {
    return Date.now() + this._off;
  }

  _tick() {
    const root = this.shadowRoot;
    const now = this._now() / 1000;
    root.querySelectorAll("[data-cd]").forEach((el) => {
      const t = Number(el.dataset.cd);
      const d = t - now;
      el.textContent = d > 0 ? "in " + dur(d) : "jetzt";
    });
    root.querySelectorAll("[data-ago]").forEach((el) => {
      el.textContent = "vor " + dur(now - Number(el.dataset.ago));
    });
    const win = root.querySelector("[data-win]");
    if (win) {
      const left = Number(win.dataset.win) - now;
      win.textContent = left > 0 ? dur(left) : "0:00";
    }
  }

  /* ---------- Bausteine ---------- */

  _status(a) {
    const [label, tone, text] = STATUS[a.status] || [a.status, "info", ""];
    return { label, tone, text };
  }

  _pill(a) {
    const s = this._status(a);
    const pulse = a.status === "ueberlast" || a.status === "begrenzt" ? "pulse" : "";
    return `<span class="pill ${s.tone} ${pulse}"><span class="dot"></span>${esc(s.label)}</span>`;
  }

  _banners(a) {
    const out = [];
    if (a.dry_run)
      out.push(`<div class="banner info">${ico("flask")}<div><b>Testbetrieb</b> – es wird nur protokolliert, nichts geschaltet.</div></div>`);
    (a.paused || []).forEach((p) => {
      if (/Testbetrieb/.test(p)) return;
      out.push(`<div class="banner warn">${ico("pause")}<div>${esc(p)}</div></div>`);
    });
    return out.join("");
  }

  _gauge(a) {
    const max = Math.max(a.limit_w * 1.25, (a.forecast_w || 0) * 1.05, 1);
    const ang = (v) => Math.PI * (1 - Math.min(Math.max(v, 0), max) / max);
    const R = 90, cx = 110, cy = 105;
    const pt = (v, r = R) => [cx + r * Math.cos(ang(v)), cy - r * Math.sin(ang(v))];
    const arc = (v0, v1, r = R) => {
      const [x0, y0] = pt(v0, r), [x1, y1] = pt(v1, r);
      return `M${x0.toFixed(1)} ${y0.toFixed(1)} A${r} ${r} 0 0 1 ${x1.toFixed(1)} ${y1.toFixed(1)}`;
    };
    const f = a.forecast_w ?? 0;
    const col = a.allowed_w != null && f > a.allowed_w ? "var(--error-color,#e53935)"
      : f > a.target_w ? "var(--warning-color,#fb8c00)" : "var(--success-color,#43a047)";
    const [lx0, ly0] = pt(a.limit_w, R - 12), [lx1, ly1] = pt(a.limit_w, R + 12);
    let marker = "";
    if (a.allowed_w != null) {
      const [ax0, ay0] = pt(a.allowed_w, R - 10), [ax1, ay1] = pt(a.allowed_w, R + 10);
      marker = `<line x1="${ax0}" y1="${ay0}" x2="${ax1}" y2="${ay1}" stroke="var(--primary-text-color)" stroke-width="2" stroke-dasharray="3 2"/>`;
    }
    return `<div class="gauge"><svg viewBox="0 0 220 130">
      <path d="${arc(0, max)}" fill="none" stroke="var(--divider-color,rgba(127,127,127,.3))" stroke-width="14" stroke-linecap="round"/>
      ${f > 0 ? `<path d="${arc(0, Math.min(f, max))}" fill="none" stroke="${col}" stroke-width="14" stroke-linecap="round"/>` : ""}
      <line x1="${lx0}" y1="${ly0}" x2="${lx1}" y2="${ly1}" stroke="var(--error-color,#e53935)" stroke-width="3"/>
      ${marker}
      <text x="${cx}" y="${cy - 14}" text-anchor="middle" class="big">${kw(f)}</text>
      <text x="${cx}" y="${cy + 2}" text-anchor="middle">kW Prognose Viertelstunde</text>
      <text x="${cx}" y="${cy + 18}" text-anchor="middle">Grenze ${kw(a.limit_w)} kW · erlaubt jetzt ${kw(a.allowed_w)} kW</text>
    </svg></div>`;
  }

  _chart(a) {
    const W = 600, H = 190, L = 34, Rr = 8, T = 8, B = 22;
    const s = a.series || [];
    if (s.length < 2) return `<div class="empty">Der Verlauf füllt sich in wenigen Sekunden …</div>`;
    const t0 = s[0][0], t1 = Math.max(s[s.length - 1][0], t0 + 60);
    const ymax = Math.max(a.limit_w * 1.2, ...s.map((p) => p[1]), 1000);
    const X = (t) => L + ((t - t0) / (t1 - t0)) * (W - L - Rr);
    const Y = (v) => T + (1 - v / ymax) * (H - T - B);
    const line = (i) => s.map((p, k) => `${k ? "L" : "M"}${X(p[0]).toFixed(1)} ${Y(p[i]).toFixed(1)}`).join(" ");
    const area = `${line(1)} L${X(t1)} ${Y(0)} L${X(t0)} ${Y(0)} Z`;
    // 15-Minuten-Raster
    let grid = "";
    for (let t = Math.ceil(t0 / 900) * 900; t <= t1; t += 900) {
      grid += `<line x1="${X(t)}" x2="${X(t)}" y1="${T}" y2="${H - B}" stroke="var(--divider-color,rgba(127,127,127,.3))" stroke-dasharray="2 4"/>
        <text x="${X(t)}" y="${H - 6}" text-anchor="middle">${clock(t * 1000)}</text>`;
    }
    const step = ymax > 12000 ? 5000 : ymax > 6000 ? 2000 : 1000;
    let yl = "";
    for (let v = 0; v <= ymax; v += step)
      yl += `<line x1="${L}" x2="${W - Rr}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--divider-color,rgba(127,127,127,.18))"/><text x="${L - 4}" y="${Y(v) + 3}" text-anchor="end">${kw(v)}</text>`;
    // Aktionen als Punkte
    const dots = (a.log || [])
      .filter((e) => e.t >= t0 && e.t <= t1)
      .map((e) => {
        const [, tone] = logKind(e);
        const col = { ok: "#43a047", warn: "#fb8c00", bad: "#e53935", info: "#039be5" }[tone];
        return `<circle cx="${X(e.t).toFixed(1)}" cy="${H - B - 6}" r="4.5" fill="${col}" stroke="var(--card-background-color,#fff)" stroke-width="1.5"><title>${esc(e.text)}</title></circle>`;
      })
      .join("");
    return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Netzbezug der letzten Stunde">
      ${yl}${grid}
      <path d="${area}" fill="var(--primary-color)" opacity=".12"/>
      <path d="${line(1)}" fill="none" stroke="var(--primary-color)" stroke-width="2" stroke-linejoin="round"/>
      <path d="${line(2)}" fill="none" stroke="var(--success-color,#43a047)" stroke-width="1.5" stroke-dasharray="5 3"/>
      <line x1="${L}" x2="${W - Rr}" y1="${Y(a.limit_w)}" y2="${Y(a.limit_w)}" stroke="var(--error-color,#e53935)" stroke-width="1.5"/>
      ${dots}
    </svg>
    <div class="legend"><span><i style="background:var(--primary-color)"></i>Netzbezug</span><span><i style="background:var(--success-color,#43a047)"></i>erlaubt jetzt</span><span><i style="background:var(--error-color,#e53935)"></i>Grenze</span><span>● Aktionen</span></div>`;
  }

  _hist(a) {
    const h = a.hist || [];
    if (!h.length) return `<div class="empty">Noch keine abgeschlossene Viertelstunde.</div>`;
    const W = 600, H = 110, L = 34, T = 6, B = 18;
    const ymax = Math.max(a.limit_w * 1.2, ...h.map((p) => p[1]), 1000);
    const bw = (W - L - 8) / h.length;
    const Y = (v) => T + (1 - v / ymax) * (H - T - B);
    const bars = h.map((p, i) => {
      const over = p[1] > a.limit_w, near = p[1] > a.target_w;
      const col = over ? "var(--error-color,#e53935)" : near ? "var(--warning-color,#fb8c00)" : "var(--success-color,#43a047)";
      const x = L + i * bw + bw * 0.15;
      return `<rect x="${x.toFixed(1)}" y="${Y(p[1]).toFixed(1)}" width="${(bw * 0.7).toFixed(1)}" height="${(H - B - Y(p[1])).toFixed(1)}" rx="2" fill="${col}"><title>${clock(p[0] * 1000)}: ${fmtW(p[1])}</title></rect>
        ${i % 4 === 0 ? `<text x="${x + bw * 0.35}" y="${H - 4}" text-anchor="middle">${clock(p[0] * 1000)}</text>` : ""}`;
    }).join("");
    return `<svg class="chart" viewBox="0 0 ${W} ${H}"><text x="${L - 4}" y="${Y(0) + 3}" text-anchor="end">0</text>
      <text x="${L - 4}" y="${Y(a.limit_w) + 3}" text-anchor="end">${kw(a.limit_w)}</text>
      <line x1="${L}" x2="${W - 8}" y1="${Y(a.limit_w)}" y2="${Y(a.limit_w)}" stroke="var(--error-color,#e53935)" stroke-width="1.5"/>
      ${bars}</svg>`;
  }

  _tiles(a) {
    const toneOf = { ok: "ok", limited: "warn", off: "bad", pending: "info", outage: "bad", battery: "info" };
    const iconOf = { range: "car", switch: "car", appliance: "plug", battery: "battery", setpoint: "thermo" };
    return `<div class="tiles">${(a.devices || []).map((d) => {
      const tone = !d.available ? "idle" : toneOf[d.state] || "idle";
      const p = d.kind === "battery"
        ? (d.soc != null ? Math.round(d.soc) + " %" : "–")
        : d.kind === "setpoint"
          ? (d.value != null ? String(d.value).replace(".", ",") : "–")
          : fmtW(d.power_w);
      const extra = (d.kind === "battery" || d.kind === "setpoint") && d.power_w != null ? ` · ${fmtW(d.power_w)}` : d.amps != null && d.on ? ` · ${d.amps} A` : "";
      return `<div class="tile ${tone}"><div class="n">${ico(iconOf[d.kind] || "bolt")}<span>${esc(d.name)}</span></div>
        <div class="p">${p}</div><div class="d">${esc(!d.available ? "nicht erreichbar" : d.detail)}${extra}</div></div>`;
    }).join("")}</div>`;
  }

  _upcoming(a, limit = 6) {
    const up = (a.upcoming || []).slice(0, limit);
    if (!up.length) return `<div class="empty">Aktuell ist nichts geplant.</div>`;
    return `<div class="list">${up.map((u) => `<div class="row info">${ico(upIcon[u.kind] || "clock")}<div class="x">${esc(u.text)}<div class="muted">${clock(u.t * 1000)} Uhr</div></div><span class="cd" data-cd="${u.t}"></span></div>`).join("")}</div>`;
  }

  _logRows(a, limit = 8) {
    const log = (a.log || []).slice(-limit).reverse();
    if (!log.length) return `<div class="empty">Noch keine Aktionen.</div>`;
    return `<div class="list">${log.map((e) => {
      const [ic, tone] = logKind(e);
      const txt = e.text.replace(/^\[Test\]\s*/, "");
      return `<div class="row ${tone}">${ico(ic)}<div class="x">${esc(txt)}${e.test ? ' <span class="badge info">Test</span>' : ""}</div><span class="t">${clock(e.t * 1000)}</span></div>`;
    }).join("")}</div>`;
  }

  _kpis(a) {
    return `<div class="kpis">
      <div class="kpi"><b>${fmtW(a.series?.length ? a.series[a.series.length - 1][1] : null)}</b><span>Netzbezug jetzt</span></div>
      <div class="kpi"><b><span data-win="${a.window_end || 0}">–</span></b><span>bis Viertelstunde endet</span></div>
      <div class="kpi"><b>${fmtW(a.month_peak_w)}</b><span>Spitze diesen Monat</span></div>
    </div>`;
  }

  /* ---------- Layouts ---------- */

  _cockpit(a) {
    const s = this._status(a);
    return `${this._head(a)}<div class="sub">${esc(s.text)}</div>${this._banners(a)}
      <div class="cols"><div>${this._gauge(a)}</div><div>${this._kpis(a)}</div></div>
      <h3>Netzbezug – letzte Stunde</h3>${this._chart(a)}
      <h3>Geräte</h3>${this._tiles(a)}
      <div class="cols">
        <div><h3>Als Nächstes</h3>${this._upcoming(a)}</div>
        <div><h3>Letzte Aktionen</h3>${this._logRows(a)}</div>
      </div>
      <h3>Spitzen der letzten Viertelstunden</h3>${this._hist(a)}`;
  }

  _timeline(a) {
    const past = (a.log || []).slice(-8);
    const future = (a.upcoming || []).slice(0, 6).reverse();
    const rowsPast = past.map((e) => {
      const [ic, tone] = logKind(e);
      return `<div class="ev ${tone}"><div class="when">${ico(ic)}<span>${clock(e.t * 1000, true)}</span><span data-ago="${e.t}"></span>${e.test ? '<span class="badge info">Test</span>' : ""}</div>
        <div class="what">${esc(e.text.replace(/^\[Test\]\s*/, ""))}</div></div>`;
    }).join("") || `<div class="empty">Noch keine Aktionen.</div>`;
    const rowsFuture = future.map((u) => `<div class="ev future info"><div class="when">${ico(upIcon[u.kind] || "clock")}<span>${clock(u.t * 1000)} Uhr</span><span class="cd" data-cd="${u.t}"></span></div>
        <div class="what">${esc(u.text)}</div></div>`).join("") || `<div class="empty">Aktuell ist nichts geplant.</div>`;
    return `${this._head(a)}${this._banners(a)}${this._kpis(a)}${this._chart(a)}
      <h3>Verlauf und Ausblick</h3>
      <div class="tl">
        ${rowsFuture}
        <div class="now">${ico("clock")}<span>Jetzt · ${esc(this._status(a).label)}</span><span>${fmtW(a.series?.length ? a.series[a.series.length - 1][1] : null)}</span></div>
        ${rowsPast}
      </div>
      <h3>Geräte</h3>${this._tiles(a)}`;
  }

  _compact(a) {
    const cur = a.series?.length ? a.series[a.series.length - 1][1] : 0;
    const ratio = Math.min(100, (cur / Math.max(a.limit_w, 1)) * 100);
    const tone = a.allowed_w != null && cur > a.allowed_w ? "bad" : cur > a.target_w ? "warn" : "ok";
    const last = (a.log || []).slice(-1)[0];
    const next = (a.upcoming || [])[0];
    const chips = (a.devices || []).map((d) => {
      const t = !d.available ? "idle" : { ok: "ok", limited: "warn", off: "bad", pending: "info", outage: "bad", battery: "info" }[d.state] || "idle";
      return `<span class="chip ${t}" title="${esc(d.detail)}"><i></i>${esc(d.name)}</span>`;
    }).join("");
    return `<div class="cmp">
      <div class="head" style="margin:0">${this._pill(a)}<span class="title">${esc(this._config.title || "Lastmanager")}</span>${a.dry_run ? '<span class="badge info">Test</span>' : ""}</div>
      <div class="line"><b>${fmtW(cur)}</b><div class="bar ${tone}" style="flex:1"><div style="width:${ratio}%"></div><em style="left:${Math.min(100, (a.target_w / Math.max(a.limit_w, 1)) * 100)}%"></em></div><span class="muted">${kw(a.limit_w)} kW</span></div>
      <div class="chips">${chips}</div>
      ${next ? `<div class="line info">${ico(upIcon[next.kind] || "clock")}<span class="x">${esc(next.text)}</span><span class="cd" data-cd="${next.t}"></span></div>` : ""}
      ${last ? `<div class="line ${logKind(last)[1]}">${ico(logKind(last)[0])}<span class="x">${esc(last.text.replace(/^\[Test\]\s*/, ""))}</span><span class="muted" data-ago="${last.t}"></span></div>` : ""}
      ${(a.paused || []).filter((p) => !/Testbetrieb/.test(p)).map((p) => `<div class="line warn">${ico("pause")}<span class="x">${esc(p)}</span></div>`).join("")}
    </div>`;
  }

  _head(a) {
    return `<div class="head">${this._pill(a)}<span class="title">${esc(this._config.title || "Lastmanager")}</span>${a.use_battery ? ico("battery") : ""}</div>`;
  }

  _render() {
    if (!this._config) return;
    const a = this._state?.attributes;
    let body;
    if (!this._hass) body = '<div class="empty">Lade …</div>';
    else if (!a || !a.devices)
      body = `<div class="empty">Keine Lastmanager-Daten gefunden. Prüfe, ob die Integration läuft und gib ggf. <code>entity:</code> an (Sensor „Dashboard-Daten“).</div>`;
    else {
      try {
        body = this[`_${this._config.layout}`](a);
      } catch (e) {
        console.error("lastmanager-card", e);
        body = `<div class="empty">Darstellungsfehler: ${esc(e.message)}</div>`;
      }
    }
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>${body}</ha-card>`;
    this._tick();
  }
}

if (!customElements.get("lastmanager-card")) customElements.define("lastmanager-card", LastmanagerCard);
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "lastmanager-card")) {
  window.customCards.push({
    type: "lastmanager-card",
    name: "Lastmanager",
    description: "Zustand, Aktionsverlauf und geplante Abläufe des Lastmanagers (layout: cockpit, timeline, compact).",
    preview: false,
  });
}
console.info(`%c LASTMANAGER-CARD %c ${VERSION} `, "background:#039be5;color:#fff", "");
