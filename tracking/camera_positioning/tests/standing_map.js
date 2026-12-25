// Run with node tests/standing_map.js from camera_positioning.
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const source = fs.readFileSync("backend/app.js", "utf8");
const render = "const demo=false;"+source.match(/function renderMap\(\)\{[^]*?\n\}/)[0];
for (const labels of [["sitting"], ["unknown"], ["standing"], ["standing","sitting","unknown"], []]) {
  const records = labels.map((posture, track_id) => ({posture, track_id}));
  const scene = { records };
  const tracking = {fusion:{position:1}, csi:{aligned:true,position:2}};
  function mapDraw(cal, rows, csi, fusion) {
    assert.deepEqual(rows, records.filter(r => r.posture === "standing"));
    assert.equal(csi, 2);
    assert.equal(fusion, labels.length === 1 && labels[0] === "standing" ? 1 : null);
  }
  vm.runInNewContext(render + "\nrenderMap()", {scene, tracking, mapDraw});
  assert.equal(scene.records.length, labels.length);
}
