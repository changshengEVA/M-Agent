const fs = require("fs");
const path = require("path");
const assert = require("assert");

const ROOT = path.resolve(__dirname, "..", "..");
const mirrorCode = fs.readFileSync(
  path.join(ROOT, "src", "m_agent", "lab", "static", "trace-mirror.js"),
  "utf8"
);
eval(mirrorCode);

const fixturePath = path.join(ROOT, "tests", "fixtures", "mirror_fixture.json");
const fixture = JSON.parse(fs.readFileSync(fixturePath, "utf8"));

const mirror = globalThis.MAgentMirror.createMirror({ startMs: fixture.start_ms });
for (const rec of fixture.records) {
  mirror.ingest(rec);
}

const TOL = 1e-9;
let maxThetaErr = 0;
let maxPErr = 0;
let maxUErr = 0;
let maxKErr = 0;
let checkedEnvs = 0;

for (const sample of fixture.samples) {
  const t = sample.t;
  const th = mirror.calcTheta(t);
  const thErr = Math.abs(th - sample.theta);
  if (thErr > maxThetaErr) maxThetaErr = thErr;
  assert.ok(
    thErr < TOL,
    `Theta mismatch at t=${t}: js=${th}, py=${sample.theta}, err=${thErr}`
  );

  for (const [sid, expected] of Object.entries(sample.envs)) {
    const sig = mirror.getSignalById(sid);
    assert.ok(sig, `Missing signal ${sid} at t=${t}`);
    const p = mirror.calcP(sig, t);
    const u = mirror.calcU(sig, t);
    const k = mirror.calcKappa(sig, t);
    const pErr = Math.abs(p - expected.p);
    const uErr = Math.abs(u - expected.u);
    const kErr = Math.abs(k - expected.kappa);
    if (pErr > maxPErr) maxPErr = pErr;
    if (uErr > maxUErr) maxUErr = uErr;
    if (kErr > maxKErr) maxKErr = kErr;
    assert.ok(pErr < TOL, `P mismatch for ${sid} at t=${t}: js=${p}, py=${expected.p}, err=${pErr}`);
    assert.ok(uErr < TOL, `U mismatch for ${sid} at t=${t}: js=${u}, py=${expected.u}, err=${uErr}`);
    assert.ok(kErr < TOL, `kappa mismatch for ${sid} at t=${t}: js=${k}, py=${expected.kappa}, err=${kErr}`);
    checkedEnvs++;
  }
}

console.log(
  `MIRROR PARITY PASS: ${fixture.samples.length} samples, ${checkedEnvs} env checks ` +
    `(maxErr theta=${maxThetaErr.toExponential(2)}, P=${maxPErr.toExponential(2)}, U=${maxUErr.toExponential(2)}, kappa=${maxKErr.toExponential(2)})`
);
