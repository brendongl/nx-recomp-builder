// nx-recomp-builder page: reads the builder's state once a second and sends what you press.
"use strict";
const KEY = new URLSearchParams(location.search).get("k") || "";
const $ = (id) => document.getElementById(id);
let S = null;
let editing = new Set();

async function api(path, body) {
  const r = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-Key": KEY, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error("builder answered " + r.status);
  return r.json();
}

const gb = (b) => (b / 1e9).toFixed(b >= 1e10 ? 0 : 1) + " GB";
const clock = (s) => {
  s = Math.max(0, Math.round(s));
  const m = Math.floor(s / 60), r = s % 60;
  return m ? `${m} min ${String(r).padStart(2, "0")} s` : `${r} s`;
};
function text(id, value) { const el = $(id); if (el.textContent !== value) el.textContent = value; }
function setInput(id, value) { if (!editing.has(id) && document.activeElement !== $(id)) $(id).value = value || ""; }

function tree(game, steps, result) {
  const done = (id) => steps.find((s) => s.id === id)?.state === "done" || !!result;
  const parts = game.sd_folder.split("/");
  const rows = [];
  parts.forEach((p, i) => rows.push({ t: p + "/", d: Math.min(i, 2), on: done("finish") || done("unpack") }));
  const depth = Math.min(parts.length, 2);
  rows.push({ t: game.nro, d: depth, on: done("finish") });
  rows.push({ t: "game/", d: depth, on: done("unpack") });
  const ul = $("tree");
  const html = rows.map((r) => `<li class="d${r.d}${r.on ? " on" : ""}">${r.t.replace(/</g, "&lt;")}</li>`).join("");
  if (ul.innerHTML !== html) ul.innerHTML = html;
}

