// Draws the pages from what the server says (`lab`) and what you picked here (`my`). Every change ends in draw().
let lab = null;
let lost = false;
const my = { tab: "scene", scene: null, sel: null, kept: null, split: 50, zoom: false, big: false, paused: false, sort: false, note: "", closed: false };

const $ = (id) => document.getElementById(id);

// el("button.main", {onclick}, "text", child...) makes one element
function el(what, props = {}, ...children) {
  const [tag, ...classes] = what.split(".");
  const node = document.createElement(tag);
  node.className = classes.join(" ");
  for (const [k, v] of Object.entries(props)) {
    if (k in node) node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}
const button = (kind, label, onclick, props = {}) => el(`button${kind}`, { onclick, ...props }, label);

// Server

async function call(path, body) {
  const answer = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "X-Look-Lab": "1" }, body: JSON.stringify(body),
  });
  const data = await answer.json();
  if (data.error) throw new Error(data.error);
  return data;
}

function take(data) {
  const before = JSON.stringify(lab);
  // A new version invalidates the pending edit, even when IDs happen to match.
  if (lab && lab.saveVersion !== data.saveVersion) {
    my.kept = [...data.saved];
    my.note = "Settings changed. Review the refreshed list before saving.";
  }
  lab = data;
  if (!lab.scenes.some((s) => s.id === my.scene)) my.scene = lab.scenes[0]?.id ?? null;
  if (!lab.settings.some((s) => s.id === my.sel)) my.sel = (lab.settings.find((s) => s.limited) ?? lab.settings[0])?.id ?? null;
  my.kept ??= [...lab.saved];
  my.kept = my.kept.filter((id) => !id.includes("/") || look(id)); // a chosen value that isn't in the list anymore
  return before !== JSON.stringify(lab);
}

async function act(path, body, note = "") {
  try {
    take(await call(path, body));
    if (path === "/api/save") my.kept = [...lab.saved];
    my.note = note;
  } catch (e) {
    if (path === "/api/save") {
      try { take(await call("/api/state")); } catch { lost = true; }
    }
    my.note = e.message;
    draw();
    return false;
  }
  draw();
  return true;
}

async function poll() {
  if (my.closed) return;
  try {
    const wasJob = lab?.job;
    const changed = take(await call("/api/state"));
    if (wasJob?.trial?.length > 1 && !wasJob.group && !lab.job) my.tab = "kept";
    if (changed || lost) { lost = false; draw(); }
  } catch {
    if (!lost && !my.closed) { lost = true; draw(); }
  }
  setTimeout(poll, lab?.job ? 700 : 2500);
}

// Numbers

const key = (ids) => [...ids].sort().join("+") || "base";
const result = (ids) => lab.results[my.scene]?.[key(ids)];
const fps = (ms) => `${Math.round(1000 / ms)} FPS`;
const ms = (n) => `${n.toFixed(1)} ms`;
const tooSmall = () => `under ${ms(Math.ceil(lab.tooSmallMs * 10) / 10)}`;
const look = (id) => lab.settings.find((s) => s.id === id);
const isKept = (id) => my.kept.includes(id);
const kept = () => lab.settings.filter((s) => isKept(s.id));
const dirty = () => key(my.kept) !== key(lab.saved);

function cost(id) {
  const one = result([id]), base = one?.baseline;
  if (!base || !one) return null;
  if (!one.ms) return { ms: null, group: true, words: "Individual cost unknown" };
  const exact = Math.round((one.ms - base.ms) * 1000) / 1000, tiny = Math.abs(exact) < lab.tooSmallMs;
  return { ms: exact, tiny, words: tiny ? tooSmall() : "about " + ms(Math.abs(exact)) };
}
function short(s) {
  if (!s.limited) return "";
  const c = cost(s.id);
  return !c ? "Not measured" : c.group || c.tiny ? c.words : "about " + (c.ms > 0 ? "+" : "") + ms(c.ms);
}

function order() {
  const list = [...lab.settings];
  if (!my.sort) return list;
  const rank = (s) => cost(s.id)?.ms ?? 1000;
  return list.sort((a, b) => rank(a) - rank(b));
}

