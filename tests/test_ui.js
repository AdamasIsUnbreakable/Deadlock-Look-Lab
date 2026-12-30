// Run with node --test tests/test_ui.js. Exercise the same scripts as index.html.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");

function page() {
  const context = vm.createContext({
    requestAnimationFrame() {}, addEventListener() {}, setTimeout() {},
    fetch: () => new Promise(() => {}),
    document: {
      createElement: () => ({
        children: [], onclick: null, setAttribute() {}, append(...children) { this.children.push(...children); },
      }),
    },
  });
  const run = (code) => vm.runInContext(code, context);
  for (const file of ["text.js", "all.js", "app.js"]) {
    run(fs.readFileSync(path.join(__dirname, "..", "ui", file), "utf8"));
  }
  run(`lab = {
    settings: [{id:"fog", name:"Fog", limited:true}], resultsId:"current", saved:[],
    tooSmallMs:0.2, results:{neon:{base:{ms:12}, fog:{ms:8.1, baseline:{ms:7.9}}}}
  };
  my.scene = "neon"; my.kept = ["fog"];`);
  return run;
}

test("a later baseline cannot change the original 0.20 ms cost", () => {
  const run = page();
  assert.equal(run('cost("fog").ms'), 0.2);
  assert.equal(run('cost("fog").tiny'), false);
  assert.match(run("JSON.stringify(keptPage())"), /7\.9 ms/);
});

test("clip-only settings have no individual timing, bar or estimated FPS", () => {
  const run = page();
  run('lab.results.neon.fog = {baseline:{ms:8}, group:"fog+grass", groupMs:8.1}');
  assert.equal(run('cost("fog").ms'), null);
  assert.equal(run("timeBar(lab.settings[0])"), null);
  assert.equal(run('speed(result(["fog"]))'), 8.1);
  const output = run("JSON.stringify(keptPage())");
  assert.match(output, /Individual cost unknown/);
  assert.match(output, /Not measured/);
  assert.equal(output.match(/FPS/g).length, 1); // only the measured baseline
});

test("a failed catalog request waits for explicit retry, even when redrawn", async () => {
  const run = page();
  run(`let calls = 0; my.tab="all";
       call = async () => { calls++; throw Error("Read failed"); };
       draw = () => { if (calls < 5) allPage(); };`);
  await run("loadAll()");
  await run("loadAll()");
  assert.equal(run("calls"), 1);
  assert.match(run("JSON.stringify(allPage())"), /Retry/);
  run("allPage().children[1].onclick()");
  assert.equal(run("calls"), 2);
});

test("speedups keep their sign and use the absolute noise threshold", () => {
  const run = page();
  run('lab.fpsMarks=[60]; lab.results.neon.fog = {baseline:{ms:8}, ms:7, p95_ms:9}');
  assert.equal(run('cost("fog").ms'), -1);
  assert.match(run("JSON.stringify(timeBar(lab.settings[0]))"), /Combined frame time/);
  assert.equal(run('cost("fog").tiny'), false);
  assert.match(run("costLine(lab.settings[0])"), /saves about 1.0 ms/i);
  assert.match(run("short(lab.settings[0])"), /-1.0 ms/);
  run('lab.results.neon.fog.ms = 7.8');
  assert.equal(run('cost("fog").tiny'), false);
  run('lab.results.neon.fog.ms = 7.81');
  assert.equal(run('cost("fog").tiny'), true);
});

test("refresh resets stale pending changes when another window saves", () => {
  const run = page();
  run('lab.saveVersion="a"; lab.scenes=[]; take({...lab, saveVersion:"b", saved:["grass"]})');
  assert.equal(run("JSON.stringify(my.kept)"), '["grass"]');
});

test("failed save refreshes ownership and keeps the page open", async () => {
  const run = page();
  run(`lab.saveVersion="old"; lab.scenes=[]; draw=()=>{};
       let requested=[];
       call=async (path, body)=>{
         requested.push([path,body?.saveVersion]);
         if (path==="/api/save") throw Error("changed");
         return {...lab, saved:["fog"], saveVersion:"new"};
       };`);
  await run("saveAndClose()");
  assert.equal(run("JSON.stringify(requested)"), '[["/api/save","old"],["/api/state",null]]');
  assert.equal(run("lab.saveVersion"), "new");
  assert.equal(run("my.note"), "changed");
  assert.ok(!run("my.closed"));
});

function keptPair() {
  const run = page();
  run(`lab.settings.push({id:"grass", name:"Grass", limited:true});
       my.kept.push("grass");
       lab.results.neon = {base:{ms:8}, fog:{ms:3, baseline:{ms:8}}, grass:{ms:4, baseline:{ms:8}}};`);
  return run;
}

test("Kept prompts for a joint test when separate costs imply an impossible frame time", () => {
  const run = keptPair();
  for (const grass of [4, 5, Number.MAX_VALUE]) { // negative, zero, overflow during rounding
    run(`lab.results.neon.grass.ms = ${grass}`);
    const output = run("JSON.stringify(keptPage())");
    assert.equal(output.match(/FPS/g).length, 1);
    assert.match(output, /Not measured/);
    assert.match(output, /Measure these together to get a frame time/);
    assert.doesNotMatch(output, /estimated from individual tests/);
  }
});

test("Kept shows a positive estimate and prefers a joint measurement over separate costs", () => {
  const run = keptPair();
  run("lab.results.neon.grass.ms = 7");
  const estimate = run("JSON.stringify(keptPage())");
  assert.match(estimate, /2\.0 ms/);
  assert.match(estimate, /500 FPS, estimated from individual tests/);
  run('lab.results.neon.grass.ms = 4; lab.results.neon["fog+grass"] = {ms:5, baseline:{ms:8}}');
  const measured = run("JSON.stringify(keptPage())");
  assert.match(measured, /5\.0 ms/);
  assert.match(measured, /200 FPS, measured together/);
});