function render(s) {
  S = s;
  const g = s.game;
  document.documentElement.style.setProperty("--accent", g.accent);
  document.documentElement.style.setProperty("--accent-ink", g.accent_ink);
  document.title = `${g.name}: Switch builder`;
  text("title", g.name);
  text("kicker", "Your disc, built for Switch");
  text("meta", `builder ${s.version} · ${s.system} · ${s.jobs} compiler jobs`);
  text("sdBrand", "SD card");
  text("discHelp", `The ${g.disc_system ? g.disc_system + " " : ""}disc of ${g.name} (${g.editions.join(", ")}): a disc image (.iso), a .7z with the image in it, or the folder it was unpacked into. Nothing from the disc leaves this computer.`);
  text("buildHelp", `About ${Math.round(s.need_free_gb)} GB of free space is needed. The first build downloads devkitPro's Switch compiler (about 120 MB) from devkitPro and then compiles the game; on a typical PC that takes 15 to 45 minutes. Stop at any time: Build carries on where it was.`);

  setInput("disc", s.disc);
  const dn = s.disc_note || {};
  const note = $("discNote");
  note.textContent = dn.text || "";
  note.className = "note" + (dn.text ? (dn.ok ? " ok" : " bad") : "");

  // steps
  const ol = $("steps");
  if (ol.children.length !== s.steps.length) {
    ol.innerHTML = s.steps.map((st) => `<li data-id="${st.id}"><span class="mark" aria-hidden="true"></span><span class="name"></span><span class="info"></span><div class="bar"><i></i></div></li>`).join("");
  }
  let total = 0;
  s.steps.forEach((st, i) => {
    const li = ol.children[i];
    li.className = st.state;
    li.querySelector(".name").textContent = st.title;
    let info = st.note || "";
    if (st.state === "done") info = st.seconds != null ? clock(st.seconds) : "done";
    if (st.state === "failed") info = "stopped here";
    li.querySelector(".info").textContent = info;
    const p = st.state === "done" ? 1 : st.progress || 0;
    li.querySelector(".bar").hidden = st.state !== "running";
    li.querySelector(".bar i").style.width = (p * 100).toFixed(1) + "%";
    total += p;
  });
  const b = s.build;
  const running = b.state === "running" || b.state === "stopping";
  $("build").disabled = running || !s.disc || s.copy.state === "running" || s.send.state === "running";
  $("build").textContent = b.state === "stopped" || b.state === "failed" ? "Carry on building" : s.result && !running ? "Build again" : "Build";
  $("stop").hidden = !running;
  $("stop").disabled = b.state === "stopping";
  text("elapsed", running && b.started ? clock(s.now - b.started) : b.state === "done" && b.ended ? `finished in ${clock(b.ended - b.started)}` : "");
  $("buildAlert").hidden = !(b.state === "failed" || b.state === "stopped") || !b.message;
  text("buildMsg", b.message || "");
  text("buildHint", b.hint || "");
  $("pickDisc").disabled = $("pickFolder").disabled = !s.can_browse || running;

  // the card
  const frac = s.result && !running ? 1 : total / s.steps.length;
  $("sdFill").style.height = (frac * 12).toFixed(2) + "%";
  tree(g, s.steps, s.result && !running ? s.result : null);
  text("sdCaption", s.result && !running
    ? `Built ${s.result.built}: ${s.result.files} files, ${gb(s.result.bytes)}. Copy the switch folder to the root of your SD card.`
    : running ? "Building. The folder fills in as each part is ready." : "Nothing built yet. The folder above is what you will copy to your SD card.");

  // putting it on the Switch
  const ready = !!s.result && !running;
  $("putLocked").hidden = ready;
  $("putBody").hidden = !ready;
  $("putPanel").classList.toggle("dim", !ready);
  setInput("dest", s.copy.dest);
  setInput("host", s.send.host);
  setInput("port", s.send.port);
  setInput("user", s.send.user);
  const c = s.copy, copying = c.state === "running" || c.state === "stopping";
  $("copy").hidden = copying; $("copyStop").hidden = !copying;
  $("pickSd").disabled = !s.can_browse || copying;
  $("copyBar").hidden = !copying;
  $("copyBar").querySelector("i").style.width = c.total ? (100 * c.done / c.total).toFixed(1) + "%" : "0";
  const cn = $("copyNote");
  cn.textContent = copying ? `${gb(c.done)} of ${gb(c.total)} · ${c.file}` : [c.message, c.hint].filter(Boolean).join(" ");
  cn.className = "note" + (c.state === "done" ? " ok" : c.state === "failed" ? " bad" : "");
  const t = s.send, sending = t.state === "running" || t.state === "stopping";
  $("send").hidden = sending; $("sendStop").hidden = !sending;
  $("sendBar").hidden = !sending;
  $("sendBar").querySelector("i").style.width = t.total ? (100 * t.sent / t.total).toFixed(1) + "%" : "0";
  const sn = $("sendNote");
  sn.textContent = sending ? `${gb(t.sent)} of ${gb(t.total)} · ${t.file}` : [t.message, t.hint].filter(Boolean).join(" ");
  sn.className = "note" + (t.state === "done" ? " ok" : t.state === "failed" ? " bad" : "");
  text("launch", g.launch || `On the Switch, open the homebrew menu from a game (hold R while starting it) and choose ${g.name}.`);

  // log
  const log = $("log");
  const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 20;
  const joined = s.log.join("\n");
  if (log.textContent !== joined) {
    log.textContent = joined;
    if (atEnd) log.scrollTop = log.scrollHeight;
  }
  $("logLink").href = "/api/log?k=" + encodeURIComponent(KEY);

  // credits, once
  if (!$("credits").dataset.done && g.credits) {
    $("credits").innerHTML = "";
    g.credits.split("\n\n").forEach((para) => { const p = document.createElement("p"); p.textContent = para; $("credits").appendChild(p); });
    if (g.repo) { const p = document.createElement("p"); const a = document.createElement("a"); a.href = g.repo; a.textContent = g.repo; a.target = "_blank"; a.rel = "noreferrer"; p.append("Source: ", a); $("credits").appendChild(p); }
    $("credits").dataset.done = "1";
  }
}

async function tick() {
  try { render(await api("/api/state")); }
  catch (e) { text("meta", "The builder window was closed. Start the builder again to carry on."); }
}

function act(path, body) { return api(path, body || {}).then(render).catch(() => {}); }

$("pickDisc").onclick = () => act("/api/browse", { kind: "disc" });
$("pickFolder").onclick = () => act("/api/browse", { kind: "folder" });
$("pickSd").onclick = () => act("/api/browse", { kind: "sd" });
for (const id of ["disc", "dest", "host", "port", "user"]) {
  $(id).addEventListener("input", () => editing.add(id));
  $(id).addEventListener("change", () => {
    editing.delete(id);
    if (id === "disc") act("/api/disc", { path: $("disc").value });
  });
}
$("build").onclick = () => act("/api/disc", { path: $("disc").value }).then(() => act("/api/build"));
$("stop").onclick = () => act("/api/stop");
$("copy").onclick = () => { editing.delete("dest"); act("/api/copy", { dest: $("dest").value }); };
$("copyStop").onclick = () => act("/api/copy-stop");
$("send").onclick = () => {
  ["host", "port", "user"].forEach((i) => editing.delete(i));
  act("/api/send", { host: $("host").value, port: $("port").value, user: $("user").value, password: $("password").value });
};
$("sendStop").onclick = () => act("/api/send-stop");
$("openOut").onclick = () => act("/api/open");

tick();
setInterval(tick, 1000);