// Actions

// A test can't start while one is running or something is in the way
const blocked = () => !!(lab.job || lab.problem);
const measure = (...trials) => act("/api/measure", { scene: my.scene, trials });
const measureAll = (...trials) => act("/api/measure", { scene: my.scene, trials, group: true });
const same = (a, b) => look(a)?.key && look(a).key === look(b)?.key; // two values for one setting can't both be kept
const keep = (id) => { my.kept = [...my.kept.filter((k) => !same(k, id)), id]; my.note = ""; draw(); };
const drop = (id) => { my.kept = my.kept.filter((k) => k !== id); my.note = ""; draw(); };
const go = (tab) => { my.tab = tab; my.note = ""; draw(); };
function next() {
  const list = order(), at = list.findIndex((s) => s.id === my.sel);
  if (at === list.length - 1) return go("kept");
  my.sel = list[at + 1].id;
  draw();
}
const save = (ids, note) => act("/api/save", { ids, saveVersion: lab.saveVersion }, note);
async function close() {
  try { await call("/api/quit", {}); } catch (e) { my.note = e.message; return draw(); }
  my.closed = true;
  draw();
}
async function saveAndClose() {
  if (await save(my.kept, "") && !dirty()) await close();
}

// Pages

function scenePage() {
  return el("div.start", {},
    el("section", {},
      el("h1", {}, "Pick a scene to test in"),
      el("p.quiet", {}, TEXT.scene),
      el("div.scenes", {}, lab.scenes.map((s) => {
        const done = Object.keys(lab.results[s.id] ?? {}).filter((k) => look(k)).length;
        const shot = lab.results[s.id]?.base?.picture;
        const src = shot ? file(shot) : s.thumb;
        return el("button.scene", { onclick: () => { my.scene = s.id; draw(); }, "aria-pressed": s.id === my.scene },
          src ? el("img", { src, alt: "" }) : el("div.blank"),
          el("strong", {}, s.name),
          el("span", {}, done ? `${done} of ${lab.settings.length} measured` : "Nothing measured yet"));
      }))),
    el("section", {},
      lab.history?.length > 0 && el("details", {},
        el("summary", {}, "Earlier results (Steam account unknown)"),
        lab.history.map((r) => el("p", {}, r.scene, " · ", r.trial, r.ms ? " · " + ms(r.ms) : "",
          ["picture", "clip"].map((kind) => r[kind] && el("a", {
            href: "/pictures/" + r.folder + "/" + encodeURIComponent(r[kind]), target: "_blank", rel: "noopener"
          }, " " + kind))))),
      el("h2", {}, "Before your first test"),
      el("ul", {}, TEXT.before.map((t) => el("li", {}, t))),
      button(".main", "Use this scene", () => go("compare"), { disabled: !my.scene })));
}

// Clips. The page is drawn again after every click, so the videos are kept here and keep their place.
const file = (name) => `/pictures/${lab.resultsId}/${name}`;
const clips = new Map();
let playing = [];
const haveClips = (...sides) => sides.some(Boolean) && sides.every((r) => !r || r.clip);
const showClips = (...sides) => !lab.job && haveClips(...sides);

const speed = (r) => r.ms ?? r.groupMs; // a clip without its own test has the speed of the group
const slowClip = (...sides) => sides.some((r) => r && r.clipFps < 970 / speed(r));

function clip(r) {
  const src = file(r.clip);
  if (!clips.has(src)) clips.set(src, el("video", { src, poster: file(r.picture), muted: true, playsInline: true, preload: "auto" }));
  return clips.get(src);
}

function playTogether(videos) {
  for (const v of playing) if (!videos.includes(v)) v.pause();
  if (videos.some((v) => !playing.includes(v))) {
    my.paused = matchMedia("(prefers-reduced-motion: reduce)").matches;
    for (const v of videos) { v.currentTime = 0; v.playbackRate = 1; }
  }
  playing = videos;
}

