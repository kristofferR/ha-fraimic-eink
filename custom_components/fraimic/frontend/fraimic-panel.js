/* Fraimic panel. Native web component, no build step or external runtime. */

const API = "/api/fraimic";
const SEARCH_DELAY = 350;
const PREVIEW_CACHE_BYTES = 24 * 1024 * 1024;
const DITHER_LABELS = { auto: "Automatic", bayer: "Bayer", none: "None", floyd_steinberg: "Floyd-Steinberg", atkinson: "Atkinson", official: "Fraimic official" };
const SOURCE_LIMIT = 40;
const ALL_SOURCES_LIMIT = 8;
const INITIAL_RENDER_LIMIT = 60;
const RENDER_PAGE_SIZE = 60;
const SIGNED_PATH_LIMIT = 512;
const QUEUE_SNAPS = [220, 320, 420];
const END_ACTIONS = [
  ["stop", "Stop", "The last picture stays on the frame."],
  ["repeat", "Repeat queue", "Play your queue again from the start."],
  ["auto", "Auto mode", "Keep showing new art from your sources."],
];
const AUTO_INTERVALS = [[1800, "30 minutes"], [3600, "1 hour"], [7200, "2 hours"], [14400, "4 hours"], [21600, "6 hours"], [43200, "12 hours"], [86400, "Once a day"]];
const AVOID_REPEATS = [[0, "Off"], [7, "7 days"], [30, "30 days"], [90, "90 days"], [-1, "Until all shown"]];
const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
// Intervals (minutes) a frame's own wake schedule accepts: they divide a day.
const WAKE_INTERVALS = [[60, "1 h"], [90, "1.5 h"], [120, "2 h"], [180, "3 h"], [240, "4 h"], [360, "6 h"], [480, "8 h"], [720, "12 h"], [1440, "24 h"]];
const MAX_WAKE_TIMES = 4;
const MAX_AUTO_SOURCES = 12;
const AI_SAMPLE = "a fox reading under a lamp";
const AI_SERVICES = [["openrouter", "OpenRouter"], ["local", "Local server"], ["ai_task", "Home Assistant AI Task"]];
const AI_PROVIDERS = [["", "None"], ...AI_SERVICES];
const AI_SHORT_NAMES = { openrouter: "OpenRouter", local: "Local server", ai_task: "AI Task" };
// This browser's service and model picks in Create.
const AI_CHOICE_KEY = "fraimic-ai-create";
// Turns mic audio into 16-bit PCM for Assist, like Home Assistant's own recorder.
const RECORDER_WORKLET = `registerProcessor("fraimic-recorder", class extends AudioWorkletProcessor {
  process([input]) {
    const samples = input?.[0];
    if (samples?.length) {
      const pcm = new Int16Array(samples.length);
      for (let i = 0; i < samples.length; i++) {
        const sample = Math.max(-1, Math.min(1, samples[i]));
        pcm[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      }
      this.port.postMessage(pcm, [pcm.buffer]);
    }
    return true;
  }
});`;
const VOICE_MODES = [["art", "Create artwork"], ["fraimic", "Use Fraimic's AI"], ["assist", "Ask Assist"], ["fixed", "Show a fixed picture"]];
// Mirrors ai_art.apply_template so the dialogs can show the exact prompt.
const applyTemplate = (template, request) => {
  const text = String(request || "").split(/\s+/).filter(Boolean).join(" ");
  if (!template.includes("{prompt}")) return `${template.trim()} ${text}`.trim();
  return template.replaceAll("{prompt}", text.replace(/\.+$/, "")).trim();
};
const usd = (value) => value == null ? "" : value === 0 ? "Free" : `$${value < 0.1 ? value.toFixed(3) : value.toFixed(2)}`;
const languageName = (code) => {
  try { return new Intl.DisplayNames([navigator.language], { type: "language" }).of(code) || code; } catch (_error) { return code; }
};
const PALETTE = ["black", "white", "yellow", "red", "blue", "green", "neutral"];
const PLATE_THEME = {
  black: ["var(--primary-text-color)", "var(--primary-background-color)"],
  white: ["var(--primary-background-color)", "var(--primary-text-color)"],
  yellow: ["var(--warning-color)", "var(--primary-text-color)"],
  red: ["var(--error-color)", "var(--text-primary-color)"],
  blue: ["var(--primary-color)", "var(--text-primary-color)"],
  green: ["var(--success-color)", "var(--primary-text-color)"],
};
const ANCHORS = [
  "top_left", "top", "top_right", "left", "center", "right",
  "bottom_left", "bottom", "bottom_right",
];
const OVERLAY_TYPES = [
  "clock", "date", "todo", "agenda", "weather", "stat",
  "entities", "chart", "gauge", "text", "caption",
];

const h = (value) => String(value ?? "")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;")
  .replaceAll('"', "&quot;")
  .replaceAll("'", "&#039;");

const storedArray = (key, fallback = []) => {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "null");
    return Array.isArray(value) ? value.filter((item) => typeof item === "string") : fallback;
  } catch (_error) { return fallback; }
};

const storedObject = (key) => {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "null");
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  } catch (_error) { return {}; }
};

const storeValue = (key, value) => {
  try { localStorage.setItem(key, value); } catch (_error) { /* storage is optional */ }
};

const css = String.raw`
  :host {
    --frame-aspect: 4 / 3;
    --top-h: 56px;
    --filter-h: 48px;
    --player-h: 64px;
    --panel-left: 0px;
    --panel-right: 0px;
    --chrome: var(--app-header-background-color, var(--card-background-color));
    --surface: var(--card-background-color, var(--secondary-background-color));
    --text: var(--primary-text-color);
    --muted: var(--secondary-text-color);
    --line: var(--divider-color);
    --accent: var(--primary-color);
    --accent-text: var(--text-primary-color, var(--primary-background-color));
    display: block;
    min-height: 100%;
    color: var(--text);
    background: var(--primary-background-color);
    font-family: var(--paper-font-body1_-_font-family, system-ui, sans-serif);
  }
  * { box-sizing: border-box; }
  button, input, select, textarea { font: inherit; color: inherit; }
  button, [role="button"], input, select, textarea { min-height: 44px; }
  button:focus-visible, input:focus-visible, select:focus-visible,
  textarea:focus-visible, [tabindex]:focus-visible {
    outline: 2px solid var(--accent); outline-offset: 2px;
  }
  button { border: 0; background: none; cursor: pointer; }
  .shell { min-height: 100vh; padding-bottom: var(--player-h); }
  .top {
    position: sticky; top: 0; z-index: 30; height: var(--top-h);
    display: flex; align-items: center; gap: 8px; padding: 0 16px;
    background: var(--chrome); border-bottom: 1px solid var(--line);
  }
  .brand, .crumb { font-size: 17px; font-weight: 650; letter-spacing: -.02em; white-space: nowrap; }
  .crumb { color: var(--muted); }
  .spacer { flex: 1 1 auto; }
  .frames { display: flex; align-items: center; gap: 6px; overflow-x: auto; scrollbar-width: none; }
  .frames::-webkit-scrollbar { display: none; }
  .chip, .btn, .icon-btn, .seg button {
    border: 1px solid var(--line); border-radius: 4px; background: var(--surface);
  }
  .chip { border-radius: 16px; }
  .chip, .btn { height: 32px; min-height: 32px; padding: 0 10px; display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; }
  .chip.selected, .btn.primary, .seg button.selected {
    background: var(--accent); color: var(--accent-text); border-color: var(--accent);
  }
  .btn.quiet { border-color: transparent; background: transparent; }
  .btn:disabled, .create-mic:disabled { opacity: .45; cursor: default; }
  .btn.small { height: 28px; min-height: 28px; font-size: 12px; }
  .icon-btn { width: 44px; height: 44px; display: inline-grid; place-items: center; border-color: transparent; background: transparent; }
  ha-icon { --mdc-icon-size: 20px; }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--disabled-text-color); flex: none; }
  .dot.online { background: var(--success-color); }
  .dot.charging { background: var(--warning-color); }
  .filter {
    position: sticky; top: var(--top-h); z-index: 25; min-height: var(--filter-h);
    display: flex; align-items: center; gap: 7px; padding: 7px 16px;
    background: var(--chrome); border-bottom: 1px solid var(--line); flex-wrap: nowrap;
    overflow-x: auto; scrollbar-width: none;
  }
  .filter::-webkit-scrollbar { display: none; }
  .search { position: relative; width: min(340px, 32vw); min-width: 220px; }
  .search ha-icon { position: absolute; left: 10px; top: 12px; color: var(--muted); pointer-events: none; }
  .search input, .field input, .field select, .field textarea {
    width: 100%; border: 1px solid var(--line); border-radius: 6px;
    background: var(--surface); padding: 0 10px;
  }
  .search input { height: 34px; min-height: 34px; padding-left: 36px; }
  .counter { color: var(--muted); font-size: 12px; white-space: nowrap; }
  main { min-height: calc(100vh - var(--top-h) - var(--player-h)); }
  .browse-layout { display: grid; grid-template-columns: 232px minmax(0, 1fr); min-height: calc(100vh - var(--top-h) - var(--filter-h) - var(--player-h)); }
  .browse-results { min-width: 0; }
  .source-rail {
    position: sticky; top: calc(var(--top-h) + var(--filter-h)); align-self: start;
    height: calc(100vh - var(--top-h) - var(--filter-h) - var(--player-h));
    overflow-y: auto; padding: 9px 7px 18px; border-right: 1px solid var(--line);
    background: var(--chrome);
  }
  .source-group-label {
    padding: 11px 9px 5px; color: var(--muted); font-size: 10px;
    font-weight: 700; letter-spacing: .07em; text-transform: uppercase;
  }
  .source-tree { position: relative; }
  .source-tree.drag-over::before { content: ""; position: absolute; z-index: 2; left: 6px; right: 6px; top: 0; height: 2px; background: var(--accent); }
  .source-tree-row { display: flex; align-items: center; min-width: 0; }
  .source-grip { width: 22px; min-height: 36px; display: grid; place-items: center; color: var(--muted); cursor: grab; opacity: .45; }
  .source-tree:hover > .source-tree-row > .source-grip, .source-grip:focus-visible { opacity: 1; }
  .source-expand { width: 26px; min-height: 36px; display: grid; place-items: center; color: var(--muted); }
  .source-expand ha-icon { transition: transform 140ms ease; }
  .source-expand[aria-expanded="true"] ha-icon { transform: rotate(90deg); }
  .source-expand-placeholder { width: 26px; flex: none; }
  .source-option {
    min-width: 0; min-height: 38px; flex: 1; display: flex; align-items: center; gap: 7px;
    padding: 5px 7px; border-left: 2px solid transparent; color: var(--muted);
    text-align: left;
  }
  .source-option:hover { color: var(--text); background: var(--secondary-background-color); }
  .source-option.selected { border-left-color: var(--accent); color: var(--text); background: var(--secondary-background-color); }
  .source-option.favorites { color: var(--error-color); }
  .source-option:disabled { color: var(--disabled-text-color); cursor: default; }
  .source-option span:first-of-type { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .source-option .source-meta { margin-left: auto; color: var(--muted); font-size: 10px; }
  .source-option ha-icon { --mdc-icon-size: 16px; flex: none; }
  .source-children { display: none; padding-left: 32px; }
  .source-children.open { display: block; }
  .source-child-row { display: grid; grid-template-columns: 22px minmax(0, 1fr); align-items: center; min-width: 0; }
  .source-child-row .source-expand { width: 22px; }
  .source-child-row .source-expand-placeholder { width: 22px; }
  .source-child-row .source-option { min-height: 34px; padding-top: 3px; padding-bottom: 3px; font-size: 12px; }
  .source-child-row > .source-children { grid-column: 2; width: 100%; padding-left: 12px; }
  .source-divider { height: 1px; margin: 10px 7px 3px; background: var(--line); }
  .content { padding: 18px 16px 28px; }
  .failure {
    display: flex; align-items: center; gap: 8px; padding: 10px 16px;
    border-bottom: 1px solid var(--line); color: var(--muted); font-size: 13px;
  }
  .row-head { display: flex; align-items: baseline; gap: 10px; margin: 18px 0 9px; }
  .row-head h2 { margin: 0; font-size: 15px; font-weight: 650; }
  .masonry { columns: 180px; column-gap: 14px; }
  .tile {
    display: inline-block; width: 100%; margin: 0 0 17px;
    break-inside: avoid; border-radius: 8px; contain: paint;
  }
  .tile:focus-visible {
    outline: 0;
    box-shadow: inset 0 0 0 2px var(--accent);
  }
  .art {
    position: relative; width: 100%; aspect-ratio: var(--art-aspect, 4 / 3);
    overflow: hidden; border-radius: 8px; background: #0d0d0d;
  }
  .art img { width: 100%; height: 100%; object-fit: cover; display: block; }
  .glass { aspect-ratio: var(--frame-aspect); border-radius: 4px; background: #0d0d0d; overflow: hidden; }
  .glass img { width: 100%; height: 100%; object-fit: cover; }
  img.image-failed { visibility: hidden; }
  .cap { padding-top: 7px; min-width: 0; line-height: 1.35; }
  .cap b, .cap span { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .cap b { font-size: 13px; font-weight: 600; }
  .cap span { color: var(--muted); font-size: 12px; }
  .actions {
    position: absolute; left: 0; right: 0; bottom: 0; padding: 24px 8px 8px;
    display: flex; gap: 6px; align-items: center; opacity: 0;
    background: linear-gradient(transparent, color-mix(in srgb, #0d0d0d 88%, transparent));
  }
  .tile:hover .actions, .tile:focus-within .actions { opacity: 1; }
  .actions .btn { height: 26px; min-height: 26px; padding: 0 7px; font-size: 11px; }
  .actions .icon-btn { width: 28px; height: 28px; min-height: 28px; color: var(--primary-text-color); }
  .tile-heart {
    position: absolute; top: 2px; right: 2px; width: 36px; height: 36px; min-height: 36px;
    display: grid; place-items: center; color: #fff; opacity: 0;
    filter: drop-shadow(0 1px 2px rgba(0, 0, 0, .75));
  }
  .tile-heart ha-icon { --mdc-icon-size: 22px; }
  .tile:hover .tile-heart, .tile:focus-within .tile-heart, .tile-heart[aria-pressed="true"] { opacity: 1; }
  .queue-head .icon-btn[aria-pressed="true"] { color: var(--accent); background: var(--surface); }
  .favorite-btn[aria-pressed="true"], .tile-heart[aria-pressed="true"] { color: var(--error-color); }
  .favorites-chip ha-icon { --mdc-icon-size: 15px; }
  .favorites-chip.selected { color: var(--error-color); background: var(--surface); border-color: var(--line); }
  .badge { position: absolute; top: 7px; padding: 3px 6px; border-radius: 4px; background: var(--surface); color: var(--text); font-size: 10px; }
  .badge.right { right: 7px; }
  .loading-grid { columns: 180px; column-gap: 14px; }
  .placeholder { display: inline-block; width: 100%; margin-bottom: 14px; break-inside: avoid; }
  .block { aspect-ratio: var(--skeleton-aspect); background: var(--divider-color); border-radius: 8px; }
  .block-line { height: 11px; width: 68%; margin-top: 8px; border-radius: 3px; background: var(--divider-color); }
  .empty { max-width: 620px; margin: 0 auto; padding: 72px 24px; text-align: center; }
  .empty h2 { margin: 0 0 8px; font-size: 22px; }
  .empty p { color: var(--muted); line-height: 1.5; }
  .empty-actions { display: flex; gap: 8px; justify-content: center; flex-wrap: wrap; margin-top: 18px; }
  .adding-bar { position: sticky; top: calc(var(--top-h) + var(--filter-h)); z-index: 20; display: flex; align-items: center; gap: 8px; min-height: 42px; padding: 6px 16px; background: var(--surface); border-bottom: 1px solid var(--line); }
  .load-more { display: flex; justify-content: center; padding: 12px 0 4px; }
  .shell.queue-open main { opacity: .35; pointer-events: none; }
  .player {
    position: fixed; z-index: 50; left: var(--panel-left); right: var(--panel-right); bottom: 0; height: var(--player-h);
    display: flex; align-items: center; gap: 10px; padding: 0 16px;
    background: var(--chrome); border-top: 1px solid var(--line);
  }
  .player.unreachable .player-art { opacity: .45; }
  .player.unreachable { border-top-color: var(--error-color); }
  .player-art { width: 52px; flex: none; }
  .player-copy { min-width: 0; max-width: 340px; }
  .player-copy b, .player-copy span { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  .player-copy b { font-size: 13px; } .player-copy span { font-size: 12px; color: var(--muted); }
  .transport { display: flex; align-items: center; }
  .progress { width: min(220px, 18vw); height: 2px; background: var(--line); }
  .progress i { display: block; height: 100%; background: var(--accent); }
  .menu {
    position: fixed; z-index: 90; width: min(300px, calc(100vw - 24px)); padding: 6px;
    background: var(--surface); border: 1px solid var(--line); border-radius: 8px;
    box-shadow: var(--ha-card-box-shadow, none);
  }
  .menu.top-menu { top: 52px; right: 12px; }
  .menu.player-menu { right: 12px; bottom: 60px; }
  .menu h3 { margin: 8px 10px; font-size: 13px; }
  .menu button { width: 100%; display: flex; align-items: center; gap: 9px; padding: 0 10px; text-align: left; border-radius: 5px; }
  .menu button:hover { background: var(--secondary-background-color); }
  .menu button span:last-child { margin-left: auto; color: var(--muted); font-size: 12px; }
  .queue-sheet {
    position: fixed; z-index: 45; left: var(--panel-left); right: var(--panel-right); bottom: var(--player-h);
    height: var(--queue-height, 420px); max-height: min(420px, calc(100vh - var(--top-h) - var(--player-h)));
    background: var(--surface); border-top: 1px solid var(--line); overflow: auto;
    transition: height 180ms ease-out;
  }
  .queue-sheet.dragging { transition: none; user-select: none; }
  .queue-handle { position: absolute; top: 10px; left: 50%; z-index: 3; width: 56px; height: 20px; display: grid; place-items: start center; transform: translateX(-50%); cursor: ns-resize; touch-action: none; }
  .queue-handle::after { content: ""; width: 42px; height: 4px; border-radius: 4px; background: var(--disabled-text-color); }
  .queue-head { display: flex; align-items: center; gap: 8px; padding: 8px 16px; }
  .queue-toolbar { position: sticky; top: 0; z-index: 2; min-height: 48px; padding-top: 14px; background: var(--surface); }
  .queue-head h2 { margin: 0; font-size: 14px; }
  .queue-interval { height: 38px; min-height: 38px; align-items: flex-start; flex-direction: column; justify-content: center; gap: 0; line-height: 1.1; }
  .queue-interval small { color: var(--muted); font-size: 9px; font-weight: 500; }
  .queue-interval b { font-size: 12px; }
  .queue-interval-menu { width: 230px; margin: 0 60px 8px auto; padding: 6px; border: 1px solid var(--line); border-radius: 8px; background: var(--chrome); }
  .queue-interval-menu h3 { margin: 7px 10px; font-size: 13px; }
  .queue-interval-menu button { width: 100%; min-height: 40px; display: flex; align-items: center; padding: 0 10px; text-align: left; }
  .queue-interval-menu button:hover { background: var(--secondary-background-color); }
  .queue-interval-menu button span { margin-left: auto; color: var(--muted); font-size: 11px; }
  .wake-menu { width: 320px; padding: 12px; }
  .wake-menu h3 { margin: 0 0 8px; }
  .wake-menu .seg { flex-wrap: wrap; }
  .wake-menu .seg button, .wake-menu .wake-actions button, .wake-menu .wake-line > button, .wake-menu .wake-time button { width: auto; min-height: 30px; height: 30px; padding: 0 9px; font-size: 12px; }
  .wake-line { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin-top: 10px; }
  .wake-line .label { width: 100%; color: var(--muted); font-size: 11px; }
  .wake-time { display: inline-flex; align-items: center; }
  .wake-time input { height: 30px; }
  .wake-sum { display: grid; gap: 4px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line); font-size: 12px; }
  .wake-sum div { display: flex; justify-content: space-between; gap: 10px; }
  .wake-sum span, .wake-hint { color: var(--muted); }
  .wake-hint { margin: 10px 0 0; font-size: 11px; line-height: 1.45; }
  .wake-actions { display: flex; gap: 8px; margin-top: 12px; }
  .row-time { margin-left: auto; color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .row-time.next { color: var(--accent); font-weight: 600; }
  .queue-list { margin: 0; padding: 0; list-style: none; }
  .queue-row { min-height: 68px; display: flex; align-items: center; gap: 10px; padding: 7px 16px; border-bottom: 1px solid var(--line); cursor: pointer; }
  .queue-row:hover { background: var(--secondary-background-color); }
  .queue-row.drag-over { border-top: 2px solid var(--accent); }
  .queue-head.drag-over { box-shadow: inset 0 2px 0 var(--accent); }
  .queue-now { display: flex; align-items: center; gap: 10px; padding: 14px 16px 8px; }
  .queue-now .row-art { outline: 1px solid var(--accent); outline-offset: 1px; }
  .queue-head .sub, .queue-more { color: var(--muted); font-size: 12px; font-weight: 400; }
  .queue-more { padding: 10px 16px 16px; }
  .grip { color: var(--muted); cursor: grab; }
  .row-art { width: 52px; flex: none; }
  button.row-art, button.player-art { min-height: 0; padding: 0; display: block; }
  button.row-art:hover, button.player-art:hover { outline: 1px solid var(--accent); outline-offset: 1px; }
  .dither-preview { position: relative; display: grid; place-items: center; }
  .dither-preview .counter { position: absolute; inset: 0; display: grid; place-items: center; text-align: center; white-space: normal; padding: 0 24px; }
  .dither-preview img { position: relative; }
  .dither-modal .dialog-body { padding: 12px; }
  .row-copy { min-width: 0; flex: 1; }
  .row-copy .auto-tag { display: inline; margin-right: 6px; padding: 0 4px; border: 1px solid var(--line); border-radius: 3px; color: var(--accent); font-size: 10px; font-weight: 700; letter-spacing: .05em; vertical-align: 1px; }
  .auto-divider { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; padding: 10px 16px 8px; border-bottom: 1px solid var(--line); background: var(--secondary-background-color); }
  .auto-divider.drag-over { box-shadow: inset 0 2px 0 var(--accent); }
  .auto-divider b { display: inline-flex; align-items: center; gap: 6px; margin-right: 4px; font-size: 13px; }
  .auto-divider .chip { height: 24px; min-height: 24px; padding: 0 8px; font-size: 11px; }
  .auto-list .row-copy, .auto-list .row-art { opacity: .8; }
  .end-menu button { flex-direction: column; align-items: flex-start; justify-content: center; gap: 1px; padding: 6px 10px; }
  .end-menu button small { color: var(--muted); font-size: 11px; }
  .end-menu button[aria-checked="true"] b { color: var(--accent); }
  .dialog.auto-dialog { width: min(640px, 94vw); }
  .auto-section { margin-bottom: 16px; padding-bottom: 14px; border-bottom: 1px solid var(--line); }
  .auto-section:last-child { margin-bottom: 0; padding-bottom: 0; border-bottom: 0; }
  .auto-section h3 { margin: 0 0 8px; color: var(--muted); font-size: 11px; font-weight: 600; letter-spacing: .06em; text-transform: uppercase; }
  .auto-source { display: flex; align-items: center; gap: 8px; min-height: 52px; border-bottom: 1px solid var(--line); }
  .auto-line { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 8px 0; }
  .auto-line > .label { width: 128px; flex: none; color: var(--muted); font-size: 12px; }
  .auto-dialog input, .auto-dialog select { min-height: 34px; height: 34px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); padding: 0 8px; font-size: 13px; }
  .auto-dialog input[type="checkbox"] { width: 18px; height: 18px; min-height: 18px; margin: 0 8px 0 0; padding: 0; }
  .auto-dialog label.label { display: inline-flex; align-items: center; }
  .auto-dialog .seg { flex-wrap: wrap; }
  .auto-dialog .seg button { height: 30px; min-height: 30px; font-size: 12px; }
  .auto-dialog .weight button { width: 34px; padding: 0; }
  .auto-hint { margin: 4px 0 0; color: var(--muted); font-size: 12px; }
  .ai-dialog .field, .create-dialog .field { margin-bottom: 10px; }
  .ai-dialog .field input, .ai-dialog .field select, .create-dialog .field select { width: 100%; }
  .ai-dialog textarea, .create-dialog textarea { width: 100%; min-height: 82px; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); padding: 8px 10px; font-size: 13px; line-height: 1.45; resize: vertical; }
  .ai-row { display: flex; align-items: center; gap: 8px; }
  .ai-row > input { flex: 1 1 auto; min-width: 0; }
  .ai-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 0 10px; }
  .ai-status { margin: 6px 0 10px; font-size: 12px; }
  .ai-status.ok { color: var(--success-color); }
  .ai-status.error { color: var(--error-color); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; }
  .chips .chip { height: 30px; min-height: 30px; font-size: 12px; }
  .chip.ai-new { border-style: dashed; }
  .link-btn { min-height: 0; padding: 0; color: var(--accent); font-size: 12px; text-decoration: underline; }
  .ai-dialog .auto-hint a { color: var(--accent); }
  .ai-models { display: grid; margin-bottom: 8px; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; }
  .ai-model { display: grid; grid-template-columns: 16px minmax(0, 1fr) auto; gap: 10px; align-items: center; min-height: 48px; padding: 6px 10px; border-top: 1px solid var(--line); text-align: left; }
  .ai-model:first-child { border-top: 0; }
  .ai-model.selected { background: color-mix(in srgb, var(--accent) 12%, transparent); }
  .ai-radio { width: 16px; height: 16px; border: 2px solid var(--muted); border-radius: 50%; }
  .ai-model.selected .ai-radio { border-color: var(--accent); background: var(--accent); box-shadow: inset 0 0 0 3px var(--surface); }
  .ai-style-editor { margin: 10px 0; padding: 12px; border: 1px solid var(--line); border-radius: 6px; background: var(--secondary-background-color, var(--surface)); }
  .ai-preview { flex: 1 1 auto; min-width: 0; margin: 0; color: var(--muted); font-size: 12.5px; line-height: 1.45; overflow-wrap: anywhere; }
  .backend-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; }
  .backend-tile { min-width: 0; padding: 9px 10px; border: 1px solid var(--line); border-radius: 6px; }
  .backend-tile small { display: flex; align-items: center; gap: 6px; color: var(--muted); font-size: 11.5px; }
  .backend-tile b { display: block; margin-top: 2px; font-size: 15px; }
  .backend-tile span { color: var(--muted); font-size: 12px; }
  .backend-tile.alert b { color: var(--error-color); }
  .dot.offline { background: var(--error-color); }
  .backend-pending { display: flex; align-items: center; gap: 12px; padding: 9px 10px; border: 1px solid var(--line); border-radius: 6px; }
  .backend-pending img { width: 40px; max-height: 56px; object-fit: contain; border-radius: 3px; flex: none; }
  .backend-steps { display: flex; flex-wrap: wrap; gap: 4px 8px; margin-top: 3px; color: var(--muted); font-size: 12px; }
  .backend-steps .done { color: var(--text); }
  .backend-steps .done::before { content: "✓ "; color: var(--success-color); }
  .voice-request { display: grid; grid-template-columns: 72px minmax(0, 1fr) auto; gap: 10px; align-items: center; width: 100%; min-height: 52px; padding: 6px 0; border-top: 1px solid var(--line); text-align: left; }
  .voice-request:first-child { border-top: 0; }
  .voice-request time { color: var(--muted); font-size: 12px; }
  .voice-request .row-copy b { white-space: normal; }
  .status-pill { padding: 2px 8px; border: 1px solid var(--line); border-radius: 10px; font-size: 11.5px; white-space: nowrap; }
  .status-pill.ok { color: var(--success-color); border-color: color-mix(in srgb, var(--success-color) 50%, transparent); }
  .status-pill.warn { color: var(--warning-color); border-color: color-mix(in srgb, var(--warning-color) 50%, transparent); }
  .status-pill.error { color: var(--error-color); border-color: color-mix(in srgb, var(--error-color) 50%, transparent); }
  .status-pill.active { color: var(--accent); border-color: color-mix(in srgb, var(--accent) 50%, transparent); }
  .ai-voice { padding: 8px 0; border-top: 1px solid var(--line); }
  .ai-voice:first-of-type { border-top: 0; }
  .ai-voice > b { display: block; margin-bottom: 6px; font-size: 13px; }
  .ai-sent { margin: 10px 0; }
  .ai-sent label { display: block; margin-bottom: 5px; color: var(--muted); font-size: 12px; }
  .ai-subhead { margin: 14px 0 6px; font-size: 13px; }
  .ready-dot { display: inline-block; width: 7px; height: 7px; margin-right: 6px; border-radius: 50%; background: var(--success-color); }
  .create-compose { border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
  .create-compose:focus-within { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
  .create-compose.listening { border-color: var(--error-color); box-shadow: 0 0 0 1px var(--error-color); }
  .create-dialog .create-compose textarea { display: block; min-height: 108px; border: 0; background: transparent; padding: 10px 12px 4px; font-size: 15px; resize: none; }
  .create-compose textarea:focus-visible { outline: none; }
  .create-compose-bar { display: flex; align-items: center; gap: 8px; padding: 0 6px 6px 12px; }
  .create-hint { color: var(--muted); font-size: 12px; }
  .create-mic { width: 40px; height: 40px; min-height: 40px; flex: none; display: grid; place-items: center; border: 1px solid var(--line); border-radius: 50%; background: var(--surface); }
  .create-mic.recording { border-color: var(--error-color); background: var(--error-color); color: var(--text-primary-color, #fff); }
  .create-mic.unavailable { color: var(--muted); }
  .create-label { margin: 14px 0 6px; color: var(--muted); font-size: 12px; }
  .create-note { display: grid; gap: 2px; margin-top: 14px; padding: 10px 12px; border: 1px solid var(--line); border-left: 3px solid var(--accent); border-radius: 6px; font-size: 13px; }
  .create-note span { color: var(--muted); }
  .create-service-wrap { position: relative; min-width: 0; }
  .btn.create-service { max-width: min(340px, 62vw); margin-left: -6px; padding: 0 4px 0 6px; color: var(--muted); font-size: 12.5px; }
  .btn.create-service > span { overflow: hidden; text-overflow: ellipsis; }
  .btn.create-service[aria-expanded="true"] { border-color: var(--line); color: var(--text); }
  .menu.create-menu { position: absolute; left: -6px; bottom: calc(100% + 6px); z-index: 2; max-height: min(360px, 60vh); overflow: auto; }
  .create-menu button { min-height: 40px; }
  .menu.create-menu button > span:last-child:not(.menu-end) { margin-left: 0; color: inherit; font-size: inherit; }
  .create-menu .menu-check { width: 18px; flex: none; display: grid; place-items: center; --mdc-icon-size: 18px; }
  .create-menu .menu-text { min-width: 0; flex: 1; }
  .create-menu .menu-text b { display: block; font-weight: 500; }
  .create-menu .menu-text small { display: block; overflow: hidden; color: var(--muted); font-size: 12px; white-space: nowrap; text-overflow: ellipsis; }
  .create-menu .menu-end { flex: none; }
  .create-menu .menu-muted { color: var(--muted); }
  .create-menu hr { margin: 4px 0; border: 0; border-top: 1px solid var(--line); }
  .create-menu .menu-note { margin: 8px 10px; color: var(--muted); font-size: 12.5px; }
  .create-menu .menu-note.error { color: var(--error-color); }
  .create-working { display: grid; justify-items: center; gap: 4px; padding: 32px 8px; text-align: center; }
  .create-working ha-icon { --mdc-icon-size: 32px; color: var(--accent); }
  .create-working p { margin: 0; }
  .create-result { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; justify-items: center; }
  .create-result figure { margin: 0; max-width: 100%; }
  .create-result img { display: block; height: min(48vh, 420px); max-width: 100%; aspect-ratio: var(--create-aspect, 3 / 4); object-fit: cover; border-radius: 6px; background: var(--secondary-background-color, var(--line)); }
  .create-result figcaption { margin-top: 4px; color: var(--muted); font-size: 12px; }
  .create-meta { margin-top: 10px; }
  .row-copy b, .row-copy span { display: block; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  .row-copy b { font-size: 13px; } .row-copy span { color: var(--muted); font-size: 12px; }
  .row-actions { display: flex; }
  .playlist-head { display: flex; gap: 16px; align-items: flex-start; margin-bottom: 18px; }
  .playlist-head h1 { margin: 0; font-size: 24px; }
  .playlist-head p { margin: 5px 0 0; color: var(--muted); }
  .playlist-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 14px; }
  .playlist-card { border-top: 1px solid var(--line); padding: 14px 0; text-align: left; }
  .mosaic { display: grid; grid-template-columns: repeat(4, 1fr); gap: 3px; aspect-ratio: var(--frame-aspect); margin-bottom: 10px; }
  .mosaic .glass { width: 100%; height: 100%; border-radius: 2px; }
  .playlist-card h2 { margin: 0; font-size: 16px; }
  .playlist-card p { margin: 4px 0 0; color: var(--muted); font-size: 12px; }
  .slide-row { display: flex; align-items: center; gap: 12px; min-height: 80px; border-bottom: 1px solid var(--line); }
  .slide-row .number { width: 26px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .slide-row .row-art { width: 64px; }
  .modal-backdrop { position: fixed; inset: 0; z-index: 100; display: grid; place-items: center; padding: 24px; background: color-mix(in srgb, var(--primary-background-color) 72%, transparent); }
  .dialog { width: min(880px, 92vw); max-height: 90vh; display: flex; flex-direction: column; overflow: hidden; background: var(--surface); border: 1px solid var(--line); border-radius: 9px; }
  .dialog-title { min-height: 56px; flex: none; display: flex; align-items: center; gap: 10px; padding: 9px 16px; border-bottom: 1px solid var(--line); }
  .dialog-heading { min-width: 0; }
  .dialog-title h2 { margin: 0; font-size: 16px; }
  .dialog-subtitle { display: flex; align-items: center; gap: 5px; margin-top: 4px; color: var(--muted); font-size: 12px; }
  .dialog-header-actions { display: flex; align-items: center; gap: 2px; }
  .dialog-body { flex: 1 1 auto; min-height: 0; overflow: auto; overscroll-behavior: contain; padding: 16px; }
  .dialog-actions { flex: none; display: flex; align-items: center; gap: 8px; padding: 12px 16px; border-top: 1px solid var(--line); flex-wrap: wrap; }
  .dialog.detail-dialog { width: min(1120px, 94vw); }
  .detail-dialog .dialog-body { padding: 0; }
  .detail-grid { display: grid; grid-template-columns: minmax(0, 1.85fr) minmax(280px, .62fr); }
  .detail-workspace { min-width: 0; padding: 20px; border-right: 1px solid var(--line); }
  .detail-inspector { min-width: 0; padding: 20px; background: var(--secondary-background-color); }
  .detail-section-head { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
  .detail-section-head h3 { margin: 0; font-size: 13px; }
  .preview-tools { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 12px 0; }
  .preview-tools .detail-select { width: 150px; }
  [data-preview-retry][hidden] { display: none; }
  .artwork-viewport { overflow: auto; border-radius: 8px; }
  .artwork-viewport.zoomed { height: clamp(240px, 52vh, 600px); }
  .preview-toggle { display: flex; align-items: center; gap: 8px; font-size: 13px; cursor: pointer; }
  .preview-toggle input { min-height: 0; width: 16px; height: 16px; accent-color: var(--accent); }
  .crop-window canvas { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
  .crop-window canvas[hidden] { display: none; }
  .crop-window.fixed { cursor: default; touch-action: auto; }
  .preview-status { margin: 10px 0; padding: 10px 12px; border: 1px solid var(--line); border-radius: 5px; font-size: 13px; line-height: 1.5; }
  .preview-status[data-busy="true"] { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, var(--surface)); font-weight: 600; }
  .preview-status[data-error="true"] { border-color: var(--error-color); }
  .crop-preview-status { position: absolute; top: 10px; left: 10px; right: 10px; width: fit-content; max-width: calc(100% - 20px); padding: 8px 12px; border: 1px solid #8ab9f5; border-radius: 5px; background: #162332; color: #fff; font-size: 13px; font-weight: 600; pointer-events: none; z-index: 2; }
  .preview-note { color: var(--muted); font-size: 12px; line-height: 1.5; margin: 8px 0; }
  .preview-calibration { margin-top: 12px; font-size: 12px; }
  .preview-calibration input { width: min(100%, 320px); display: block; }
  .preview-ruler-wrap { overflow: auto; padding: 8px 0; }
  .preview-ruler { height: 10px; border: solid var(--text); border-width: 0 1px 1px; }
  .crop-stage { position: relative; width: 100%; aspect-ratio: var(--art-aspect, 4 / 3); border-radius: 8px; overflow: hidden; background: #0d0d0d; }
  .crop-stage > img { width: 100%; height: 100%; object-fit: fill; display: block; position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%) rotate(var(--art-rotation, 0deg)); }
  .crop-window { position: absolute; box-shadow: 0 3px 16px color-mix(in srgb, #0d0d0d 35%, transparent); cursor: move; touch-action: none; }
  .crop-window::before { content: ""; position: absolute; inset: 0; border: 2px solid var(--primary-text-color); z-index: 1; pointer-events: none; }
  .crop-window::after { content: attr(data-label); position: absolute; left: 0; bottom: 0; padding: 3px 5px; color: #fff; background: color-mix(in srgb, #0d0d0d 78%, transparent); font-size: 10px; white-space: nowrap; pointer-events: none; z-index: 2; }
  .crop-resize { position: absolute; right: -8px; bottom: -8px; width: 18px; height: 18px; border: 2px solid var(--primary-text-color); background: var(--accent); cursor: nwse-resize; touch-action: none; z-index: 3; }
  .crop-tools { display: flex; gap: 8px; flex-wrap: wrap; margin: 26px 0 8px; }
  .crop-hint { display: flex; align-items: center; gap: 5px; margin: 8px 0 0; color: var(--muted); font-size: 12px; }
  .detail-setting { display: flex; align-items: center; justify-content: space-between; gap: 14px; padding: 15px 0; border-bottom: 1px solid var(--line); }
  .detail-setting-copy { min-width: 0; }
  .detail-setting h3, .artwork-details h3 { margin: 0; font-size: 13px; }
  .detail-setting p { margin: 3px 0 0; color: var(--muted); font-size: 11px; }
  .detail-select { width: 116px; min-height: 36px; height: 36px; padding: 0 8px; border: 1px solid var(--line); border-radius: 5px; background: var(--surface); flex: none; }
  .artwork-details { padding-top: 18px; }
  .detail-meta-list { margin: 10px 0 0; }
  .detail-meta-row { display: grid; grid-template-columns: 68px minmax(0, 1fr); gap: 10px; padding: 4px 0; font-size: 12px; line-height: 1.4; }
  .detail-meta-row dt { color: var(--muted); }
  .detail-meta-row dd { margin: 0; min-width: 0; }
  .detail-text-link { min-height: auto; padding: 0; color: var(--accent); text-align: left; }
  .detail-text-link:hover { text-decoration: underline; text-underline-offset: 2px; }
  .dialog-subtitle .detail-text-link { color: inherit; }
  .detail-description { margin: 12px 0 0; color: var(--muted); font-size: 12px; line-height: 1.45; }
  .detail-links { display: flex; align-items: flex-start; gap: 5px; flex-direction: column; margin-top: 12px; }
  .detail-links .btn { justify-content: flex-start; padding-left: 0; }
  .favorite-btn[aria-pressed="true"] ha-icon { --mdc-icon-size: 22px; }
  .detail-ready { color: var(--muted); font-size: 12px; }
  .field { margin-bottom: 14px; }
  .field label { display: block; margin-bottom: 5px; color: var(--muted); font-size: 12px; }
  .field textarea { min-height: 82px; padding-top: 8px; }
  .seg { display: flex; gap: 4px; }
  .seg button { min-height: 34px; height: 34px; padding: 0 10px; }
  .toast { position: fixed; z-index: 120; left: 16px; bottom: calc(var(--player-h) + 16px); max-width: min(520px, calc(100vw - 32px)); display: flex; gap: 10px; align-items: center; padding: 11px 13px; background: var(--surface); border: 1px solid var(--line); border-radius: 7px; box-shadow: var(--ha-card-box-shadow, none); }
  .toast.error { border-color: var(--error-color); }
  .toast button { min-height: 28px; color: var(--accent); }
  .overlay-editor { position: fixed; z-index: 80; inset: 0 0 var(--player-h); background: var(--primary-background-color); overflow: auto; }
  .editor-top { height: var(--top-h); position: sticky; top: 0; z-index: 5; display: flex; align-items: center; gap: 8px; padding: 0 16px; background: var(--chrome); border-bottom: 1px solid var(--line); }
  .editor-grid { min-height: calc(100% - var(--top-h)); display: grid; grid-template-columns: minmax(0, 1fr) 360px; }
  .canvas-pane { padding: 24px; min-width: 0; }
  .canvas-row { display: flex; align-items: flex-start; gap: 18px; }
  .canvas { position: relative; width: min(460px, 100%); aspect-ratio: var(--frame-aspect); background: #0d0d0d; overflow: hidden; flex: none; }
  .canvas.dragging { background-image: linear-gradient(to right, var(--line) 1px, transparent 1px), linear-gradient(to bottom, var(--line) 1px, transparent 1px); background-size: calc(100% / 12) calc(100% / 8); }
  .canvas > img { width: 100%; height: 100%; object-fit: cover; }
  .overlay-box { position: absolute; display: grid; place-items: center; overflow: hidden; border: 1px solid var(--accent); cursor: move; color: var(--plate-text, var(--text)); }
  .overlay-box.panel { background: var(--plate-color, var(--surface)); }
  .overlay-box.outline { box-shadow: inset 0 0 0 2px var(--plate-color, var(--surface)); }
  .overlay-box.selected { outline: 2px solid var(--accent); outline-offset: 2px; }
  .overlay-box .resize { position: absolute; right: 0; bottom: 0; width: 16px; height: 16px; background: var(--accent); cursor: nwse-resize; }
  .editor-hint { max-width: 250px; color: var(--muted); font-size: 13px; line-height: 1.5; }
  .preview-strip { display: flex; gap: 8px; margin-top: 16px; overflow-x: auto; }
  .preview-thumb { width: 84px; flex: none; padding: 0; border: 2px solid transparent; }
  .preview-thumb.selected { border-color: var(--accent); }
  .inspector { border-left: 1px solid var(--line); background: var(--surface); overflow: auto; }
  .inspector-section { padding: 14px; border-bottom: 1px solid var(--line); }
  .inspector-section h3 { margin: 0 0 9px; font-size: 13px; }
  .layer { display: flex; align-items: center; min-height: 52px; gap: 8px; padding: 5px 8px; border-left: 2px solid transparent; }
  .layer.selected { border-left-color: var(--accent); background: var(--secondary-background-color); }
  .layer-copy { flex: 1; min-width: 0; }
  .layer-copy b, .layer-copy span { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .layer-copy span { color: var(--muted); font-size: 11px; }
  .anchor-grid { width: 110px; display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; aspect-ratio: var(--frame-aspect); }
  .anchor-grid button { min-height: 28px; border: 1px solid var(--line); background: var(--primary-background-color); }
  .anchor-grid button.selected { background: var(--accent); }
  .preset-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 8px; }
  .type-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-top: 12px; }
  .type-grid button { min-width: 0; padding: 5px; border: 1px solid var(--line); border-radius: 4px; }
  .weekday-row, .check-row { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .weekday-row button { min-width: 36px; min-height: 36px; border: 1px solid var(--line); border-radius: 4px; }
  .weekday-row button.selected { background: var(--accent); color: var(--accent-text); }
  .check-row input { min-height: auto; }
  .preset { min-height: 72px; padding: 8px; text-align: left; border: 1px solid var(--line); border-radius: 6px; }
  .danger { color: var(--error-color); }
  .upload-row { display: flex; gap: 10px; align-items: center; min-height: 62px; border-bottom: 1px solid var(--line); }
  .drop-active { outline: 2px dashed var(--accent); outline-offset: -8px; }
  @media (hover: none) { .actions { opacity: 1; } }
  @media (max-width: 900px) {
    .progress, .overlay-tag { display: none; }
    .browse-layout { grid-template-columns: 190px minmax(0, 1fr); }
    .editor-grid { grid-template-columns: 1fr; }
    .detail-grid { grid-template-columns: minmax(0, 1.45fr) minmax(260px, .7fr); }
    .inspector { border-left: 0; border-top: 1px solid var(--line); }
  }
  @media (max-width: 599px) {
    .create-keys { display: none; }
    .top, .filter, .content, .player, .queue-row, .queue-head, .queue-now { padding-left: 12px; padding-right: 12px; }
    .top .nav-label, .player .previous, .player .next, .player .frame-more { display: none; }
    .top .brand { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
    .frames { min-width: 0; }
    .filter { flex-wrap: nowrap; overflow-x: auto; }
    .browse-layout { display: block; }
    .source-rail {
      position: sticky; top: calc(var(--top-h) + var(--filter-h)); z-index: 19;
      height: auto; display: flex; gap: 3px; overflow-x: auto; padding: 6px 12px;
      border-right: 0; border-bottom: 1px solid var(--line); scrollbar-width: none;
    }
    .source-rail::-webkit-scrollbar { display: none; }
    .source-group, .source-tree, .source-tree-row, .source-child-row, .source-children.open { display: contents; }
    .source-group-label { display: none; }
    .source-grip, .source-expand-placeholder, .source-children:not(.open), .source-divider { display: none; }
    .source-expand {
      width: 34px; min-width: 34px; min-height: 38px; flex: none;
      border-bottom: 2px solid transparent;
    }
    .source-expand[aria-expanded="true"] { color: var(--text); border-bottom-color: var(--accent); }
    .source-option { width: auto; min-width: max-content; border-left: 0; border-bottom: 2px solid transparent; }
    .source-option.selected { border-bottom-color: var(--accent); }
    .search { min-width: 44px; width: 44px; }
    .search input { width: 44px; color: transparent; padding: 0; }
    .search:focus-within { position: absolute; left: 8px; right: 8px; width: auto; z-index: 2; }
    .search:focus-within input { width: 100%; color: var(--text); padding-left: 36px; }
    .masonry, .loading-grid { columns: 140px; }
    .player-art { width: 44px; }
    .player { gap: 6px; }
    .player-copy { flex: 1; max-width: 42vw; }
    .player .spacer { display: none; }
    .queue-sheet { height: calc(100vh - var(--player-h)) !important; max-height: calc(100vh - var(--player-h)); }
    .detail-grid { grid-template-columns: 1fr; }
    .detail-workspace { border-right: 0; border-bottom: 1px solid var(--line); }
    .modal-backdrop { padding: 0; align-items: end; }
    .dialog { width: 100%; max-height: calc(100vh - 12px); border-radius: 9px 9px 0 0; }
    .playlist-head { flex-direction: column; }
    .slide-row { display: grid; grid-template-columns: 16px 24px 64px minmax(0, 1fr); gap: 8px; padding: 12px 0; }
    .slide-row .row-actions { grid-column: 1 / -1; justify-content: flex-end; flex-wrap: wrap; gap: 4px; }
    .slide-row .row-actions .icon-btn { width: 44px; min-height: 44px; }
    .editor-top { padding: 0 10px; }
    .canvas-pane { padding: 12px; }
    .canvas-row { display: block; }
    .editor-hint { max-width: none; margin-top: 12px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .queue-sheet { transition: none; }
  }
`;

class FraimicPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._frames = [];
    this._selectedFrameId = localStorage.getItem("fraimic-frame") || null;
    this._sources = [];
    this._sourceOrder = storedArray("fraimic-source-order");
    this._expandedSources = new Set(storedArray("fraimic-expanded-sources", ["saved", "reframed", "@playlists"]));
    this._sourceChildren = new Map();
    this._sourceNodeMeta = new Map();
    this._sourceTreeLoading = new Set();
    this._galleryBySource = new Map();
    this._galleryCursorBySource = new Map();
    this._galleryTotalBySource = new Map();
    this._sourceStatus = new Map();
    this._facets = { artists: [], colours: [], collections: [], eras: [] };
    this._query = "";
    this._selectedSource = "all";
    this._selectedBrowseId = "";
    this._galleryTitle = "";
    this._colours = new Set();
    this._artist = "";
    this._era = "";
    this._fits = false;
    this._rendersWell = false;
    this._galleryLoading = false;
    this._galleryGeneration = 0;
    this._galleryRequestKey = null;
    this._galleryLoadedAt = 0;
    this._sourcesGeneration = 0;
    this._playerGeneration = 0;
    this._detailGeneration = 0;
    this._renderLimit = INITIAL_RENDER_LIMIT;
    this._route = "browse";
    this._playlistId = null;
    this._playlists = [];
    this._playlist = null;
    this._player = null;
    this._queueOpen = false;
    this._queueHeight = 420;
    this._queueDragging = false;
    this._menu = null;
    this._modal = null;
    this._toast = null;
    this._toastTimer = null;
    this._detail = null;
    this._detailOptions = null;
    this._previewEnabled = false;
    this._previewScale = "fit";
    this._previewRuler = 189;
    this._detailPreview = null;
    this._previewObserver = null;
    this._favoritePending = new Set();
    this._cropDrafts = new Map();
    this._uploads = [];
    this._addingToPlaylist = null;
    this._overlaysOpen = false;
    this._overlayData = null;
    this._overlayDraft = [];
    this._overlaySaved = "[]";
    this._selectedOverlayId = null;
    this._selectedPreview = null;
    this._dropActive = false;
    this._initialized = false;
    this._refreshTimer = null;
    this._searchTimer = null;
    this._loadingMore = false;
    this._draggedArt = null;
    this._signedPaths = new Map();
    this._signedPathPromises = new Map();
    this._imageObserver = null;
    this._boundsObserver = null;
    this._playerSignature = null;
    this._onPop = () => { this._syncRoute(); this._loadRoute(); };
    this._onShadowKeyDown = (event) => this._handleKeyDown(event);
    this._onWindowResize = () => this._syncPanelBounds();
  }

  connectedCallback() {
    window.addEventListener("popstate", this._onPop);
    window.addEventListener("resize", this._onWindowResize);
    window.addEventListener("keydown", this._onShadowKeyDown);
    this._syncPanelBounds();
    if ("ResizeObserver" in window) {
      this._boundsObserver ||= new ResizeObserver(() => this._syncPanelBounds());
      this._boundsObserver.observe(this);
    }
    if (this._initialized) this._startRefresh();
  }

  disconnectedCallback() {
    window.removeEventListener("popstate", this._onPop);
    window.removeEventListener("resize", this._onWindowResize);
    window.removeEventListener("keydown", this._onShadowKeyDown);
    clearInterval(this._refreshTimer);
    clearTimeout(this._searchTimer);
    clearTimeout(this._toastTimer);
    this._imageObserver?.disconnect();
    this._boundsObserver?.disconnect();
    this._disposeDetailPreview();
    this._cancelDictation();
  }

  set hass(value) {
    this._hass = value;
    if (this._initialized) return;
    this._initialized = true;
    this._syncRoute();
    this._render();
    this._loadAll();
    this._startRefresh();
  }

  set narrow(value) { this._narrow = value; }

  get _frame() {
    return this._frames.find((frame) => frame.id === this._selectedFrameId) || this._frames[0] || null;
  }

  _syncPanelBounds() {
    const bounds = this.getBoundingClientRect();
    this.style.setProperty("--panel-left", `${Math.max(0, bounds.left)}px`);
    this.style.setProperty("--panel-right", `${Math.max(0, window.innerWidth - bounds.right)}px`);
  }

  get _basePath() {
    return window.location.pathname.startsWith("/fraimic_panel") ? "/fraimic_panel" : "/fraimic";
  }

  get _frameAspect() {
    const frame = this._frame;
    if (!frame?.width || !frame?.height) return "4 / 3";
    return [90, 270].includes(frame.rotation)
      ? `${frame.height} / ${frame.width}`
      : `${frame.width} / ${frame.height}`;
  }

  async _api(path, options = {}) {
    const response = await this._hass.fetchWithAuth(`${API}/${path}`, options);
    const text = await response.text();
    let body = null;
    try { body = text ? JSON.parse(text) : null; } catch (_error) { /* plain-text error body */ }
    if (!response.ok) throw new Error(body?.message || text || response.statusText || "Request did not complete");
    return body;
  }

  _json(body) {
    return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  }

  _syncRoute() {
    const suffix = window.location.pathname.slice(this._basePath.length).replace(/^\/+|\/+$/g, "");
    const parts = suffix.split("/").filter(Boolean);
    if (parts[0] === "playlists") {
      this._route = parts[1] ? "playlist" : "playlists";
      this._playlistId = parts[1] ? decodeURIComponent(parts[1]) : null;
    } else {
      this._route = "browse";
      this._playlistId = null;
    }
  }

  _navigate(path) {
    if (this._overlaysOpen && this._overlaysDirty() && !confirm("Discard unsaved overlay changes?")) return;
    if (this._overlaysOpen) this._closeOverlayEditor();
    history.pushState({}, "", `${this._basePath}${path}`);
    window.dispatchEvent(new Event("location-changed"));
    this._syncRoute();
    this._menu = null;
    this._loadRoute();
  }

  _haNavigate(path) {
    history.pushState({}, "", path);
    window.dispatchEvent(new Event("location-changed"));
  }

  async _loadAll() {
    try {
      const previousFrameId = this._selectedFrameId;
      const { frames } = await this._api("frames");
      this._frames = frames;
      if (!frames.some((frame) => frame.id === this._selectedFrameId)) {
        this._selectedFrameId = frames[0]?.id || null;
      }
      if (this._selectedFrameId !== previousFrameId) {
        this._queueOpen = false;
        this._player = null;
      }
      if (this._selectedFrameId) localStorage.setItem("fraimic-frame", this._selectedFrameId);
      await Promise.all([this._loadPlayer(false), this._loadPlaylists(), this._loadSources()]);
      await this._loadRoute();
    } catch (error) {
      this._notify(this._friendlyError(error), { error: true });
      this._render();
    }
  }

  async _loadRoute() {
    if (this._route === "browse") return this._loadGallery();
    if (this._route === "playlists") await this._loadPlaylists();
    if (this._route === "playlist" && this._playlistId) await this._loadPlaylist(this._playlistId);
    this._render();
  }

  async _loadSources() {
    if (!this._selectedFrameId) return;
    const entryId = this._selectedFrameId;
    const generation = ++this._sourcesGeneration;
    const data = await this._api(`gallery/sources?entry_id=${encodeURIComponent(entryId)}`);
    if (generation !== this._sourcesGeneration || entryId !== this._selectedFrameId) return;
    this._sources = data.sources || [];
    for (const source of this._sources) {
      if (!Array.isArray(source.children)) continue;
      const key = this._sourceNodeKey(source.key, "");
      this._sourceChildren.set(key, source.children);
      this._sourceNodeMeta.set(key, { hasItems: Boolean(source.count), hasChildren: source.children.length > 0, loaded: true, title: source.name });
    }
    const current = new Set(this._sources.map((source) => source.key));
    this._sourceOrder = [
      ...this._sourceOrder.filter((key) => current.has(key)),
      ...this._sources.map((source) => source.key).filter((key) => !this._sourceOrder.includes(key)),
    ];
    const preload = this._sources
      .filter((source) => source.hierarchical && this._expandedSources.has(source.key) && !this._sourceChildren.has(this._sourceNodeKey(source.key, "")))
      .map((source) => this._loadSourceNode(source.key, "", false));
    if (preload.length) void Promise.all(preload).then(() => {
      if (generation === this._sourcesGeneration && entryId === this._selectedFrameId) this._renderPreservingFocus();
    });
  }

  async _loadPlaylists() {
    if (!this._selectedFrameId) return;
    const entryId = this._selectedFrameId;
    const data = await this._api(`playlists?entry_id=${encodeURIComponent(entryId)}`);
    if (entryId !== this._selectedFrameId) return;
    this._playlists = data.playlists || [];
  }

  async _loadPlaylist(id) {
    const entryId = this._selectedFrameId;
    if (!entryId) return;
    try {
      const playlist = await this._api(`playlists/${encodeURIComponent(id)}?entry_id=${encodeURIComponent(entryId)}`);
      if (entryId === this._selectedFrameId && this._route === "playlist" && this._playlistId === id) this._playlist = playlist;
    } catch (error) {
      if (entryId !== this._selectedFrameId || this._route !== "playlist" || this._playlistId !== id) return;
      this._notify(this._friendlyError(error), { error: true });
      this._navigate("/playlists");
    }
  }

  async _loadPlayer(render = true) {
    if (!this._selectedFrameId) { this._player = null; if (render) this._render(); return; }
    const entryId = this._selectedFrameId;
    const generation = ++this._playerGeneration;
    try {
      const player = await this._api(`player?entry_id=${encodeURIComponent(entryId)}`);
      if (generation !== this._playerGeneration || entryId !== this._selectedFrameId) return;
      const signature = this._playerRenderSignature(player);
      const changed = signature !== this._playerSignature;
      this._player = player;
      this._playerSignature = signature;
      if (render && changed && !this._modal && !this._overlaysOpen && !this._queueDragging) {
        this._renderPreservingFocus();
      } else if (render && !changed) {
        this._updatePlayerTiming();
      }
    } catch (_error) { /* a frame may be reloading */ }
  }

  _playerRenderSignature(player) {
    const copy = structuredClone(player);
    // The fixed player bar does not justify rebuilding every gallery image
    // whenever its five-second poll advances a timer.
    if (copy?.seconds_elapsed != null) delete copy.seconds_elapsed;
    if (copy?.seconds_remaining != null) delete copy.seconds_remaining;
    return JSON.stringify(copy);
  }

  _updatePlayerTiming() {
    const player = this._player;
    const current = player?.preview || player?.current || {};
    const state = player?.preview?.status === "sending" ? "sending" : player?.state || "idle";
    const meta = this.shadowRoot?.querySelector("[data-player-meta]");
    if (meta && current.title && !player?.preview && !["sending", "asleep", "unreachable"].includes(state)) {
      meta.textContent = [
        current.artist,
        player.playlist_name,
        this._playbackStatus(player),
      ].filter(Boolean).join(" · ");
    }
    const progress = this.shadowRoot?.querySelector("[data-player-progress]");
    if (progress && this._cycle(player) && state !== "sending") {
      const percent = Math.min(100, Math.max(0, (player.seconds_elapsed || 0) / this._cycle(player) * 100));
      progress.style.width = `${percent}%`;
    }
  }

  _startRefresh() {
    clearInterval(this._refreshTimer);
    this._refreshTimer = setInterval(() => {
      this._loadPlayer();
      if (this._modal?.className?.includes("backend-dialog")) this._loadBackendStatus();
    }, 5000);
  }

  async _loadGallery(force = false) {
    if (!this._selectedFrameId) return;
    const entryId = this._selectedFrameId;
    const generation = ++this._galleryGeneration;
    const sources = this._selectedSource === "all"
      ? this._sources.filter((source) => source.available)
      : this._sources.filter((source) => source.key === this._selectedSource);
    const query = this._query.trim();
    const requestKey = `${entryId}\u0000${this._selectedSource}\u0000${this._selectedBrowseId}\u0000${query}`;
    const replacesVisibleQuery = requestKey !== this._galleryRequestKey;
    if (!force && !replacesVisibleQuery && this._galleryBySource.size
      && Date.now() - this._galleryLoadedAt < 5 * 60 * 1000) {
      this._galleryLoading = false;
      this._renderPreservingFocus();
      return;
    }
    this._loadingMore = false;
    this._renderLimit = INITIAL_RENDER_LIMIT;
    this._galleryRequestKey = requestKey;
    this._galleryLoading = true;
    // A manual refresh keeps the existing grid in place. A different query or
    // source gets one stable skeleton and one atomic result swap; individual
    // provider responses no longer repeatedly reorder the masonry.
    if (replacesVisibleQuery) {
      this._galleryBySource = new Map();
      this._galleryCursorBySource = new Map();
      this._galleryTotalBySource = new Map();
      this._sourceStatus = new Map();
      this._facets = { artists: [], colours: [], collections: [], eras: [] };
      this._galleryTitle = this._selectedBrowseId ? this._galleryTitle : "";
      this._renderPreservingFocus();
    }
    const nextBySource = new Map();
    const nextCursorBySource = new Map();
    const nextTotalBySource = new Map();
    const nextStatus = new Map();
    const nextFacets = { artists: [], colours: [], collections: [], eras: [] };
    const limit = this._selectedSource === "all" ? ALL_SOURCES_LIMIT : SOURCE_LIMIT;
    // Sources answer anywhere between 40 ms (library) and 10 s (a cold museum
    // API). For a new query, paint what has arrived at most once a second
    // instead of holding the empty grid until the slowest provider is done.
    let lastPaint = 0;
    const commit = (final) => {
      if (generation !== this._galleryGeneration || entryId !== this._selectedFrameId) return;
      this._galleryBySource = nextBySource;
      this._galleryCursorBySource = nextCursorBySource;
      this._galleryTotalBySource = nextTotalBySource;
      this._sourceStatus = nextStatus;
      this._facets = nextFacets;
      this._galleryLoading = !final;
      lastPaint = Date.now();
      this._renderPreservingFocus();
    };
    await Promise.all(sources.map(async (source) => {
      try {
        const params = new URLSearchParams({ entry_id: entryId, source: source.key, limit: String(limit) });
        if (this._selectedSource !== "all" && this._selectedBrowseId) params.set("browse_id", this._selectedBrowseId);
        if (query) params.set("q", query);
        if (force) params.set("refresh", "1");
        const data = await this._api(`gallery?${params}`);
        if (generation !== this._galleryGeneration || entryId !== this._selectedFrameId) return;
        nextBySource.set(source.key, data.results || []);
        nextCursorBySource.set(source.key, data.next_cursor ?? null);
        nextTotalBySource.set(source.key, data.total ?? (data.results || []).length);
        nextStatus.set(source.key, data.source_status?.[0] || { source: source.key, status: "ready" });
        if (this._selectedSource !== "all" && data.title) this._galleryTitle = data.title;
        this._mergeFacetsInto(nextFacets, data.facets || {});
      } catch (error) {
        if (generation !== this._galleryGeneration) return;
        nextStatus.set(source.key, { source: source.key, status: "error", detail: error.message });
      }
      // A manual refresh keeps the old grid until the atomic final swap.
      if (replacesVisibleQuery && Date.now() - lastPaint > 1000) commit(false);
    }));
    if (generation !== this._galleryGeneration || entryId !== this._selectedFrameId) return;
    this._galleryLoadedAt = Date.now();
    commit(true);
  }

  async _loadMoreGallery() {
    if (this._loadingMore || this._galleryLoading) return;
    if (this._renderLimit < this._filteredItems.length) {
      this._renderLimit += RENDER_PAGE_SIZE;
      this._renderPreservingFocus();
      return;
    }
    const pending = [...this._galleryCursorBySource.entries()].filter(([, cursor]) => cursor !== null && cursor !== undefined);
    if (!pending.length) return;
    const generation = this._galleryGeneration;
    this._loadingMore = true;
    this._renderPreservingFocus();
    await Promise.all(pending.map(async ([source, cursor]) => {
      try {
        const limit = this._selectedSource === "all" ? ALL_SOURCES_LIMIT : SOURCE_LIMIT;
        const params = new URLSearchParams({ entry_id: this._selectedFrameId, source, limit: String(limit), cursor: String(cursor) });
        if (this._selectedSource !== "all" && this._selectedBrowseId) params.set("browse_id", this._selectedBrowseId);
        if (this._query.trim()) params.set("q", this._query.trim());
        const data = await this._api(`gallery?${params}`);
        if (generation !== this._galleryGeneration) return;
        const existing = this._galleryBySource.get(source) || [];
        const seen = new Set(existing.map((item) => item.id));
        this._galleryBySource.set(source, [...existing, ...(data.results || []).filter((item) => !seen.has(item.id))]);
        this._galleryCursorBySource.set(source, data.next_cursor ?? null);
        this._galleryTotalBySource.set(source, data.total ?? existing.length + (data.results || []).length);
        this._mergeFacets(data.facets || {});
      } catch (error) {
        if (generation !== this._galleryGeneration) return;
        this._sourceStatus.set(source, { source, status: "error", detail: error.message });
      }
    }));
    if (generation !== this._galleryGeneration) return;
    this._loadingMore = false;
    this._renderPreservingFocus();
  }

  _mergeFacets(next) {
    this._mergeFacetsInto(this._facets, next);
  }

  _mergeFacetsInto(target, next) {
    for (const key of Object.keys(target)) {
      const values = new Map(target[key].map((item) => [item.value, item.count]));
      for (const item of next[key] || []) values.set(item.value, (values.get(item.value) || 0) + item.count);
      target[key] = [...values].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count);
    }
  }

  get _allGalleryItems() {
    const seen = new Set();
    const items = [];
    // Prefer the saved copy, including its crop and library actions, even when
    // its provider responds first. Provider payloads link back to this ID.
    const sources = [...this._galleryBySource.entries()].sort(([a], [b]) =>
      Number(b === "saved") - Number(a === "saved"));
    for (const [, sourceItems] of sources) {
      for (const item of sourceItems) {
        const key = item.favorite_image_id
          ? `saved:${item.favorite_image_id}` : `${item.source}:${item.id}`;
        if (!seen.has(key)) { seen.add(key); items.push(item); }
      }
    }
    return items;
  }

  get _filteredItems() {
    return this._allGalleryItems.filter((item) => {
      if (this._colours.size && !this._colours.has(item.colour)) return false;
      if (this._artist && item.artist !== this._artist) return false;
      if (this._era && String(item.year) !== this._era) return false;
      if (this._fits && this._aspectDifference(item) > 0.15) return false;
      if (this._rendersWell && Number(item.palette_score) < 0.75) return false;
      return true;
    }).sort((a, b) => {
      const aDifference = this._aspectDifference(a);
      const bDifference = this._aspectDifference(b);
      const aUnknown = !Number.isFinite(aDifference);
      const bUnknown = !Number.isFinite(bDifference);
      if (aUnknown !== bUnknown) return aUnknown ? 1 : -1;
      const fitOrder = Number(aDifference > 0.15) - Number(bDifference > 0.15);
      if (fitOrder) return fitOrder;
      if (this._rendersWell && b.palette_score !== a.palette_score) return b.palette_score - a.palette_score;
      return aUnknown ? 0 : aDifference - bDifference;
    });
  }

  _aspectDifference(item) {
    if (!item.dimensions_known || !item.width || !item.height) return Number.POSITIVE_INFINITY;
    const frame = this._frame;
    const frameAspect = frame?.width && frame?.height
      ? ([90, 270].includes(frame.rotation) ? frame.height / frame.width : frame.width / frame.height)
      : 4 / 3;
    return Math.abs((item.width / item.height) / frameAspect - 1);
  }

  _mergeRouteTitle() {
    if (this._route === "playlist") return `<button class="btn quiet crumb-back" data-nav="/playlists">Playlists</button><span class="crumb">›</span><span class="brand">${h(this._playlist?.name || "Playlist")}</span>`;
    if (this._route === "playlists") return `<button class="btn quiet crumb-back" data-nav="/">Fraimic</button><span class="crumb">›</span><span class="brand">Playlists</span>`;
    return `<button class="btn quiet brand" data-nav="/">Fraimic</button>`;
  }

  _render() {
    if (!this.shadowRoot) return;
    this.style.setProperty("--frame-aspect", this._frameAspect);
    const html = `
      <style>${css}</style>
      <div class="shell${this._dropActive ? " drop-active" : ""}${this._queueOpen ? " queue-open" : ""}">
        ${this._topTemplate()}
        ${this._route === "browse" ? this._filterTemplate() : ""}
        <main ${this._queueOpen ? "inert" : ""}>${this._mainTemplate()}</main>
        ${this._playerTemplate()}
        ${this._queueOpen ? this._queueTemplate() : ""}
        ${this._menuTemplate()}
        ${this._modalTemplate()}
        ${this._overlaysOpen ? this._overlayEditorTemplate() : ""}
        ${this._toast ? `<div class="toast${this._toast.error ? " error" : ""}" role="status" aria-live="polite"><span>${h(this._toast.text)}</span>${this._toast.action ? `<button data-toast-action>${h(this._toast.action)}</button>` : ""}</div>` : ""}
        <input id="upload" type="file" accept="image/*" multiple hidden>
      </div>`;
    this.shadowRoot.innerHTML = html;
    this._bind();
    this._signImages();
  }

  _renderPreservingFocus() {
    const active = this.shadowRoot.activeElement;
    const controls = [...this.shadowRoot.querySelectorAll("button, [href], input, select, textarea, [tabindex]")];
    const focus = active ? {
      id: active.id,
      ariaLabel: active.getAttribute("aria-label") || "",
      text: active.textContent.trim(),
      index: controls.indexOf(active),
    } : null;
    const start = active?.selectionStart;
    this._render();
    if (!focus) return;
    const replacements = [...this.shadowRoot.querySelectorAll("button, [href], input, select, textarea, [tabindex]")];
    const replacement = replacements.find((control) =>
      (focus.id && control.id === focus.id) ||
      (focus.ariaLabel && control.getAttribute("aria-label") === focus.ariaLabel) ||
      (focus.text && control.textContent.trim() === focus.text)
    ) || replacements[focus.index];
    replacement?.focus();
    if (typeof start === "number") replacement?.setSelectionRange?.(start, start);
  }

  _topTemplate() {
    const frames = this._frames.map((frame) => {
      const content = `<span class="dot ${frame.charging ? "charging" : frame.online ? "online" : ""}"></span>${h(frame.name)}`;
      const status = frame.charging ? "charging" : frame.online ? "online" : frame.asleep ? "asleep" : "unreachable";
      const label = `${frame.name}, ${status}${frame.battery == null ? "" : `, ${frame.battery}% battery`}`;
      return this._frames.length === 1
        ? `<span class="chip selected" aria-label="${h(label)}">${content}</span>`
        : `<button class="chip${frame.id === this._selectedFrameId ? " selected" : ""}" data-frame="${h(frame.id)}" role="radio" aria-checked="${frame.id === this._selectedFrameId}" aria-label="${h(label)}">${content}</button>`;
    }).join("");
    return `<header class="top">
      ${this._mergeRouteTitle()}
      <div class="frames" ${this._frames.length > 1 ? `role="radiogroup" aria-label="Frames"` : ""}>${frames}</div>
      <span class="spacer"></span>
      <button class="btn quiet" data-create aria-label="Create"><ha-icon icon="mdi:creation"></ha-icon><span class="nav-label">Create</span></button>
      <button class="btn quiet" data-nav="/playlists" aria-label="Playlists"><ha-icon icon="mdi:playlist-music"></ha-icon><span class="nav-label">Playlists</span></button>
      <button class="btn quiet" data-upload aria-label="Upload"><ha-icon icon="mdi:upload"></ha-icon><span class="nav-label">Upload</span></button>
      <button class="icon-btn" data-menu="app" aria-label="App menu"><ha-icon icon="mdi:dots-vertical"></ha-icon></button>
    </header>`;
  }

  _filterTemplate() {
    const colourLabel = this._colours.size ? `Colour: ${[...this._colours].join(", ")}` : "Colour";
    const activeFilters = this._colours.size || this._artist || this._era || this._fits || this._rendersWell || this._selectedSource !== "all";
    return `<div class="filter">
      <div class="search"><ha-icon icon="mdi:magnify"></ha-icon><input id="gallery-search" value="${h(this._query)}" placeholder="Search art, artist, subject, colour" aria-label="Search art, artist, subject, colour"></div>
      ${this._facets.colours.length || this._colours.size ? `<button class="chip${this._colours.size ? " selected" : ""}" data-menu="colour">${h(colourLabel)}</button>` : ""}
      <button class="chip${this._artist ? " selected" : ""}" data-menu="artist">${h(this._artist || "Artist")}</button>
      ${this._facets.eras.length ? `<button class="chip${this._era ? " selected" : ""}" data-menu="era">${h(this._era || "Era")}</button>` : ""}
      <button class="chip${this._fits ? " selected" : ""}" data-toggle="fits">Fits ${h(this._frame?.name || "frame")}</button>
      <button class="chip${this._rendersWell ? " selected" : ""}" data-toggle="renders" title="Ranked by frame aspect and source resolution.">Renders well</button>
      <button class="chip favorites-chip${this._viewingFavorites ? " selected" : ""}" data-toggle="favorites" aria-pressed="${this._viewingFavorites}"><ha-icon icon="mdi:heart${this._viewingFavorites ? "" : "-outline"}"></ha-icon>Favorites</button>
      <span class="spacer"></span><span class="counter">${this._galleryCounter()}</span>
      ${activeFilters ? `<button class="btn quiet small" data-clear-filters>Clear filters</button>` : ""}
    </div>`;
  }

  _sourceNodeKey(source, browseId = "") { return `${this._selectedFrameId || ""}\u0000${source}\u0000${browseId}`; }

  _orderedSources() {
    const order = new Map(this._sourceOrder.map((key, index) => [key, index]));
    return [...this._sources].sort((a, b) =>
      (order.get(a.key) ?? Number.MAX_SAFE_INTEGER) - (order.get(b.key) ?? Number.MAX_SAFE_INTEGER));
  }

  _sourceChildrenTemplate(source, browseId = "", depth = 0) {
    if (depth > 4) return "";
    const parentKey = this._sourceNodeKey(source.key, browseId);
    const children = this._sourceChildren.get(parentKey);
    if (!children) return this._sourceTreeLoading.has(parentKey)
      ? `<div class="source-option" aria-live="polite"><span>Loading…</span></div>` : "";
    return children.map((child) => {
      if (source.key === "saved" && ["favorites", "uploads", "creations"].includes(child.id)) return "";
      const childId = child.id || "";
      const childKey = this._sourceNodeKey(source.key, childId);
      const childMeta = this._sourceNodeMeta.get(childKey);
      const canExpand = source.key !== "saved" && !(childMeta?.loaded && !childMeta.hasChildren);
      const expanded = this._expandedSources.has(childKey);
      const selected = this._selectedSource === source.key && this._selectedBrowseId === childId;
      return `<div class="source-child-row">
        ${canExpand ? `<button class="source-expand" data-source-expand="${h(source.key)}" data-browse-id="${h(childId)}" aria-label="${expanded ? "Collapse" : "Expand"} ${h(child.title)}" aria-expanded="${expanded}"><ha-icon icon="mdi:chevron-right"></ha-icon></button>` : `<span class="source-expand-placeholder"></span>`}
        <button class="source-option${selected ? " selected" : ""}" data-source-node="${h(source.key)}" data-browse-id="${h(childId)}" data-source-title="${h(child.title)}" aria-current="${selected ? "true" : "false"}"><span>${h(child.title)}</span>${child.count == null ? "" : `<span class="source-meta">${child.count}</span>`}</button>
        ${expanded ? `<div class="source-children open">${this._sourceChildrenTemplate(source, childId, depth + 1)}</div>` : ""}
      </div>`;
    }).join("");
  }

  _sourceRailTemplate() {
    const available = this._sources.filter((source) => source.available).length;
    const favoritesCount = this._sourceChildren.get(this._sourceNodeKey("saved"))?.find((child) => child.id === "favorites")?.count;
    const uploadsCount = this._sourceChildren.get(this._sourceNodeKey("saved"))?.find((child) => child.id === "uploads")?.count;
    const viewingUploads = this._selectedSource === "saved" && this._selectedBrowseId === "uploads";
    const creationsCount = this._sourceChildren.get(this._sourceNodeKey("saved"))?.find((child) => child.id === "creations")?.count;
    const viewingCreations = this._selectedSource === "saved" && this._selectedBrowseId === "creations";
    const trees = this._orderedSources().map((source) => {
      const status = this._sourceStatus.get(source.key)?.status;
      const warning = status === "error" ? `<ha-icon icon="mdi:alert-circle-outline" title="Source unavailable"></ha-icon>` : "";
      const expanded = this._expandedSources.has(source.key);
      const selected = this._selectedSource === source.key && !this._selectedBrowseId;
      const icon = source.group === "library" ? "image-multiple-outline" : source.group === "photography" ? "camera-outline" : source.group === "daily" ? "calendar-star" : source.group === "collections" ? "palette-outline" : "image-outline";
      const meta = source.requires_key ? "key" : source.count;
      return `<div class="source-tree" data-source-tree="${h(source.key)}">
        <div class="source-tree-row">
          <button class="source-grip" draggable="true" data-source-move-handle="${h(source.key)}" aria-label="Reorder ${h(source.name)}"><ha-icon icon="mdi:drag-vertical"></ha-icon></button>
          ${source.hierarchical ? `<button class="source-expand" data-source-expand="${h(source.key)}" data-browse-id="" aria-label="${expanded ? "Collapse" : "Expand"} ${h(source.name)}" aria-expanded="${expanded}"><ha-icon icon="mdi:chevron-right"></ha-icon></button>` : `<span class="source-expand-placeholder"></span>`}
          <button class="source-option${selected ? " selected" : ""}" data-source="${h(source.key)}" ${source.available ? "" : "disabled"} aria-current="${selected ? "true" : "false"}"><ha-icon icon="mdi:${icon}"></ha-icon><span>${h(source.name)}</span><span class="source-meta">${warning}${meta == null ? "" : h(meta)}</span></button>
        </div>
        ${source.hierarchical && expanded ? `<div class="source-children open">${this._sourceChildrenTemplate(source)}</div>` : ""}
      </div>`;
    }).join("");
    const playlistsExpanded = this._expandedSources.has("@playlists");
    return `<nav class="source-rail" aria-label="Artwork navigation">
      <div class="source-group"><div class="source-group-label">Sources</div>
        <div class="source-tree-row"><span class="source-grip"></span><span class="source-expand-placeholder"></span><button class="source-option favorites${this._viewingFavorites ? " selected" : ""}" data-source-node="saved" data-browse-id="favorites" data-source-title="Favorites" aria-current="${this._viewingFavorites ? "true" : "false"}"><ha-icon icon="mdi:heart"></ha-icon><span>Favorites</span>${favoritesCount == null ? "" : `<span class="source-meta">${favoritesCount}</span>`}</button></div>
        <div class="source-tree-row"><span class="source-grip"></span><span class="source-expand-placeholder"></span><button class="source-option${viewingUploads ? " selected" : ""}" data-source-node="saved" data-browse-id="uploads" data-source-title="Uploads" aria-current="${viewingUploads ? "true" : "false"}"><ha-icon icon="mdi:folder-upload-outline"></ha-icon><span>Uploads</span>${uploadsCount == null ? "" : `<span class="source-meta">${uploadsCount}</span>`}</button></div>
        ${creationsCount ? `<div class="source-tree-row"><span class="source-grip"></span><span class="source-expand-placeholder"></span><button class="source-option${viewingCreations ? " selected" : ""}" data-source-node="saved" data-browse-id="creations" data-source-title="Creations" aria-current="${viewingCreations ? "true" : "false"}"><ha-icon icon="mdi:creation"></ha-icon><span>Creations</span><span class="source-meta">${creationsCount}</span></button></div>` : ""}
        <div class="source-tree-row"><span class="source-grip"></span><span class="source-expand-placeholder"></span><button class="source-option${this._selectedSource === "all" ? " selected" : ""}" data-source="all" aria-current="${this._selectedSource === "all" ? "true" : "false"}"><ha-icon icon="mdi:view-grid-outline"></ha-icon><span>All sources</span><span class="source-meta">${available}</span></button></div>
        ${trees}
      </div>
      <div class="source-divider"></div>
      <div class="source-group"><div class="source-group-label">Playlists</div>
        <div class="source-tree-row"><span class="source-grip"></span><button class="source-expand" data-static-expand="@playlists" aria-label="${playlistsExpanded ? "Collapse" : "Expand"} saved playlists" aria-expanded="${playlistsExpanded}"><ha-icon icon="mdi:chevron-right"></ha-icon></button><button class="source-option" data-nav="/playlists"><ha-icon icon="mdi:playlist-music-outline"></ha-icon><span>Saved playlists</span><span class="source-meta">${this._playlists.length}</span></button></div>
        ${playlistsExpanded ? `<div class="source-children open">${this._playlists.map((playlist) => `<div class="source-child-row"><span class="source-expand-placeholder"></span><button class="source-option" data-nav="/playlists/${encodeURIComponent(playlist.id)}"><span>${h(playlist.name)}</span><span class="source-meta">${playlist.slide_count}</span></button></div>`).join("")}</div>` : ""}
      </div>
    </nav>`;
  }

  async _loadSourceNode(source, browseId = "", renderLoading = true) {
    const key = this._sourceNodeKey(source, browseId);
    const existing = this._sourceNodeMeta.get(key);
    if (existing?.loaded) return existing;
    if (this._sourceTreeLoading.has(key)) return existing || null;
    this._sourceTreeLoading.add(key);
    if (renderLoading) this._renderPreservingFocus();
    try {
      const params = new URLSearchParams({ entry_id: this._selectedFrameId, source });
      if (browseId) params.set("browse_id", browseId);
      const data = await this._api(`gallery/tree?${params}`);
      const folders = data.folders || [];
      const meta = { hasItems: Boolean(data.has_items), hasChildren: folders.length > 0, loaded: true, title: data.title || "" };
      this._sourceChildren.set(key, folders);
      this._sourceNodeMeta.set(key, meta);
      return meta;
    } catch (error) {
      this._notify(this._friendlyError(error), { error: true });
      return null;
    } finally {
      this._sourceTreeLoading.delete(key);
    }
  }

  _persistExpandedSources() {
    storeValue("fraimic-expanded-sources", JSON.stringify([...this._expandedSources]));
  }

  async _toggleSourceNode(source, browseId = "") {
    const expansionKey = browseId ? this._sourceNodeKey(source, browseId) : source;
    if (this._expandedSources.has(expansionKey)) {
      this._expandedSources.delete(expansionKey);
      this._persistExpandedSources();
      this._renderPreservingFocus();
      return;
    }
    const meta = await this._loadSourceNode(source, browseId);
    if (!meta) return;
    this._expandedSources.add(expansionKey);
    this._persistExpandedSources();
    this._renderPreservingFocus();
  }

  async _activateSourceNode(source, browseId, title) {
    if (source === "saved") return this._setSource(source, browseId, title);
    const meta = await this._loadSourceNode(source, browseId);
    if (!meta) return;
    if (meta.hasItems || !meta.hasChildren) return this._setSource(source, browseId, meta.title || title);
    const expansionKey = this._sourceNodeKey(source, browseId);
    this._expandedSources.add(expansionKey);
    this._persistExpandedSources();
    this._renderPreservingFocus();
  }

  _toggleStaticSource(key) {
    this._expandedSources.has(key) ? this._expandedSources.delete(key) : this._expandedSources.add(key);
    this._persistExpandedSources();
    this._renderPreservingFocus();
  }

  _reorderSource(sourceKey, targetKey) {
    if (sourceKey === targetKey) return;
    const order = [...this._sourceOrder];
    const from = order.indexOf(sourceKey), to = order.indexOf(targetKey);
    if (from < 0 || to < 0) return;
    order.splice(to, 0, order.splice(from, 1)[0]);
    this._sourceOrder = order;
    storeValue("fraimic-source-order", JSON.stringify(order));
    this._renderPreservingFocus();
  }

  _galleryCounter() {
    if (this._galleryLoading) {
      const total = this._selectedSource === "all" ? this._sources.filter((source) => source.available).length : 1;
      const answered = this._sourceStatus.size;
      return `Searching ${Math.max(0, total - answered)} sources`;
    }
    const total = [...this._galleryTotalBySource.values()].reduce((sum, value) => sum + Number(value || 0), 0);
    return `${Math.max(total, this._filteredItems.length).toLocaleString()} results`;
  }

  _mainTemplate() {
    if (!this._frames.length) return `<div class="empty"><h2>No frames yet</h2><p>Fraimic finds frames on your network automatically. If yours is asleep, wake it by pressing the button on the back, then try again.</p><div class="empty-actions"><button class="btn primary" data-add-frame>Add a frame</button><button class="btn" data-reload-frames>Search again</button></div></div>`;
    if (this._route === "playlists") return this._playlistsTemplate();
    if (this._route === "playlist") return this._playlistTemplate();
    return this._browseTemplate();
  }

  _failureTemplate() {
    const failed = [...this._sourceStatus.entries()].filter(([, status]) => status.status === "error");
    const needsKey = [...this._sourceStatus.entries()].filter(([, status]) => status.status === "needs_key");
    if (needsKey.length && this._selectedSource !== "all") {
      const source = this._sources.find((item) => item.key === needsKey[0][0]);
      return `<div class="empty"><h2>${h(source?.name)} needs a free API key</h2><p>Add it once in the integration options and ${h(source?.name)} joins the gallery like any other source.</p><div class="empty-actions"><button class="btn primary" data-options>Open integration options</button></div></div>`;
    }
    if (!failed.length) return "";
    const names = failed.map(([key]) => this._sources.find((source) => source.key === key)?.name || key);
    return `<div class="failure"><span class="dot charging"></span><span>${h(names.join(" and "))} did not answer. Results are missing from those.</span><span class="spacer"></span><button class="btn small" data-retry>Retry</button><button class="btn quiet small" data-dismiss-failures>Dismiss</button></div>`;
  }

  _browseTemplate() {
    const failure = this._failureTemplate();
    const items = this._filteredItems;
    const visibleItems = items.slice(0, this._renderLimit);
    const layout = (body) => `<div class="browse-layout">${this._sourceRailTemplate()}<div class="browse-results">${failure}${body}</div></div>`;
    if (this._galleryLoading && !items.length) return layout(`<div class="content">${this._loadingTemplate()}</div>`);
    if (!items.length && !this._galleryLoading) return layout(`<div class="empty"><h2>Nothing matched</h2><p>Try all sources, or drop the Fits filter to include more art.</p><div class="empty-actions"><button class="btn primary" data-source="all">Search all sources</button><button class="btn" data-clear-filters>Clear filters</button></div></div>`);
    const discovering = !this._query.trim() && !this._colours.size && !this._artist && !this._era && !this._fits && !this._rendersWell;
    const adding = this._addingToPlaylist ? this._playlists.find((playlist) => playlist.id === this._addingToPlaylist) : null;
    const firstRun = this._player?.state === "idle" && !localStorage.getItem(`fraimic-shown-${this._selectedFrameId}`)
      ? `<div class="empty" style="padding:44px 24px 20px"><h2>${h(this._frame.name)} is showing nothing yet</h2><p>Tap any picture below to put it on the wall, or start a playlist so it changes through the day.</p></div>` : "";
    return layout(`${adding ? `<div class="adding-bar"><b>Adding to ${h(adding.name)}</b><span class="spacer"></span><button class="btn quiet small" data-stop-adding>Done</button></div>` : ""}${firstRun}<div class="content">
      <div class="row-head"><h2>${h(this._query || this._galleryTitle || (discovering ? "Discover artwork" : "Results"))}</h2><span class="spacer"></span>${this._selectedSource !== "all" ? `<button class="btn quiet small" data-add-auto title="Auto mode can pick new art from here when the queue ends">Add to auto mode</button>` : ""}<button class="btn quiet small" data-save-results>Save as playlist</button></div>
      <div class="masonry">${visibleItems.map((item) => this._tileTemplate(item)).join("")}</div>
      ${visibleItems.length < items.length || [...this._galleryCursorBySource.values()].some((cursor) => cursor != null) ? `<div class="load-more"><button class="btn" data-load-more ${this._loadingMore ? "disabled" : ""}>${this._loadingMore ? "Loading more" : "Load more"}</button></div>` : ""}
    </div>`);
  }

  _loadingTemplate() {
    const aspects = ["3/2", "3/4", "4/3", "1/1", "2/3", "16/9", "3/4", "5/4"];
    return `<div class="loading-grid">${aspects.map((aspect) => `<div class="placeholder"><div class="block" style="--skeleton-aspect:${aspect}"></div><div class="block-line"></div></div>`).join("")}</div>`;
  }

  _tileTemplate(item) {
    const aspect = `${Math.max(1, item.width || 4)} / ${Math.max(1, item.height || 3)}`;
    const src = this._imageAttrs(item.thumbnail_url, `${item.title}${item.artist ? `, ${item.artist}` : ""}`);
    return `<article class="tile" tabindex="0" draggable="true" data-item="${h(item.source)}:${h(item.id)}" data-keyboard-item>
      <div class="art" style="--art-aspect:${aspect}" data-detail="${h(item.source)}:${h(item.id)}">
        <img ${src} width="${Math.max(1, item.width || 4)}" height="${Math.max(1, item.height || 3)}" loading="lazy" decoding="async">
        ${item.queued ? `<span class="badge right">queued</span>` : ""}
        ${this._heartTemplate("tile-heart", item.favorite, `data-favorite data-source-id="${h(item.source)}" data-item-id="${h(item.id)}"`)}
        <div class="actions">
          <button class="btn primary" data-art-action="show_now" data-source-id="${h(item.source)}" data-item-id="${h(item.id)}">Show now</button>
          <button class="btn" data-art-action="queue" data-source-id="${h(item.source)}" data-item-id="${h(item.id)}">+ Queue</button>
          <button class="icon-btn" data-quick-playlist data-source-id="${h(item.source)}" data-item-id="${h(item.id)}" aria-label="Add to playlist"><ha-icon icon="mdi:playlist-plus"></ha-icon></button>
          <button class="icon-btn" data-detail="${h(item.source)}:${h(item.id)}" aria-label="Picture details"><ha-icon icon="mdi:dots-horizontal"></ha-icon></button>
        </div>
      </div>
      <div class="cap"><b>${h(item.title)}</b>${item.artist ? `<span>${h(item.artist)}</span>` : ""}</div>
    </article>`;
  }

  _playlistsTemplate() {
    if (!this._playlists.length) return `<div class="empty"><h2>No playlists yet. Save collections of art to add to any frame’s queue.</h2><div class="empty-actions"><button class="btn primary" data-create-playlist>Create playlist</button><button class="btn" data-nav="/">Browse art</button></div></div>`;
    return `<div class="content"><div class="playlist-head"><div><h1>Playlists</h1><p>Saved collections, ready to add to a frame’s queue.</p></div><span class="spacer"></span><button class="btn primary" data-create-playlist>Create playlist</button></div>
      <div class="playlist-grid">${this._playlists.map((playlist) => this._playlistCard(playlist)).join("")}</div></div>`;
  }

  _playlistCard(playlist) {
    const thumbs = [...(playlist.thumbnails || []), null, null, null, null].slice(0, 4);
    return `<article class="playlist-card" data-playlist-drop="${h(playlist.id)}">
      <button data-nav="/playlists/${encodeURIComponent(playlist.id)}" style="width:100%;text-align:left;padding:0">
        <div class="mosaic">${thumbs.map((thumb) => `<div class="glass">${thumb ? `<img ${this._imageAttrs(thumb, "")}>` : ""}</div>`).join("")}</div>
        <h2>${h(playlist.name)}</h2><p>${playlist.slide_count} pictures</p>
        ${playlist.playing?.length ? `<p>Playing on ${h(playlist.playing.map((frame) => frame.name).join(", "))}</p>` : ""}
      </button>
      <div class="row-actions"><button class="btn small" data-play-playlist="${h(playlist.id)}">Add to queue</button><button class="icon-btn" data-playlist-menu="${h(playlist.id)}" aria-label="Playlist menu"><ha-icon icon="mdi:dots-horizontal"></ha-icon></button></div>
    </article>`;
  }

  _playlistTemplate() {
    const playlist = this._playlist;
    if (!playlist) return this._loadingTemplate();
    const slides = playlist.slides || [];
    return `<div class="content"><div class="playlist-head"><div><h1>${h(playlist.name)}</h1><p>${slides.length} pictures · saved separately from your queue</p></div><span class="spacer"></span><button class="btn" data-play-playlist="${h(playlist.id)}">Add to queue</button><button class="btn" data-play-playlist="${h(playlist.id)}" data-playlist-action="play_next">Play next</button><button class="btn primary" data-add-from-browse="${h(playlist.id)}">Add art</button><button class="icon-btn" data-playlist-menu="${h(playlist.id)}" aria-label="Playlist menu"><ha-icon icon="mdi:dots-horizontal"></ha-icon></button></div>
      ${slides.length ? `<ol class="queue-list">${slides.map((slide, index) => this._slideTemplate(slide, index, playlist)).join("")}</ol>` : `<div class="empty"><h2>This playlist is empty. Add art from the gallery, or drop pictures here.</h2><div class="empty-actions"><button class="btn primary" data-add-from-browse="${h(playlist.id)}">Add art</button></div></div>`}
    </div>`;
  }

  _slideTemplate(slide, index, playlist) {
    const movement = `<button class="icon-btn" data-move-slide="top" data-slide-index="${index}" aria-label="Move to top" ${index === 0 ? "disabled" : ""}><ha-icon icon="mdi:chevron-double-up"></ha-icon></button><button class="icon-btn" data-move-slide="up" data-slide-index="${index}" aria-label="Move up" ${index === 0 ? "disabled" : ""}><ha-icon icon="mdi:chevron-up"></ha-icon></button><button class="icon-btn" data-move-slide="down" data-slide-index="${index}" aria-label="Move down" ${index === playlist.slides.length - 1 ? "disabled" : ""}><ha-icon icon="mdi:chevron-down"></ha-icon></button><button class="icon-btn" data-move-slide="bottom" data-slide-index="${index}" aria-label="Move to bottom" ${index === playlist.slides.length - 1 ? "disabled" : ""}><ha-icon icon="mdi:chevron-double-down"></ha-icon></button>`;
    return `<li class="slide-row" draggable="true" data-slide-id="${h(slide.id)}" data-slide-index="${index}">
      <span class="grip" aria-hidden="true"><ha-icon icon="mdi:drag"></ha-icon></span><span class="number">${index + 1}</span>
      ${this._artPreviewCell(slide)}
      <div class="row-copy"><b>${h(slide.title)}</b><span>${h(slide.meta)}${slide.overlays === "inherit" && this._player?.overlay_count ? ` · Inheriting ${this._player.overlay_count} overlays from ${this._frame?.name}` : ""}</span></div>
      <div class="row-actions">${movement}<button class="icon-btn" data-slide-settings="${h(slide.id)}" aria-label="Slide settings"><ha-icon icon="mdi:tune"></ha-icon></button><button class="icon-btn" data-remove-slide="${h(slide.id)}" aria-label="Remove"><ha-icon icon="mdi:close"></ha-icon></button></div>
    </li>`;
  }

  _playerTemplate() {
    const player = this._player;
    if (!this._frame) return `<footer class="player"><div class="player-copy"><b>Nothing playing</b><span>Pick a playlist, or show a picture from the gallery</span></div></footer>`;
    const frame = player?.frame ?? this._frame;
    const current = player?.preview || player?.current || {};
    const state = player?.preview?.status === "sending" ? "sending" : player?.state || "idle";
    let title = current.title || player?.playlist_name || "Nothing playing";
    let meta = player?.playlist_id ? "Displayed artwork not confirmed" : "Pick a playlist, or show a picture from the gallery";
    if (state === "sending") meta = this._lanCommands() ? `Sending to ${this._frame.name}. The panel takes about 30 seconds.` : "Handing off to the local backend";
    else if (state === "unreachable" && frame.missed_wake) {
      title = `${frame.name} missed its ${this._clockTime(frame.missed_wake)} wake`;
      meta = `Last seen ${this._lastSeenMinutes(frame.last_seen)} minutes ago, check power and wifi.`;
    } else if (state === "unreachable") {
      title = `Could not reach ${this._frame.name}`;
      meta = `Last seen ${this._lastSeenMinutes(frame.last_seen)} minutes ago, check power and wifi.`;
    } else if (player?.preview) meta = this._previewMeta(player.preview);
    else if (state === "asleep" && player?.wakes?.active && !player.paused && player.wakes.slots?.length) meta = `${this._frame.name} is asleep · next change ${this._slotTime(player.wakes.slots[0])}`;
    else if (state === "asleep") meta = `${this._frame.name} is asleep · ${current.title ? "still showing this" : "displayed artwork not confirmed"}`;
    else if (current.title) meta = [current.artist, player.playlist_name, this._playbackStatus(player)].filter(Boolean).join(" · ");
    const progress = state === "sending"
      ? Number(player.sending_progress || 0)
      : this._cycle(player) ? Math.min(100, Math.max(0, (player.seconds_elapsed || 0) / this._cycle(player) * 100)) : 0;
    const transport = player?.transport_available && state !== "unreachable"
      ? `<div class="transport"><button class="icon-btn previous" data-player-action="previous" aria-label="Previous" ${state === "sending" ? "disabled" : ""}><ha-icon icon="mdi:skip-previous"></ha-icon></button><button class="btn primary" data-player-action="${player?.paused ? "play" : "pause"}" aria-label="${player?.paused ? "Play" : "Pause"}" ${state === "sending" ? "disabled" : ""}><ha-icon icon="mdi:${player?.paused ? "play" : "pause"}"></ha-icon></button><button class="icon-btn next" data-player-action="next" aria-label="Next" ${state === "sending" ? "disabled" : ""}><ha-icon icon="mdi:skip-next"></ha-icon></button></div>`
      : "";
    const stateActions = state === "idle" && !player?.transport_available
      ? `<button class="btn primary" data-change-playlist>Choose a playlist</button>${player?.end_action === "auto" ? "" : `<button class="btn" data-end-action="auto">Start auto mode</button>`}`
      : state === "unreachable"
        ? this._lanCommands() ? `<button class="btn" data-player-action="retry">Retry</button><button class="btn quiet" data-device>Device page</button>` : `<button class="btn" data-backend-status>Local backend</button>`
        : "";
    const previewMeta = this._previewMeta(player?.preview);
    const barArt = current.thumbnail_url ? `<img ${this._imageAttrs(current.thumbnail_url, "")}>` : "";
    const barArtCell = current.thumbnail_url
      ? `<button class="player-art glass" data-dither-preview="" data-preview-title="${h(current.title || "Now showing")}" data-preview-meta="${h(previewMeta)}" aria-label="Preview ${h(current.title || "artwork")}" title="Frame preview">${barArt}</button>`
      : `<div class="player-art glass"></div>`;
    return `<footer class="player ${h(state)}" tabindex="0" data-player>
      ${barArtCell}
      <div class="player-copy"><b>${h(title)}</b><span data-player-meta>${h(meta)}</span></div>
      ${current.source && current.item_id && !["idle", "unreachable"].includes(state) ? this._heartTemplate("icon-btn favorite-btn", current.favorite, "data-player-favorite") : ""}
      ${!["idle", "asleep", "unreachable"].includes(state) ? `<div class="progress"><i data-player-progress style="width:${progress}%"></i></div>` : ""}
      ${transport}${state === "asleep" && player?.waiting_count ? `<span class="counter">${player.waiting_count} waiting</span>` : ""}
      <span class="spacer"></span>${stateActions}${player?.overlay_count && state !== "unreachable" ? `<button class="chip overlay-tag" data-overlays>${player.overlay_count} overlays</button>` : ""}<button class="btn" data-queue-toggle>Queue ${player?.queue_count || 0}${player?.end_action === "auto" ? " + Auto" : ""} <ha-icon icon="mdi:chevron-${this._queueOpen ? "down" : "up"}"></ha-icon></button><button class="icon-btn frame-more" data-menu="frame" aria-label="Frame menu"><ha-icon icon="mdi:dots-vertical"></ha-icon></button>
    </footer>`;
  }

  _queueTemplate() {
    const player = this._player || {};
    const items = player.hand_queue || [];
    const current = player.preview || player.current || {};
    const interval = this._formatInterval(player.interval).replace(/^every /, "");
    const wakes = player.wakes?.active ? player.wakes : null;
    const nowMeta = h(this._previewMeta(player.preview));
    return `<section class="queue-sheet" style="--queue-height:${this._queueHeight}px" aria-label="Queue" tabindex="-1">
      <div class="queue-now queue-toolbar"><div class="queue-handle" data-queue-handle aria-label="Resize queue"></div>
        ${current.title ? `<button class="row-art glass" data-dither-preview="" data-preview-title="${h(current.title)}" data-preview-meta="${nowMeta}" aria-label="Preview ${h(current.title)}">${current.thumbnail_url ? `<img ${this._imageAttrs(current.thumbnail_url, "")}>` : ""}</button><div class="row-copy"><b>${h(current.title)}</b><span>${nowMeta}</span></div>` : `<h2>Queue</h2>`}
        <span class="spacer"></span><button class="btn queue-interval" data-menu="interval" aria-expanded="${this._menu === "interval"}"><small>${wakes ? "Changes at" : "Changes every"}</small><b>${h(wakes ? this._wakeSummary(wakes.schedule) : interval)} <ha-icon icon="mdi:chevron-down"></ha-icon></b></button><button class="icon-btn" data-queue-toggle aria-label="Close queue"><ha-icon icon="mdi:close"></ha-icon></button>
      </div>
      ${this._menu === "interval" ? this._intervalMenuTemplate("queue-interval-menu") : ""}
      ${player.delay ? `<div class="failure" role="status"><span>${h(this._playbackStatus(player))}</span><button class="btn small" data-options>Power settings</button></div>` : ""}
      ${wakes?.missed && wakes.last_wake?.outcome === "missed" ? `<div class="failure" role="status"><span>${h(this._frame?.name || "The frame")} missed its ${h(this._clockTime(wakes.last_wake.wake))} wake. To wake on schedule it needs its time servers and its 8.8.8.8 connection check.</span></div>` : ""}
      <div class="queue-head"><h2>Up next</h2><span class="sub">${items.length}</span><span class="spacer"></span>
        <button class="icon-btn" data-toggle-shuffle aria-label="Shuffle queue" aria-pressed="${Boolean(player.shuffle)}" title="Shuffle queue"><ha-icon icon="mdi:shuffle${player.shuffle ? "" : "-disabled"}"></ha-icon></button>
        <button class="btn small" data-menu="end" aria-expanded="${this._menu === "end"}" aria-label="End of queue: ${h(this._endLabel(player))}">Then: ${h(this._endLabel(player))} <ha-icon icon="mdi:chevron-down"></ha-icon></button>
        <button class="btn small" data-clear-queue ${items.length || player.repeat ? "" : "disabled"}>Clear</button>
      </div>
      ${this._menu === "end" ? this._endMenuTemplate("queue-interval-menu end-menu") : ""}
      <ol class="queue-list" data-art-drop="queue">${items.map((item, index) => this._queueRow(item, index)).join("")}</ol>
      <div class="queue-more" data-art-drop="queue" data-queue-end>${items.length ? "Drop art here to add it to the queue" : player.end_action === "auto" ? "Drop art here to show it before auto mode's picks." : player.end_action === "repeat" ? "Repeat is on. The queue starts again after this picture." : current.title ? "Queue finished. This picture stays on the frame." : "Add pictures or a playlist, then press Play."}</div>
      ${player.end_action === "auto" ? this._autoQueueTemplate(player, items.length) : ""}
    </section>`;
  }

  _autoQueueTemplate(player, offset) {
    const picks = player.auto_queue || [];
    const sources = player.auto?.sources || [];
    const hint = picks.length
      ? "Remove an auto pick to get a different one. Drag it above the divider to keep it."
      : player.auto?.error ? `Could not get new art. ${player.auto.error}. Trying again in a few minutes.` : "Finding new art from your sources.";
    return `<div class="auto-divider" data-queue-keep><b><ha-icon icon="mdi:creation"></ha-icon>Auto</b>${sources.map((source) => `<span class="chip">${h(source.label)}${source.weight > 1 ? ` ${source.weight}×` : ""}</span>`).join("")}<span class="spacer"></span><button class="btn quiet small" data-new-picks ${picks.length ? "" : "disabled"}><ha-icon icon="mdi:refresh"></ha-icon>New picks</button><button class="btn small" data-auto-settings>Settings</button></div>
      <ol class="queue-list auto-list">${picks.map((item, index) => this._queueRow(item, offset + index, true)).join("")}</ol>
      <div class="queue-more">${h(hint)}</div>`;
  }

  _queueRow(item, index, auto = false) {
    const remove = auto ? "Swap for another pick" : "Remove from queue";
    return `<li class="queue-row" draggable="true" data-queue-section="queue" data-queue-index="${index}" data-queue-id="${h(item.id)}"${auto ? " data-queue-auto" : ""} data-play-row tabindex="0" aria-label="Show ${h(item.title)} now" aria-description="Alt+Up or Alt+Down to reorder" aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"><span class="grip"><ha-icon icon="mdi:drag"></ha-icon></span>${this._artPreviewCell(item)}<div class="row-copy"><b>${auto ? `<span class="auto-tag">AUTO</span>` : ""}${h(item.title)}</b><span>${h(item.meta)}</span></div>${this._rowTime(index)}<div class="row-actions"><button class="icon-btn" data-remove-queue="${index}:${h(item.id)}" aria-label="${remove}" title="${remove}"><ha-icon icon="mdi:close"></ha-icon></button></div></li>`;
  }

  // When a queued picture reaches a frame that sleeps between changes.
  _rowTime(index) {
    const wakes = this._player?.wakes;
    const slot = wakes?.active && !this._player?.paused ? wakes.slots?.[index] : null;
    return slot ? `<span class="row-time${index === 0 ? " next" : ""}">${h(this._slotTime(slot))}</span>` : "";
  }

  _endLabel(player) { return (END_ACTIONS.find(([value]) => value === player?.end_action) || END_ACTIONS[0])[1]; }

  _endMenuTemplate(className) {
    return `<div class="${className}" role="menu"><h3>When the queue ends</h3>${END_ACTIONS.map(([value, label, description]) => `<button role="menuitemradio" aria-checked="${this._player?.end_action === value}" data-end-action="${value}"><b>${label}</b><small>${description}</small></button>`).join("")}</div>`;
  }

  _artPreviewCell(item) {
    const art = item.thumbnail_url ? `<img ${this._imageAttrs(item.thumbnail_url, "")}>` : "";
    if (item.live || item.blank) return `<div class="row-art glass">${art}</div>`;
    return `<button class="row-art glass" data-dither-preview="${h(item.id)}" data-preview-title="${h(item.title)}" data-preview-meta="${h(item.meta)}" aria-label="Preview ${h(item.title)} on the frame" title="Frame preview">${art}</button>`;
  }

  _menuTemplate() {
    if (!this._menu) return "";
    if (this._menu === "app") return `<div class="menu top-menu"><h3>App menu</h3><button data-source="saved">Manage library <span>${this._galleryBySource.get("saved")?.length || ""}</span></button><button data-ai-settings>AI art <span>›</span></button><button data-options>Sources, cache and performance</button><button data-reload>Reload sources</button><button data-add-frame>Add a frame</button><button data-docs>Documentation</button></div>`;
    if (this._menu === "frame") return `<div class="menu player-menu"><h3>${h(this._frame?.name)}</h3><button data-overlays>Overlays <span>${this._player?.overlay_count || 0} on</span></button><button data-change-playlist>Add a playlist <span>›</span></button><button data-toggle-shuffle>Shuffle <span>${this._player?.shuffle ? "on" : "off"}</span></button><button data-menu="end">When the queue ends <span>${h(this._endLabel(this._player))}</span></button><button data-auto-settings>Auto mode settings <span>›</span></button><button data-menu="interval">${this._player?.wakes?.active ? `Changes at <span>${h(this._wakeSummary(this._player.wakes.schedule))}</span>` : `Changes every <span>${h(this._formatInterval(this._player?.interval))}</span>`}</button><button data-options>Image, cache and performance <span>›</span></button>${this._lanCommands() ? "" : `<button data-backend-status>Local backend <span>›</span></button>`}${this._lanCommands() ? `<button data-player-action="refresh">Refresh panel now</button>${this._frame?.charging ? "" : `<button data-player-action="sleep">Put to sleep</button>`}` : ""}<button data-device>Device page</button></div>`;
    if (this._menu === "interval") {
      return this._queueOpen ? "" : this._intervalMenuTemplate("menu player-menu");
    }
    if (this._menu === "end") return this._queueOpen ? "" : this._endMenuTemplate("menu player-menu end-menu");
    if (["colour", "artist", "era"].includes(this._menu)) return this._facetMenu();
    return "";
  }

  _intervalMenuTemplate(className) {
    const wakes = this._player?.wakes;
    if (wakes && (wakes.active || this._wakeDraft)) return this._wakeMenuTemplate(className, wakes);
    const values = [[900,"15 minutes"],[1800,"30 minutes"],[2700,"45 minutes"],[3600,"1 hour"],[7200,"2 hours"],[14400,"4 hours"],[21600,"6 hours"],[43200,"12 hours"],[86400,"Once a day"]];
    return `<div class="${className}"><h3>Changes every</h3>${values.map(([value,label]) => `<button data-interval="${value}">${label}<span>${value === this._player?.interval ? "current" : ""}</span></button>`).join("")}<button data-custom-interval>Custom interval…</button>${wakes ? `<button data-wake-edit>Sleep between changes… <span>›</span></button>` : ""}<div class="failure">Playback follows this interval in every power mode. Each change uses battery.</div></div>`;
  }

  // The frame's own wake schedule (firmware 0.2.31+): when art changes on a frame that sleeps in between.
  _wakeMenuTemplate(className, wakes) {
    const draft = this._wakeDraft ??= structuredClone(wakes.schedule || { times: ["07:00", "19:00"], interval: null, days: [...WEEKDAYS] });
    const days = new Set(draft.days);
    const name = this._frame?.name || "The frame";
    const saved = wakes.active && JSON.stringify(wakes.schedule) === JSON.stringify(draft);
    const status = !saved ? "" : wakes.synced ? "Yes" : wakes.next_wake ? "At its next wake" : "When you tap the frame";
    const intervalMode = draft.interval !== null;
    return `<div class="${className} wake-menu" role="dialog" aria-label="When art changes"><h3>When art changes</h3>
      <div class="seg" role="radiogroup" aria-label="Schedule type"><button role="radio" aria-checked="${intervalMode}" class="${intervalMode ? "selected" : ""}" data-wake-mode="interval">Every…</button><button role="radio" aria-checked="${!intervalMode}" class="${intervalMode ? "" : "selected"}" data-wake-mode="times">At set times</button></div>
      ${intervalMode
        ? `<div class="wake-line"><span class="label">Every</span><div class="seg" role="radiogroup" aria-label="Every">${WAKE_INTERVALS.map(([value, label]) => `<button role="radio" aria-checked="${value === draft.interval}" class="${value === draft.interval ? "selected" : ""}" data-wake-interval="${value}">${label}</button>`).join("")}</div></div>`
        : `<div class="wake-line"><span class="label">Times (up to ${MAX_WAKE_TIMES})</span>${draft.times.map((value, index) => `<span class="wake-time"><input type="time" data-wake-time="${index}" value="${h(value)}" aria-label="Time ${index + 1}"><button class="icon-btn" data-wake-remove-time="${index}" aria-label="Remove ${h(value)}" ${draft.times.length === 1 ? "disabled" : ""}><ha-icon icon="mdi:close"></ha-icon></button></span>`).join("")}${draft.times.length < MAX_WAKE_TIMES ? `<button class="btn small" data-wake-add-time>Add time</button>` : ""}</div>`}
      <div class="wake-line"><span class="label">Days</span><div class="seg">${WEEKDAYS.map((day) => `<button aria-pressed="${days.has(day)}" class="${days.has(day) ? "selected" : ""}" data-wake-day="${day}">${day[0].toUpperCase()}${day.slice(1)}</button>`).join("")}</div></div>
      <div class="wake-sum"><div><span>${h(name)} sleeps between changes</span><b>${h(this._wakeCount(draft))}</b></div>
        ${saved && wakes.next_wake ? `<div><span>Next wake</span><b>${h(this._slotTime(wakes.next_wake))}</b></div>` : ""}
        ${status ? `<div><span>Saved on frame</span><b>${h(status)}</b></div>` : ""}</div>
      <p class="wake-hint">The frame stores up to ${MAX_WAKE_TIMES} times, or an interval counted from midnight on its own clock. To change more often than hourly, turn wakes off and keep the frame awake.</p>
      <div class="wake-actions">${wakes.active ? `<button class="btn" data-wake-off>Turn off wakes</button>` : `<button class="btn" data-wake-cancel>Cancel</button>`}<span class="spacer"></span><button class="btn primary" data-wake-save ${draft.days.length ? "" : "disabled"}>Save</button></div>
    </div>`;
  }

  _wakeSummary(schedule) {
    if (!schedule) return "";
    const when = schedule.interval ? `Every ${(WAKE_INTERVALS.find(([value]) => value === schedule.interval) || [0, `${schedule.interval} min`])[1]}` : schedule.times.join(" · ");
    const days = schedule.days || WEEKDAYS;
    if (days.length === 7) return when;
    const weekdays = days.length === 5 && !days.includes("sat") && !days.includes("sun");
    return `${when} · ${weekdays ? "Weekdays" : days.map((day) => day[0].toUpperCase() + day.slice(1)).join(", ")}`;
  }

  _wakeCount(schedule) {
    const perDay = schedule.interval ? 1440 / schedule.interval : schedule.times.length;
    const days = schedule.days.length;
    if (days === 7) return `${perDay} ${perDay === 1 ? "wake" : "wakes"} a day`;
    const perWeek = perDay * days;
    return `${perWeek} ${perWeek === 1 ? "wake" : "wakes"} a week`;
  }

  // "19:00" today, "Wed 07:00" this week, else a date.
  _slotTime(iso) {
    const date = new Date(iso);
    const time = date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    const days = Math.round((new Date(date).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
    if (days === 0) return time;
    if (days > 0 && days < 7) return `${date.toLocaleDateString(undefined, { weekday: "short" })} ${time}`;
    return `${date.toLocaleDateString(undefined, { day: "numeric", month: "short" })} ${time}`;
  }

  async _saveWake(schedule) {
    if (await this._setPlayback("wake_schedule", schedule)) this._wakeDraft = null;
  }

  _facetMenu() {
    const key = this._menu;
    const items = key === "colour" ? PALETTE.map((value) => ({ value, count: this._facets.colours.find((item) => item.value === value)?.count || 0 })) : this._facets[`${key}s`] || [];
    return `<div class="menu top-menu"><h3>${key[0].toUpperCase() + key.slice(1)}</h3>${items.slice(0, 100).map((item) => {
      const selected = key === "colour" ? this._colours.has(item.value) : this[`_${key}`] === String(item.value);
      return `<button data-facet="${key}" data-facet-value="${h(item.value)}"><ha-icon icon="mdi:${selected ? "checkbox-marked" : "checkbox-blank-outline"}"></ha-icon>${h(item.value)}<span>${item.count}</span></button>`;
    }).join("")}</div>`;
  }

  _modalTemplate() {
    if (!this._modal) return "";
    const { title, body, actions = "", subtitle = "", headerActions = "", className = "" } = this._modal;
    return `<div class="modal-backdrop" data-modal-backdrop><section class="dialog${className ? ` ${h(className)}` : ""}" role="dialog" aria-modal="true" aria-labelledby="dialog-title"><div class="dialog-title"><div class="dialog-heading"><h2 id="dialog-title">${h(title)}</h2>${subtitle ? `<div class="dialog-subtitle">${subtitle}</div>` : ""}</div><span class="spacer"></span><div class="dialog-header-actions">${headerActions}<button class="icon-btn" data-close-modal aria-label="Close"><ha-icon icon="mdi:close"></ha-icon></button></div></div><div class="dialog-body">${body}</div>${actions ? `<div class="dialog-actions">${actions}</div>` : ""}</section></div>`;
  }

  _overlayEditorTemplate() {
    const data = this._overlayData;
    if (!data) return `<section class="overlay-editor">${this._loadingTemplate()}</section>`;
    const selected = this._overlayDraft.find((overlay) => overlay.id === this._selectedOverlayId);
    const preview = data.preview_thumbnails.find((item) => item.id === this._selectedPreview) || data.preview_thumbnails[0];
    return `<section class="overlay-editor">
      <header class="editor-top"><span class="brand">${h(this._frame?.name)}</span><span class="crumb">›</span><span class="brand">Overlays</span><span class="counter">${h(this._frame?.width)} × ${h(this._frame?.height)}</span><span class="spacer"></span>${this._frames.length > 1 ? `<button class="btn quiet" data-copy-overlays>Copy to ${h(this._frames.find((frame) => frame.id !== this._selectedFrameId)?.name)}</button>` : ""}<button class="btn" data-discard-overlays>Discard</button><button class="btn primary" data-save-overlays>Save</button></header>
      <div class="editor-grid"><div class="canvas-pane"><div class="canvas-row"><div class="canvas">${preview?.thumbnail_url ? `<img ${this._imageAttrs(preview.thumbnail_url, "")}>` : ""}${this._overlayDraft.filter((overlay) => overlay.enabled).map((overlay) => this._overlayBox(overlay)).join("")}</div><div class="editor-hint"><b>Preview over</b><p>Check legibility against the darkest and lightest art in the playlist.</p><p>The panel has six colours and no transparency, so a plate is solid or nothing.</p></div></div>
      <div class="preview-strip">${data.preview_thumbnails.map((item) => `<button class="preview-thumb glass${item.id === preview?.id ? " selected" : ""}" data-preview="${h(item.id)}" title="${h(item.title)}${item.darkest ? " · darkest" : item.lightest ? " · lightest" : ""}">${item.thumbnail_url ? `<img ${this._imageAttrs(item.thumbnail_url, "")}>` : ""}</button>`).join("")}</div></div>
      <aside class="inspector"><div class="inspector-section"><h3>Overlays on this frame</h3>${this._overlayDraft.map((overlay, index) => this._layerTemplate(overlay, index)).join("")}<button class="btn quiet" data-add-overlay>+ Add overlay</button></div>${selected ? this._inspectorTemplate(selected) : this._presetTemplate()}</aside></div>
    </section>`;
  }

  _overlayBox(overlay) {
    const label = overlay.type === "clock" ? "09:41" : overlay.type === "caption" ? "Title · Artist · Source" : overlay.type[0].toUpperCase() + overlay.type.slice(1);
    const [plateColour, plateText] = PLATE_THEME[overlay.plate_color] || PLATE_THEME.white;
    return `<div class="overlay-box ${h(overlay.plate)}${overlay.id === this._selectedOverlayId ? " selected" : ""}" style="--plate-color:${plateColour};--plate-text:${plateText};left:${overlay.x / 12 * 100}%;top:${overlay.y / 8 * 100}%;width:${overlay.w / 12 * 100}%;height:${overlay.h / 8 * 100}%" data-overlay-box="${h(overlay.id)}"><span>${h(label)}</span><span class="resize" data-overlay-resize="${h(overlay.id)}"></span></div>`;
  }

  _layerTemplate(overlay, index) {
    return `<div class="layer${overlay.id === this._selectedOverlayId ? " selected" : ""}" draggable="true" data-layer-index="${index}" data-select-overlay="${h(overlay.id)}"><button class="icon-btn" data-toggle-overlay="${h(overlay.id)}" aria-label="${overlay.enabled ? "Disable" : "Enable"}"><ha-icon icon="mdi:${overlay.enabled ? "toggle-switch" : "toggle-switch-off-outline"}"></ha-icon></button><div class="layer-copy"><b>${h(overlay.type[0].toUpperCase() + overlay.type.slice(1))}</b><span>${h(overlay.anchor.replaceAll("_", " "))} · ${h(overlay.visibility?.mode || "always")}</span></div><button class="icon-btn" data-layer-move="up:${h(overlay.id)}" aria-label="Move up" ${index === 0 ? "disabled" : ""}><ha-icon icon="mdi:chevron-up"></ha-icon></button><button class="icon-btn" data-layer-move="down:${h(overlay.id)}" aria-label="Move down" ${index === this._overlayDraft.length - 1 ? "disabled" : ""}><ha-icon icon="mdi:chevron-down"></ha-icon></button></div>`;
  }

  _inspectorTemplate(overlay) {
    return `<div class="inspector-section"><h3>Selected: ${h(overlay.type[0].toUpperCase() + overlay.type.slice(1))}</h3>
      ${this._overlayOptionsTemplate(overlay)}
    </div>
    <div class="inspector-section"><h3>Position</h3><div class="anchor-grid">${ANCHORS.map((anchor) => `<button class="${overlay.anchor === anchor ? "selected" : ""}" data-anchor="${anchor}" aria-label="${anchor.replaceAll("_", " ")}"></button>`).join("")}</div><div class="seg" style="margin-top:8px">${["s","m","l"].map((size) => `<button class="${overlay.size === size ? "selected" : ""}" data-overlay-size="${size}">${size.toUpperCase()}</button>`).join("")}</div><p class="counter">Or drag on the canvas. Snaps to a 12 by 8 grid.</p></div>
    <div class="inspector-section"><h3>Plate</h3><div class="seg">${["none","panel","outline"].map((plate) => `<button class="${overlay.plate === plate ? "selected" : ""}" data-overlay-plate="${plate}">${plate[0].toUpperCase() + plate.slice(1)}</button>`).join("")}</div><div class="field"><label>Colour</label><select data-overlay-field="plate_color">${PALETTE.slice(0,6).map((colour) => `<option value="${colour}" ${overlay.plate_color === colour ? "selected" : ""}>${colour}</option>`).join("")}</select></div></div>
    <div class="inspector-section"><h3>Text size</h3><div class="seg">${["s","m","l"].map((size) => `<button class="${overlay.text_size === size ? "selected" : ""}" data-text-size="${size}">${size.toUpperCase()}</button>`).join("")}</div></div>
    <div class="inspector-section"><h3>Show</h3><div class="seg">${["always","times","condition"].map((mode) => `<button class="${overlay.visibility?.mode === mode ? "selected" : ""}" data-visibility="${mode}">${mode[0].toUpperCase() + mode.slice(1)}</button>`).join("")}</div>${overlay.visibility?.mode === "times" ? `<div class="field"><label>From</label><input type="time" data-visibility-field="from" value="${h(overlay.visibility.from)}"></div><div class="field"><label>To</label><input type="time" data-visibility-field="to" value="${h(overlay.visibility.to)}"></div><div class="weekday-row">${[["mon","M"],["tue","T"],["wed","W"],["thu","T"],["fri","F"],["sat","S"],["sun","S"]].map(([day,label]) => `<button class="${overlay.visibility?.days?.includes(day) ? "selected" : ""}" data-weekday="${day}" aria-label="${day}">${label}</button>`).join("")}</div>` : ""}${overlay.visibility?.mode === "condition" ? `<div class="field"><label>Entity</label><input data-visibility-field="entity" value="${h(overlay.visibility.entity || "")}"></div><div class="field"><label>State</label><input data-visibility-field="state" value="${h(overlay.visibility.state || "on")}"></div>` : ""}${["todo","agenda","entities"].includes(overlay.type) ? `<label class="check-row"><input type="checkbox" data-visibility-check="hide_when_empty" ${overlay.visibility?.hide_when_empty ? "checked" : ""}> Hide when empty</label>` : ""}</div>
    <div class="inspector-section"><button class="btn danger" data-remove-overlay>Remove this overlay</button></div>`;
  }

  _overlayOptionsTemplate(overlay) {
    const options = overlay.options || {};
    const entity = (domain, label = "Entity", value = options.entity) => `<div class="field"><label>${label}</label><select data-overlay-option="entity"><option value="">Choose entity</option>${(this._overlayData.entities?.[domain] || []).map((item) => `<option value="${h(item)}" ${value === item ? "selected" : ""}>${h(item)}</option>`).join("")}</select></div>`;
    const number = (key, label, value, min, max) => `<div class="field"><label>${label}</label><input type="number" min="${min}" max="${max}" data-overlay-option="${key}" value="${h(value)}"></div>`;
    const text = (key, label, value = "") => `<div class="field"><label>${label}</label><input data-overlay-option="${key}" value="${h(value)}"></div>`;
    if (overlay.type === "clock" || overlay.type === "date") return `<div class="field"><label>Format</label><input data-overlay-option="format" value="${h(options.format || (overlay.type === "clock" ? "%H:%M" : "%A, %-d %B"))}"></div>${overlay.type === "clock" ? `<p class="counter">Updates when the picture changes, not every minute. E-ink refreshes cost battery.</p>` : ""}`;
    if (overlay.type === "todo") return `${entity("todo")}${number("max_items", "Max items", options.max_items || 6, 1, 20)}<label class="check-row"><input type="checkbox" data-overlay-option="show_title" ${options.show_title !== false ? "checked" : ""}> Show title</label>`;
    if (overlay.type === "agenda") return `<div class="field"><label>Calendars</label><input data-overlay-option-list="entities" value="${h((options.entities || []).join(", "))}"></div>${number("days", "Days ahead", options.days || 3, 1, 14)}${number("max_events", "Max events", options.max_events || 6, 1, 20)}`;
    if (overlay.type === "weather") return `${entity("weather")}<div class="field"><label>View</label><select data-overlay-option="view"><option value="current" ${options.view !== "forecast" ? "selected" : ""}>Current</option><option value="forecast" ${options.view === "forecast" ? "selected" : ""}>Forecast</option></select></div>${options.view === "forecast" ? number("count", "Count", options.count || 5, 1, 8) : ""}`;
    if (overlay.type === "stat") return `${entity("sensor")}${text("name", "Name", options.name)}${text("unit", "Unit", options.unit)}${number("precision", "Precision", options.precision ?? 1, 0, 3)}<label class="check-row"><input type="checkbox" data-overlay-option="trend" ${options.trend ? "checked" : ""}> Trend</label>`;
    if (overlay.type === "entities") return `<div class="field"><label>Entity list</label><input data-overlay-option-list="entities" value="${h((options.entities || []).map((item) => typeof item === "string" ? item : item.entity).join(", "))}"></div>${number("max_rows", "Max rows", options.max_rows || 6, 1, 30)}`;
    if (overlay.type === "chart") return `<div class="field"><label>Entities</label><input data-overlay-option-list="entities" value="${h((options.entities || []).join(", "))}"></div>${number("hours", "Hours", options.hours || 24, 1, 168)}<div class="field"><label>Style</label><select data-overlay-option="style">${["line","area","bar"].map((style) => `<option value="${style}" ${options.style === style ? "selected" : ""}>${style}</option>`).join("")}</select></div>${number("min", "Minimum", options.min ?? 0, -100000, 100000)}${number("max", "Maximum", options.max ?? 100, -100000, 100000)}`;
    if (overlay.type === "gauge") return `${entity("sensor")}${number("min", "Minimum", options.min ?? 0, -100000, 100000)}${number("max", "Maximum", options.max ?? 100, -100000, 100000)}<div class="field"><label>Thresholds</label><textarea data-overlay-thresholds>${h(JSON.stringify(options.thresholds || []))}</textarea></div>`;
    if (overlay.type === "text") return `<div class="field"><label>Template</label><textarea data-overlay-option="template">${h(options.template || "")}</textarea></div><div class="field"><label>Align</label><select data-overlay-option="align"><option value="left" ${options.align !== "center" ? "selected" : ""}>Left</option><option value="center" ${options.align === "center" ? "selected" : ""}>Centre</option></select></div><div class="field"><label>Size</label><select data-overlay-option="size">${["s","m","l"].map((size) => `<option value="${size}" ${options.size === size ? "selected" : ""}>${size.toUpperCase()}</option>`).join("")}</select></div>`;
    if (overlay.type === "caption") return `<div class="check-row">${["title","artist","source","year"].map((field) => `<label><input type="checkbox" data-caption-field="${field}" ${(options.fields || []).includes(field) ? "checked" : ""}> ${field}</label>`).join("")}</div>`;
    return "";
  }

  _presetTemplate() {
    const presets = [["clock","Clock corner","Time, top left"],["todo","Todo corner","A list, bottom right"],["info","Info strip","Clock, weather, date"],["side","Side panel","Agenda and stats"],["caption","Caption","Title, artist, source"],["morning","Morning panel","Full dashboard, 06:00 to 09:00"]];
    return `<div class="inspector-section"><h3>${this._overlayDraft.length ? "Add overlay" : "No overlays yet"}</h3><div class="preset-grid">${presets.map(([id,name,meta]) => `<button class="preset" data-preset="${id}"><b>${name}</b><span class="cap"><span>${meta}</span></span></button>`).join("")}</div><h3 style="margin-top:16px">One overlay</h3><div class="type-grid">${OVERLAY_TYPES.map((type) => `<button data-preset="${type}">${type[0].toUpperCase() + type.slice(1)}</button>`).join("")}</div><button class="btn quiet" data-start-empty>Start from nothing</button></div>`;
  }

  _bind() {
    const root = this.shadowRoot;
    root.querySelectorAll("[data-nav]").forEach((node) => node.onclick = () => this._navigate(node.dataset.nav));
    root.querySelectorAll("[data-frame]").forEach((node) => node.onclick = () => this._selectFrame(node.dataset.frame));
    root.querySelectorAll("[data-source]").forEach((node) => node.onclick = () => this._setSource(node.dataset.source));
    root.querySelectorAll("[data-source-node]").forEach((node) => node.onclick = () => this._activateSourceNode(node.dataset.sourceNode, node.dataset.browseId || "", node.dataset.sourceTitle || ""));
    root.querySelectorAll("[data-source-expand]").forEach((node) => node.onclick = () => this._toggleSourceNode(node.dataset.sourceExpand, node.dataset.browseId || ""));
    root.querySelectorAll("[data-static-expand]").forEach((node) => node.onclick = () => this._toggleStaticSource(node.dataset.staticExpand));
    root.querySelectorAll("[data-menu]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); this._menu = this._menu === node.dataset.menu ? null : node.dataset.menu; this._wakeDraft = null; this._renderPreservingFocus(); });
    root.querySelector("#gallery-search")?.addEventListener("input", (event) => this._search(event.target.value));
    root.querySelector("[data-toggle='fits']")?.addEventListener("click", () => { this._fits = !this._fits; this._render(); });
    root.querySelector("[data-toggle='renders']")?.addEventListener("click", () => { this._rendersWell = !this._rendersWell; this._render(); });
    root.querySelector("[data-toggle='favorites']")?.addEventListener("click", () => this._viewingFavorites ? this._setSource("all") : this._setSource("saved", "favorites", "Favorites"));
    root.querySelectorAll("[data-favorite]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); this._toggleFavorite(node.dataset.sourceId, node.dataset.itemId, node.getAttribute("aria-pressed") === "true"); });
    root.querySelector("[data-player-favorite]")?.addEventListener("click", () => { const current = this._player?.preview || this._player?.current; if (current?.source) this._toggleFavorite(current.source, current.item_id, Boolean(current.favorite)); });
    root.querySelectorAll("[data-clear-filters]").forEach((node) => node.onclick = () => this._clearFilters());
    root.querySelectorAll("[data-facet]").forEach((node) => node.onclick = () => this._setFacet(node.dataset.facet, node.dataset.facetValue));
    root.querySelectorAll("[data-detail]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); const [source, ...rest] = node.dataset.detail.split(":"); this._openDetail(source, rest.join(":"), node); });
    root.querySelectorAll("[data-art-action]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); if (node.dataset.artAction === "show_now") this._showNow(node.dataset.sourceId, node.dataset.itemId); else this._artAction(node.dataset.artAction, node.dataset.sourceId, node.dataset.itemId); });
    root.querySelectorAll("[data-quick-playlist]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); this._quickPlaylist(node.dataset.sourceId, node.dataset.itemId); });
    root.querySelectorAll("[data-save-results]").forEach((node) => node.onclick = () => this._saveAsPlaylist(this._query || "Gallery", this._filteredItems));
    root.querySelectorAll("[data-load-more]").forEach((node) => node.onclick = () => this._loadMoreGallery());
    root.querySelectorAll("[data-stop-adding]").forEach((node) => node.onclick = () => { this._addingToPlaylist = null; this._render(); });
    root.querySelectorAll("[data-upload]").forEach((node) => node.onclick = () => root.getElementById("upload")?.click());
    root.getElementById("upload")?.addEventListener("change", (event) => this._uploadFiles([...event.target.files]));
    root.querySelectorAll("[data-player-action]").forEach((node) => node.onclick = () => this._playerAction(node.dataset.playerAction));
    root.querySelectorAll("[data-queue-toggle]").forEach((node) => node.onclick = () => this._toggleQueue());
    // The dimmed main area is pointer-events:none, so its clicks land on the shell.
    root.querySelector(".shell")?.addEventListener("click", (event) => { if (this._queueOpen && event.target === event.currentTarget) this._toggleQueue(); });
    root.querySelector("[data-queue-handle]")?.addEventListener("pointerdown", (event) => this._dragQueueSheet(event));
    root.querySelector("[data-clear-queue]")?.addEventListener("click", () => this._queueAction({ action: "clear" }));
    root.querySelectorAll("[data-play-row]").forEach((node) => {
      const play = () => { if (!this._player?.sending) this._queueAction({ action: "play", section: node.dataset.queueSection, index: Number(node.dataset.queueIndex), slide_id: node.dataset.queueId }); };
      node.onclick = (event) => { if (!event.target.closest("button")) play(); };
      node.onkeydown = (event) => {
        if (event.target !== node) return;
        if (event.key === "Enter") { event.preventDefault(); play(); }
        this._moveQueueRowWithKeyboard(event, node);
      };
    });
    root.querySelectorAll("[data-dither-preview]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); this._openDitherPreview(node.dataset.ditherPreview, node.dataset.previewTitle, node.dataset.previewMeta); });
    root.querySelectorAll("[data-remove-queue]").forEach((node) => node.onclick = () => { const [index, ...id] = node.dataset.removeQueue.split(":"); this._queueAction({ action: "remove", index: Number(index), slide_id: id.join(":") }); });
    root.querySelectorAll("[data-create-playlist]").forEach((node) => node.onclick = () => this._createPlaylist());
    root.querySelectorAll("[data-play-playlist]").forEach((node) => node.onclick = () => this._playPlaylist(node.dataset.playPlaylist, node.dataset.playlistAction || "queue"));
    root.querySelectorAll("[data-add-from-browse]").forEach((node) => node.onclick = () => { this._addingToPlaylist = node.dataset.addFromBrowse; this._navigate("/"); this._notify(`Add art to ${this._playlist?.name || "playlist"}.`); });
    root.querySelectorAll("[data-playlist-menu]").forEach((node) => node.onclick = () => this._playlistMenu(node.dataset.playlistMenu));
    root.querySelectorAll("[data-move-slide]").forEach((node) => node.onclick = () => this._moveSlide(Number(node.dataset.slideIndex), node.dataset.moveSlide));
    root.querySelectorAll("[data-remove-slide]").forEach((node) => node.onclick = () => this._removeSlide(node.dataset.removeSlide));
    root.querySelectorAll("[data-slide-settings]").forEach((node) => node.onclick = () => this._slideSettings(node.dataset.slideSettings));
    root.querySelectorAll("[data-close-modal]").forEach((node) => node.onclick = () => this._closeModal());
    root.querySelector("[data-modal-backdrop]")?.addEventListener("click", (event) => { if (event.target === event.currentTarget) this._closeModal(); });
    root.querySelectorAll("[data-overlays]").forEach((node) => node.onclick = () => this._openOverlays());
    root.querySelectorAll("[data-change-playlist]").forEach((node) => node.onclick = () => this._changePlaylist());
    root.querySelectorAll("[data-toggle-shuffle]").forEach((node) => node.onclick = () => this._toggleShuffle());
    root.querySelectorAll("[data-end-action]").forEach((node) => node.onclick = () => this._setPlayback("end_action", node.dataset.endAction));
    root.querySelectorAll("[data-new-picks]").forEach((node) => node.onclick = () => this._playerAction("new_picks"));
    root.querySelectorAll("[data-auto-settings]").forEach((node) => node.onclick = () => this._openAutoSettings());
    root.querySelectorAll("[data-add-auto]").forEach((node) => node.onclick = () => this._addGalleryToAuto());
    this._bindAutoSettings();
    root.querySelectorAll("[data-create]").forEach((node) => node.onclick = () => this._openCreate());
    root.querySelectorAll("[data-ai-settings]").forEach((node) => node.onclick = () => this._openAiSettings());
    root.querySelectorAll("[data-backend-status]").forEach((node) => node.onclick = () => this._openBackendStatus());
    root.querySelectorAll("[data-backend-creations]").forEach((node) => node.onclick = () => { this._closeModal(); this._setSource("saved", "creations", "Creations"); });
    this._bindAiSettings();
    this._bindCreate();
    root.querySelectorAll("[data-custom-interval]").forEach((node) => node.onclick = () => this._customInterval());
    const wakeDraft = () => this._wakeDraft;
    const wakeRender = () => this._renderPreservingFocus();
    root.querySelectorAll("[data-wake-edit]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); this._wakeDraft = structuredClone(this._player?.wakes?.schedule || { times: ["07:00", "19:00"], interval: null, days: [...WEEKDAYS] }); wakeRender(); });
    root.querySelectorAll("[data-wake-mode]").forEach((node) => node.onclick = () => { const draft = wakeDraft(); if (node.dataset.wakeMode === "interval") { draft.interval ||= 360; draft.times = []; } else { draft.interval = null; if (!draft.times.length) draft.times = ["07:00"]; } wakeRender(); });
    root.querySelectorAll("[data-wake-interval]").forEach((node) => node.onclick = () => { wakeDraft().interval = Number(node.dataset.wakeInterval); wakeRender(); });
    root.querySelectorAll("[data-wake-time]").forEach((node) => node.onchange = () => { wakeDraft().times[Number(node.dataset.wakeTime)] = node.value; });
    root.querySelectorAll("[data-wake-remove-time]").forEach((node) => node.onclick = () => { wakeDraft().times.splice(Number(node.dataset.wakeRemoveTime), 1); wakeRender(); });
    root.querySelectorAll("[data-wake-add-time]").forEach((node) => node.onclick = () => { wakeDraft().times.push("12:00"); wakeRender(); });
    root.querySelectorAll("[data-wake-day]").forEach((node) => node.onclick = () => { const draft = wakeDraft(); const days = new Set(draft.days); if (!days.delete(node.dataset.wakeDay)) days.add(node.dataset.wakeDay); draft.days = WEEKDAYS.filter((day) => days.has(day)); wakeRender(); });
    root.querySelectorAll("[data-wake-save]").forEach((node) => node.onclick = () => { const draft = wakeDraft(); this._saveWake({ times: draft.interval ? [] : [...new Set(draft.times)].sort(), interval: draft.interval, days: draft.days }); });
    root.querySelectorAll("[data-wake-off]").forEach((node) => node.onclick = () => this._saveWake(null));
    root.querySelectorAll("[data-wake-cancel]").forEach((node) => node.onclick = () => { this._wakeDraft = null; this._menu = null; wakeRender(); });
    root.querySelectorAll("[data-interval]").forEach((node) => node.onclick = () => this._setInterval(Number(node.dataset.interval)));
    root.querySelectorAll("[data-options]").forEach((node) => node.onclick = () => this._haNavigate("/config/integrations/integration/fraimic"));
    root.querySelectorAll("[data-add-frame]").forEach((node) => node.onclick = () => this._haNavigate("/config/integrations/dashboard/add?domain=fraimic"));
    root.querySelectorAll("[data-reload], [data-retry]").forEach((node) => node.onclick = () => this._loadGallery(true));
    root.querySelector("[data-reload-frames]")?.addEventListener("click", () => this._loadAll());
    root.querySelector("[data-dismiss-failures]")?.addEventListener("click", () => { for (const [key, status] of this._sourceStatus) if (status.status === "error") this._sourceStatus.delete(key); this._render(); });
    root.querySelector("[data-docs]")?.addEventListener("click", () => window.open("https://github.com/kristofferR/ha-fraimic-eink", "_blank", "noopener"));
    root.querySelector("[data-device]")?.addEventListener("click", () => {
      const host = this._frame?.host;
      if (host) window.open(`http://${host}`, "_blank", "noopener");
    });
    root.querySelector("[data-toast-action]")?.addEventListener("click", () => { const action = this._toast?.callback; this._toast = null; action?.(); this._render(); });
    this._bindKeyboard();
    this._bindDnD();
    this._bindSourceReorder();
    this._bindDetailModal();
    this._bindOverlayEditor();
    root.host.onclick = (event) => { if (this._menu && !event.composedPath().some((node) => node?.classList?.contains("menu") || node?.classList?.contains("wake-menu")) && !event.composedPath().some((node) => node?.dataset?.menu)) { this._menu = null; this._wakeDraft = null; this._renderPreservingFocus(); } };
  }

  _bindKeyboard() {
    this.shadowRoot.querySelectorAll("[data-keyboard-item]").forEach((node) => node.onkeydown = (event) => {
      if (event.key === "Enter" && event.target === node) node.querySelector("[data-detail]")?.click();
      if (event.key.toLowerCase() === "s") node.querySelector("[data-art-action='show_now']")?.click();
      if (event.key.toLowerCase() === "q") node.querySelector("[data-art-action='queue']")?.click();
      if (event.key.toLowerCase() === "f") node.querySelector("[data-favorite]")?.click();
    });
    this.shadowRoot.querySelector("[data-player]")?.addEventListener("keydown", (event) => { if (event.code === "Space" && event.target === event.currentTarget) { event.preventDefault(); this._playerAction("toggle"); } });
  }

  _handleKeyDown(event) {
    if (event.key === "Escape") {
      if (this._modal?.className?.includes("create-dialog") && this._createState?.menu) {
        this._createState.menu = null;
        this._refreshCreate();
      } else if (this._modal) this._closeModal();
      else if (this._overlaysOpen) this._requestCloseOverlays();
      else if (this._queueOpen) this._toggleQueue();
    }
    if (this._modal && event.key === "Tab") this._trapModalFocus(event);
  }

  _bindDnD() {
    const shell = this.shadowRoot.querySelector(".shell");
    shell?.addEventListener("dragenter", (event) => { if ([...event.dataTransfer?.types || []].includes("Files")) { this._dropActive = true; this._render(); } });
    shell?.addEventListener("dragover", (event) => { if ([...event.dataTransfer?.types || []].includes("Files")) event.preventDefault(); });
    shell?.addEventListener("drop", (event) => { if (event.dataTransfer?.files?.length) { event.preventDefault(); this._dropActive = false; this._uploadFiles([...event.dataTransfer.files]); } });
    this.shadowRoot.querySelectorAll("[data-item]").forEach((tile) => {
      tile.ondragstart = (event) => {
        const [source, ...id] = tile.dataset.item.split(":");
        this._draggedArt = { source, itemId: id.join(":"), title: tile.querySelector(".cap b")?.textContent || "Picture" };
        event.dataTransfer.effectAllowed = "copy";
        event.dataTransfer.setData("text/plain", JSON.stringify(this._draggedArt));
      };
      tile.ondragend = () => { this._draggedArt = null; };
    });
    this.shadowRoot.querySelectorAll("[data-art-drop]").forEach((target) => {
      target.addEventListener("dragover", (event) => { if (this._draggedArt) event.preventDefault(); });
      target.addEventListener("drop", (event) => {
        if (!this._draggedArt) return;
        event.preventDefault();
        const row = event.target.closest("[data-queue-index]");
        this._dropArt(target.dataset.artDrop, row ? Number(row.dataset.queueIndex) : undefined);
      });
    });
    this.shadowRoot.querySelectorAll("[data-playlist-drop]").forEach((target) => {
      target.addEventListener("dragover", (event) => { if (this._draggedArt) event.preventDefault(); });
      target.addEventListener("drop", (event) => { if (this._draggedArt) { event.preventDefault(); this._dropArt("playlist-card", undefined, target.dataset.playlistDrop); } });
    });
    const player = this.shadowRoot.querySelector("[data-player]");
    let expandTimer = null;
    player?.addEventListener("dragenter", () => { if (this._draggedArt && !this._queueOpen) expandTimer = setTimeout(() => { this._queueOpen = true; this._render(); }, 600); });
    player?.addEventListener("dragleave", () => clearTimeout(expandTimer));
    this._bindQueueDnD();
    this._bindReorder("[data-slide-id]", (source, target) => this._reorderSlides(Number(source.dataset.slideIndex), Number(target.dataset.slideIndex)));
  }

  _bindSourceReorder() {
    let dragged = null;
    const trees = [...this.shadowRoot.querySelectorAll("[data-source-tree]")];
    for (const tree of trees) {
      tree.ondragstart = (event) => {
        dragged = tree;
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", tree.dataset.sourceTree);
      };
      tree.ondragover = (event) => {
        if (!dragged || dragged === tree) return;
        event.preventDefault();
        tree.classList.add("drag-over");
      };
      tree.ondragleave = () => tree.classList.remove("drag-over");
      tree.ondrop = (event) => {
        event.preventDefault();
        tree.classList.remove("drag-over");
        if (dragged) this._reorderSource(dragged.dataset.sourceTree, tree.dataset.sourceTree);
        dragged = null;
      };
      tree.ondragend = () => {
        dragged = null;
        this.shadowRoot.querySelectorAll(".source-tree.drag-over").forEach((node) => node.classList.remove("drag-over"));
      };
    }
    this.shadowRoot.querySelectorAll("[data-source-move-handle]").forEach((handle) => {
      handle.onkeydown = (event) => {
        if (!event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
        const index = this._sourceOrder.indexOf(handle.dataset.sourceMoveHandle);
        const target = this._sourceOrder[index + (event.key === "ArrowUp" ? -1 : 1)];
        if (!target) return;
        event.preventDefault();
        this._reorderSource(handle.dataset.sourceMoveHandle, target);
      };
    });
  }

  _dropArt(section, index, playlistId = null) {
    const art = this._draggedArt;
    this._draggedArt = null;
    if (!art) return;
    if (section === "queue") this._artAction("queue", art.source, art.itemId, null, { queueIndex: index });
    else if (playlistId) this._artAction("add_playlist", art.source, art.itemId, playlistId);
  }

  async _moveQueueRowWithKeyboard(event, row) {
    if (!event.altKey || !["ArrowUp", "ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const index = Number(row.dataset.queueIndex);
    const itemId = row.dataset.queueId;
    const to = index + (event.key === "ArrowUp" ? -1 : 1);
    const hand = this._player.hand_queue.length;
    await this._reorderQueue("queue", index, to, index >= hand && to < hand);
    [...this.shadowRoot.querySelectorAll("[data-queue-id]")].find((node) => node.dataset.queueId === itemId)?.focus();
  }

  _bindQueueDnD() {
    let dragged = null;
    const clear = () => { dragged = null; this.shadowRoot.querySelectorAll(".drag-over").forEach((node) => node.classList.remove("drag-over")); };
    this.shadowRoot.querySelectorAll("[data-queue-section]").forEach((row) => {
      row.ondragstart = (event) => { dragged = row; event.dataTransfer.effectAllowed = "move"; };
      row.ondragover = (event) => { if (dragged && dragged !== row) { event.preventDefault(); row.classList.add("drag-over"); } };
      row.ondragleave = () => row.classList.remove("drag-over");
      row.ondrop = (event) => { if (dragged && dragged !== row) { event.preventDefault(); event.stopPropagation(); this._reorderQueue("queue", Number(dragged.dataset.queueIndex), Number(row.dataset.queueIndex), "queueAuto" in dragged.dataset && !("queueAuto" in row.dataset)); clear(); } };
      row.ondragend = clear;
    });
    const end = this.shadowRoot.querySelector("[data-queue-end]");
    end?.addEventListener("dragover", (event) => { if (dragged) event.preventDefault(); });
    end?.addEventListener("drop", (event) => { if (dragged) { event.preventDefault(); const hand = this._player.hand_queue.length; const auto = "queueAuto" in dragged.dataset; this._reorderQueue("queue", Number(dragged.dataset.queueIndex), auto ? hand : hand - 1, auto); clear(); } });
    const divider = this.shadowRoot.querySelector("[data-queue-keep]");
    divider?.addEventListener("dragover", (event) => { if (dragged && "queueAuto" in dragged.dataset) { event.preventDefault(); divider.classList.add("drag-over"); } });
    divider?.addEventListener("dragleave", () => divider.classList.remove("drag-over"));
    divider?.addEventListener("drop", (event) => { if (dragged && "queueAuto" in dragged.dataset) { event.preventDefault(); this._reorderQueue("queue", Number(dragged.dataset.queueIndex), this._player.hand_queue.length, true); clear(); } });
  }

  _bindReorder(selector, onDrop) {
    let dragged = null;
    this.shadowRoot.querySelectorAll(selector).forEach((row) => {
      row.ondragstart = (event) => { dragged = row; event.dataTransfer.effectAllowed = "move"; };
      row.ondragover = (event) => { if (dragged && dragged !== row) { event.preventDefault(); row.classList.add("drag-over"); } };
      row.ondragleave = () => row.classList.remove("drag-over");
      row.ondrop = (event) => { event.preventDefault(); row.classList.remove("drag-over"); if (dragged) onDrop(dragged, row); dragged = null; };
      row.ondragend = () => { dragged = null; this.shadowRoot.querySelectorAll(".drag-over").forEach((node) => node.classList.remove("drag-over")); };
    });
  }

  _bindOverlayEditor() {
    const root = this.shadowRoot;
    root.querySelectorAll("[data-select-overlay]").forEach((node) => node.onclick = () => { this._selectedOverlayId = node.dataset.selectOverlay; this._render(); });
    root.querySelectorAll("[data-toggle-overlay]").forEach((node) => node.onclick = (event) => { event.stopPropagation(); this._updateOverlay(node.dataset.toggleOverlay, (overlay) => { overlay.enabled = !overlay.enabled; }); });
    root.querySelectorAll("[data-layer-move]").forEach((node) => node.onclick = () => { const [direction, id] = node.dataset.layerMove.split(":"); const index = this._overlayDraft.findIndex((overlay) => overlay.id === id); const target = direction === "up" ? index - 1 : index + 1; if (target >= 0 && target < this._overlayDraft.length) { [this._overlayDraft[index], this._overlayDraft[target]] = [this._overlayDraft[target], this._overlayDraft[index]]; this._render(); } });
    root.querySelectorAll("[data-overlay-box]").forEach((node) => node.onpointerdown = (event) => { if (event.target.dataset.overlayResize) return; this._dragOverlay(event, node.dataset.overlayBox, false); });
    root.querySelectorAll("[data-overlay-resize]").forEach((node) => node.onpointerdown = (event) => { event.stopPropagation(); this._dragOverlay(event, node.dataset.overlayResize, true); });
    root.querySelectorAll("[data-preview]").forEach((node) => node.onclick = () => { this._selectedPreview = node.dataset.preview; this._render(); });
    root.querySelectorAll("[data-anchor]").forEach((node) => node.onclick = () => this._setAnchor(node.dataset.anchor));
    root.querySelectorAll("[data-overlay-size]").forEach((node) => node.onclick = () => this._setOverlaySize(node.dataset.overlaySize));
    root.querySelectorAll("[data-overlay-plate]").forEach((node) => node.onclick = () => this._updateSelected((overlay) => { overlay.plate = node.dataset.overlayPlate; }));
    root.querySelectorAll("[data-text-size]").forEach((node) => node.onclick = () => this._updateSelected((overlay) => { overlay.text_size = node.dataset.textSize; }));
    root.querySelectorAll("[data-visibility]").forEach((node) => node.onclick = () => this._updateSelected((overlay) => { overlay.visibility ||= {}; overlay.visibility.mode = node.dataset.visibility; }));
    root.querySelectorAll("[data-overlay-option]").forEach((node) => node.onchange = () => this._updateSelected((overlay) => { overlay.options ||= {}; overlay.options[node.dataset.overlayOption] = node.type === "checkbox" ? node.checked : node.type === "number" ? Number(node.value) : node.value; }, false));
    root.querySelectorAll("[data-overlay-option-list]").forEach((node) => node.onchange = () => this._updateSelected((overlay) => { overlay.options ||= {}; overlay.options[node.dataset.overlayOptionList] = node.value.split(",").map((value) => value.trim()).filter(Boolean); }, false));
    root.querySelectorAll("[data-overlay-thresholds]").forEach((node) => node.onchange = () => { try { const value = JSON.parse(node.value); this._updateSelected((overlay) => { overlay.options ||= {}; overlay.options.thresholds = value; }, false); } catch (_error) { this._notify("Thresholds must be valid JSON.", { error: true }); } });
    root.querySelectorAll("[data-caption-field]").forEach((node) => node.onchange = () => this._updateSelected((overlay) => { overlay.options ||= {}; const fields = new Set(overlay.options.fields || []); node.checked ? fields.add(node.dataset.captionField) : fields.delete(node.dataset.captionField); overlay.options.fields = [...fields]; }, false));
    root.querySelectorAll("[data-overlay-field]").forEach((node) => node.onchange = () => this._updateSelected((overlay) => { overlay[node.dataset.overlayField] = node.value; }));
    root.querySelectorAll("[data-visibility-field]").forEach((node) => node.onchange = () => this._updateSelected((overlay) => { overlay.visibility ||= {}; overlay.visibility[node.dataset.visibilityField] = node.value; }));
    root.querySelectorAll("[data-visibility-check]").forEach((node) => node.onchange = () => this._updateSelected((overlay) => { overlay.visibility ||= {}; overlay.visibility[node.dataset.visibilityCheck] = node.checked; }, false));
    root.querySelectorAll("[data-weekday]").forEach((node) => node.onclick = () => this._updateSelected((overlay) => { overlay.visibility ||= {}; const days = new Set(overlay.visibility.days || []); days.has(node.dataset.weekday) ? days.delete(node.dataset.weekday) : days.add(node.dataset.weekday); overlay.visibility.days = [...days]; }));
    root.querySelector("[data-remove-overlay]")?.addEventListener("click", () => { this._overlayDraft = this._overlayDraft.filter((overlay) => overlay.id !== this._selectedOverlayId); this._selectedOverlayId = this._overlayDraft[0]?.id || null; this._render(); });
    root.querySelector("[data-add-overlay]")?.addEventListener("click", () => { this._selectedOverlayId = null; this._render(); });
    root.querySelectorAll("[data-preset]").forEach((node) => node.onclick = () => this._applyPreset(node.dataset.preset));
    root.querySelector("[data-start-empty]")?.addEventListener("click", () => { this._overlayDraft = []; this._selectedOverlayId = null; this._render(); });
    root.querySelector("[data-save-overlays]")?.addEventListener("click", () => this._saveOverlays());
    root.querySelector("[data-discard-overlays]")?.addEventListener("click", () => this._discardOverlays());
    root.querySelector("[data-copy-overlays]")?.addEventListener("click", () => this._copyOverlays());
    this._bindReorder("[data-layer-index]", (source, target) => { const from = Number(source.dataset.layerIndex), to = Number(target.dataset.layerIndex); const [overlay] = this._overlayDraft.splice(from, 1); this._overlayDraft.splice(to, 0, overlay); this._render(); });
  }

  async _selectFrame(id) {
    if (id === this._selectedFrameId) return;
    this._selectedFrameId = id;
    localStorage.setItem("fraimic-frame", id);
    this._queueOpen = false;
    await Promise.all([this._loadPlayer(false), this._loadSources(), this._loadPlaylists()]);
    await this._loadRoute();
  }

  _setSource(source, browseId = "", title = "") {
    this._selectedSource = source;
    this._selectedBrowseId = source === "all" ? "" : browseId;
    this._galleryTitle = source === "all" ? "" : title;
    this._menu = null;
    if (this._route !== "browse") this._navigate("/");
    else this._loadGallery();
  }

  _search(value) {
    this._query = value;
    clearTimeout(this._searchTimer);
    this._searchTimer = setTimeout(() => this._loadGallery(), SEARCH_DELAY);
  }

  _clearFilters() {
    this._selectedSource = "all"; this._selectedBrowseId = ""; this._galleryTitle = ""; this._colours.clear(); this._artist = ""; this._era = ""; this._fits = false; this._rendersWell = false; this._menu = null; this._loadGallery();
  }

  _setFacet(kind, value) {
    if (kind === "colour") this._colours.has(value) ? this._colours.delete(value) : this._colours.add(value);
    else this[`_${kind}`] = this[`_${kind}`] === value ? "" : value;
    this._render();
  }

  async _artAction(action, source, itemId, playlistId = null, options = {}, targetEntryId = null) {
    try {
      const entryId = targetEntryId || this._selectedFrameId;
      const fit = options.fit || "cover";
      const crop = fit === "cover" ? options.crop : null;
      const data = await this._api("gallery/action", this._json({ action, entry_id: entryId, source, item_id: itemId, playlist_id: playlistId, fit, mode: options.mode || "auto", tone: options.tone || "balanced", crop, queue_index: options.queueIndex, playlist_before_id: options.beforeSlideId }));
      const item = this._findItem(source, itemId);
      if (item && data.item) Object.assign(item, data.item);
      const targetFrame = this._frames.find((frame) => frame.id === entryId) || this._frame;
      if (!options.quiet) {
        if (action === "show_now") { localStorage.setItem(`fraimic-shown-${entryId}`, "1"); this._notify(`Sending to ${targetFrame.name}. The panel takes about 30 seconds.`); }
        if (action === "queue") this._notify(`Added to the queue, ${(this._player?.queue_count || 0) + 1} upcoming.`, { action: "Open queue", callback: () => { this._queueOpen = true; } });
        if (action === "add_playlist") this._notify(`Added to ${this._playlists.find((playlist) => playlist.id === playlistId)?.name}.`, { action: "Open", callback: () => this._navigate(`/playlists/${encodeURIComponent(playlistId)}`) });
        if (action === "save") this._notify("Saved to your library.");
        if (action === "favorite") this._notify("Added to favorites.");
        if (action === "unfavorite") this._notify("Removed from favorites.");
        await Promise.all([this._loadPlayer(false), this._loadPlaylists()]);
        this._render();
      }
      return data;
    } catch (error) {
      if (options.quiet) throw error;
      this._notify(this._friendlyError(error), { error: true });
    }
  }

  _findItem(source, itemId) { return this._allGalleryItems.find((item) => item.source === source && item.id === itemId); }

  _quickPlaylist(source, itemId) {
    const target = this._addingToPlaylist || (this._playlists.length === 1 ? this._playlists[0].id : null);
    if (target) return this._artAction("add_playlist", source, itemId, target);
    this._choosePlaylist(source, itemId);
  }

  _choosePlaylist(source, itemId, options = {}) {
    this._openModal("Add to playlist", `<div class="queue-list">${this._playlists.map((playlist) => `<button class="queue-row" data-modal-playlist="${h(playlist.id)}"><span>${h(playlist.name)}</span><span class="spacer"></span><span class="counter">${playlist.slide_count}</span></button>`).join("")}</div>`);
    this.shadowRoot.querySelectorAll("[data-modal-playlist]").forEach((node) => node.onclick = () => { this._closeModal(); this._artAction("add_playlist", source, itemId, node.dataset.modalPlaylist, options); });
  }

  _showNow(source, itemId, options = {}) {
    if (this._frames.length <= 1) { this._closeModal(); return this._artAction("show_now", source, itemId, null, options); }
    const item = this._detail || this._findItem(source, itemId) || {};
    const frames = [...this._frames].sort((a, b) => this._fitDifference(item, a) - this._fitDifference(item, b));
    this._openModal("Show now", `<div class="queue-list">${frames.map((frame, index) => `<button class="queue-row" data-show-frame="${h(frame.id)}"><b>${h(frame.name)}</b><span class="spacer"></span><span class="counter">${index === 0 ? `${this._frameShape(frame)}, suits this` : `${this._frameShape(frame)}, will crop`}</span></button>`).join("")}${frames.length === 2 ? `<button class="queue-row" data-show-both>Both frames</button>` : ""}</div>`);
    // Other frames use their own saved crop/rotation or the renderer's default fit.
    this.shadowRoot.querySelectorAll("[data-show-frame]").forEach((node) => node.onclick = () => {
      const frame = this._frames.find((candidate) => candidate.id === node.dataset.showFrame);
      const targetOptions = { ...options, crop: frame?.id === this._selectedFrameId ? options.crop : null };
      this._closeModal(); this._artAction("show_now", source, itemId, null, targetOptions, frame.id);
    });
    this.shadowRoot.querySelector("[data-show-both]")?.addEventListener("click", async () => {
      this._closeModal();
      for (const frame of frames) {
        const targetOptions = { ...options, crop: frame.id === this._selectedFrameId ? options.crop : null };
        await this._artAction("show_now", source, itemId, null, targetOptions, frame.id);
      }
    });
  }

  async _openDetail(source, itemId, trigger) {
    const generation = ++this._detailGeneration;
    const item = this._findItem(source, itemId);
    this._modalTrigger = trigger;
    this._openModal(item?.title || "Picture", this._loadingTemplate());
    try {
      const params = new URLSearchParams({ entry_id: this._selectedFrameId, source, item_id: itemId });
      const detail = await this._api(`gallery/detail?${params}`);
      if (generation !== this._detailGeneration || !this._modal) return;
      this._detail = { ...detail, source, itemId };
      const key = this._cropKey(source, itemId, this._selectedFrameId);
      const crop = this._cropDrafts.get(key) || detail.saved_crop ||
        (detail.dimensions_known === false ? null : this._defaultCrop(detail, this._frame));
      this._detailOptions = { fit: "cover", mode: "auto", tone: "balanced", crop };
      this._previewEnabled = false;
      this._previewScale = "fit";
      this._renderDetailModal();
    } catch (error) { this._closeModal(); this._notify(this._friendlyError(error), { error: true }); }
  }

  _renderDetailModal() {
    const detail = this._detail;
    if (!detail) return;
    const options = this._detailOptions;
    const crop = this._rotateCrop(this._editorCrop, detail.saved_rotation);
    const editable = options.fit === "cover" && detail.dimensions_known !== false;
    const cropWindow = `<div class="crop-window${editable ? "" : " fixed"}" data-crop-window data-label="Visible on ${h(this._frame.name)}" style="${this._cropStyle(options.fit === "cover" ? crop : [0, 0, 1, 1])}"><canvas role="img" aria-label="Selected crop with tone and dithering applied" hidden></canvas><span class="crop-preview-status" data-crop-preview-status hidden></span>${editable ? '<span class="crop-resize" data-crop-resize></span>' : ""}</div>`;
    const relatedFrame = this._frames.filter((frame) => frame.id !== this._selectedFrameId).sort((a, b) => this._fitDifference(detail, a) - this._fitDifference(detail, b))[0];
    const sourceHref = this._safeHref(detail.source_page_url);
    const artAspect = options.fit === "cover" ? this._detailSourceRatio : this._frameAspect;
    const fitNotes = { cover: "Fills the whole frame", contain: "Shows the complete artwork", stretch: "Fills without cropping" };
    const toneNotes = { vivid: "More colour and contrast", balanced: "Natural colour and contrast", soft: "Gentler, paper-like result" };
    const modeNotes = { auto: "Chooses the best method for the artwork", official: "Matches Fraimic's converter", none: "Uses the nearest panel colours", bayer: "Ordered pattern, good for graphics", floyd_steinberg: "Detailed diffusion for photographs", atkinson: "Lighter diffusion with stronger highlights" };
    const artistLink = detail.artist ? `<button class="detail-text-link" data-related-query="${h(detail.artist)}">${h(detail.artist)}</button>` : "Unknown";
    const sourceLink = `<button class="detail-text-link" data-related-source="${h(detail.source)}">${h(detail.source_name || detail.source)}</button>`;
    const body = `<div class="detail-grid">
      <div class="detail-workspace">
        <div class="detail-section-head"><h3>${h(this._frame.name)}</h3><span class="spacer"></span><span class="counter">${h(this._frame.width)} × ${h(this._frame.height)}${this._panelPpi ? ` · ${this._panelPpi} PPI` : ""}</span></div>
        <div class="artwork-viewport${this._previewEnabled && this._previewScale !== "fit" ? " zoomed" : ""}" data-artwork-viewport><div class="crop-stage" style="--art-aspect:${artAspect};--art-rotation:${detail.saved_rotation || 0}deg"><img ${this._imageAttrs(detail.image_url, `${detail.title}${detail.artist ? `, ${detail.artist}` : ""}`)} style="object-fit:${options.fit === "contain" ? "contain" : "fill"}">${cropWindow}</div></div>
        ${editable ? `<div class="crop-tools"><button class="btn small" data-crop-command="reset"><ha-icon icon="mdi:restore"></ha-icon> Reset</button><button class="btn small" data-crop-command="centre"><ha-icon icon="mdi:image-filter-center-focus"></ha-icon> Centre</button><button class="btn small" data-crop-command="in"><ha-icon icon="mdi:magnify-plus-outline"></ha-icon> Zoom in</button><button class="btn small" data-crop-command="out"><ha-icon icon="mdi:magnify-minus-outline"></ha-icon> Zoom out</button></div><p class="crop-hint"><ha-icon icon="mdi:cursor-move"></ha-icon> Drag the crop to choose what stays inside the frame.</p>` : `<p class="crop-hint">${h(fitNotes[options.fit])}.</p>`}
        ${detail.dimensions_known === false ? '<div class="preview-status" data-artwork-error data-error="true" role="status" hidden>Could not load the picture for cropping. <button class="btn small" data-artwork-retry>Retry image</button></div>' : ""}
        ${this._detailPreviewTemplate()}
      </div>
      <aside class="detail-inspector" aria-label="Display settings">
        <div class="detail-section-head"><h3>Display settings</h3><span class="spacer"></span><span class="counter">Spectra 6</span></div>
        <div class="detail-setting"><div class="detail-setting-copy"><h3>Fit</h3><p>${h(fitNotes[options.fit])}</p></div><select class="detail-select" data-detail-fit aria-label="Artwork fit"><option value="cover" ${options.fit === "cover" ? "selected" : ""}>Cover</option><option value="contain" ${options.fit === "contain" ? "selected" : ""}>Contain</option><option value="stretch" ${options.fit === "stretch" ? "selected" : ""}>Stretch</option></select></div>
        <div class="detail-setting"><div class="detail-setting-copy"><h3>Tone</h3><p>${options.mode === "official" ? "Fraimic official uses its own fixed tone" : h(toneNotes[options.tone])}</p></div><select class="detail-select" data-detail-tone aria-label="Artwork tone" ${options.mode === "official" ? "disabled" : ""}><option value="vivid" ${options.tone === "vivid" ? "selected" : ""}>Vivid</option><option value="balanced" ${options.tone === "balanced" ? "selected" : ""}>Balanced</option><option value="soft" ${options.tone === "soft" ? "selected" : ""}>Soft</option></select></div>
        <div class="detail-setting"><div class="detail-setting-copy"><h3>Dithering</h3><p>${h(modeNotes[options.mode])}</p></div><select class="detail-select" data-detail-mode aria-label="Artwork dithering"><option value="auto" ${options.mode === "auto" ? "selected" : ""}>Automatic</option><option value="official" ${options.mode === "official" ? "selected" : ""}>Fraimic official</option><option value="none" ${options.mode === "none" ? "selected" : ""}>None</option><option value="bayer" ${options.mode === "bayer" ? "selected" : ""}>Bayer</option><option value="floyd_steinberg" ${options.mode === "floyd_steinberg" ? "selected" : ""}>Floyd-Steinberg</option><option value="atkinson" ${options.mode === "atkinson" ? "selected" : ""}>Atkinson</option></select></div>
        <div class="preview-tools"><label class="preview-toggle"><input type="checkbox" data-toggle-preview ${this._previewEnabled ? "checked" : ""}>Preview inside the crop (beta)</label></div>
        <div class="preview-status" data-preview-status role="status" aria-live="polite" hidden></div><button class="btn small" data-preview-retry hidden>Retry preview</button>
        <section class="artwork-details"><h3>Artwork details</h3><dl class="detail-meta-list">
          <div class="detail-meta-row"><dt>Artist</dt><dd>${artistLink}</dd></div>
          <div class="detail-meta-row"><dt>Source</dt><dd>${sourceLink}</dd></div>
          <div class="detail-meta-row"><dt>Original</dt><dd>${detail.dimensions_known ? `${h(detail.width)} × ${h(detail.height)}` : "Dimensions unavailable"}</dd></div>
          ${detail.year ? `<div class="detail-meta-row"><dt>Year</dt><dd>${h(detail.year)}</dd></div>` : ""}
          ${detail.style ? `<div class="detail-meta-row"><dt>Style</dt><dd>${h(detail.style)}</dd></div>` : ""}
          ${detail.made_with ? `<div class="detail-meta-row"><dt>Made with</dt><dd>${h(String(detail.made_with).split("/").pop())}${detail.cost != null ? `, ${h(usd(detail.cost))}` : ""}</dd></div>` : ""}
          ${detail.license ? `<div class="detail-meta-row"><dt>License</dt><dd>${h(detail.license)}</dd></div>` : ""}
        </dl>${detail.description ? `<p class="detail-description">${h(detail.description)}</p>` : ""}
        <div class="detail-links">${relatedFrame && this._fitDifference(detail, relatedFrame) < this._fitDifference(detail, this._frame) ? `<button class="btn quiet small" data-related-frame="${h(relatedFrame.id)}">Better on ${h(relatedFrame.name)}</button>` : ""}${sourceHref ? `<a class="btn quiet small" href="${h(sourceHref)}" target="_blank" rel="noopener"><ha-icon icon="mdi:open-in-new"></ha-icon> Open original artwork</a>` : ""}${detail.source === "saved" ? `<button class="btn quiet small danger" data-detail-action="delete">Remove from library</button>` : ""}</div></section>
      </aside>
    </div>`;
    const actions = `<span class="detail-ready">Ready for ${h(this._frame.name)} · ${h(options.fit[0].toUpperCase() + options.fit.slice(1))} · ${h(options.tone[0].toUpperCase() + options.tone.slice(1))}</span><span class="spacer"></span><button class="btn primary" data-detail-action="show_now"><ha-icon icon="mdi:send"></ha-icon> Show now</button><button class="btn" data-detail-action="play_next">Play next</button><button class="btn" data-detail-action="queue">Add to queue</button><button class="btn" data-detail-action="playlist"><ha-icon icon="mdi:playlist-plus"></ha-icon> Add to playlist</button>`;
    const subtitle = `${artistLink}<span>·</span>${sourceLink}`;
    const headerActions = this._heartTemplate("icon-btn favorite-btn", detail.favorite, "data-detail-favorite");
    this._openModal(detail.title, body, actions, { className: "detail-dialog", subtitle, headerActions });
  }

  _bindDetailModal() {
    const detail = this._detail;
    const options = this._detailOptions;
    if (!detail || !options || !this._modal?.className?.includes("detail-dialog")) return;
    this.shadowRoot.querySelectorAll("[data-detail-action]").forEach((node) => node.onclick = () => {
      const action = node.dataset.detailAction;
      if (action === "playlist") this._choosePlaylist(detail.source, detail.itemId, options);
      else if (action === "show_now") this._showNow(detail.source, detail.itemId, options);
      else if (action === "delete") this._deleteSavedPicture(detail);
      else { this._closeModal(); this._artAction(action, detail.source, detail.itemId, null, options); }
    });
    this.shadowRoot.querySelector("[data-detail-favorite]")?.addEventListener("click", () => this._toggleFavorite(detail.source, detail.itemId, Boolean(detail.favorite), options));
    this.shadowRoot.querySelector("[data-detail-fit]")?.addEventListener("change", (event) => { options.fit = event.target.value; this._renderDetailModal(); });
    this.shadowRoot.querySelector("[data-detail-tone]")?.addEventListener("change", (event) => { options.tone = event.target.value; this._renderDetailModal(); });
    this.shadowRoot.querySelector("[data-detail-mode]")?.addEventListener("change", (event) => { options.mode = event.target.value; this._renderDetailModal(); });
    this.shadowRoot.querySelector("[data-toggle-preview]")?.addEventListener("change", (event) => {
      this._previewEnabled = event.target.checked;
      if (!this._previewEnabled) {
        this._previewScale = "fit";
      }
      this._renderDetailModal();
    });
    this.shadowRoot.querySelector("[data-preview-scale]")?.addEventListener("change", (event) => { this._previewScale = event.target.value; this._renderDetailModal(); });
    this.shadowRoot.querySelector("[data-preview-ruler]")?.addEventListener("input", (event) => {
      this._previewRuler = Number(event.target.value);
      this.shadowRoot.querySelector(".preview-ruler").style.width = `${this._previewRuler}px`;
      this._sizeArtworkPreview();
    });
    this.shadowRoot.querySelector("[data-preview-retry]")?.addEventListener("click", () => {
      this._detailPreview?.errors.delete(this._detailPreview.wanted);
      this._queueDetailPreview();
    });
    this._previewObserver?.disconnect();
    const viewport = this.shadowRoot.querySelector("[data-artwork-viewport]");
    if (viewport) {
      if (detail.dimensions_known === false) {
        // The catalog's 4:3 placeholder is only for layout. Keep edits and saved crops.
        const image = viewport.querySelector(".crop-stage img");
        const error = this.shadowRoot.querySelector("[data-artwork-error]");
        const failed = () => {
          if (this._detail === detail && image.isConnected && error) error.hidden = false;
        };
        this.shadowRoot.querySelector("[data-artwork-retry]")?.addEventListener("click", () => {
          this._signedPaths.delete(detail.image_url);
          this._renderDetailModal();
        });
        const measure = () => {
          if (this._detail !== detail || !image.isConnected || this._cropDragging) return;
          if (!image.naturalWidth || !image.naturalHeight) return failed();
          Object.assign(detail, { width: image.naturalWidth, height: image.naturalHeight, dimensions_known: true });
          options.crop ||= this._defaultCrop(detail, this._frame);
          this._renderDetailModal();
        };
        image.addEventListener("error", failed, { once: true });
        // An unsigned image with no src also reports complete.
        if (image.complete && (image.naturalWidth || image.currentSrc || image.src)) queueMicrotask(measure);
        else image.addEventListener("load", measure, { once: true });
      }
      this._previewObserver = new ResizeObserver(() => {
        if (this._cropDragging) return;
        this._sizeArtworkPreview();
        this._paintDetailPreview();
      });
      this._previewObserver.observe(viewport);
      this._previewObserver.observe(viewport.querySelector("[data-crop-window]"));
      this._sizeArtworkPreview();
      this._queueDetailPreview();
    }
    this.shadowRoot.querySelectorAll("[data-crop-command]").forEach((node) => node.onclick = () => this._adjustCrop(node.dataset.cropCommand));
    this.shadowRoot.querySelector("[data-crop-window]")?.addEventListener("pointerdown", (event) => { if (options.fit === "cover" && !event.target.hasAttribute("data-crop-resize")) this._dragCrop(event, false); });
    this.shadowRoot.querySelector("[data-crop-resize]")?.addEventListener("pointerdown", (event) => { event.stopPropagation(); this._dragCrop(event, true); });
    this.shadowRoot.querySelectorAll("[data-related-query]").forEach((node) => node.onclick = () => { this._query = node.dataset.relatedQuery; this._closeModal(); this._loadGallery(); });
    this.shadowRoot.querySelectorAll("[data-related-source]").forEach((node) => node.onclick = () => { this._closeModal(); this._setSource(node.dataset.relatedSource); });
    this.shadowRoot.querySelectorAll("[data-related-frame]").forEach((node) => node.onclick = async () => { this._closeModal(); await this._selectFrame(node.dataset.relatedFrame); this._openDetail(detail.source, detail.itemId, null); });
  }

  get _panelPpi() {
    // Published panel density: https://fraimic.com/ (Product specifications).
    const sides = [this._frame?.width, this._frame?.height].sort((a, b) => a - b).join("x");
    return { "1200x1600": 150, "1440x2560": 94 }[sides] || null;
  }

  _detailPreviewTemplate() {
    const ppi = this._panelPpi;
    const scale = this._previewScale;
    if (!this._previewEnabled) return "";
    return `<div class="preview-tools"><label for="preview-scale">Zoom</label><select id="preview-scale" class="detail-select" data-preview-scale>
      <option value="fit" ${scale === "fit" ? "selected" : ""}>Fit artwork</option>
      <option value="pixels" ${scale === "pixels" ? "selected" : ""}>1:1 pixels</option>
      ${ppi ? `<option value="physical" ${scale === "physical" ? "selected" : ""}>Physical size</option>` : ""}
      </select><span class="counter">${scale === "pixels" ? "One panel pixel per screen pixel" : scale === "physical" ? "Calibrate below, then scroll to inspect" : "Only the frame area is processed"}</span></div>
      ${ppi ? `<p class="preview-note">${ppi} PPI · ${(25.4 / ppi).toFixed(3)} mm per panel pixel. Six panel colours; room lighting and your screen affect the colour match.</p>` : `<p class="preview-note">Six panel colours; room lighting and your screen affect the colour match.</p>`}
      ${scale === "physical" ? `<div class="preview-calibration"><label for="preview-ruler">Match this line to 5 cm on a real ruler.</label><div class="preview-ruler-wrap"><div class="preview-ruler" style="width:${this._previewRuler}px"></div></div><input id="preview-ruler" data-preview-ruler type="range" min="80" max="500" step="1" value="${this._previewRuler}"><p class="preview-note">Adjust again if you move to another screen or change browser zoom. View from the same distance you would view the frame.</p></div>` : ""}`;
  }

  _disposeDetailPreview() {
    this._cropDragging = false;
    const state = this._detailPreview;
    this._detailPreview = null;
    this._previewObserver?.disconnect();
    if (!state) return;
    clearTimeout(state.timer);
    state.controller?.abort();
    state.bitmap?.image.close();
  }

  _queueDetailPreview() {
    if (!this._detail || this._cropDragging || !this._modal?.className?.includes("detail-dialog")) return;
    const options = this._detailOptions;
    const params = new URLSearchParams({ entry_id: this._selectedFrameId, source: this._detail.source, item_id: this._detail.itemId, fit: options.fit, tone: options.tone, resolution: "native" });
    if (options.fit === "cover" && options.crop) params.set("crop", JSON.stringify(options.crop));
    const context = params.toString();
    const keyFor = (mode) => `${API}/gallery/preview?${context}&mode=${mode}`;
    const fresh = !this._detailPreview;
    const state = this._detailPreview ||= { cache: new Map(), bytes: 0, errors: new Map(), warmed: new Set(), pending: null, bitmap: null };
    if (state.context !== context) {
      state.context = context;
      state.warmKeys = this._detail.warm_previews === false ? [] : Object.keys(DITHER_LABELS).map(keyFor);
      state.warmed.clear();
      state.errors.clear();
    }
    state.wanted = keyFor(options.mode);
    this._showDetailPreview(state);
    this._paintDetailPreview();
    if (state.pending) return;
    // One render at a time. The selected mode jumps ahead of speculative work,
    // and a crop/tone/fit change replaces the remaining background queue.
    const missing = (key) => !state.cache.has(key) && !state.errors.has(key);
    const key = missing(state.wanted) ? state.wanted : state.warmKeys.find((candidate) => missing(candidate) && !state.warmed.has(candidate));
    if (state.scheduled === key) return;
    clearTimeout(state.timer);
    state.scheduled = key;
    if (!key) return;
    state.timer = setTimeout(async () => {
      state.scheduled = null;
      if (this._cropDragging) return;
      state.pending = key;
      state.controller = new AbortController();
      try {
        const response = await this._hass.fetchWithAuth(key, { signal: state.controller.signal });
        if (!response.ok) throw new Error(await response.text() || "Preview could not be rendered");
        const blob = await response.blob();
        if (state !== this._detailPreview) return;
        if (blob.size > PREVIEW_CACHE_BYTES) throw new Error("Preview is too large to cache");
        // Cache compressed PNGs; only the visible selection gets a decoded bitmap.
        state.bytes -= state.cache.get(key)?.size || 0;
        state.cache.delete(key);
        state.cache.set(key, blob);
        state.bytes += blob.size;
        while (state.bytes > PREVIEW_CACHE_BYTES || state.cache.size > 18) {
          const oldest = [...state.cache.keys()].find((candidate) => candidate !== state.wanted);
          state.bytes -= state.cache.get(oldest).size;
          state.cache.delete(oldest);
        }
        state.errors.delete(key);
      } catch (error) {
        if (state !== this._detailPreview) return;
        state.errors.set(key, this._friendlyError(error));
      } finally {
        state.pending = null;
        if (state === this._detailPreview) {
          state.warmed.add(key);
          this._queueDetailPreview();
        }
      }
    }, fresh ? 0 : key === state.wanted ? SEARCH_DELAY : 50);
  }

  async _showDetailPreview(state) {
    const key = state.wanted;
    const blob = state.cache.get(key);
    if (!this._previewEnabled || !blob || state.errors.has(key) || state.bitmap?.key === key || state.decoding) return;
    state.decoding = key;
    try {
      const image = await createImageBitmap(blob);
      if (state !== this._detailPreview || state.wanted !== key || !this._previewEnabled) { image.close(); return; }
      state.bitmap?.image.close();
      state.bitmap = { key, image };
    } catch (error) {
      if (state !== this._detailPreview) return;
      state.errors.set(key, this._friendlyError(error));
      state.bytes -= state.cache.get(key)?.size || 0;
      state.cache.delete(key);
    } finally {
      if (state.decoding === key) state.decoding = null;
      if (state === this._detailPreview) {
        this._showDetailPreview(state);
        this._paintDetailPreview();
      }
    }
  }

  _sizeArtworkPreview() {
    const viewport = this.shadowRoot.querySelector("[data-artwork-viewport]");
    if (!viewport || !this._detail) return;
    const stage = viewport.querySelector(".crop-stage");
    if (!this._previewEnabled || this._previewScale === "fit") {
      stage.style.width = "100%";
    } else {
      const frameWidth = [90, 270].includes(this._frame.rotation) ? this._frame.height : this._frame.width;
      const crop = this._rotateCrop(this._editorCrop, this._detail.saved_rotation);
      const fraction = this._detailOptions.fit === "cover" ? crop[2] - crop[0] : 1;
      const scale = this._previewScale === "pixels" ? 1 / (window.devicePixelRatio || 1) : (this._previewRuler * 25.4 / 50) / this._panelPpi;
      const width = frameWidth * scale / fraction;
      stage.style.width = `${width}px`;
      // Scale the whole artwork together, keeping the crop's original context.
      const center = this._detailOptions.fit === "cover" ? [(crop[0] + crop[2]) / 2, (crop[1] + crop[3]) / 2] : [.5, .5];
      viewport.scrollLeft = stage.clientWidth * center[0] - viewport.clientWidth / 2;
      viewport.scrollTop = stage.clientHeight * center[1] - viewport.clientHeight / 2;
    }
    const image = stage.querySelector("img");
    const sideways = [90, 270].includes(this._detail.saved_rotation);
    image.style.width = `${sideways ? stage.clientHeight : stage.clientWidth}px`;
    image.style.height = `${sideways ? stage.clientWidth : stage.clientHeight}px`;
  }

  _paintDetailPreview() {
    const state = this._detailPreview;
    const canvas = this.shadowRoot.querySelector(".crop-window canvas");
    if (!canvas) return;
    const bitmap = this._previewEnabled && !this._cropDragging && state?.bitmap?.key === state?.wanted ? state?.bitmap?.image : null;
    canvas.hidden = !bitmap;
    const status = this.shadowRoot.querySelector("[data-preview-status]");
    const retry = this.shadowRoot.querySelector("[data-preview-retry]");
    const badge = this.shadowRoot.querySelector("[data-crop-preview-status]");
    if (!status || !state) return;
    const error = state.errors.get(state.wanted);
    const busy = !bitmap && !error;
    const mode = DITHER_LABELS[this._detailOptions.mode];
    const tone = this._detailOptions.mode === "official" ? "fixed tone" : this._detailOptions.tone;
    const waiting = state.pending && state.pending !== state.wanted && !state.cache.has(state.wanted);
    const message = this._cropDragging ? "Release to update the preview." : error ? error : bitmap ? `${mode} · ${tone} preview ready` : `${waiting ? "Preparing" : "Rendering"} ${mode} · ${tone}…`;
    status.hidden = !this._previewEnabled;
    status.dataset.busy = String(busy);
    status.dataset.error = String(Boolean(error));
    status.textContent = message + (busy && !this._cropDragging ? waiting ? " Finishing the current render first." : " Original artwork remains visible until ready." : "");
    retry.hidden = !this._previewEnabled || !error;
    badge.hidden = !this._previewEnabled || Boolean(bitmap);
    badge.textContent = error ? "Preview failed. Retry below Dithering." : message;
    if (!bitmap) return;
    // CSS minification can skip whole rows of dither dots. Resample from the
    // native bitmap at device resolution and retain every dot for 1:1 zoom.
    const pixels = this._previewScale === "pixels";
    canvas.style.imageRendering = pixels ? "pixelated" : "auto";
    const bounds = canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const width = pixels ? bitmap.width : Math.min(bitmap.width, Math.round(bounds.width * dpr));
    const height = pixels ? bitmap.height : Math.min(bitmap.height, Math.round(bounds.height * dpr));
    if (!width || !height) return;
    if (canvas.dataset.previewKey === state.wanted && canvas.width === width && canvas.height === height) return;
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(bitmap, 0, 0, width, height);
    canvas.dataset.previewKey = state.wanted;
  }

  get _viewingFavorites() { return this._selectedSource === "saved" && this._selectedBrowseId === "favorites"; }

  _heartTemplate(className, favorite, attrs) {
    const on = Boolean(favorite);
    return `<button class="${className}" ${attrs} aria-pressed="${on}" aria-label="${on ? "Remove from favorites" : "Add to favorites"}"><ha-icon icon="mdi:heart${on ? "" : "-outline"}"></ha-icon></button>`;
  }

  /** Flip a favorite optimistically wherever the picture shows: tile, detail dialog, player bar. */
  async _toggleFavorite(source, itemId, wasFavorite, options = {}) {
    const key = `${source}:${itemId}`;
    if (this._favoritePending.has(key)) return;
    const item = this._findItem(source, itemId);
    // The cloud-submitted preview and the confirmed picture can be the same art.
    const onWall = [this._player?.preview, this._player?.current].filter((pic) => pic?.source === source && pic?.item_id === itemId);
    const detail = this._detail?.source === source && this._detail?.itemId === itemId ? this._detail : null;
    const setLocal = (value) => { if (item) item.favorite = value; for (const pic of onWall) pic.favorite = value; if (detail) detail.favorite = value; };
    const refresh = () => { this._renderPreservingFocus(); if (this._detail) this._renderDetailModal(); };
    this._favoritePending.add(key);
    setLocal(!wasFavorite);
    refresh();
    let saved = false;
    try {
      await this._artAction(wasFavorite ? "unfavorite" : "favorite", source, itemId, null, { ...options, quiet: true });
      saved = true;
    } catch (error) {
      setLocal(wasFavorite);
      this._notify(this._friendlyError(error), { error: true });
    }
    if (saved) {
      // The server has committed the change; a failed refresh must not roll the heart back.
      this._galleryLoadedAt = 0;
      this._notify(wasFavorite ? "Removed from favorites." : "Added to favorites.");
      await Promise.allSettled([this._loadSources(), this._loadPlayer(false), this._viewingFavorites ? this._loadGallery(true) : null]);
    }
    this._favoritePending.delete(key);
    refresh();
  }

  async _deleteSavedPicture(detail) {
    if (!confirm(`Remove ${detail.title} from your library?`)) return;
    try {
      await this._api(`library/image/${encodeURIComponent(detail.itemId)}`, { method: "DELETE" });
      this._closeModal();
      this._galleryLoadedAt = 0;
      await Promise.all([this._loadGallery(), this._loadPlaylists(), this._loadPlayer(false)]);
      this._notify("Removed from your library.");
    } catch (error) {
      this._notify(this._friendlyError(error), { error: true });
    }
  }

  _cropKey(source, itemId, frameId) { return `${frameId}:${source}:${itemId}`; }

  _frameRatio(frame) {
    if (!frame?.width || !frame?.height) return 4 / 3;
    return [90, 270].includes(frame.rotation) ? frame.height / frame.width : frame.width / frame.height;
  }

  _frameShape(frame) { const ratio = this._frameRatio(frame); return ratio > 1.08 ? "landscape" : ratio < .92 ? "portrait" : "square"; }

  _fitDifference(item, frame) { return Math.abs(((item.width || 4) / (item.height || 3)) / this._frameRatio(frame) - 1); }

  _defaultCrop(detail, frame) {
    const sourceRatio = (detail.width || 4) / (detail.height || 3);
    const frameRatio = this._frameRatio(frame);
    const normalizedRatio = ([90, 270].includes(detail.saved_rotation) ? 1 / frameRatio : frameRatio) / sourceRatio;
    if (normalizedRatio <= 1) return [(1 - normalizedRatio) / 2, 0, (1 + normalizedRatio) / 2, 1];
    const height = 1 / normalizedRatio;
    return [0, (1 - height) / 2, 1, (1 + height) / 2];
  }

  _cropStyle(crop) { return `left:${crop[0] * 100}%;top:${crop[1] * 100}%;width:${(crop[2] - crop[0]) * 100}%;height:${(crop[3] - crop[1]) * 100}%`; }

  get _editorCrop() {
    // Keep provisional geometry out of actions and previews while the image loads.
    return this._detailOptions.crop || this._defaultCrop(this._detail, this._frame);
  }

  get _detailSourceRatio() {
    const ratio = (this._detail.width || 4) / (this._detail.height || 3);
    return [90, 270].includes(this._detail.saved_rotation) ? 1 / ratio : ratio;
  }

  _rotateCrop([x0, y0, x1, y1], rotation = 0) {
    // Stored crops use original coordinates; the editor shows the saved rotation.
    switch ((rotation + 360) % 360) {
      case 90: return [1 - y1, x0, 1 - y0, x1];
      case 180: return [1 - x1, 1 - y1, 1 - x0, 1 - y0];
      case 270: return [y0, 1 - x1, y1, 1 - x0];
      default: return [x0, y0, x1, y1];
    }
  }

  _setDetailCrop(crop, render = true) {
    if (!crop.every(Number.isFinite)) return;
    this._detailOptions.crop = crop.map((value) => Math.max(0, Math.min(1, value)));
    this._cropDrafts.set(this._cropKey(this._detail.source, this._detail.itemId, this._selectedFrameId), this._detailOptions.crop);
    if (render) this._renderDetailModal();
  }

  _adjustCrop(command) {
    if (this._detail.dimensions_known === false) return;
    if (command === "reset") return this._setDetailCrop(this._defaultCrop(this._detail, this._frame));
    const [x0,y0,x1,y1] = this._editorCrop;
    if (command === "centre") return this._setDetailCrop([(1 - (x1 - x0)) / 2, (1 - (y1 - y0)) / 2, (1 + (x1 - x0)) / 2, (1 + (y1 - y0)) / 2]);
    const currentWidth = x1 - x0, currentHeight = y1 - y0;
    const scale = command === "in" ? .88 : Math.min(1.12, 1 / currentWidth, 1 / currentHeight);
    const width = currentWidth * scale, height = currentHeight * scale;
    this._setDetailCrop([.5 - width / 2, .5 - height / 2, .5 + width / 2, .5 + height / 2]);
  }

  _dragCrop(event, resize) {
    if (this._detail.dimensions_known === false) return;
    const target = event.currentTarget;
    const stage = target.closest(".crop-stage");
    const windowNode = stage.querySelector("[data-crop-window]");
    const original = this._rotateCrop(this._editorCrop, this._detail.saved_rotation);
    this._cropDragging = true;
    this._paintDetailPreview();
    const startX = event.clientX, startY = event.clientY;
    target.setPointerCapture(event.pointerId);
    const move = (next) => {
      if (!stage.isConnected || !stage.clientWidth || !stage.clientHeight) return;
      const dx = (next.clientX - startX) / stage.clientWidth, dy = (next.clientY - startY) / stage.clientHeight;
      let crop;
      if (resize) {
        const normalizedRatio = this._frameRatio(this._frame) / this._detailSourceRatio;
        let width = Math.max(.12, Math.min(1 - original[0], original[2] - original[0] + dx));
        let height = width / normalizedRatio;
        if (height > 1 - original[1]) { height = 1 - original[1]; width = height * normalizedRatio; }
        crop = [original[0], original[1], original[0] + width, original[1] + height];
      } else {
        const width = original[2] - original[0], height = original[3] - original[1];
        const x = Math.max(0, Math.min(1 - width, original[0] + dx));
        const y = Math.max(0, Math.min(1 - height, original[1] + dy));
        crop = [x, y, x + width, y + height];
      }
      this._setDetailCrop(this._rotateCrop(crop, -(this._detail.saved_rotation || 0)), false);
      windowNode.style.cssText = this._cropStyle(crop);
    };
    const up = () => { this._cropDragging = false; target.removeEventListener("pointermove", move); target.removeEventListener("pointerup", up); target.removeEventListener("pointercancel", up); this._renderDetailModal(); };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", up);
    target.addEventListener("pointercancel", up);
  }

  async _saveAsPlaylist(name, items) {
    const value = prompt("Playlist name", name);
    if (!value) return;
    try {
      const playlist = await this._api("playlists", this._json({ name: value }));
      const selected = items.slice(0, 50);
      let added = 0;
      let failure = null;
      for (const item of selected) {
        try {
          await this._artAction("add_playlist", item.source, item.id, playlist.id, { quiet: true });
          added += 1;
        } catch (error) { failure = error; }
      }
      await this._loadPlaylists();
      const partial = added !== selected.length;
      this._notify(partial ? `Added ${added} of ${selected.length} to ${playlist.name}. ${this._friendlyError(failure)}` : `Added to ${playlist.name}.`, { error: partial, action: "Open", callback: () => this._navigate(`/playlists/${encodeURIComponent(playlist.id)}`) });
    } catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  async _uploadFiles(files) {
    if (!files.length) return;
    this._uploads = files.map((file) => ({ file, status: "Uploading" }));
    this._showUploads();
    for (const upload of this._uploads) {
      const form = new FormData(); form.append("file", upload.file, upload.file.name);
      try {
        const response = await this._hass.fetchWithAuth(`${API}/library/upload`, { method: "POST", body: form });
        const body = await response.json();
        if (!response.ok) throw new Error(body.message || response.statusText);
        upload.status = `Saved · ${body.width} × ${body.height}`;
      } catch (error) { upload.status = this._friendlyError(error); upload.error = true; }
      this._showUploads();
    }
    this._galleryLoadedAt = 0;
    try {
      await this._loadSources();
      if (this._uploads.some((upload) => !upload.error)) {
        // Start unfiltered so the newly uploaded pictures are visible.
        this._query = ""; this._colours.clear(); this._artist = ""; this._era = "";
        this._fits = false; this._rendersWell = false;
        this._setSource("saved", "uploads", "Uploads");
      } else {
        await this._loadGallery();
      }
    } catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  _showUploads() {
    this._openModal(`Uploading ${this._uploads.length} pictures`, `<div>${this._uploads.map((upload) => `<div class="upload-row"><ha-icon icon="mdi:${upload.error ? "alert-circle-outline" : upload.status.startsWith("Saved") ? "check" : "image-outline"}"></ha-icon><div class="row-copy"><b>${h(upload.file.name)}</b><span class="${upload.error ? "danger" : ""}">${h(upload.status)}</span></div></div>`).join("")}</div>`, this._uploads.every((upload) => upload.status !== "Uploading") ? `<span class="spacer"></span><button class="btn primary" data-close-modal>Done</button>` : "");
  }

  async _playerAction(action) {
    try {
      this._player = await this._api("player/control", this._json({ entry_id: this._selectedFrameId, action }));
      this._menu = null;
      // The frame only queues sleep: it can still decline (charging cable) or install an update first.
      if (action === "sleep") this._notify("Sleep requested. The frame stays awake if it reports a charging cable."); else this._render();
    }
    catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  async _queueAction(body) {
    try {
      this._player = await this._api("player/queue", this._json({ entry_id: this._selectedFrameId, ...body }));
      const message = body.action === "clear" ? "Queue cleared. The current picture stays on the frame." : body.action === "remove" ? "Removed from queue." : body.action === "reorder" ? "Queue reordered." : null;
      if (message) this._notify(message); else this._render();
    }
    catch (error) { this._notify(this._friendlyError(error), { error: true }); await this._loadPlayer(); }
  }

  _openDitherPreview(slideId, title, meta) {
    // Empty slideId = the now-showing artwork, which is already the dithered PNG.
    const url = slideId
      ? `/api/fraimic/player/queue/preview/${encodeURIComponent(this._selectedFrameId)}/${encodeURIComponent(slideId)}`
      : (this._player?.preview || this._player?.current)?.thumbnail_url;
    if (!url) return;
    this._openModal(
      title || "Frame preview",
      `<div class="dither-preview glass"><span class="counter">Rendering the six colour preview. This can take a few seconds.</span><img ${this._imageAttrs(url, title || "Frame preview")}></div>`,
      "",
      { subtitle: h(meta || `Dithered for ${this._frame?.name || "the frame"}`), className: "dither-modal" },
    );
  }

  _toggleQueue() {
    this._queueOpen = !this._queueOpen;
    if (!this._queueOpen && this._menu === "interval") this._menu = null;
    this._render();
    if (this._queueOpen) this.shadowRoot.querySelector(".queue-sheet")?.focus();
    else this.shadowRoot.querySelector("[data-player] [data-queue-toggle]")?.focus();
  }

  // ``keep`` moves an auto pick above the divider, making it part of your queue.
  _reorderQueue(section, from, to, keep = false) {
    const hand = this._player.hand_queue || [];
    const items = [...hand, ...(this._player.auto_queue || [])];
    if ((from === to && !keep) || from < 0 || to < 0 || from >= items.length || to >= items.length) return;
    // Your queue always plays first, so its items cannot move below the divider.
    if (from < hand.length && to >= hand.length) return;
    const [item] = items.splice(from, 1); items.splice(to, 0, item);
    return this._queueAction({ action: "reorder", section, ordered_ids: items.map((candidate) => candidate.id), keep_ids: keep ? [item.id] : [] });
  }

  _dragQueueSheet(event) {
    const target = event.currentTarget;
    const sheet = target.closest(".queue-sheet");
    const startY = event.clientY, startHeight = this._queueHeight;
    this._queueDragging = true; sheet.classList.add("dragging"); target.setPointerCapture(event.pointerId);
    const move = (next) => { this._queueHeight = Math.max(180, Math.min(window.innerHeight - 120, startHeight + startY - next.clientY)); sheet.style.setProperty("--queue-height", `${this._queueHeight}px`); };
    const up = () => { target.removeEventListener("pointermove", move); target.removeEventListener("pointerup", up); target.removeEventListener("pointercancel", up); this._queueDragging = false; sheet.classList.remove("dragging"); this._queueHeight = QUEUE_SNAPS.reduce((best, value) => Math.abs(value - this._queueHeight) < Math.abs(best - this._queueHeight) ? value : best, QUEUE_SNAPS[0]); this._render(); };
    target.addEventListener("pointermove", move); target.addEventListener("pointerup", up); target.addEventListener("pointercancel", up);
  }

  async _createPlaylist() {
    const name = prompt("Playlist name", "New playlist"); if (!name) return;
    try { const playlist = await this._api("playlists", this._json({ name, entry_id: this._selectedFrameId })); await this._loadPlaylists(); this._navigate(`/playlists/${encodeURIComponent(playlist.id)}`); }
    catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  async _playPlaylist(id, action = "queue") {
    if (action === "play" && this._player?.queue_count && !confirm("Replace the upcoming queue with this playlist?")) return;
    try { await this._api(`playlists/${encodeURIComponent(id)}/control`, this._json({ action, entry_id: this._selectedFrameId })); await Promise.all([this._loadPlaylists(), this._loadPlayer(false)]); this._notify(action === "queue" ? "Playlist added to queue." : action === "play_next" ? "Playlist will play next." : "Playing playlist."); this._render(); }
    catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  _playlistMenu(id) {
    const playlist = this._playlists.find((item) => item.id === id) || this._playlist;
    this._openModal(playlist?.name || "Playlist", `<div class="queue-list"><button class="queue-row" data-playlist-enqueue="queue">Add to queue</button><button class="queue-row" data-playlist-enqueue="play_next">Play next</button><button class="queue-row" data-playlist-enqueue="play">Play now · replace queue</button><button class="queue-row" data-playlist-edit="rename">Rename</button><button class="queue-row" data-playlist-edit="duplicate">Duplicate</button><button class="queue-row danger" data-playlist-edit="delete">Delete</button></div>`);
    this.shadowRoot.querySelectorAll("[data-playlist-enqueue]").forEach((node) => node.onclick = () => { this._closeModal(); this._playPlaylist(id, node.dataset.playlistEnqueue); });
    this.shadowRoot.querySelectorAll("[data-playlist-edit]").forEach((node) => node.onclick = () => this._editPlaylist(id, node.dataset.playlistEdit));
  }

  async _editPlaylist(id, action) {
    this._closeModal();
    try {
      if (action === "delete") { if (!confirm("Delete this playlist?")) return; await this._api(`playlists/${encodeURIComponent(id)}`, { method: "DELETE" }); this._navigate("/playlists"); return; }
      const name = action === "rename" ? prompt("Playlist name", this._playlist?.name || "") : null;
      if (action === "rename" && name === null) return;
      const playlist = await this._api(`playlists/${encodeURIComponent(id)}`, this._json(action === "rename" ? { action, name, entry_id: this._selectedFrameId } : { action, entry_id: this._selectedFrameId }));
      await this._loadPlaylists(); this._navigate(`/playlists/${encodeURIComponent(playlist.id)}`);
    } catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  _moveSlide(index, direction) { this._reorderSlides(index, direction === "top" ? 0 : direction === "bottom" ? this._playlist.slides.length - 1 : direction === "up" ? index - 1 : index + 1); }

  async _reorderSlides(from, to) {
    if (!this._playlist || from === to || to < 0 || to >= this._playlist.slides.length) return;
    const slides = [...this._playlist.slides]; const [slide] = slides.splice(from, 1); slides.splice(to, 0, slide); this._playlist.slides = slides; this._render();
    try { const data = await this._api(`playlists/${encodeURIComponent(this._playlist.id)}/slides`, this._json({ action: "reorder", ordered_ids: slides.map((item) => item.id), entry_id: this._selectedFrameId })); this._playlist = data.playlist; this._render(); }
    catch (error) { this._notify(this._friendlyError(error), { error: true }); await this._loadPlaylist(this._playlist.id); this._render(); }
  }

  async _removeSlide(id) {
    try { const data = await this._api(`playlists/${encodeURIComponent(this._playlist.id)}/slides`, this._json({ action: "remove", slide_id: id, entry_id: this._selectedFrameId })); this._playlist = data.playlist; this._notify(`Removed from ${this._playlist.name}.`, { action: "Undo", callback: () => this._undoRemove(data.undo_token) }); this._render(); }
    catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  async _undoRemove(token) { const data = await this._api(`playlists/${encodeURIComponent(this._playlist.id)}/slides`, this._json({ action: "undo", undo_token: token, entry_id: this._selectedFrameId })); this._playlist = data.playlist; this._render(); }

  _slideSettings(id) {
    const slide = this._playlist.slides.find((item) => item.id === id);
    this._openModal("Slide settings", `<div class="field"><label>Fit</label><select id="slide-fit"><option value="cover" ${slide.fit === "cover" ? "selected" : ""}>Cover</option><option value="contain" ${slide.fit === "contain" ? "selected" : ""}>Contain</option></select></div><div class="field"><label>Tone</label><select id="slide-tone">${["soft","balanced","vivid"].map((tone) => `<option value="${tone}" ${slide.tone === tone ? "selected" : ""}>${tone}</option>`).join("")}</select></div><div class="field"><label>Dithering</label><select id="slide-mode"><option value="auto" ${slide.mode === "auto" ? "selected" : ""}>Automatic</option><option value="official" ${slide.mode === "official" ? "selected" : ""}>Fraimic official</option><option value="none" ${slide.mode === "none" ? "selected" : ""}>None</option><option value="bayer" ${slide.mode === "bayer" ? "selected" : ""}>Bayer</option><option value="floyd_steinberg" ${slide.mode === "floyd_steinberg" ? "selected" : ""}>Floyd-Steinberg</option><option value="atkinson" ${slide.mode === "atkinson" ? "selected" : ""}>Atkinson</option></select></div><div class="field"><label>Overlays</label><select id="slide-overlays"><option value="inherit" ${slide.overlays === "inherit" ? "selected" : ""}>Inherit from ${h(this._frame?.name || "frame")}</option><option value="none" ${slide.overlays === "none" ? "selected" : ""}>None</option></select></div>`, `<span class="spacer"></span><button class="btn primary" data-save-slide>Save</button>`);
    this.shadowRoot.querySelector("[data-save-slide]").onclick = async () => { try { const data = await this._api(`playlists/${encodeURIComponent(this._playlist.id)}/slides`, this._json({ action: "settings", slide_id: id, fit: this.shadowRoot.getElementById("slide-fit").value, tone: this.shadowRoot.getElementById("slide-tone").value, mode: this.shadowRoot.getElementById("slide-mode").value, overlays: this.shadowRoot.getElementById("slide-overlays").value, entry_id: this._selectedFrameId })); this._playlist = data.playlist; this._closeModal(); this._render(); } catch (error) { this._notify(this._friendlyError(error), { error: true }); } };
  }

  _changePlaylist() { this._navigate("/playlists"); }

  _cycle(player) { return player?.cycle_seconds || player?.interval || 0; }

  _autoSourceKey(source) { return [source.kind, source.source, source.browse_id, source.query, source.playlist_id].map((part) => part || "").join("\u0000"); }

  _autoSourceOptions() {
    const library = this._sources.find((source) => source.key === "saved");
    return [
      { group: "Mix", source: { kind: "shuffle", label: "Surprise me" } },
      ...(library?.children || []).map((child) => ({ group: "My library", source: { kind: "gallery", source: "saved", browse_id: child.id, label: child.id ? child.title : "My library" } })),
      ...this._sources.filter((source) => source.key !== "saved" && source.available).map((source) => ({ group: "Online sources", source: { kind: "gallery", source: source.key, label: source.name } })),
      ...this._playlists.map((playlist) => ({ group: "Saved playlists", source: { kind: "playlist", playlist_id: playlist.id, label: playlist.name } })),
    ];
  }

  _autoSourceDetail(source) {
    if (source.kind === "shuffle") return ["mdi:creation", "A random source each time"];
    if (source.kind === "playlist") return ["mdi:playlist-music-outline", "A random slide from this playlist"];
    if (source.source === "saved") return [source.browse_id === "favorites" ? "mdi:heart-outline" : "mdi:image-multiple-outline", "Pictures in your library"];
    const name = this._sources.find((item) => item.key === source.source)?.name || source.source;
    if (source.query) return ["mdi:magnify", `Search on ${name}`];
    if (source.browse_id) return ["mdi:folder-outline", `Folder on ${name}`];
    return ["mdi:web", `Random picks from ${name}`];
  }

  // ---------------------------------------------------------------- AI art

  // `tab` opens on one service; from Create, closing returns there with the text kept.
  async _openAiSettings({ tab = "", returnToCreate = false } = {}) {
    this._menu = null;
    this._cancelDictation();
    try { this._ai = await this._api("ai/settings"); } catch (error) { return this._notify(error.message, { error: true }); }
    const ai = this._ai;
    this._aiDraft = {
      provider: ai.provider,
      openrouter_key: "",
      openrouter_model: ai.openrouter.model,
      local_url: ai.local.url,
      local_api: ai.local.api,
      local_model: ai.local.model,
      local_steps: ai.local.steps,
      ai_task_entity: ai.ai_task_entity || ai.choices.image_entities[0]?.id || "",
      style: ai.style,
      styles: ai.styles.map(({ id, name, template }) => ({ id, name, template })),
      rewrite_entity: ai.rewrite_entity,
      dictation_pipeline: ai.dictation_pipeline || "",
      voice: Object.fromEntries(ai.voice.map(({ entry_id: entryId, mode, image, stt, language, agent, ai_task_entity }) => [entryId, { mode, image, stt, language, agent, ai_task_entity }])),
    };
    this._aiTab = tab || ai.provider || AI_SERVICES[0][0];
    this._aiVoiceLoaded = JSON.stringify(this._aiDraft.voice);
    this._aiEditStyle = null;
    this._aiCheck = null;
    this._openModal("AI art settings", this._aiSettingsBody(), this._aiSettingsActions(), {
      className: "auto-dialog ai-dialog",
      subtitle: "Shared by all frames",
      onClose: returnToCreate ? () => this._openCreate() : null,
    });
    this._aiServiceChanged();
    this._loadPipelines();
  }

  // Load what the service being edited needs: models and credit, or the server.
  _aiServiceChanged() {
    const draft = this._aiDraft;
    if (this._aiTab === "openrouter") {
      if (!this._aiModels?.list || this._aiModels.entryId !== this._selectedFrameId) this._loadAiModels();
      if (this._ai.openrouter.has_key || draft.openrouter_key) this._checkAi();
    }
    if (this._aiTab === "local" && draft.local_url) this._checkAi();
  }

  // Whether a service in the settings draft can make pictures.
  _aiDraftReady(service) {
    const draft = this._aiDraft;
    if (service === "openrouter" || service === "local") {
      if (this._aiCheck?.service === service) return Boolean(this._aiCheck.ok);
      const unchanged = service === "openrouter" ? !draft.openrouter_key : draft.local_url === this._ai.local.url && draft.local_api === this._ai.local.api;
      return unchanged && Boolean(this._ai.ready[service]);
    }
    if (service === "ai_task") return this._ai.choices.image_entities.some((entity) => entity.id === draft.ai_task_entity);
    return false;
  }

  _refreshAiSettings() {
    if (!this._modal?.className?.includes("ai-dialog")) return;
    this._modal.body = this._aiSettingsBody();
    this._modal.actions = this._aiSettingsActions();
    this._renderPreservingFocus();
  }

  _aiSettingsActions() {
    const usage = this._ai?.usage;
    const spent = usage?.count ? `This month: ${usage.count} picture${usage.count === 1 ? "" : "s"}${usage.cost ? `, ${usd(usage.cost)}` : ""}` : "";
    return `<span class="counter">${h(spent)}</span><span class="spacer"></span><button class="btn" data-close-modal>Cancel</button><button class="btn primary" data-ai-save>Save</button>`;
  }

  _aiCheckText(check) {
    if (check.api) {
      const kind = check.api === "sdwebui" ? "a Stable Diffusion WebUI server" : "an OpenAI-style image server";
      return `Connected to ${kind}${check.models?.length ? ` with ${check.models.length} model${check.models.length === 1 ? "" : "s"}` : ""}.`;
    }
    return check.credits == null ? "Connected." : `Connected. $${check.credits.toFixed(2)} credit left.`;
  }

  _aiSettingsBody() {
    const ai = this._ai;
    const draft = this._aiDraft;
    const tab = this._aiTab;
    const check = this._aiCheck?.service === tab ? this._aiCheck : null;
    const options = (choices, value) => choices.map(([choice, label]) => `<option value="${h(choice)}" ${choice === value ? "selected" : ""}>${h(label)}</option>`).join("");
    const status = check?.pending ? `<p class="auto-hint" role="status">Checking…</p>`
      : check?.error ? `<p class="ai-status error" role="status">${h(check.error)}</p>`
      : check?.ok ? `<p class="ai-status ok" role="status">${h(this._aiCheckText(check))}</p>` : "";
    let service = "";
    if (tab === "openrouter") {
      const placeholder = ai.openrouter.has_key ? `Saved key${ai.openrouter.key_hint ? ` ending in ${ai.openrouter.key_hint}` : ""}` : "sk-or-v1-…";
      service = `<div class="field"><label for="ai-key">OpenRouter API key</label><div class="ai-row"><input id="ai-key" type="password" autocomplete="off" spellcheck="false" placeholder="${h(placeholder)}" value="${h(draft.openrouter_key)}"><button class="btn" data-ai-check>Check</button></div></div>
        ${status}<p class="auto-hint">Create a key at <a href="https://openrouter.ai/keys" target="_blank" rel="noreferrer">openrouter.ai/keys</a>. OpenRouter bills per picture, and each picture keeps its cost.</p>`;
    } else if (tab === "local") {
      const models = check?.ok ? check.models || [] : draft.local_model ? [draft.local_model] : [];
      service = `<div class="field"><label for="ai-url">Server address</label><div class="ai-row"><input id="ai-url" type="url" spellcheck="false" placeholder="http://192.168.1.20:7860" value="${h(draft.local_url)}"><button class="btn" data-ai-check>Connect</button></div></div>
        ${status}
        ${draft.local_api ? `<div class="ai-grid"><div class="field"><label for="ai-local-model">Model</label><select id="ai-local-model">${options([["", "Server default"], ...models.map((model) => [model, model])], draft.local_model)}</select></div>${draft.local_api === "sdwebui" ? `<div class="field"><label for="ai-steps">Steps</label><input id="ai-steps" type="number" min="1" max="150" placeholder="Server default" value="${h(draft.local_steps ?? "")}"></div>` : ""}</div>` : ""}
        <p class="auto-hint">Works with servers that speak the OpenAI images API, such as LocalAI and stable-diffusion.cpp, or the Stable Diffusion WebUI API, such as AUTOMATIC1111, Forge, SD.Next and Draw Things. Pictures are made in the frame's shape.</p>`;
    } else {
      service = ai.choices.image_entities.length
        ? `<div class="field"><label for="ai-entity">AI Task entity</label><select id="ai-entity">${options(ai.choices.image_entities.map((entity) => [entity.id, entity.name]), draft.ai_task_entity)}</select></div><p class="auto-hint">These make square pictures, so the frame crops them, and their cost is not recorded.</p>`
        : `<p class="auto-hint">No AI Task entity here can make pictures yet. Add one with an integration such as OpenAI, or use OpenRouter or a local server.</p>`;
    }
    const models = this._aiModels;
    const modelList = tab !== "openrouter" ? "" : `<h4 class="ai-subhead">Default model</h4>${models?.error ? `<p class="ai-status error">${h(models.error)}</p>` : models?.list ? this._aiModelList(models.list, draft.openrouter_model) : `<p class="auto-hint">Loading models…</p>`}`;
    const current = draft.styles.find((style) => style.id === draft.style) || draft.styles[0];
    const editing = draft.styles.find((style) => style.id === this._aiEditStyle);
    const builtin = editing && ai.builtin_styles[editing.id];
    const editor = !editing ? "" : `<div class="ai-style-editor">
        <div class="field"><label for="ai-style-name">Name</label><input id="ai-style-name" maxlength="40" value="${h(editing.name)}"></div>
        <div class="field"><label for="ai-style-template">Template</label><textarea id="ai-style-template" maxlength="2000">${h(editing.template)}</textarea><p class="auto-hint">Put {prompt} where the request goes. Leave it out to add the request at the end.</p></div>
        <div class="field"><label>Preview with “${h(AI_SAMPLE)}”</label><p class="ai-preview" id="ai-style-preview">${h(applyTemplate(editing.template, AI_SAMPLE))}</p></div>
        <div class="ai-row">${builtin ? `<button class="btn" data-ai-reset-style ${builtin.name === editing.name && builtin.template === editing.template ? "disabled" : ""}>Reset to default</button>` : `<button class="btn" data-ai-delete-style>Delete style</button>`}<span class="spacer"></span><button class="btn" data-ai-done-style>Done</button></div>
      </div>`;
    const frames = ai.voice.filter((frame) => frame.available);
    return `<section class="auto-section"><h3>Image services</h3>
        <div class="seg" role="radiogroup" aria-label="Service to set up">${AI_SERVICES.map(([id, label]) => `<button role="radio" aria-checked="${tab === id}" class="${tab === id ? "selected" : ""}" data-ai-tab="${id}">${this._aiDraftReady(id) ? `<span class="ready-dot" title="Ready"></span>` : ""}${h(label)}</button>`).join("")}</div>
        <div style="margin-top:10px">${service}</div>
        ${modelList}
        <div class="auto-line"><label class="label" for="ai-default">Default service</label><select id="ai-default">${options(AI_PROVIDERS, draft.provider)}</select></div>
        <p class="auto-hint">Set up as many as you like; a green dot means ready. The default is used by the voice button and automations, and is chosen first in Create.</p>
      </section>
      <section class="auto-section"><h3>Styles</h3>
        <div class="chips" role="radiogroup" aria-label="Default style">${draft.styles.map((style) => `<button class="chip${style.id === draft.style ? " selected" : ""}" role="radio" aria-checked="${style.id === draft.style}" data-ai-style="${h(style.id)}">${h(style.name)}</button>`).join("")}<button class="chip ai-new" data-ai-new-style><ha-icon icon="mdi:plus"></ha-icon>New style</button></div>
        <p class="auto-hint">Each style wraps your words in a template. The selected one is chosen first in Create. ${editing ? "" : `<button class="link-btn" data-ai-edit-style>Edit ${h(current?.name || "style")}</button>`}</p>
        ${editor}
      </section>
      <section class="auto-section"><h3>Rewrite</h3>
        <div class="auto-line"><label class="label" for="ai-rewrite">Rewrite requests first</label><select id="ai-rewrite">${options([["", "Off"], ...ai.choices.data_entities.map((entity) => [entity.id, entity.name])], draft.rewrite_entity)}</select></div>
        <p class="auto-hint">Optional. An AI Task entity turns short or non-English requests into a detailed English prompt before the style is applied.</p>
      </section>
      <section class="auto-section"><h3>Speech</h3>
        ${this._aiDictationSettings()}
        <h4 class="ai-subhead">Voice button</h4>
        ${frames.length ? frames.map((frame) => this._aiVoiceRow(frame)).join("") : `<p class="auto-hint">The voice button works on frames that use local backend delivery, set in the frame's Configure dialog.</p>`}
      </section>`;
  }

  _aiDictationSettings() {
    const pipelines = this._pipelines?.list;
    if (this._pipelinesError) return `<p class="auto-hint">${h(this._pipelinesError)}</p>`;
    if (!pipelines) return `<p class="auto-hint">Loading Assist pipelines…</p>`;
    if (!pipelines.length) return `<p class="auto-hint">To dictate in Create, add speech to text to an Assist pipeline under Settings › Voice assistants.</p>`;
    const wanted = this._aiDraft.dictation_pipeline;
    const fallback = this._dictationPipeline("");
    const chosen = this._dictationPipeline(wanted);
    const engine = this._hass?.states?.[chosen.stt_engine]?.attributes?.friendly_name || chosen.stt_engine;
    const language = chosen.stt_language ? `, ${languageName(chosen.stt_language)}` : "";
    const select = pipelines.length < 2 ? "" : `<div class="auto-line"><label class="label" for="ai-dictation">Dictation</label><select id="ai-dictation"><option value="">Default (${h(fallback.name)})</option>${pipelines.map((pipeline) => `<option value="${h(pipeline.id)}" ${pipeline.id === wanted ? "selected" : ""}>${h(pipeline.name)}</option>`).join("")}</select></div>`;
    return `${select}<p class="auto-hint">The mic in Create uses ${h(engine)}${h(language)} from the ${h(chosen.name)} pipeline. Browsers allow the mic on HTTPS and in the Home Assistant app.</p>`;
  }

  _aiModelList(list, selected) {
    const shown = list.filter((model) => model.recommended || model.id === selected);
    const others = list.filter((model) => !shown.includes(model));
    const price = (model) => model.price != null ? usd(model.price) : "Per token";
    return `<div class="ai-models" role="radiogroup" aria-label="Model">${shown.map((model) => `<button class="ai-model${model.id === selected ? " selected" : ""}" role="radio" aria-checked="${model.id === selected}" data-ai-model="${h(model.id)}"><span class="ai-radio"></span><span class="row-copy"><b>${h(model.name)}</b><span>${h(model.note || model.id)}${model.fits_frame ? "" : ". Square only"}</span></span><span class="counter">${h(price(model))}</span></button>`).join("")}</div>
      ${others.length ? `<div class="auto-line"><label class="label" for="ai-other-model">Other models</label><select id="ai-other-model"><option value="">${others.length} more…</option>${others.map((model) => `<option value="${h(model.id)}">${h(model.name)}</option>`).join("")}</select></div>` : ""}
      <p class="auto-hint">Prices are per picture at this frame's size. Models billed per token show their real cost after each picture.</p>`;
  }

  _aiVoiceLanguages(voice) {
    const ai = this._ai;
    const stt = ai.choices.stt.find((entity) => entity.id === voice.stt);
    const languages = stt?.languages?.length ? stt.languages : [ai.choices.language];
    const fallback = languages.find((code) => code === ai.choices.language) || languages.find((code) => code.split("-")[0] === ai.choices.language.split("-")[0]) || languages[0];
    return { languages, language: languages.includes(voice.language) ? voice.language : fallback };
  }

  _aiVoiceRow(frame) {
    const ai = this._ai;
    const voice = this._aiDraft.voice[frame.entry_id];
    const select = (key, value, choices, label) => `<div class="field"><label for="ai-voice-${h(frame.entry_id)}-${key}">${h(label)}</label><select id="ai-voice-${h(frame.entry_id)}-${key}" data-ai-voice="${h(frame.entry_id)}:${key}">${choices.map(([choice, text]) => `<option value="${h(choice)}" ${choice === value ? "selected" : ""}>${h(text)}</option>`).join("")}</select></div>`;
    const fields = [select("mode", voice.mode, VOICE_MODES, "When you speak")];
    if (voice.mode === "fraimic") {
      return `<div class="ai-voice"><b>${h(frame.name)}</b><div class="ai-grid">${fields.join("")}</div><p class="auto-hint">The companion sends only the recording to Fraimic's server and shows the picture it makes. The frame keeps polling the companion, so Fraimic never offers it firmware.</p></div>`;
    }
    if (voice.mode === "fixed") {
      fields.push(select("image", voice.image, [["", "Choose a picture…"], ...ai.choices.images.map((image) => [image.id, image.title])], "Picture"));
    } else {
      const { languages, language } = this._aiVoiceLanguages(voice);
      fields.push(select("stt", voice.stt, [["", "Choose…"], ...ai.choices.stt.map((entity) => [entity.id, entity.name])], "Speech to text"));
      fields.push(select("language", language, languages.map((code) => [code, languageName(code)]), "Language"));
      if (voice.mode === "assist") fields.push(select("agent", voice.agent || "homeassistant", ai.choices.agents.map((agent) => [agent.id, agent.name]), "Assist agent"));
      if (voice.mode === "art" && this._aiDraft.provider === "ai_task") {
        const entities = ai.choices.image_entities.map((entity) => [entity.id, entity.name]);
        if (voice.ai_task_entity && !entities.some(([id]) => id === voice.ai_task_entity)) entities.push([voice.ai_task_entity, `${voice.ai_task_entity} (unavailable)`]);
        fields.push(select("ai_task_entity", voice.ai_task_entity || "", [["", "Shared image service"], ...entities], "AI Task entity"));
      }
    }
    return `<div class="ai-voice"><b>${h(frame.name)}</b><div class="ai-grid">${fields.join("")}</div></div>`;
  }

  async _loadAiModels(extra = "") {
    const entryId = this._selectedFrameId;
    const params = new URLSearchParams({ entry_id: entryId });
    if (extra) params.set("model", extra);
    try {
      const data = await this._api(`ai/models?${params}`);
      this._aiModels = { entryId, list: data.models };
    } catch (error) {
      this._aiModels = { entryId, list: null, error: error.message };
    }
    this._refreshAiSettings();
    this._refreshCreate();
  }

  async _checkAi() {
    const draft = this._aiDraft;
    const service = this._aiTab;
    const patch = { provider: service };
    if (service === "openrouter" && draft.openrouter_key) patch.openrouter_key = draft.openrouter_key;
    if (service === "local") patch.local_url = draft.local_url;
    const key = draft.openrouter_key;
    const check = { pending: true, service };
    this._aiCheck = check;
    this._refreshAiSettings();
    let result;
    try { result = await this._api("ai/check", this._json(patch)); } catch (error) { result = { ok: false, error: error.message }; }
    if (this._aiDraft !== draft || this._aiCheck !== check || (service === "local" && draft.local_url !== patch.local_url) || (service === "openrouter" && draft.openrouter_key !== key)) return;
    this._aiCheck = { ...result, service };
    if (service === "local") {
      draft.local_api = result.ok ? result.api : draft.local_url === this._ai.local.url ? this._ai.local.api : "";
      const models = result.models || [];
      if (result.ok && !models.includes(draft.local_model)) draft.local_model = models.length === 1 ? models[0] : "";
    }
    this._refreshAiSettings();
  }

  _bindAiSettings() {
    if (!this._modal?.className?.includes("ai-dialog")) return;
    const root = this.shadowRoot;
    const draft = this._aiDraft;
    const on = (selector, event, handler) => root.querySelectorAll(selector).forEach((node) => node.addEventListener(event, (domEvent) => handler(node, domEvent)));
    const editing = () => draft.styles.find((style) => style.id === this._aiEditStyle);
    on("[data-ai-tab]", "click", (node) => { this._aiTab = node.dataset.aiTab; this._aiCheck = null; this._refreshAiSettings(); this._aiServiceChanged(); });
    on("#ai-default", "change", (node) => { draft.provider = node.value; });
    on("#ai-dictation", "change", (node) => { draft.dictation_pipeline = node.value; this._refreshAiSettings(); });
    on("#ai-key", "input", (node) => { draft.openrouter_key = node.value.trim(); this._aiCheck = null; this._refreshAiSettings(); });
    on("#ai-url", "input", (node) => { draft.local_url = node.value.trim(); draft.local_api = ""; this._aiCheck = null; this._refreshAiSettings(); });
    on("#ai-key, #ai-url", "keydown", (_node, event) => { if (event.key === "Enter") { event.preventDefault(); this._checkAi(); } });
    on("[data-ai-check]", "click", () => this._checkAi());
    on("#ai-local-model", "change", (node) => { draft.local_model = node.value; });
    on("#ai-steps", "change", (node) => { draft.local_steps = node.value ? Number(node.value) : null; });
    on("#ai-entity", "change", (node) => { draft.ai_task_entity = node.value; });
    on("[data-ai-model]", "click", (node) => { draft.openrouter_model = node.dataset.aiModel; this._refreshAiSettings(); });
    on("#ai-other-model", "change", (node) => { if (!node.value) return; draft.openrouter_model = node.value; this._refreshAiSettings(); this._loadAiModels(node.value); });
    on("[data-ai-style]", "click", (node) => { draft.style = node.dataset.aiStyle; if (this._aiEditStyle) this._aiEditStyle = draft.style; this._refreshAiSettings(); });
    on("[data-ai-edit-style]", "click", () => { this._aiEditStyle = draft.style; this._refreshAiSettings(); });
    on("[data-ai-new-style]", "click", () => {
      const id = `custom_${Date.now().toString(36)}`;
      draft.styles.push({ id, name: "New style", template: "{prompt}" });
      draft.style = id;
      this._aiEditStyle = id;
      this._refreshAiSettings();
      queueMicrotask(() => root.getElementById("ai-style-name")?.select());
    });
    on("#ai-style-name", "input", (node) => { editing().name = node.value; });
    on("#ai-style-name", "change", () => this._refreshAiSettings());
    on("#ai-style-template", "input", (node) => {
      editing().template = node.value;
      const preview = root.getElementById("ai-style-preview");
      if (preview) preview.textContent = applyTemplate(node.value, AI_SAMPLE);
    });
    on("[data-ai-reset-style]", "click", () => { Object.assign(editing(), this._ai.builtin_styles[this._aiEditStyle]); this._refreshAiSettings(); });
    on("[data-ai-delete-style]", "click", () => {
      draft.styles = draft.styles.filter((style) => style.id !== this._aiEditStyle);
      draft.style = this._ai.style !== this._aiEditStyle && draft.styles.some((style) => style.id === this._ai.style) ? this._ai.style : "eink_poster";
      this._aiEditStyle = null;
      this._refreshAiSettings();
    });
    on("[data-ai-done-style]", "click", () => { this._aiEditStyle = null; this._refreshAiSettings(); });
    on("#ai-rewrite", "change", (node) => { draft.rewrite_entity = node.value; });
    on("[data-ai-voice]", "change", (node) => {
      const [entryId, key] = node.dataset.aiVoice.split(":");
      draft.voice[entryId][key] = node.value;
      if (key === "mode" || key === "stt") this._refreshAiSettings();
    });
    on("[data-ai-save]", "click", () => this._saveAiSettings());
  }

  async _saveAiSettings() {
    const ai = this._ai;
    const { openrouter_key: key, ...patch } = structuredClone(this._aiDraft);
    if (patch.provider === "openrouter" && !key && !ai.openrouter.has_key) return this._notify("Paste an OpenRouter API key before making it the default.", { error: true });
    if (patch.provider === "local" && !patch.local_api) return this._notify("Connect to the local server before making it the default.", { error: true });
    if (patch.provider === "ai_task" && !patch.ai_task_entity) return this._notify("Choose an AI Task entity before making it the default.", { error: true });
    if (patch.styles.some((style) => !style.name.trim() || !style.template.trim())) return this._notify("Every style needs a name and a template.", { error: true });
    if (JSON.stringify(patch.voice) !== this._aiVoiceLoaded) {
      const loaded = JSON.parse(this._aiVoiceLoaded);
      for (const frame of ai.voice.filter((candidate) => candidate.available)) {
        const voice = patch.voice[frame.entry_id];
        const changed = JSON.stringify(voice) !== JSON.stringify(loaded[frame.entry_id]);
        if (changed && voice.mode === "fixed" && !voice.image) return this._notify(`Choose a picture for ${frame.name}'s voice button.`, { error: true });
        const transcribes = voice.mode === "art" || voice.mode === "assist";
        if (changed && transcribes && !voice.stt) return this._notify(`Choose speech to text for ${frame.name}'s voice button.`, { error: true });
        // Save the language shown, so an STT entity without HA's language still works.
        if (transcribes) voice.language = this._aiVoiceLanguages(voice).language;
      }
    }
    if (key) patch.openrouter_key = key;
    try {
      this._ai = await this._api("ai/settings", this._json(patch));
      this._closeModal();
      this._notify("AI art settings saved.");
    } catch (error) { this._notify(error.message, { error: true }); }
  }

  async _openCreate() {
    this._menu = null;
    try { this._ai = await this._api("ai/settings"); } catch (error) { return this._notify(error.message, { error: true }); }
    const ai = this._ai;
    const previous = this._createState;
    if (previous?.previewUrl) URL.revokeObjectURL(previous.previewUrl);
    const keep = previous?.phase === "compose";
    const service = this._createDefaultService();
    this._createState = {
      request: keep ? previous.request : "",
      style: keep && ai.styles.some((style) => style.id === previous.style) ? previous.style : ai.style,
      prompt: keep ? previous.prompt : null,
      editing: keep ? previous.editing : false,
      service,
      model: this._createSavedModel(service),
      entryId: this._selectedFrameId,
      phase: "compose",
      result: null,
      error: null,
      previewUrl: null,
      menu: null,
      dictation: null,
    };
    this._openModal("Create", this._createBody(), this._createActions(), {
      className: "auto-dialog create-dialog",
      subtitle: "Saved to Creations",
      headerActions: `<button class="icon-btn" data-create-settings aria-label="AI art settings" title="AI art settings"><ha-icon icon="mdi:cog-outline"></ha-icon></button>`,
    });
    queueMicrotask(() => this.shadowRoot.getElementById("create-request")?.focus());
    if (service === "openrouter" && (!this._aiModels?.list || this._aiModels.entryId !== this._selectedFrameId)) this._loadAiModels();
    if (!this._pipelines) this._loadPipelines();
  }

  _refreshCreate() {
    if (!this._modal?.className?.includes("create-dialog")) return;
    this._modal.body = this._createBody();
    this._modal.actions = this._createActions();
    this._renderPreservingFocus();
  }

  _createStyle() {
    const styles = this._ai.styles;
    return styles.find((style) => style.id === this._createState.style) || styles[0];
  }

  // The service this browser used last, else the default, else any that is ready.
  _createDefaultService() {
    const ai = this._ai;
    const saved = storedObject(AI_CHOICE_KEY).service;
    return [saved, ai.provider, ...AI_SERVICES.map(([id]) => id)].find((id) => id && ai.ready[id]) || "";
  }

  _createSavedModel(service) {
    const ai = this._ai;
    const saved = storedObject(AI_CHOICE_KEY).models?.[service];
    if (service === "openrouter") return typeof saved === "string" && saved ? saved : ai.openrouter.model;
    if (service === "local") return typeof saved === "string" ? saved : ai.local.model;
    return "";
  }

  // Remembered per browser; the default in settings stays for the voice button and automations.
  _rememberCreateService() {
    const { service, model } = this._createState;
    const saved = storedObject(AI_CHOICE_KEY);
    const models = saved.models && typeof saved.models === "object" ? saved.models : {};
    storeValue(AI_CHOICE_KEY, JSON.stringify({ service, models: { ...models, [service]: model } }));
  }

  _pickCreateService(service) {
    const state = this._createState;
    state.service = service;
    state.model = this._createSavedModel(service);
    state.menu = null;
    this._rememberCreateService();
    if (service === "openrouter" && (!this._aiModels?.list || this._aiModels.entryId !== this._selectedFrameId)) this._loadAiModels();
    this._refreshCreate();
  }

  _createModelName(service, model) {
    const ai = this._ai;
    if (service === "openrouter") return this._aiModels?.list?.find((candidate) => candidate.id === model)?.name || model;
    if (service === "local") return model || "Server default";
    return ai.choices.image_entities.find((entity) => entity.id === ai.ai_task_entity)?.name || ai.ai_task_entity;
  }

  _createPrice(service, model) {
    if (service === "local") return "Free";
    const price = service === "openrouter" ? this._aiModels?.list?.find((candidate) => candidate.id === model)?.price : null;
    return price != null ? usd(price) : "";
  }

  _createModelChoices() {
    const state = this._createState;
    if (state.service === "openrouter") return { list: this._aiModels?.list, error: this._aiModels?.error };
    const local = this._aiLocalModels;
    if (local?.url !== this._ai.local.url) return {};
    return { list: local.list?.map((id) => ({ id, name: id })), error: local.error };
  }

  async _loadLocalModels() {
    const url = this._ai.local.url;
    const loaded = this._aiLocalModels;
    if (loaded?.url === url && (loaded.list || loaded.pending)) return;
    this._aiLocalModels = { url, pending: true };
    let result;
    try { result = await this._api("ai/check", this._json({ provider: "local" })); } catch (error) { result = { ok: false, error: error.message }; }
    if (this._aiLocalModels?.url !== url) return;
    this._aiLocalModels = result.ok ? { url, list: result.models || [] } : { url, error: result.error };
    this._refreshCreate();
  }

  _createBody() {
    const state = this._createState;
    const ai = this._ai;
    if (state.phase === "working") {
      const where = state.service === "local" ? "Local servers can take a few minutes." : "This usually takes 10 to 30 seconds.";
      return `<div class="create-working" role="status"><ha-icon icon="mdi:creation"></ha-icon><p><b>Creating your picture</b></p><p class="auto-hint">${where} You can close this. The picture still lands in Creations.</p></div>`;
    }
    if (state.phase === "result") return this._createResultBody();
    const listening = state.dictation === "listening";
    const problem = this._dictationProblem();
    const mic = listening
      ? `<button class="create-mic recording" data-create-mic aria-label="Stop dictating"><ha-icon icon="mdi:stop"></ha-icon></button>`
      : state.dictation
        ? `<button class="create-mic" disabled aria-label="Writing down what you said"><ha-icon icon="mdi:dots-horizontal"></ha-icon></button>`
        : `<button class="create-mic${problem ? " unavailable" : ""}" data-create-mic aria-label="Dictate" title="${h(problem || "Dictate with this device's microphone")}"><ha-icon icon="mdi:microphone"></ha-icon></button>`;
    const keys = /Mac|iPhone|iPad/.test(globalThis.navigator?.platform || "") ? "⌘+Enter" : "Ctrl+Enter";
    const hint = listening ? "Listening. Tap stop when you're done." : state.dictation ? "Writing it down…" : "";
    const compose = `<div class="create-compose${listening ? " listening" : ""}">
        <textarea id="create-request" maxlength="2000" aria-label="Describe the picture" placeholder="Describe the picture, like a fox reading under a lamp on an autumn evening">${h(state.request)}</textarea>
        <div class="create-compose-bar"><span class="create-hint" role="status">${hint ? h(hint) : `<span class="create-keys">${keys} to create</span>`}</span><span class="spacer"></span>${mic}</div>
      </div>
      <p class="create-label" id="create-style-label">Style</p>
      <div class="chips" role="radiogroup" aria-labelledby="create-style-label">${ai.styles.map((style) => `<button class="chip${style.id === state.style ? " selected" : ""}" role="radio" aria-checked="${style.id === state.style}" data-create-style="${h(style.id)}">${h(style.name)}</button>`).join("")}</div>`;
    const error = state.error ? `<p class="ai-status error" role="alert">${h(state.error)}</p>` : "";
    if (!state.service) return `${compose}<div class="create-note"><b>No image service yet</b><span>Choose OpenRouter, a local server or a Home Assistant AI Task. Your text stays here.</span></div>${error}`;
    const sent = state.prompt ?? applyTemplate(this._createStyle().template, state.request.trim() || "…");
    const rewrite = ai.choices.data_entities.find((entity) => entity.id === ai.rewrite_entity);
    const frames = this._frames.length < 2 ? "" : `<div class="field"><label for="create-frame">Shaped for</label><select id="create-frame">${this._frames.map((frame) => `<option value="${h(frame.id)}" ${frame.id === state.entryId ? "selected" : ""}>${h(frame.name)}, ${h(this._frameShape(frame))}</option>`).join("")}</select></div>`;
    return `${compose}
      <div class="ai-sent">${state.editing
        ? `<label for="create-prompt">Prompt sent to the model</label><textarea id="create-prompt" maxlength="4000">${h(sent)}</textarea><p class="auto-hint">Sent exactly as written${rewrite ? ", without the rewrite" : ""}. <button class="link-btn" data-create-unedit>Use the style instead</button></p>`
        : `<div class="ai-row"><p class="ai-preview"><b>Sent:</b> <span id="create-preview">${h(sent)}</span></p><button class="btn small" data-create-edit>Edit</button></div>${rewrite ? `<p class="auto-hint">${h(rewrite.name)} rewrites your words into a detailed prompt first.</p>` : ""}`}</div>
      ${frames}${error}`;
  }

  _createResultBody() {
    const { result, entryId, previewUrl } = this._createState;
    const frame = this._frames.find((candidate) => candidate.id === entryId) || this._frame;
    const ratio = this._frameRatio(frame);
    const model = this._aiModels?.list?.find((candidate) => candidate.id === result.model)?.name || result.model;
    const meta = [model, result.style, result.cost != null ? usd(result.cost) : "", `${Math.round(result.seconds)} s`].filter(Boolean).join(" · ");
    return `<div class="create-result" style="--create-aspect:${ratio}">
        <figure><img data-path="/api/fraimic/library/image/${encodeURIComponent(result.image_id)}" alt="The new picture"><figcaption>Original</figcaption></figure>
        <figure><img id="create-frame-preview" ${previewUrl ? `src="${h(previewUrl)}"` : ""} alt="The picture on ${h(frame?.name || "the frame")}"><figcaption>On ${h(frame?.name || "the frame")}</figcaption></figure>
      </div>
      <div class="create-meta"><p class="ai-preview">“${h(result.request || result.prompt)}”</p><p class="auto-hint">${h(meta)}</p></div>`;
  }

  _createActions() {
    const state = this._createState;
    const frame = this._frames.find((candidate) => candidate.id === state.entryId) || this._frame;
    if (state.phase === "working") return `<span class="spacer"></span><button class="btn" disabled>Creating…</button>`;
    if (state.phase === "result") {
      const disabled = state.discarding ? "disabled" : "";
      return `<button class="btn" data-create-discard ${disabled}>Discard</button><button class="btn" data-create-again ${disabled}>Try again</button><span class="spacer"></span><button class="btn primary" data-create-show ${disabled}>Show on ${h(frame?.name || "frame")}</button>`;
    }
    if (!state.service) return `<span class="spacer"></span><button class="btn primary" data-create-setup=""><ha-icon icon="mdi:cog-outline"></ha-icon>Set up AI art</button>`;
    const label = `${AI_SHORT_NAMES[state.service]} · ${this._createModelName(state.service, state.model)}`;
    const ready = !state.dictation && (state.editing ? state.prompt?.trim() : state.request.trim());
    return `<div class="create-service-wrap"><button class="btn quiet create-service" data-create-menu="${state.menu ? "" : "service"}" aria-haspopup="menu" aria-expanded="${Boolean(state.menu)}" title="Image service and model"><span>${h(label)}</span><ha-icon icon="mdi:chevron-down"></ha-icon></button>${state.menu ? this._createMenuTemplate() : ""}</div>
      <span class="counter">${h(this._createPrice(state.service, state.model))}</span><span class="spacer"></span><button class="btn primary" data-create-run ${ready ? "" : "disabled"}><ha-icon icon="mdi:creation"></ha-icon>Create</button>`;
  }

  // Service and model for this picture, tucked behind the button next to Create.
  _createMenuTemplate() {
    const state = this._createState;
    const ai = this._ai;
    const check = (on) => `<span class="menu-check">${on ? `<ha-icon icon="mdi:check"></ha-icon>` : ""}</span>`;
    if (state.menu === "model") {
      const { list, error } = this._createModelChoices();
      const rows = error ? `<p class="menu-note error">${h(error)}</p>`
        : !list ? `<p class="menu-note">Loading models…</p>`
        : !list.length ? `<p class="menu-note">The server lists no models.</p>`
        : list.map((model) => `<button role="menuitemradio" aria-checked="${model.id === state.model}" data-create-model="${h(model.id)}">${check(model.id === state.model)}<span class="menu-text">${h(model.name)}</span><span class="menu-end">${h(model.price != null ? usd(model.price) : "")}</span></button>`).join("");
      return `<div class="menu create-menu" role="menu" aria-label="Model"><button role="menuitem" data-create-menu="service"><span class="menu-check"><ha-icon icon="mdi:chevron-left"></ha-icon></span><span class="menu-text">Image service</span></button><hr>${rows}</div>`;
    }
    const services = AI_SERVICES.map(([id, name]) => {
      if (!ai.ready[id]) return `<button role="menuitem" class="menu-muted" data-create-setup="${id}">${check(false)}<span class="menu-text">${h(name)}</span><span class="menu-end">Set up ›</span></button>`;
      const model = id === state.service ? state.model : this._createSavedModel(id);
      return `<button role="menuitemradio" aria-checked="${id === state.service}" data-create-service="${id}">${check(id === state.service)}<span class="menu-text"><b>${h(name)}</b><small>${h(this._createModelName(id, model))}</small></span><span class="menu-end">${h(this._createPrice(id, model))}</span></button>`;
    }).join("");
    const model = state.service === "ai_task" ? "" : `<button role="menuitem" data-create-menu="model">${check(false)}<span class="menu-text">Model</span><span class="menu-end">${h(this._createModelName(state.service, state.model))} ›</span></button>`;
    return `<div class="menu create-menu" role="menu" aria-label="Image service"><h3>Image service</h3>${services}<hr>${model}<button role="menuitem" data-create-settings><span class="menu-check"><ha-icon icon="mdi:cog-outline"></ha-icon></span><span class="menu-text">AI art settings…</span></button></div>`;
  }

  async _runCreate() {
    const state = this._createState;
    if (state.phase !== "compose" || state.dictation) return;
    if (!state.service) return this._openAiSettings({ returnToCreate: true });
    if (!(state.editing ? state.prompt?.trim() : state.request.trim())) return;
    state.phase = "working";
    state.error = null;
    state.menu = null;
    this._refreshCreate();
    try {
      state.result = await this._api("ai/create", this._json({
        entry_id: state.entryId,
        request: state.request,
        style: state.style,
        provider: state.service,
        model: state.service === "ai_task" ? null : state.model || null,
        prompt: state.editing ? state.prompt : null,
      }));
      state.phase = "result";
      this._galleryLoadedAt = 0;
      this._loadSources().then(() => { if (this._selectedSource === "saved") return this._loadGallery(); }).catch(() => {});
      if (this._createState !== state || !this._modal?.className?.includes("create-dialog")) {
        this._notify("Your picture is ready in Creations.", { action: "Open", callback: () => this._setSource("saved", "creations", "Creations") });
        return;
      }
      this._refreshCreate();
      this._loadCreatePreview(state);
    } catch (error) {
      state.phase = "compose";
      state.error = error.message;
      if (this._createState === state) this._refreshCreate();
      else this._notify(error.message, { error: true });
    }
  }

  async _loadCreatePreview(state) {
    const params = new URLSearchParams({ entry_id: state.entryId, source: "saved", item_id: state.result.image_id, fit: "cover", mode: "auto", tone: "balanced", resolution: "thumbnail" });
    try {
      const response = await this._hass.fetchWithAuth(`${API}/gallery/preview?${params}`);
      if (!response.ok) return;
      const url = URL.createObjectURL(await response.blob());
      if (this._createState !== state || state.phase !== "result") { URL.revokeObjectURL(url); return; }
      state.previewUrl = url;
      const img = this.shadowRoot.getElementById("create-frame-preview");
      if (img) img.src = url;
    } catch (_error) { /* the original still shows */ }
  }

  async _discardCreation(again) {
    const state = this._createState;
    if (state.phase !== "result" || state.discarding) return;
    state.discarding = true;
    this._refreshCreate();
    const imageId = state.result?.image_id;
    try {
      if (imageId) await this._api(`library/image/${encodeURIComponent(imageId)}`, { method: "DELETE" });
      this._galleryLoadedAt = 0;
      this._loadSources().catch(() => {});
    } catch (error) { this._notify(error.message, { error: true }); }
    if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = null;
    state.result = null;
    state.discarding = false;
    state.phase = "compose";
    if (this._createState !== state) return;
    if (again) return this._runCreate();
    else this._refreshCreate();
  }

  _bindCreate() {
    if (!this._modal?.className?.includes("create-dialog")) return;
    const root = this.shadowRoot;
    const state = this._createState;
    const on = (selector, event, handler) => root.querySelectorAll(selector).forEach((node) => node.addEventListener(event, (domEvent) => handler(node, domEvent)));
    const syncReady = () => {
      const button = root.querySelector("[data-create-run]");
      if (button) button.disabled = Boolean(state.dictation) || !(state.editing ? state.prompt?.trim() : state.request.trim());
    };
    on("#create-request", "input", (node) => {
      state.request = node.value;
      const preview = root.getElementById("create-preview");
      if (preview) preview.textContent = applyTemplate(this._createStyle().template, state.request.trim() || "…");
      syncReady();
    });
    on("#create-request, #create-prompt", "keydown", (_node, event) => { if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) { event.preventDefault(); this._runCreate(); } });
    on("#create-prompt", "input", (node) => { state.prompt = node.value; syncReady(); });
    on("[data-create-mic]", "click", () => state.dictation === "listening" ? this._stopDictation() : this._startDictation());
    on("[data-create-style]", "click", (node) => { state.style = node.dataset.createStyle; this._refreshCreate(); });
    on("[data-create-edit]", "click", () => {
      state.editing = true;
      state.prompt = applyTemplate(this._createStyle().template, state.request);
      this._refreshCreate();
      queueMicrotask(() => root.getElementById("create-prompt")?.focus());
    });
    on("[data-create-unedit]", "click", () => { state.editing = false; state.prompt = null; this._refreshCreate(); });
    on("[data-create-menu]", "click", (node, event) => {
      event.stopPropagation();
      state.menu = node.dataset.createMenu || null;
      if (state.menu === "model" && state.service === "local") this._loadLocalModels();
      this._refreshCreate();
    });
    on("[data-create-service]", "click", (node) => this._pickCreateService(node.dataset.createService));
    on("[data-create-model]", "click", (node) => { state.model = node.dataset.createModel; state.menu = null; this._rememberCreateService(); this._refreshCreate(); });
    on("[data-create-setup]", "click", (node) => this._openAiSettings({ tab: node.dataset.createSetup, returnToCreate: true }));
    on("[data-create-settings]", "click", () => this._openAiSettings({ returnToCreate: true }));
    on(".create-dialog", "click", (_node, event) => {
      if (!state.menu || event.composedPath().some((node) => node?.classList?.contains("create-menu"))) return;
      state.menu = null;
      this._refreshCreate();
    });
    on("#create-frame", "change", (node) => { state.entryId = node.value; this._refreshCreate(); });
    on("[data-create-run]", "click", () => this._runCreate());
    on("[data-create-discard]", "click", () => this._discardCreation(false));
    on("[data-create-again]", "click", () => this._discardCreation(true));
    on("[data-create-show]", "click", () => {
      const { result, entryId } = state;
      this._closeModal();
      this._artAction("show_now", "saved", result.image_id, null, {}, entryId);
    });
  }

  // ---------------------------------------------------------------- dictation
  // The Create mic streams this device's audio through an Assist pipeline's
  // speech to text, the same way Home Assistant's own voice dialog does.

  async _loadPipelines() {
    if (this._pipelinesLoading) return this._pipelinesLoading;
    this._pipelinesLoading = (async () => {
      try {
        const data = await this._hass.callWS({ type: "assist_pipeline/pipeline/list" });
        this._pipelines = { list: (data.pipelines || []).filter((pipeline) => pipeline.stt_engine), preferred: data.preferred_pipeline };
        this._pipelinesError = "";
      } catch (_error) {
        this._pipelines = null;
        this._pipelinesError = "Could not load Assist pipelines. Tap the microphone to try again.";
      }
    })();
    try {
      await this._pipelinesLoading;
    } finally {
      this._pipelinesLoading = null;
    }
    this._refreshCreate();
    this._refreshAiSettings();
  }

  // The chosen pipeline, else the preferred one, else any with speech to text.
  _dictationPipeline(wanted = this._ai?.dictation_pipeline) {
    const { list = [], preferred = null } = this._pipelines || {};
    return list.find((pipeline) => pipeline.id === wanted) || list.find((pipeline) => pipeline.id === preferred) || list[0] || null;
  }

  _dictationProblem() {
    if (!globalThis.isSecureContext || !globalThis.navigator?.mediaDevices?.getUserMedia || !globalThis.AudioWorkletNode) return "Dictation needs HTTPS or the Home Assistant app. Your keyboard's microphone still works.";
    if (this._pipelinesError) return this._pipelinesError;
    if (this._pipelines && !this._dictationPipeline()) return "To dictate here, add speech to text to an Assist pipeline under Settings › Voice assistants.";
    return "";
  }

  async _startDictation() {
    const state = this._createState;
    if (this._dictationRun || state?.phase !== "compose") return;
    if (!this._pipelines) await this._loadPipelines();
    if (this._dictationRun || this._createState !== state || state.phase !== "compose" || !this._modal?.className?.includes("create-dialog")) return;
    const problem = this._dictationProblem();
    if (problem) return this._notify(problem, { error: true });
    const field = this.shadowRoot.getElementById("create-request");
    const run = { state, start: field?.selectionStart ?? state.request.length, end: field?.selectionEnd ?? state.request.length, buffer: [], handler: null, stopped: false };
    this._dictationRun = run;
    state.dictation = "listening";
    state.menu = null;
    this._refreshCreate();
    try {
      run.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (this._dictationRun !== run) return this._releaseDictation(run);
      run.context = new AudioContext();
      if (run.context.state === "suspended") await run.context.resume();
      if (this._dictationRun !== run) return this._releaseDictation(run);
      const url = URL.createObjectURL(new Blob([RECORDER_WORKLET], { type: "text/javascript" }));
      try { await run.context.audioWorklet.addModule(url); } finally { URL.revokeObjectURL(url); }
      if (this._dictationRun !== run) return this._releaseDictation(run);
      const recorder = new AudioWorkletNode(run.context, "fraimic-recorder");
      recorder.port.onmessage = (event) => this._dictationAudio(run, event.data);
      run.context.createMediaStreamSource(run.stream).connect(recorder);
      run.captureStarted = true;
      const unsubscribe = await this._hass.connection.subscribeMessage((event) => this._dictationEvent(run, event), {
        type: "assist_pipeline/run",
        start_stage: "stt",
        end_stage: "stt",
        pipeline: this._dictationPipeline().id,
        input: { sample_rate: run.context.sampleRate },
      });
      if (this._dictationRun === run) run.unsubscribe = unsubscribe;
      else Promise.resolve(unsubscribe()).catch(() => {});
    } catch (error) {
      this._endDictation(run, error?.name === "NotAllowedError" ? "Allow the microphone for Home Assistant to dictate." : error?.message || "Dictation failed.");
    }
  }

  _dictationAudio(run, chunk) {
    if (run.stopped || this._dictationRun !== run) return;
    if (run.handler === null) run.buffer.push(chunk);
    else this._sendDictation(run, chunk);
  }

  // Binary frames start with the pipeline's handler id; an empty one ends the audio.
  _sendDictation(run, chunk = null) {
    const socket = this._hass.connection.socket;
    if (socket?.readyState !== 1) return this._endDictation(run, "Connection to Home Assistant lost. Try dictating again."); // WebSocket.OPEN
    socket.binaryType = "arraybuffer";
    const data = new Uint8Array(1 + (chunk?.byteLength || 0));
    data[0] = run.handler;
    if (chunk) data.set(new Uint8Array(chunk.buffer, chunk.byteOffset, chunk.byteLength), 1);
    socket.send(data);
  }

  _dictationEvent(run, event) {
    if (this._dictationRun !== run) return;
    if (event.type === "run-start") {
      run.handler = event.data?.runner_data?.stt_binary_handler_id ?? null;
      if (run.handler === null) return this._endDictation(run, "This Assist pipeline does not take audio.");
      for (const chunk of run.buffer.splice(0)) {
        this._sendDictation(run, chunk);
        if (this._dictationRun !== run) return;
      }
      if (run.stopped) this._sendDictation(run);
    } else if (event.type === "stt-vad-end") {
      this._stopDictation();
    } else if (event.type === "stt-end") {
      const caret = this._insertDictation(run, event.data?.stt_output?.text || "");
      this._endDictation(run);
      if (caret !== null) queueMicrotask(() => {
        const field = this.shadowRoot.getElementById("create-request");
        field?.focus();
        field?.setSelectionRange(caret, caret);
      });
    } else if (event.type === "error") {
      this._endDictation(run, event.data?.message || "Dictation failed.");
    } else if (event.type === "run-end") {
      this._endDictation(run);
    }
  }

  // Adds the words where the cursor was; returns the new cursor position.
  _insertDictation(run, text) {
    const state = run.state;
    const words = text.trim();
    if (!words) {
      this._notify("Didn't catch that. Try again.");
      return null;
    }
    const start = Math.min(run.start, state.request.length);
    const before = state.request.slice(0, start);
    const after = state.request.slice(Math.min(Math.max(run.end, start), state.request.length));
    const head = `${before}${before && !/\s$/.test(before) ? " " : ""}${words}`;
    state.request = `${head}${after && !/^\s/.test(after) ? " " : ""}${after}`.slice(0, 2000);
    return Math.min(head.length, state.request.length);
  }

  // Tap stop, or Assist heard a pause: close the mic and wait for the text.
  _stopDictation() {
    const run = this._dictationRun;
    if (!run || run.stopped) return;
    run.stopped = true;
    this._releaseDictation(run);
    if (!run.captureStarted && !run.unsubscribe) return this._endDictation(run);
    if (run.handler !== null) this._sendDictation(run);
    if (this._dictationRun !== run) return;
    run.state.dictation = "writing";
    run.timer = setTimeout(() => this._endDictation(run, "Speech to text took too long. Try again."), 30000);
    this._refreshCreate();
  }

  _releaseDictation(run) {
    run.stream?.getTracks().forEach((track) => track.stop());
    run.context?.close().catch(() => {});
    run.stream = null;
    run.context = null;
  }

  _endDictation(run, error = "") {
    if (this._dictationRun !== run) return;
    this._dictationRun = null;
    clearTimeout(run.timer);
    this._releaseDictation(run);
    if (run.unsubscribe) Promise.resolve(run.unsubscribe()).catch(() => {});
    run.state.dictation = null;
    if (error) this._notify(error, { error: true });
    if (this._createState === run.state) this._refreshCreate();
  }

  _cancelDictation() {
    if (this._dictationRun) this._endDictation(this._dictationRun);
  }

  _openAutoSettings() {
    this._menu = null;
    const { error: _error, follows_queue: _followsQueue, follows_wakes: _followsWakes, ...draft } = structuredClone(this._player?.auto || {});
    this._autoDraft = draft;
    this._openModal("Auto mode", this._autoSettingsBody(), this._autoSettingsActions(), { className: "auto-dialog", subtitle: h(this._frame?.name || "") });
  }

  _refreshAutoSettings() {
    if (this._modal?.className !== "auto-dialog") return;
    this._modal.body = this._autoSettingsBody();
    this._renderPreservingFocus();
  }

  _autoSettingsActions() {
    return `<span class="spacer"></span>${this._player?.end_action === "auto" ? "" : `<button class="btn" data-auto-save="on">Save and turn on</button>`}<button class="btn primary" data-auto-save>Save</button>`;
  }

  _autoSettingsBody() {
    const draft = this._autoDraft;
    const followsWakes = Boolean(this._player?.auto?.follows_wakes);
    const followsQueue = followsWakes || Boolean(this._player?.auto?.follows_queue);
    const sources = draft.sources || [];
    const taken = new Set(sources.map((source) => this._autoSourceKey(source)));
    const options = this._autoSourceOptions().map((option, index) => ({ ...option, index })).filter((option) => !taken.has(this._autoSourceKey(option.source)));
    const groups = [...new Set(options.map((option) => option.group))];
    const seg = (name, value, choices, label) => `<div class="seg" role="radiogroup" aria-label="${h(label)}">${choices.map(([choice, text, disabled]) => `<button role="radio" aria-checked="${choice === value}" class="${choice === value ? "selected" : ""}" data-auto-set="${name}" data-value="${h(JSON.stringify(choice))}" ${disabled ? "disabled" : ""}>${h(text)}</button>`).join("")}</div>`;
    const times = draft.times || [];
    const days = new Set(draft.days || []);
    const intervals = AUTO_INTERVALS.some(([value]) => value === draft.interval) ? AUTO_INTERVALS : [...AUTO_INTERVALS, [draft.interval, this._formatInterval(draft.interval)]];
    const select = (id, value, choices, label) => `<select id="${id}" aria-label="${h(label)}">${choices.map(([choice, text]) => `<option value="${h(choice)}" ${choice === value ? "selected" : ""}>${h(text)}</option>`).join("")}</select>`;
    return `<section class="auto-section"><h3>Sources</h3>
        ${sources.map((source, index) => { const [icon, detail] = this._autoSourceDetail(source); return `<div class="auto-source"><ha-icon icon="${icon}"></ha-icon><div class="row-copy"><b>${h(source.label)}</b><span>${h(detail)}</span></div><div class="seg weight" role="radiogroup" aria-label="How often ${h(source.label)} is picked">${[1, 2, 3].map((weight) => `<button role="radio" aria-checked="${source.weight === weight}" class="${source.weight === weight ? "selected" : ""}" data-auto-weight="${index}:${weight}">${weight}×</button>`).join("")}</div><button class="icon-btn" data-auto-remove="${index}" aria-label="Remove ${h(source.label)}" ${sources.length === 1 ? "disabled" : ""}><ha-icon icon="mdi:close"></ha-icon></button></div>`; }).join("")}
        <div class="auto-line">${sources.length < MAX_AUTO_SOURCES ? `<select id="auto-add-source" aria-label="Add a source"><option value="">Add a source…</option>${groups.map((group) => `<optgroup label="${h(group)}">${options.filter((option) => option.group === group).map((option) => `<option value="${option.index}">${h(option.source.label)}</option>`).join("")}</optgroup>`).join("")}</select>` : ""}</div>
        <p class="auto-hint">Weights set how often each source is picked. To use a gallery folder or search, open it and choose Add to auto mode.</p>
      </section>
      <section class="auto-section"><h3>When to change</h3>
        ${seg("cadence", draft.cadence, [["queue", "Same as queue"], ["interval", "Every…", followsQueue], ["times", "At set times", followsQueue]], "When to change")}
        ${draft.cadence === "queue" && !followsWakes ? `<p class="auto-hint">Follows the queue: every ${h(this._formatInterval(this._player?.interval))}.</p>` : ""}
        ${draft.cadence === "interval" ? `<div class="auto-line"><span class="label">Every</span>${select("auto-interval", draft.interval, intervals, "Change every")}</div>` : ""}
        ${draft.cadence === "times" ? `<div class="auto-line"><span class="label">Times</span>${times.map((value, index) => `<input type="time" data-auto-time="${index}" value="${h(value)}" aria-label="Change time ${index + 1}"><button class="icon-btn" data-auto-remove-time="${index}" aria-label="Remove ${h(value)}" ${times.length === 1 ? "disabled" : ""}><ha-icon icon="mdi:close"></ha-icon></button>`).join("")}<button class="btn small" data-auto-add-time>Add time</button></div>
          <div class="auto-line"><span class="label">Days</span><div class="seg">${WEEKDAYS.map((day) => `<button aria-pressed="${days.has(day)}" class="${days.has(day) ? "selected" : ""}" data-auto-day="${day}">${day[0].toUpperCase()}${day.slice(1)}</button>`).join("")}</div></div>
          <p class="auto-hint">No days selected means every day.</p>` : ""}
        ${followsWakes ? `<p class="auto-hint">This frame sleeps between changes, so auto mode changes at its wakes: ${h(this._wakeSummary(this._player?.wakes?.schedule))}.</p>` : followsQueue ? `<p class="auto-hint">This frame wakes on the queue interval, so auto mode follows it.</p>` : ""}
        <div class="auto-line"><label class="label"><input type="checkbox" id="auto-active" ${draft.active_hours ? "checked" : ""}> Active hours</label>${draft.active_hours ? `<input type="time" id="auto-active-after" value="${h(draft.active_hours.after)}" aria-label="Changes start at"><span>to</span><input type="time" id="auto-active-before" value="${h(draft.active_hours.before)}" aria-label="Changes stop at">` : `<span class="auto-hint">Any time of day</span>`}</div>
      </section>
      <section class="auto-section"><h3>Variety</h3>
        <div class="auto-line"><span class="label">Avoid repeats for</span>${seg("avoid_repeats_days", draft.avoid_repeats_days, AVOID_REPEATS, "Avoid repeats for")}</div>
        <div class="auto-line"><span class="label">Orientation</span>${seg("orientation", draft.orientation, [["prefer", "Prefer matching"], ["strict", "Matching only"]], "Orientation")}</div>
      </section>
      <section class="auto-section"><h3>Look</h3>
        <div class="auto-line"><label class="label" for="auto-caption">Caption strip</label><input type="checkbox" id="auto-caption" ${draft.caption ? "checked" : ""}><span class="auto-hint">Online art only</span></div>
        <div class="auto-line"><label class="label" for="auto-tone">Tone</label>${select("auto-tone", draft.tone, [["soft", "Soft"], ["balanced", "Balanced"], ["vivid", "Vivid"]], "Tone")}</div>
        <div class="auto-line"><label class="label" for="auto-fit">Fit</label>${select("auto-fit", draft.fit || "", [["", "Frame default"], ["cover", "Cover"], ["contain", "Contain"], ["contain_black", "Contain, black bars"]], "Fit")}</div>
        <div class="auto-line"><label class="label" for="auto-overlays">Overlays</label>${select("auto-overlays", draft.overlays, [["inherit", `Inherit from ${this._frame?.name || "frame"}`], ["none", "None"]], "Overlays")}</div>
        <p class="auto-hint">Playlist sources keep each slide's own look.</p>
      </section>`;
  }

  _bindAutoSettings() {
    if (this._modal?.className !== "auto-dialog") return;
    const root = this.shadowRoot;
    const draft = this._autoDraft;
    const on = (selector, event, handler) => root.querySelectorAll(selector).forEach((node) => node.addEventListener(event, () => handler(node)));
    on("[data-auto-set]", "click", (node) => {
      draft[node.dataset.autoSet] = JSON.parse(node.dataset.value);
      if (draft.cadence === "times" && !draft.times?.length) draft.times = ["07:00"];
      this._refreshAutoSettings();
    });
    on("[data-auto-weight]", "click", (node) => { const [index, weight] = node.dataset.autoWeight.split(":").map(Number); draft.sources[index].weight = weight; this._refreshAutoSettings(); });
    on("[data-auto-remove]", "click", (node) => { draft.sources.splice(Number(node.dataset.autoRemove), 1); this._refreshAutoSettings(); });
    on("#auto-add-source", "change", (node) => { const option = this._autoSourceOptions()[Number(node.value)]; if (option) { draft.sources.push({ ...option.source, weight: 1 }); this._refreshAutoSettings(); } });
    on("#auto-interval", "change", (node) => { draft.interval = Number(node.value); });
    on("[data-auto-time]", "change", (node) => { draft.times[Number(node.dataset.autoTime)] = node.value; });
    on("[data-auto-remove-time]", "click", (node) => { draft.times.splice(Number(node.dataset.autoRemoveTime), 1); this._refreshAutoSettings(); });
    on("[data-auto-add-time]", "click", () => { draft.times = [...draft.times, "12:00"]; this._refreshAutoSettings(); });
    on("[data-auto-day]", "click", (node) => { const days = new Set(draft.days); if (!days.delete(node.dataset.autoDay)) days.add(node.dataset.autoDay); draft.days = WEEKDAYS.filter((day) => days.has(day)); this._refreshAutoSettings(); });
    on("#auto-active", "change", (node) => { draft.active_hours = node.checked ? { after: "07:00", before: "23:00", days: [] } : null; this._refreshAutoSettings(); });
    on("#auto-active-after", "change", (node) => { draft.active_hours.after = node.value; });
    on("#auto-active-before", "change", (node) => { draft.active_hours.before = node.value; });
    on("#auto-caption", "change", (node) => { draft.caption = node.checked; });
    on("#auto-tone", "change", (node) => { draft.tone = node.value; });
    on("#auto-fit", "change", (node) => { draft.fit = node.value || null; });
    on("#auto-overlays", "change", (node) => { draft.overlays = node.value; });
    on("[data-auto-save]", "click", (node) => this._saveAutoSettings(node.dataset.autoSave === "on"));
  }

  async _saveAutoSettings(turnOn) {
    const draft = this._autoDraft;
    // Time inputs may report seconds; the backend stores HH:MM.
    const clock = (value) => String(value || "").slice(0, 5);
    const auto = { ...draft, times: draft.times.map(clock).filter(Boolean), active_hours: draft.active_hours && { ...draft.active_hours, after: clock(draft.active_hours.after), before: clock(draft.active_hours.before) } };
    try {
      this._player = await this._api("player/control", this._json({ action: "auto", auto, entry_id: this._selectedFrameId }));
      if (turnOn) this._player = await this._api("player/control", this._json({ action: "end_action", end_action: "auto", entry_id: this._selectedFrameId }));
      this._closeModal();
      this._notify(turnOn ? "Auto mode is on." : "Auto mode settings saved.");
    } catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }

  async _addGalleryToAuto() {
    const sources = this._player?.auto?.sources || [];
    const query = this._query.trim();
    const name = this._sources.find((source) => source.key === this._selectedSource)?.name || this._selectedSource;
    const folder = this._selectedBrowseId ? this._galleryTitle : "";
    const place = this._selectedSource === "saved" ? folder || "My library" : [name, folder].filter(Boolean).join(" · ");
    const source = { kind: "gallery", source: this._selectedSource, browse_id: this._selectedBrowseId || "", query, label: query ? `${place} · “${query}”` : place, weight: 1 };
    if (sources.some((item) => this._autoSourceKey(item) === this._autoSourceKey(source))) return this._notify(`${source.label} is already in auto mode.`);
    if (sources.length >= MAX_AUTO_SOURCES) return this._notify(`Auto mode can mix up to ${MAX_AUTO_SOURCES} sources.`, { error: true });
    try {
      this._player = await this._api("player/control", this._json({ action: "auto", auto: { sources: [...sources, source] }, entry_id: this._selectedFrameId }));
      const running = this._player.end_action === "auto";
      this._notify(`Added ${source.label} to auto mode.`, running ? {} : { action: "Turn on", callback: () => this._setPlayback("end_action", "auto") });
    } catch (error) { this._notify(this._friendlyError(error), { error: true }); }
  }
  async _setPlayback(action, value) { try { this._player = await this._api("player/control", this._json({ action, [action]: value, entry_id: this._selectedFrameId })); this._menu = null; this._render(); return true; } catch (error) { this._notify(this._friendlyError(error), { error: true }); return false; } }
  _toggleShuffle() { return this._setPlayback("shuffle", !this._player?.shuffle); }
  _setInterval(interval) { return this._setPlayback("interval", interval); }
  _customInterval() {
    const value = prompt("Change every how many minutes? (minimum 5)", String((this._player?.interval || 1800) / 60));
    if (value === null) return;
    const minutes = Number(value);
    if (!Number.isInteger(minutes) || minutes < 5 || !Number.isSafeInteger(minutes * 60)) {
      this._notify("Enter a whole number of minutes, at least 5.", { error: true });
      return;
    }
    return this._setInterval(minutes * 60);
  }

  _playbackStatus(player) {
    if (player?.paused && !player.exhausted) return "Paused";
    if (player?.delay) {
      const retry = player.delay.retry_at ? new Date(player.delay.retry_at).toLocaleString(undefined, { hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" }) : null;
      return `${player.delay.message}${retry ? ` Next attempt: ${retry}.` : ""}`;
    }
    if (player?.exhausted) return "Queue finished · picture stays on frame";
    return this._timeLeft(player?.seconds_remaining);
  }


  async _openOverlays() {
    this._menu = null; this._overlaysOpen = true; this._overlayData = null; this._render();
    try { this._overlayData = await this._api(`overlays?entry_id=${encodeURIComponent(this._selectedFrameId)}`); this._overlayDraft = structuredClone(this._overlayData.overlays || []); this._overlaySaved = JSON.stringify(this._overlayDraft); this._selectedOverlayId = this._overlayDraft[0]?.id || null; this._selectedPreview = this._overlayData.preview_thumbnails?.[0]?.id || null; this._render(); }
    catch (error) { this._overlaysOpen = false; this._notify(this._friendlyError(error), { error: true }); }
  }

  _updateOverlay(id, mutate, render = true) { const overlay = this._overlayDraft.find((item) => item.id === id); if (!overlay) return; mutate(overlay); if (render) this._render(); }
  _updateSelected(mutate, render = true) { this._updateOverlay(this._selectedOverlayId, mutate, render); }

  _setAnchor(anchor) {
    const dims = { s: [3,1], m: [5,2], l: [5,3] };
    this._updateSelected((overlay) => { overlay.anchor = anchor; [overlay.w, overlay.h] = dims[overlay.size || "m"]; const col = anchor.includes("left") ? 0 : anchor.includes("right") ? 12 - overlay.w : Math.floor((12 - overlay.w) / 2); const row = anchor.includes("top") ? 0 : anchor.includes("bottom") ? 8 - overlay.h : Math.floor((8 - overlay.h) / 2); overlay.x = col; overlay.y = row; });
  }

  _setOverlaySize(size) { const dims = { s: [3,1], m: [5,2], l: [5,3] }; this._updateSelected((overlay) => { overlay.size = size; [overlay.w, overlay.h] = dims[size]; overlay.x = Math.min(overlay.x, 12 - overlay.w); overlay.y = Math.min(overlay.y, 8 - overlay.h); }); }

  _dragOverlay(event, id, resize) {
    const target = event.currentTarget;
    const canvas = target.closest(".canvas"); const overlay = this._overlayDraft.find((item) => item.id === id); if (!overlay) return; this._selectedOverlayId = id;
    canvas.classList.add("dragging");
    const startX = event.clientX, startY = event.clientY, original = { ...overlay }; target.setPointerCapture(event.pointerId);
    const move = (next) => { const dx = Math.round((next.clientX - startX) / canvas.clientWidth * 12); const dy = Math.round((next.clientY - startY) / canvas.clientHeight * 8); if (resize) { overlay.w = Math.max(1, Math.min(12 - overlay.x, original.w + dx)); overlay.h = Math.max(1, Math.min(8 - overlay.y, original.h + dy)); } else { overlay.x = Math.max(0, Math.min(12 - overlay.w, original.x + dx)); overlay.y = Math.max(0, Math.min(8 - overlay.h, original.y + dy)); } const box = canvas.querySelector(`[data-overlay-box="${CSS.escape(id)}"]`); if (box) { box.style.left = `${overlay.x / 12 * 100}%`; box.style.top = `${overlay.y / 8 * 100}%`; box.style.width = `${overlay.w / 12 * 100}%`; box.style.height = `${overlay.h / 8 * 100}%`; } };
    const up = () => { target.removeEventListener("pointermove", move); target.removeEventListener("pointerup", up); target.removeEventListener("pointercancel", up); canvas.classList.remove("dragging"); this._render(); };
    target.addEventListener("pointermove", move); target.addEventListener("pointerup", up); target.addEventListener("pointercancel", up);
  }

  _newOverlay(type) {
    const id = crypto.randomUUID().replaceAll("-", ""); const entities = this._overlayData.entities || {};
    const sensor = entities.sensor?.[0] || "sensor.temperature";
    const options = type === "clock" ? { format: "%H:%M" } : type === "date" ? { format: "%A, %-d %B" } : type === "todo" ? { entity: entities.todo?.[0] || "todo.todo", max_items: 6, show_title: true } : type === "weather" ? { entity: entities.weather?.[0] || "weather.home", view: "current" } : type === "agenda" ? { entities: [entities.calendar?.[0] || "calendar.home"], days: 3, max_events: 6 } : type === "stat" ? { entity: sensor, precision: 1, trend: false } : type === "gauge" ? { entity: sensor, min: 0, max: 100, thresholds: [] } : type === "text" ? { template: "Text", align: "left", size: "m" } : type === "caption" ? { fields: ["title", "artist", "source"] } : type === "entities" ? { entities: [sensor], max_rows: 6 } : type === "chart" ? { entities: [sensor], hours: 24, style: "line" } : {};
    const geometry = { clock:["top_left","s"], date:["top_left","s"], todo:["bottom_right","l"], agenda:["right","l"], weather:["bottom_left","m"], stat:["top_right","s"], entities:["right","m"], chart:["bottom","l"], gauge:["bottom_right","m"], text:["bottom","m"], caption:["bottom_left","m"] }[type];
    const overlay = { id, type, enabled: true, options, anchor: geometry[0], size: geometry[1], x: 0, y: 0, w: 1, h: 1, plate: "panel", plate_color: "white", text_size: "m", visibility: { mode: "always", from: "00:00", to: "23:59", days: [], entity: null, state: "on", hide_when_empty: true } };
    this._positionOverlay(overlay);
    return overlay;
  }

  _positionOverlay(overlay) {
    const dims = { s: [3,1], m: [5,2], l: [5,3] };
    [overlay.w, overlay.h] = dims[overlay.size || "m"];
    overlay.x = overlay.anchor.includes("left") ? 0 : overlay.anchor.includes("right") ? 12 - overlay.w : Math.floor((12 - overlay.w) / 2);
    overlay.y = overlay.anchor.includes("top") ? 0 : overlay.anchor.includes("bottom") ? 8 - overlay.h : Math.floor((8 - overlay.h) / 2);
  }

  _applyPreset(name) {
    if (OVERLAY_TYPES.includes(name)) { const overlay = this._newOverlay(name); this._overlayDraft.push(overlay); this._selectedOverlayId = overlay.id; this._render(); return; }
    const presets = {
      info: [["clock","bottom_left"],["weather","bottom"],["date","bottom_right"]],
      side: [["agenda","right"],["stat","top_right"]],
      morning: [["clock","top_left"],["weather","top_right"],["agenda","bottom"]],
    };
    for (const [type, anchor] of presets[name] || []) { const overlay = this._newOverlay(type); overlay.anchor = anchor; if (name === "morning") overlay.visibility = { ...overlay.visibility, mode: "times", from: "06:00", to: "09:00", days: ["mon","tue","wed","thu","fri"] }; this._positionOverlay(overlay); if (name === "morning" && type === "agenda") { overlay.w = 10; overlay.x = 1; } this._overlayDraft.push(overlay); }
    this._selectedOverlayId = this._overlayDraft.at(-1)?.id || null; this._render();
  }

  async _saveOverlays() { try { const entryId = this._selectedFrameId; this._overlayData = await this._api("overlays", this._json({ action: "save", entry_id: entryId, overlays: this._overlayDraft })); this._overlayDraft = structuredClone(this._overlayData.overlays || []); const overlays = structuredClone(this._overlayDraft); const frameName = this._frames.find((frame) => frame.id === entryId)?.name || this._frame.name; this._overlaySaved = JSON.stringify(this._overlayDraft); this._overlaysOpen = false; await this._loadPlayer(false); this._notify("Overlays saved. They will appear on the next picture change.", { action: "Apply now", callback: () => this._applyOverlaysNow(entryId, overlays, frameName) }); this._render(); } catch (error) { this._notify(this._friendlyError(error), { error: true }); } }
  async _applyOverlaysNow(entryId, overlays, frameName) { try { await this._api("overlays", this._json({ action: "save", entry_id: entryId, overlays, apply_now: true })); this._notify(`Sending to ${frameName}. The panel takes about 30 seconds.`); } catch (error) { this._notify(this._friendlyError(error), { error: true }); } }
  _overlaysDirty() { return JSON.stringify(this._overlayDraft) !== this._overlaySaved; }
  _closeOverlayEditor() { this._overlaysOpen = false; this._overlayData = null; this._overlayDraft = []; this._overlaySaved = "[]"; }
  _discardOverlays() { this._closeOverlayEditor(); this._render(); }
  _requestCloseOverlays() { if (this._overlaysDirty() && !confirm("Discard unsaved overlay changes?")) return; this._discardOverlays(); }
  async _copyOverlays() { const target = this._frames.find((frame) => frame.id !== this._selectedFrameId); if (!target) return; if (!confirm(`Replace overlays on ${target.name}?`)) return; try { await this._api("overlays", this._json({ action: "copy", entry_id: this._selectedFrameId, target_entry_id: target.id })); this._notify(`Copied overlays to ${target.name}.`); } catch (error) { this._notify(this._friendlyError(error), { error: true }); } }

  _openModal(title, body, actions = "", options = {}) { if (options.className !== "detail-dialog") this._disposeDetailPreview(); if (!options.className?.includes("create-dialog")) this._cancelDictation(); this._modal = { title, body, actions, ...options }; this._render(); queueMicrotask(() => this.shadowRoot.querySelector(".dialog button, .dialog input, .dialog select")?.focus()); }
  // `onClose` runs after any close (button, Escape, Save), e.g. to reopen Create.
  _closeModal() { const onClose = this._modal?.onClose; this._cancelDictation(); this._disposeDetailPreview(); this._detailGeneration += 1; this._modal = null; this._detail = null; this._render(); this._modalTrigger?.focus?.(); this._modalTrigger = null; onClose?.(); }

  _trapModalFocus(event) {
    const focusable = [...this.shadowRoot.querySelectorAll(".dialog button:not([disabled]), .dialog input:not([disabled]), .dialog select:not([disabled]), .dialog textarea:not([disabled]), .dialog a[href]")];
    if (!focusable.length) return;
    const first = focusable[0], last = focusable.at(-1), active = this.shadowRoot.activeElement;
    if (event.shiftKey && active === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && active === last) { event.preventDefault(); first.focus(); }
  }

  _notify(text, { error = false, action = null, callback = null } = {}) {
    clearTimeout(this._toastTimer); this._toast = { text, error, action, callback }; this._render();
    if (!error) this._toastTimer = setTimeout(() => { this._toast = null; this._render(); }, action === "Undo" ? 8000 : 4000);
  }

  _friendlyError(error) {
    const message = error?.message || String(error);
    if (/too large|buffer/i.test(message)) return "That picture is too large for the frame buffer.";
    if (/upload|answer|connect|unreachable/i.test(message)) return `${this._frame?.name || "The frame"} did not answer. Check the frame before trying again.`;
    return message;
  }

  _formatInterval(seconds) {
    if (!seconds) return ""; if (seconds < 3600) return `${Math.round(seconds / 60)} min`; if (seconds === 86400) return "once a day"; const hours = seconds / 3600; return `${hours} ${hours === 1 ? "hour" : "hours"}`;
  }
  async _openBackendStatus() {
    this._menu = null;
    await this._loadBackendStatus(true);
  }

  async _loadBackendStatus(open = false) {
    const entryId = this._selectedFrameId;
    let status;
    try { status = await this._api(`backend/status/${encodeURIComponent(entryId)}`); } catch (error) {
      if (open) this._notify(this._friendlyError(error), { error: true });
      return;
    }
    if (entryId !== this._selectedFrameId) return;
    this._backendStatus = status;
    if (open) {
      this._openModal("Local backend", this._backendBody(), this._backendActions(), { className: "auto-dialog backend-dialog", subtitle: h(`${this._frame?.name || ""} · companion delivery`) });
    } else if (this._modal?.className?.includes("backend-dialog")) {
      const body = this._backendBody();
      if (body === this._modal.body) return;
      const scroll = this.shadowRoot.querySelector(".dialog-body")?.scrollTop || 0;
      this._modal.body = body;
      this._renderPreservingFocus();
      const node = this.shadowRoot.querySelector(".dialog-body");
      if (node) node.scrollTop = scroll;
    }
  }

  _backendActions() {
    return `<button class="btn" data-options>Connection settings</button><span class="spacer"></span><button class="btn" data-backend-creations>Open Creations</button>`;
  }

  _backendBody() {
    const status = this._backendStatus || {};
    const clock = (iso) => this._clockTime(iso);
    const tile = (label, value, detail, { dot = null, alert = false } = {}) => `<div class="backend-tile${alert ? " alert" : ""}"><small>${dot === null ? "" : `<span class="dot ${dot}"></span>`}${h(label)}</small><b>${h(value)}</b><span>${h(detail)}</span></div>`;
    const companion = status.online === false
      ? tile("Companion", "Offline", "Retrying every minute", { dot: "offline", alert: true })
      : status.online
        ? tile("Companion", "Connected", status.checked_at ? `Checked ${clock(status.checked_at)}` : "", { dot: "online" })
        : tile("Companion", "Not checked yet", "Checks every minute", { dot: "" });
    const seen = [status.last_seen ? `Last poll ${clock(status.last_seen)}` : "No poll yet", status.battery != null ? `${status.battery}%` : ""].filter(Boolean).join(" · ");
    const frame = status.missed_wake
      ? tile("Frame", "Missed its wake", `Expected ${clock(status.missed_wake)} · ${seen}`, { alert: true })
      : tile("Frame", (this._player?.frame ?? this._frame)?.online ? "Awake" : "Asleep", seen);
    const wake = status.next_wake
      ? tile("Next wake", clock(status.next_wake), this._untilLabel(status.next_wake))
      : tile("Next wake", "Not scheduled", "Set when a picture is queued");
    const preview = this._player?.preview;
    const handoff = preview && ["waiting", "served", "expired", "unavailable"].includes(preview.status)
      ? `<section class="auto-section"><h3>${preview.status === "waiting" ? "Waiting on the frame" : "Last handoff"}</h3><div class="backend-pending">${preview.thumbnail_url ? `<img ${this._imageAttrs(preview.thumbnail_url, "")}>` : ""}<div class="row-copy"><b>${h(preview.title)}</b><div class="backend-steps">${preview.handed_off_at ? `<span class="done">Handed off ${h(clock(preview.handed_off_at))}</span>` : ""}<span>${h(this._previewMeta(preview))}</span></div></div></div></section>`
      : "";
    const modes = Object.fromEntries(VOICE_MODES);
    const pills = { served: ["Served", "ok"], ready: ["Ready", "active"], working: ["Working", "active"], forwarded: ["Sent to Fraimic", "active"], failed: ["Failed", "error"], uncertain: ["Uncertain", "warn"], unavailable: ["Unavailable", "warn"], unknown: ["Unknown", "warn"] };
    const requests = (status.requests || []).map((request) => {
      const [label, tone] = pills[request.status] || [request.status, ""];
      const meta = request.status === "uncertain" ? "May have finished. It will not run again by itself."
        : request.status === "unknown" ? "No download status from the companion."
        : request.status === "unavailable" ? "The download is no longer available."
        : request.status === "failed" ? "The voice request failed."
        : [modes[request.mode], request.style, request.cost != null ? usd(request.cost) : ""].filter(Boolean).join(" · ");
      const what = request.transcript ? `“${request.transcript}”` : request.mode === "fixed" ? "Fixed picture" : request.mode === "fraimic" ? "Recording sent to Fraimic" : "No transcript";
      const inner = `<time>${h(clock(request.created))}</time><div class="row-copy"><b>${h(what)}</b><span>${h(meta)}</span></div><span class="status-pill ${tone}">${h(label)}</span>`;
      return request.image_id ? `<button class="voice-request" data-detail="saved:${h(request.image_id)}" aria-label="Open the picture for ${h(what)}">${inner}</button>` : `<div class="voice-request">${inner}</div>`;
    }).join("");
    const mode = status.voice_mode ? `<p class="auto-hint">Voice button: ${h(modes[status.voice_mode] || status.voice_mode)} · <button class="link-btn" data-ai-settings>Change in AI art</button></p>` : "";
    const history = status.voice_recovering
      ? `<p class="auto-hint">New voice requests are paused while Home Assistant restores the history. Picture playback and downloads of completed results can continue.</p>`
      : requests || `<p class="auto-hint">No voice requests in the last 24 hours.</p>`;
    return `<section class="auto-section"><div class="backend-tiles">${companion}${frame}${wake}</div></section>
      ${handoff}
      <section class="auto-section"><h3>Voice requests</h3>${mode}<div>${history}</div></section>`;
  }

  _untilLabel(iso) {
    const minutes = Math.round((new Date(iso) - Date.now()) / 60000);
    if (minutes < 1) return "Due now";
    return minutes < 90 ? `In ${minutes} min` : `In ${Math.round(minutes / 60)} h`;
  }

  // The local backend owns redraws and sleep, so LAN commands are refused.
  _lanCommands() { return (this._player?.frame ?? this._frame)?.delivery !== "backend"; }

  _clockTime(iso) {
    const date = new Date(iso);
    const today = date.toDateString() === new Date().toDateString();
    return date.toLocaleString(undefined, today ? { hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" });
  }

  // How far a picture that the panel has not confirmed has got.
  _previewMeta(preview) {
    if (!preview) return "Now showing";
    if (preview.status === "sending") return `Sending to ${this._frame?.name || "frame"}`;
    if (preview.status === "served") return `Served ${this._clockTime(preview.served_at)} · display unconfirmed`;
    if (preview.status === "expired") return "Delivery expired · no longer available to the frame";
    if (preview.status === "unavailable") return "Delivery unavailable · no longer offered to the frame";
    if (preview.status === "waiting") return preview.next_wake ? `Waiting for next wake at ${this._clockTime(preview.next_wake)}` : "Waiting for the frame to wake";
    return "Sent via cloud · display unconfirmed";
  }

  _lastSeenMinutes(timestamp) { return Math.max(0, Math.round((Date.now() / 1000 - Number(timestamp || Date.now() / 1000)) / 60)); }
  _timeLeft(seconds) { if (seconds == null) return ""; if (seconds < 60) return "less than a minute left"; if (seconds < 3600) return `${Math.ceil(seconds / 60)} min left`; const hours = Math.floor(seconds / 3600), minutes = Math.ceil((seconds % 3600) / 60); return `${hours} h${minutes ? ` ${minutes} min` : ""} left`; }

  _safeHref(value) {
    if (!value) return null;
    try {
      const url = new URL(value, window.location.origin);
      return ["http:", "https:"].includes(url.protocol) ? url.href : null;
    } catch (_error) { return null; }
  }

  _imageAttrs(url, alt) {
    if (!url) return `alt="${h(alt)}"`;
    if (url.startsWith("/api/")) {
      const signed = this._cachedSignedPath(url);
      return signed ? `src="${h(signed)}" alt="${h(alt)}"` : `data-path="${h(url)}" alt="${h(alt)}"`;
    }
    return `src="${h(url)}" alt="${h(alt)}"`;
  }

  _cachedSignedPath(path) {
    const cached = this._signedPaths.get(path);
    if (!cached) return null;
    if (cached.expiresAt <= Date.now()) { this._signedPaths.delete(path); return null; }
    return cached.path;
  }

  async _signImages() {
    const images = [...this.shadowRoot.querySelectorAll("img")];
    for (const img of images) {
      img.addEventListener("error", () => img.classList.add("image-failed"), { once: true });
      if (img.complete && img.currentSrc && !img.naturalWidth) img.classList.add("image-failed");
    }
    this._imageObserver?.disconnect();
    const nodes = images.filter((img) => img.matches("[data-path]:not([data-signing])"));
    if (!("IntersectionObserver" in window)) {
      await Promise.all(nodes.map((img) => this._signImage(img)));
      return;
    }
    this._imageObserver ||= new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        this._imageObserver.unobserve(entry.target);
        this._signImage(entry.target);
      }
    }, { rootMargin: "600px 0px" });
    for (const img of nodes) {
      const cached = this._cachedSignedPath(img.dataset.path);
      if (cached) img.src = cached;
      else this._imageObserver.observe(img);
    }
  }

  async _signImage(img) {
    const path = img.dataset.path;
    if (!path || img.dataset.signing) return;
    img.dataset.signing = "true";
    const cached = this._cachedSignedPath(path);
    if (cached) { if (img.isConnected) img.src = cached; return; }
    try {
      let pending = this._signedPathPromises.get(path);
      if (!pending) {
        pending = this._hass.callWS({ type: "auth/sign_path", path, expires: 3600 })
          .then((result) => {
            if (!result.path) throw new Error("Missing signed image path");
            this._signedPaths.set(path, { path: result.path, expiresAt: Date.now() + 55 * 60 * 1000 });
            if (this._signedPaths.size > SIGNED_PATH_LIMIT) this._signedPaths.delete(this._signedPaths.keys().next().value);
            return result.path;
          })
          .finally(() => this._signedPathPromises.delete(path));
        this._signedPathPromises.set(path, pending);
      }
      const signed = await pending;
      if (img.isConnected && img.dataset.path === path) img.src = signed;
    } catch (_error) {
      delete img.dataset.signing;
      if (img.isConnected && img.dataset.path === path) img.dispatchEvent(new Event("error"));
    }
  }
}

customElements.define("fraimic-panel-v2", FraimicPanel);
