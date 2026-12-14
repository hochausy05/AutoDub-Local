import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { isRenderHistoryResponse, isRenderReadinessResponse, isSubtitleReviewResponse, readRenderResponse } from "../src/api/renderResponse.js";
import { belongsToCurrentRender } from "../src/ui/renderState.js";

const root = new URL("../src/", import.meta.url);
const render = readFileSync(new URL("ui/RenderPanel.tsx", root), "utf8");
const app = readFileSync(new URL("ui/App.tsx", root), "utf8");
const boundary = readFileSync(new URL("ui/HubErrorBoundary.tsx", root), "utf8");

const historyItem = {
  id: "run-1", job_id: "job-1", artifact_id: "artifact-1", sync_plan_id: "sync-1", encoder: "libx264",
  planned_duration_us: 1_000_000, actual_duration_us: 1_000_000, width: 320, height: 240, status: "READY",
  created_at: "2026-12-14T00:00:00Z", completed_at: "2026-12-14T00:00:01Z", output_sha256: "a".repeat(64),
  output_size: 1234, job_status: "READY", options_json: "{}", verification_json: "{}",
};

test("missing job and empty history never match an export record", () => {
  assert.equal(belongsToCurrentRender(undefined, undefined), false);
  assert.equal(belongsToCurrentRender(undefined, { id: "job-1" }), false);
  assert.equal(belongsToCurrentRender({ job_id: "job-1" }, undefined), false);
  assert.equal(belongsToCurrentRender({ job_id: "job-1" }, null), false);
});

test("only the selected Job and its own Render history can read export status", () => {
  assert.equal(belongsToCurrentRender({ job_id: "job-1" }, { id: "job-1" }), true);
  assert.equal(belongsToCurrentRender({ job_id: "old-job" }, { id: "job-1" }), false);
});

test("readiness and history validators reject null and malformed responses", () => {
  assert.equal(isRenderReadinessResponse(null), false);
  assert.equal(isRenderReadinessResponse({ ready: "yes", code: null, sync_plan_id: null }), false);
  assert.equal(isRenderReadinessResponse({ ready: false, code: "sync_plan_missing", sync_plan_id: null }), true);
  assert.equal(isRenderHistoryResponse(null), false);
  assert.equal(isRenderHistoryResponse({ items: null }), false);
  assert.equal(isRenderHistoryResponse({ items: [null] }), false);
  assert.equal(isSubtitleReviewResponse(null), false);
  assert.equal(isSubtitleReviewResponse({ draft: null, active: null }), true);
});

test("empty history and valid Render items with omitted optional export fields pass", () => {
  assert.equal(isRenderHistoryResponse({ items: [] }), true);
  assert.equal(isRenderHistoryResponse({ items: [historyItem] }), true);
  for (const status of ["PENDING", "EXPORTED", "FAILED", "MISSING", null]) {
    assert.equal(isRenderHistoryResponse({ items: [{ ...historyItem, export_status: status }] }), true);
  }
  assert.equal(isRenderHistoryResponse({ items: [{ ...historyItem, export_status: "READY" }] }), false);
});

test("API 500, invalid JSON, and failed/timeout request remain errors", async () => {
  await assert.rejects(readRenderResponse(Promise.resolve({ ok: false, json: async () => ({ error: { code: "render_status_failed" } }) })), /render_status_failed/);
  await assert.rejects(readRenderResponse(Promise.resolve({ ok: true, json: async () => { throw new SyntaxError("bad json"); } })), /render_response_invalid/);
  await assert.rejects(readRenderResponse(Promise.reject(new TypeError("request timeout"))), /request timeout/);
});

test("RenderPanel exposes loading, empty, retry, and stale response guards", () => {
  assert.match(render, /dataState === "loading"/);
  assert.match(render, /setDataState\(runs\.length \? "ready" : "empty"\)/);
  assert.match(render, /dataState === "error"/);
  assert.match(render, /Thử tải lại/);
  assert.match(render, /refreshGeneration\.current/);
  assert.match(render, /belongsToCurrentRender\(current, job\)/);
});

test("workspace isolates all Hubs and fallback retains navigation and diagnostic logging", () => {
  for (const hub of ["01", "02", "03", "04"]) assert.match(app, new RegExp(`hubId="${hub}"`));
  assert.match(boundary, /componentDidCatch/);
  assert.match(boundary, /Thử tải lại/);
  assert.match(boundary, /Về trang chủ/);
  assert.match(boundary, /component_stack/);
  assert.doesNotMatch(boundary, /error\.stack\}<\/code>/);
});