const pauseWord = () => my.paused ? "Play" : "Pause";
function pause() {
  my.paused = !my.paused;
  if (my.paused) for (const v of playing) { v.pause(); v.currentTime = playing[0].currentTime; } // both on the same moment
  $("pause").textContent = pauseWord();
}
// Space always pauses, also right after a click on another button. Enter still presses buttons.
for (const type of ["keydown", "keyup"]) {
  addEventListener(type, (e) => {
    if (e.key !== " " || !$("pause")) return;
    e.preventDefault();
    if (type === "keydown" && !e.repeat) pause();
  });
}

// Both sides wait for each other at the start, and the second one speeds up or slows down a little to stay level
function keepLevel() {
  const running = my.paused ? [] : playing, [a, b] = running;
  if (running.some((v) => v.ended)) { // checked first, because Firefox never calls a video that ended ready
    for (const v of running) { v.pause(); v.currentTime = 0; }
  } else if (a && running.every((v) => v.readyState >= 3 && !v.seeking)) {
    for (const v of running) if (v.paused) v.play().catch(() => {});
    if (b) {
      const behind = a.currentTime - b.currentTime;
      if (Math.abs(behind) > 0.5) b.currentTime = a.currentTime;
      else b.playbackRate = Math.abs(behind) < 0.004 ? 1 : 1 + Math.max(-0.2, Math.min(0.2, behind * 2));
    }
  }
  requestAnimationFrame(keepLevel);
}
requestAnimationFrame(keepLevel);

function picture(s, base, one) {
  const box = el("div.picture");
  box.style.setProperty("--split", `${my.split}%`);
  const moving = showClips(base, one);
  const show = (r, word) => moving ? clip(r) : el("img", { src: file(r.picture), alt: `${s.name} ${word}`, draggable: false });
  if (base) box.append(el("div.side.off", {}, show(base, "off")));
  if (one) box.append(el("div.side.on", {}, show(one, "on")));
  if (base && one) {
    box.append(el("div.divider", {}, el("span", {}, "Off"), el("span", {}, "On")), el("input.wipe", {
      type: "range", min: 0, max: 100, step: 0.1, value: my.split, "aria-label": `Slide between ${s.name} off and on`,
      oninput: (e) => { my.split = e.target.value; box.style.setProperty("--split", `${my.split}%`); },
    }));
    box.addEventListener("pointermove", (e) => {
      if (e.buttons) return; // dragging the line, so keep the picture still
      const r = box.getBoundingClientRect();
      box.style.setProperty("--x", `${(e.clientX - r.left) / r.width * 100}%`);
      box.style.setProperty("--y", `${(e.clientY - r.top) / r.height * 100}%`);
    });
  } else if (!lab.job) {
    box.append(el(`div.none${base ? "" : ".all"}`, {}, `No picture with ${s.name} on yet`));
  }
  if (lab.job) box.append(busy());
  return box;
}

function busy() {
  const job = lab.job, names = (job.trial ?? []).map((id) => look(id)?.name ?? id).join(", ");
  const done = Object.values(lab.results).flatMap((r) => Object.values(r)).filter((r) => r.seconds);
  const usual = (done.findLast((r) => !r.ms === !!job.clipsOnly) ?? done.at(-1))?.seconds;
  const left = usual && job.trials ? Math.max(1, Math.round((usual * (job.trials - job.done) - job.seconds) / 60)) : null;
  const most = job.group && !job.clipsOnly ? "at most" : "about"; // the rest goes faster when the group turns out cheap
  const testing = names.length > 80 ? `${job.trial.length} settings together` : names;
  return el("div.busy", { role: "status" },
    el("div.title", {}, job.kind === "replay" ? "Getting a new replay" : `${job.clipsOnly ? "Making a clip of" : "Measuring"} ${testing || "your old config"}`),
    el("div", {}, job.step || "Starting", job.trials > 1 ? `. Test ${job.done + 1} of ${job.trials}` : "", left ? `, ${most} ${left} min left` : ""),
    job.kind === "measure" && el("strong", {}, "Leave the PC alone until this is done."),
    button(".outline", job.cancelling ? "Cancelling" : "Cancel", () => act("/api/cancel", {}), { disabled: job.cancelling }));
}

