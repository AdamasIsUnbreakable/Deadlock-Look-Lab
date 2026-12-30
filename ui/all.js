// The page with every setting. Picking a value puts it in the list on the Compare page, where it is tested like the others.
// The rows are built once and then hidden or shown, so what you type and where you scrolled stays.
const all = { data: null, asked: null, find: "", group: "", box: null, error: "" };

async function loadAll() {
  const id = lab.resultsId; // a different config or game means different values
  if (all.asked === id) return;
  all.asked = id;
  all.data = null;
  all.error = "";
  try {
    const data = await call("/api/all");
    if (all.asked !== id) return;
    all.data = data;
    all.error = "";
  } catch (e) {
    if (all.asked !== id) return;
    all.data = null;
    all.error = e.message;
  }
  all.box = null;
  if (my.tab === "all") draw();
}

const pickId = (s, value) => value === null ? s.key : `${s.key}=${value}`;
const picked = (s) => lab.settings.find((x) => x.key === s.key);
const word = (s, value) => value === "" ? "unknown" : s.choices.find(([v]) => v === value)?.[1]
  ?? (s.kind === "switch" ? { 1: "On", 0: "Off" }[value] : null) ?? value;

async function choose(s, value) {
  await act("/api/pick", { id: pickId(s, value), wanted: true });
}
async function unpick(id) {
  my.kept = my.kept.filter((k) => k !== id);
  await act("/api/pick", { id, wanted: false });
}

// The values you can press. Anything else goes in the box beside them.
function values(s) {
  const list = s.choices.length ? s.choices.map(([v]) => v) : s.kind === "switch" ? ["1", "0"] : s.game !== "" ? [s.game] : [];
  return list.filter((v) => Number(v) !== Number(s.now) || (isNaN(v) && v !== s.now));
}

function allRow(s) {
  const pick = picked(s), saved = pick && lab.saved.includes(pick.id);
  const off = { disabled: !!lab.job };
  const add = () => input.value.trim() && choose(s, input.value.trim().replace(",", "."));
  const input = el("input.value", { type: "text", inputMode: "decimal", placeholder: "Other value", "aria-label": `Other value for ${s.title || s.name}`, ...off,
    onkeydown: (e) => { if (e.key === "Enter") add(); } });
  const free = s.kind !== "switch" && s.choices.every(([v, name]) => name === v || name.endsWith("%")); // named choices are all there are
  const offered = values(s), undoable = s.undo && !offered.includes(s.game);
  return el("div.setting", {},
    el("div", {}, el("strong", {}, s.title || s.name), s.title && el("small.code", {}, s.name), s.about && el("p.quiet", {}, s.about)),
    el("div.now", {}, el("div", {}, "Yours: ", el("b", {}, word(s, s.now))), s.game !== "" && el("div.quiet", {}, `Game's own: ${word(s, s.game)}`)),
    s.ignored ? el("p.quiet.why", {}, TEXT.ignored[s.ignored])
      : pick ? el("div.buttons", {}, el("span.chosen", {}, saved ? "Saved: " : "In your tests: ", el("b", {}, pick.name.split(": ").pop())),
        button(".small", "Test it", () => { my.sel = pick.id; go("compare"); }, off),
        !saved && button(".link", "Remove", () => unpick(pick.id), off))
      : el("div.buttons", {}, offered.map((v) => button(".small", word(s, v), () => choose(s, v), { ...off, "aria-label": `${s.title || s.name}: ${word(s, v)}` })),
        undoable && button(".small", "Game's own", () => choose(s, null), off),
        free && [input, button(".small", "Add", add, off)]));
}

function filterAll() {
  const words = all.find.toLowerCase().split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const { node, s, text } of all.rows) {
    const here = words.every((w) => text.includes(w)) && (all.group === "ignored" ? s.ignored : (!s.ignored || words.length) && (!all.group || s.group === all.group));
    node.hidden = !here;
    shown += here ? 1 : 0;
  }
  for (const head of all.heads) head.node.hidden = !all.rows.some((r) => !r.node.hidden && r.s.group === head.id);
  all.count.textContent = shown ? `${shown} settings` : "Nothing found. Try another word.";
  for (const b of all.groups) b.setAttribute("aria-pressed", b.dataset.id === all.group);
}

function fillAll() {
  const names = Object.fromEntries(all.data.groups);
  all.rows = all.data.settings.map((s) => ({ s, node: allRow(s), text: `${s.title} ${s.name} ${s.about} ${names[s.group]}`.toLowerCase() }));
  all.heads = all.data.groups.map(([id, name]) => ({ id, node: el("h2", {}, name) }));
  all.list.replaceChildren(...all.heads.flatMap((h) => [h.node, ...all.rows.filter((r) => r.s.group === h.id).map((r) => r.node)]));
  filterAll();
}

function allPage() {
  loadAll();
  if (!all.data) return el("div.narrow", {}, el("p", {}, all.error || "Loading the settings"),
    all.error && button(".small", "Retry", () => { all.asked = null; draw(); }));
  if (!all.box) {
    const have = new Set(all.data.settings.filter((s) => !s.ignored).map((s) => s.group)), useless = all.data.settings.some((s) => s.ignored);
    all.groups = [["", "All"], ...all.data.groups.filter(([id]) => have.has(id)), ...(useless ? [["ignored", "Does nothing"]] : [])].map(([id, name]) => {
      const b = button(".small", name, () => { all.group = id; filterAll(); });
      b.dataset.id = id;
      return b;
    });
    all.count = el("p.quiet", { role: "status" });
    all.list = el("div");
    all.box = el("div.all-settings", {},
      el("h1", {}, "All settings"), el("p", {}, TEXT.every),
      el("input.find", { type: "search", placeholder: "Find a setting", "aria-label": "Find a setting", value: all.find,
        oninput: (e) => { all.find = e.target.value; filterAll(); } }),
      el("div.buttons", {}, all.groups), all.count, all.list, el("p.quiet", {}, TEXT.notHere));
    all.shown = "";
  }
  const now = JSON.stringify([lab.settings.filter((s) => s.key).map((s) => s.id), lab.saved, !!lab.job]);
  if (now !== all.shown) fillAll();
  all.shown = now;
  return all.box;
}
