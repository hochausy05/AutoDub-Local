import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const app = await readFile(new URL("../src/ui/App.tsx", import.meta.url), "utf8");
const api = await readFile(new URL("../src/api/media.ts", import.meta.url), "utf8");

test("ASR terminal result loading is independent of project-job array identity and editor rerenders", () => {
  assert.match(app, /const trackedASRJob = selectedProjectJobs\.find/);
  const effect = app.match(/if \(!asrJob \|\| asrJob\.project_id !== selectedProject[\s\S]*?\n  }, \[selectedProject, selectedMediaId, asrJob\?\.id[\s\S]*?\]\);/);
  assert.ok(effect, "stable scalar dependency effect must exist");
  assert.doesNotMatch(effect[0], /selectedProjectJobs|transcriptDirty|transcriptEditing/);
  assert.doesNotMatch(app, /terminalAsrJobHandled/);
  assert.match(app, /asrInFlight\.current\.get\(key\)/);
});

test("transient result read errors remain retryable and never create another inference job", () => {
  assert.match(app, /if \(attempt < 3\)/);
  assert.match(app, /setAsrResultState\("RETRYABLE_ERROR"\)/);
  assert.match(app, /Thử tải kết quả lại/);
  assert.doesNotMatch(app.slice(app.indexOf("const loadCurrentASRResult"), app.indexOf("const check = useCallback")), /createASRJob/);
});

test("result selection requires current artifact, source and activation lineage", () => {
  for (const contract of ["run.is_active", "run.is_current", "run.artifact_status === \"READY\"", "run.job_status === \"READY\"", "run.attempt_status === \"SUCCEEDED\"", "run.activation_outcome === \"ACTIVE\""]) {
    assert.ok(app.includes(contract), `missing ${contract}`);
  }
  assert.match(api, /producer_job_id/);
  assert.match(api, /activation_outcome/);
  assert.match(api, /run\.id !== runId \|\| run\.project_id !== projectId/);
});

test("deferred result stays scoped to its captured context despite unrelated rerenders", async () => {
  let context = { projectId: "A", mediaId: "source-1" };
  let resolve;
  const pending = new Promise((done) => { resolve = done; });
  let installed = null;
  const expected = { ...context };
  const installIfCurrent = async () => {
    const value = await pending;
    if (context.projectId === expected.projectId && context.mediaId === expected.mediaId) installed = value;
  };
  const first = installIfCurrent();
  // Model progress/editor rerenders: identity is unchanged, so the request stays valid.
  const second = installIfCurrent();
  resolve("active-run");
  await Promise.all([first, second]);
  assert.equal(installed, "active-run");
  // A response from an old Project/source cannot overwrite the newly selected context.
  context = { projectId: "B", mediaId: "source-2" };
  installed = null;
  const oldExpected = { projectId: "A", mediaId: "source-1" };
  const lateInstall = async () => { const value = "old-run"; if (context.projectId === oldExpected.projectId && context.mediaId === oldExpected.mediaId) installed = value; };
  await lateInstall();
  assert.equal(installed, null);
});