// The bright button always moves forward: Measure it, Keep it, Next setting.
function steps(s) {
  const has = cost(s.id), on = isKept(s.id), last = order().at(-1).id === s.id;
  const off = { disabled: !!lab.job };
  if (!s.limited || on) {
    return el("div.buttons", {},
      button(".main.step.wide", last ? "See what you kept" : "Next setting", next, off),
      on && button(".link", "Remove", () => drop(s.id), off));
  }
  return el("div.buttons", {},
    has ? button(".main.step", "Keep it", () => keep(s.id), off)
      : button(".main.step", "Measure it", () => measure([s.id]), { disabled: blocked() }),
    button(".outline.skip", "Skip", next, off));
}

function costLine(s) {
  if (s.unavailable) return "A required setting is missing from video.txt";
  if (!s.limited) return "Your config already has this on";
  const c = cost(s.id);
  if (!c) return "Not measured yet";
  if (c.group) return c.words;
  const prefix = isKept(s.id) ? "✓ Kept, " : "";
  if (c.tiny) return prefix + "Within measurement noise (" + c.words + ")";
  return prefix + (c.ms < 0 ? "Saves " : "Adds ") + c.words + " per frame";
}

function timeBar(s) {
  const base = result([s.id])?.baseline ?? result([]);
  if (!base || cost(s.id)?.ms == null || kept().some((k) => cost(k.id)?.ms == null)) return null;
  const c = cost(s.id), one = result([s.id]), full = 1000 / Math.min(...lab.fpsMarks) * 1.2;
  const others = kept().filter((k) => k !== s).reduce((n, k) => n + cost(k.id).ms, 0);
  const total = base.ms + others + c.ms;
  if (total <= 0) return null;
  // Negative time cannot be drawn as a stacked segment. Show the net duration.
  const parts = others < 0 || c.ms < 0
    ? [["Combined frame time", total, "--on"]]
    : [["Your old config", base.ms, "--old"], ["Settings you kept", others, "--kept"], [s.name, c.ms, "--on"]].filter((p) => p[1] > 0);
  const scale = Math.max(full, total * 1.05);
  const shown = one ?? base;
  return el("div.time", {},
    el("h2", {}, "Time to draw one frame (shorter is faster)"),
    el("div.ruler", { role: "img", "aria-label": `${ms(total)} in total` },
      el("div.bar", {}, parts.map(([, n, color]) => el("div", { style: `width:${n / scale * 100}%;background:var(${color})` }))),
      lab.fpsMarks.map((f) => el("div.mark", { style: `left:${1000 / f / scale * 100}%` }, el("span", {}, `${f} FPS`, el("br"), ms(1000 / f))))),
    el("p.quiet", {}, TEXT.marks),
    el("div.legend", {}, parts.map(([name, , color]) => el("span", {}, el("i", { style: `background:var(${color})` }), name))),
    el("p.quiet", {}, `${one ? `With ${s.name} on` : "With your old config"}, 95% of frames finish within ${ms(shown.p95_ms)}.`,
      shown.gpu !== undefined && ` The graphics card was ${shown.gpu}% busy.`));
}

function row(s) {
  const has = cost(s.id), on = isKept(s.id);
  const label = s.unavailable ? "Unavailable" : !s.limited ? "On" : on ? "✓ Kept" : has ? "Keep" : "Measure";
  const action = on ? () => drop(s.id) : has ? () => keep(s.id) : () => { my.sel = s.id; measure([s.id]); };
  return el(`div.row${s.id === my.sel ? ".picked" : ""}`, {},
    el("button.pick", { onclick: () => { my.sel = s.id; draw(); }, disabled: !!lab.job, "aria-pressed": s.id === my.sel },
      el("span", {}, s.name, s.warn && el("small", {}, s.warn)), el("span.short", {}, short(s))),
    el("button.act", { onclick: action, disabled: !!lab.job || !s.limited || (!has && !on && !!lab.problem),
      "aria-pressed": on, "aria-label": `${label}: ${s.name}` }, label));
}

