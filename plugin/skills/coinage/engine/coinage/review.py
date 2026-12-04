"""Self-contained HTML review page. Marks are kept in the browser and copied back to Claude as feedback text."""

from __future__ import annotations

import html
import json
from pathlib import Path

from . import rank
from .evolve import REASONS
from .store import Project

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Coinage review</title>
<style>
:root{--bg:#f7f6f2;--card:#fff;--ink:#1d1c1a;--mute:#6b6862;--line:#e3e0d8;--accent:#8a5a00;--good:#2f7d4a;
--warn:#a8580a;--bad:#a33a2a;--chip:#efece4}
@media (prefers-color-scheme:dark){:root{--bg:#161513;--card:#1f1e1b;--ink:#ece9e2;--mute:#9b978e;--line:#34322d;
--accent:#e0a83c;--good:#6cc08a;--warn:#e39a4e;--bad:#e2725f;--chip:#2a2925}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 system-ui,sans-serif}
header{padding:20px 16px 8px;max-width:1200px;margin:auto}h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--mute);font-size:13px}
.bar{position:sticky;top:0;z-index:2;background:var(--bg);border-bottom:1px solid var(--line);padding:10px 16px}
.bar>div{max-width:1200px;margin:auto;display:flex;flex-wrap:wrap;gap:8px;align-items:center}
input,select,button,textarea{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);
border-radius:8px;padding:6px 10px}button{cursor:pointer}button.primary{background:var(--accent);color:#fff;border:0}
main{max-width:1200px;margin:auto;padding:12px 16px 120px}
.row{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin:8px 0;
display:grid;grid-template-columns:minmax(150px,1.2fr) 2.4fr auto;gap:12px;align-items:start}
.row.favorite{border-color:var(--accent);box-shadow:0 0 0 1px var(--accent)}.row.reject{opacity:.45}
.name{font-size:22px;font-weight:650;letter-spacing:.2px}.id{color:var(--mute);font-size:12px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:2px 0 6px}.chip{background:var(--chip);border-radius:999px;
padding:1px 9px;font-size:12.5px}.chip b{font-weight:650}
.good{color:var(--good)}.warn{color:var(--warn)}.bad{color:var(--bad)}
.detail{color:var(--mute);font-size:13px}.detail p{margin:3px 0}
.acts{display:flex;flex-direction:column;gap:6px;min-width:150px}.acts button.on{background:var(--accent);color:#fff;border:0}
.out{position:fixed;left:0;right:0;bottom:0;background:var(--card);border-top:1px solid var(--line);padding:10px 16px}
.out>div{max-width:1200px;margin:auto;display:flex;gap:8px;align-items:center}textarea{flex:1;height:48px}
@media (max-width:760px){.row{grid-template-columns:1fr}.acts{flex-direction:row;flex-wrap:wrap}}
</style></head><body>
<header><h1>__TITLE__</h1><div class="sub">__SUB__</div></header>
<div class="bar"><div>
<input id="q" placeholder="Search names" size="16">
<select id="st"><option value="">All statuses</option><option>scored</option><option>shortlisted</option>
<option>favorite</option><option>rejected</option></select>
<select id="sort"><option value="sort_key">Sort: overall</option><option value="creative">Creative</option>
<option value="slop">Least slop</option><option value="availability">Availability</option>
<option value="preference">Your taste</option><option value="name">A-Z</option></select>
<label class="sub"><input type="checkbox" id="hideslop"> hide slop over 50</label>
<span class="sub" id="count"></span></div></div>
<main id="list"></main>
<div class="out"><div><textarea id="fb" readonly placeholder="Your marks appear here as feedback for Claude."></textarea>
<button class="primary" id="copy">Copy feedback</button><button id="reset">Clear marks</button></div></div>
<script>
const DATA = __DATA__, REASONS = __REASONS__, KEY = "coinage:" + __SLUG__;
let marks = {};
try { marks = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch (e) {}
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(marks)); } catch (e) {} ; renderOut(); };
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const tone = (v, good, bad, rev) => v == null ? "" : (rev ? (v <= good ? "good" : v >= bad ? "bad" : "warn")
  : (v >= good ? "good" : v <= bad ? "bad" : "warn"));