function comparePage() {
  const s = look(my.sel), one = result([s.id]), base = one?.baseline ?? result([]), list = order(), c = cost(s.id);
  playTogether(showClips(base, one) ? [base, one].filter(Boolean).map(clip) : []);
  const missing = lab.settings.filter((x) => x.limited && !cost(x.id));
  const side = (word, r) => el("div", {}, el("div.name", {}, `${s.name} ${word}`),
    el("div.number", {}, r?.ms ? ms(r.ms) : r ? "Not measured alone" : "Not measured"),
    el("div", {}, r?.ms ? fps(r.ms) : "\u00a0"));
  return el(`div.compare${my.big ? ".big" : ""}${my.zoom ? ".zoomed" : ""}`, {},
    el("section.view", {},
      el("div.above.quiet", {}, el("span", {}, `Scene: ${lab.scenes.find((x) => x.id === my.scene)?.name ?? "none"}`),
        el("div.buttons", {},
          showClips(base, one) && button(".small.pause", pauseWord(), pause, { id: "pause", title: "Space" }),
          button(".small", my.zoom ? "Zoom out" : "Zoom in", () => { my.zoom = !my.zoom; draw(); }, { "aria-pressed": my.zoom }),
          button(".small", my.big ? "Show the list" : "Bigger picture", () => { my.big = !my.big; draw(); }, { "aria-pressed": my.big }))),
      el("div.sides", {}, side("off", base), side("on", one)),
      picture(s, base, one),
      my.big && el("div.buttons.under", {}, steps(s), el("span", {}, `${s.name}: ${costLine(s)}`), s.warn && el("span.warn", {}, s.warn)),
      showClips(base, one) && el("p.quiet", {}, slowClip(base, one) ? TEXT.slowClip : TEXT.clip),
      timeBar(s)),
    el("section.list", { "aria-label": "Settings" },
      el("div.card", {},
        el("div.place.quiet", {}, `${list.indexOf(s) + 1} of ${list.length}`),
        el("h1", {}, s.name), el("p.cost", {}, costLine(s)), el("p", {}, s.about, c?.tiny && ` ${TEXT.noChange}`), steps(s),
        c?.group && el("p.quiet", {}, TEXT.group),
        c?.group && button(".outline", "Measure it alone", () => measure([s.id]), { disabled: blocked() }),
        s.warn && el("p.warn", {}, s.warn)),
      el("div.buttons", { style: "margin-bottom:8px" },
        button(".small", my.sort ? "Sorted by cost" : "Sort by cost", () => { my.sort = !my.sort; draw(); }, { "aria-pressed": my.sort })),
      list.map(row),
      missing.length > 0 && button(".outline.all", missing.length === lab.settings.length ? "Measure all of them" : `Measure the other ${missing.length}`,
        () => measureAll(...missing.map((x) => [x.id])), { disabled: blocked() }),
      missing.length > 1 && el("p.quiet", {}, TEXT.all),
      el("p.quiet", {}, TEXT.noise(lab.tooSmallMs, tooSmall()))));
}

function keptPage() {
  const list = kept(), together = list.length ? result(my.kept) : null;
  const base = together?.baseline ?? result([]);
  const unknown = list.filter((s) => cost(s.id)?.ms == null);
  let total = together?.ms;
  if (total == null && base && !unknown.length) {
    const estimate = base.ms + list.reduce((n, s) => n + cost(s.id).ms, 0);
    if (Number.isFinite(estimate) && estimate > 0) total = estimate;
  }
  const missing = unknown.length ? `${unknown.map((s) => s.name).join(", ")} not measured in this scene`
    : "Measure these together to get a frame time.";
  const how = list.length < 2 ? "" : together?.ms ? "measured together" : "estimated from individual tests";
  return el("div.narrow", {},
    el("h1", {}, !list.length ? "You haven't kept anything yet" : `You kept ${list.length} setting${list.length > 1 ? "s" : ""}`),
    !list.length && el("p", {}, "Press Keep it on a setting you like, and it shows up here."),
    base && list.length > 0 && el("div.totals", {},
      el("div", {}, "Your old config", el("div.number", {}, ms(base.ms)), fps(base.ms)),
      el("div", {}, "With what you kept", el("div.number", {}, total ? ms(total) : "Not measured"),
        total ? [fps(total), how].filter(Boolean).join(", ") : missing)),
    list.map((s) => el("div.keptrow", {}, el("strong", {}, s.name, s.warn && el("small", {}, s.warn)), el("span", {}, short(s)),
      button(".small", "Remove", () => drop(s.id), { disabled: !!lab.job }))),
    el("div.buttons", {},
      list.length > 1 && button(".outline", together?.ms ? "Measured together" : "Measure these together",
        () => { my.tab = "compare"; measure(my.kept); }, { disabled: !!together?.ms || blocked() }),
      button(".main", "Save these settings", () => save(my.kept, my.kept.length ? TEXT.savedNow : TEXT.undone), { disabled: !dirty() || !!lab.job }),
      (lab.saved.length > 0 || lab.partialVideo) && button(".outline", "Undo the save", () => save([], TEXT.undone), { disabled: !!lab.job })),
    lab.partialVideo && el("p.warn", {}, "Part of a saved setting changed outside Look Lab. Undo restores only the values Look Lab still controls."),
    el("p.quiet", {}, lab.saved.length && dirty() ? TEXT.changed : TEXT.save));
}

function finishPage() {
  const names = kept().map((s) => s.name).join(", ");
  return el("div.narrow", {}, el("h1", {}, "Save your changes first?"),
    el("p", {}, names ? `You kept ${names}, and that isn't saved yet.` : "You removed everything you had saved. Saving puts your old settings back."),
    el("div.buttons", {}, button(".main", "Save and finish", saveAndClose), button(".outline", "Finish without saving", close),
      button(".outline", "Keep testing", () => go("compare"))));
}

function donePage() {
  const names = lab.settings.filter((s) => lab.saved.includes(s.id)).map((s) => s.name).join(", ");
  return el("div.narrow", {}, el("h1", {}, "All done"),
    el("p", {}, names ? `Saved: ${names}.` : "Your config is the same as before. No new settings are saved."), el("p", {}, TEXT.closed));
}

// Frame

const PAGES = { scene: scenePage, compare: comparePage, all: allPage, kept: keptPage, finish: finishPage };

function draw() {
  if (!lab) return;
  const focus = document.activeElement?.textContent;
  $("tabs").replaceChildren(...(my.closed ? [] : [["scene", "Scene"], ["compare", "Compare"], ["all", "All settings"], ["kept", `Kept (${my.kept.length})`]]).map(([id, label]) =>
    button("", label, () => go(id), { "aria-pressed": my.tab === id, disabled: !!lab.job || !lab.settings.length })));
  $("status").textContent = my.closed ? "" : lab.job?.kind === "measure" ? "Testing, leave the PC alone" : "Deadlock is only open during a test";
  $("finish").hidden = my.closed;
  $("finish").disabled = !!lab.job;
  $("finish").onclick = () => dirty() ? go("finish") : close();
  const words = lost ? "Look Lab stopped. Open it again from its icon." : my.note || lab.message || lab.problem?.text;
  $("message").hidden = !words || my.closed;
  $("message").replaceChildren(words ?? "", ...(lab.problem?.id === "replay" && !lab.job && !lost ? [button(".small", "Get a new replay", () => act("/api/replay", {}))] : []));
  if (lab.job) my.tab = "compare";
  if (my.closed || my.tab !== "compare") playTogether([]); // they would play on unseen
  $("screen").replaceChildren(my.closed ? donePage() : lab.settings.length ? PAGES[my.tab]() : "");
  if (focus && !$("screen").contains(document.activeElement)) [...document.querySelectorAll("button")].find((b) => b.textContent === focus)?.focus({ preventScroll: true });
}

poll();