function domainLine(ds) {
  if (!ds.length) return "domains not checked";
  return ds.map(d => `${esc(d.domain)}: <span class="${/available/.test(d.status) ? "good"
    : d.status === "unknown" ? "warn" : "bad"}">${esc(d.status.replace(/_/g, " "))}</span>`).join(" | ");
}
function row(c) {
  const m = marks[c.id] || {};
  const crit = c.critique ? `<p><b>${esc(c.critique.verdict)}</b> ${esc(c.critique.strengths)}</p>
    <p>${esc(c.critique.weaknesses)}</p><p>${esc(c.critique.tradeoffs)}</p>` : "";
  return `<div class="row ${m.action || ""}" data-id="${c.id}">
  <div><div class="name">${esc(c.name)}</div><div class="id">#${c.id} | round ${c.round} | ${esc(c.strategy)}${c.direction ? " | " + esc(c.direction) : ""}</div></div>
  <div><div class="chips">
   <span class="chip">creative <b class="${tone(c.creative, 70, 50)}">${c.creative ?? "–"}</b></span>
   <span class="chip">slop <b class="${tone(c.slop, 30, 55, true)}">${c.slop ?? "–"}</b></span>
   <span class="chip">taste <b>${c.preference ?? "–"}</b></span>
   <span class="chip">availability <b class="${tone(c.availability, 60, 20)}">${c.availability ?? "–"}</b></span>
   <span class="chip">collision <b class="${c.collision === "high" ? "bad" : c.collision === "medium" ? "warn" : ""}">${esc(c.collision)}</b></span>
   ${c.convergence > 1 ? `<span class="chip" title="Isolated generators that produced this name">found by <b class="${c.convergence >= 3 ? "warn" : ""}">${c.convergence}</b></span>` : ""}
  </div><div class="detail">
   ${c.rationale ? `<p>${esc(c.rationale)}</p>` : ""}
   ${c.sources.length ? `<p>from: ${esc(c.sources.join(", "))}</p>` : ""}
   ${c.warnings ? `<p class="bad">${esc(c.warnings)}</p>` : ""}
   ${c.slop_flags ? `<p class="warn">slop flags: ${esc(c.slop_flags)}</p>` : ""}
   <p>${domainLine(c.domains)}</p>${crit}</div></div>
  <div class="acts">
   <button data-a="favorite" class="${m.action === "favorite" ? "on" : ""}">★ Favorite</button>
   <button data-a="shortlist" class="${m.action === "shortlist" ? "on" : ""}">✓ Shortlist</button>
   <select data-r>${["<option value=''>✗ Reject…</option>"].concat(REASONS.map(r =>
     `<option ${m.reason === r ? "selected" : ""} value="${r}">${r.replace(/_/g, " ")}</option>`)).join("")}</select>
   <input data-n placeholder="note" value="${esc(m.note || "")}">
  </div></div>`;
}
function render() {
  const q = document.getElementById("q").value.toLowerCase(), st = document.getElementById("st").value;
  const key = document.getElementById("sort").value, hide = document.getElementById("hideslop").checked;
  let rows = DATA.filter(c => (!q || c.name.toLowerCase().includes(q)) && (!st || c.status === st)
    && (!hide || (c.slop ?? 0) <= 50));
  rows.sort((a, b) => key === "name" ? a.name.localeCompare(b.name) : key === "slop" ? (a.slop ?? 99) - (b.slop ?? 99)
    : (b[key] ?? -999) - (a[key] ?? -999));
  document.getElementById("list").innerHTML = rows.map(row).join("");
  document.getElementById("count").textContent = rows.length + " of " + DATA.length;
}
function renderOut() {
  const lines = [];
  for (const [id, m] of Object.entries(marks)) {
    if (m.action === "reject") lines.push(`reject ${id} ${m.reason || ""}${m.note ? ": " + m.note : ""}`.trim());
    else if (m.action) lines.push(`${m.action} ${id}${m.note ? ": " + m.note : ""}`);
    else if (m.note) lines.push(`note ${id}: ${m.note}`);
  }
  document.getElementById("fb").value = lines.length ? "coinage-feedback\\n" + lines.join("\\n") : "";
}
document.getElementById("list").addEventListener("click", e => {
  const b = e.target.closest("button[data-a]"); if (!b) return;
  const id = b.closest(".row").dataset.id, m = marks[id] || {};
  m.action = m.action === b.dataset.a ? undefined : b.dataset.a; delete m.reason; marks[id] = m; save(); render();
});
document.getElementById("list").addEventListener("change", e => {
  const id = e.target.closest(".row")?.dataset.id; if (!id) return; const m = marks[id] || {};
  if (e.target.matches("[data-r]")) { m.action = e.target.value ? "reject" : undefined; m.reason = e.target.value; }
  if (e.target.matches("[data-n]")) m.note = e.target.value.replace(/:/g, " -");
  marks[id] = m; save(); render();
});
["q", "st", "sort", "hideslop"].forEach(i => document.getElementById(i).addEventListener("input", render));
document.getElementById("copy").onclick = async () => {
  const t = document.getElementById("fb"); try { await navigator.clipboard.writeText(t.value); }
  catch (e) { t.select(); document.execCommand("copy"); } };
document.getElementById("reset").onclick = () => { if (confirm("Clear all marks?")) { marks = {}; save(); render(); } };
render(); renderOut();
</script></body></html>"""


def write(project: Project, out: Path | None = None, statuses: tuple[str, ...] = (
        "scored", "shortlisted", "favorite", "rejected"), current_round: bool = True) -> Path:
    """Write review.html for the project and return its path."""
    board = rank.leaderboard(project, statuses, current_round=current_round)
    keep = ("id", "name", "strategy", "round", "status", "creative", "slop", "preference", "availability",
            "collision", "rationale", "sources", "slop_flags", "warnings", "domains", "critique", "sort_key",
            "convergence", "direction")
    data = [{k: r.get(k) for k in keep} for r in board]
    for d in data:
        d["domains"] = [{k: x[k] for k in ("domain", "status")} for x in d["domains"]]
        if d["critique"]:
            d["critique"] = {k: d["critique"].get(k) for k in ("verdict", "strengths", "weaknesses", "tradeoffs")}
    brief = project.brief()
    page = (PAGE.replace("__TITLE__", html.escape(f"Coinage | {brief.get('title') or project.slug}"))
            .replace("__SUB__", html.escape(f"Round {project.round} | {len(data)} names | "
                                            f"{brief.get('product', '')[:140]}"))
            .replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
            .replace("__REASONS__", json.dumps(list(REASONS)))
            .replace("__SLUG__", json.dumps(project.slug)))
    path = out or project.path / "review.html"
    path.write_text(page, encoding="utf-8")
    return path
