import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const app = readFileSync(new URL("../src/ui/App.tsx", import.meta.url), "utf8");
const tts = readFileSync(new URL("../src/ui/TTSPanel.tsx", import.meta.url), "utf8");
const sync = readFileSync(new URL("../src/ui/SyncPanel.tsx", import.meta.url), "utf8");
const styles = readFileSync(new URL("../src/ui/styles.css", import.meta.url), "utf8");
const includes = (source, pattern) => assert.ok(pattern.test(source), `missing source contract: ${pattern}`);

test("Hub 01 exposes one paired version selector and one content table", () => {
  assert.equal((app.match(/className="hub1-version-selector"/g) ?? []).length, 1);
  assert.equal((app.match(/className="translation-table-scroll unified-content-scroll"/g) ?? []).length, 1);
  includes(app, /changeContentVersion\("original"\)/);
  includes(app, /changeContentVersion\("approved"\)/);
  includes(app, /changeTranslationTab\(tab\);\s*setTranscriptTab\(tab\)/);
  assert.doesNotMatch(app, /Transcription Runs|Bản dịch gốc|processing-video/);
});

test("Hub 01 never joins a translation from another transcript lineage", () => {
  includes(app, /translationRun\.transcript_revision_id === activeTranscriptAccepted\?\.id/);
  includes(app, /translationEditor\?\.transcript_revision_id === activeTranscriptAccepted\.id/);
  includes(app, /translationRun\.transcript_revision_id === approvedViewRevision\.id/);
  includes(app, /className="hub1-live-status"/);
});

test("Hub 01 table keeps native wheel/touch scrolling and allows edge chaining", () => {
  includes(styles, /\.hub1-workspace \.unified-content-scroll\{[^}]*overflow-y:auto[^}]*overscroll-behavior-y:auto[^}]*touch-action:pan-y/);
  assert.doesNotMatch(styles, /\.hub1-workspace \.unified-content-scroll\{[^}]*overscroll-behavior:contain/);
  includes(app, /hub1-table-scroll:\$\{selectedProject\}:\$\{selectedMediaId\}/);
});

test("Hub 02 switches mounted panels without disabling their shared Job tracking", () => {
  includes(app, /audioHubTab === "tts"/);
  includes(app, /audioHubTab === "sync"/);
  includes(app, /active=\{workspaceHub === 1\} visible=\{audioHubTab === "tts" && workspaceHub === 1\}/);
  includes(app, /active=\{workspaceHub === 1\} visible=\{audioHubTab === "sync" && workspaceHub === 1\}/);
  includes(app, /autodub:audio-hub-tab:/);
  includes(sync, /className="sync-toolbar-actions"/);
});

test("Hub 02 keeps the accepted VieNeu defaults and explicit primary action", () => {
  includes(tts, /restored\?\.voice \?\? "Hải Đăng"/);
  includes(tts, /restored\?\.rate \?\? 1\.2/);
  includes(tts, /restored\?\.batch \?\? 16/);
  assert.doesNotMatch(tts, /Kiểm tra lại engine/);
  includes(tts, /className="primary-button generate-tts-button"/);
  includes(styles, /\.tts-controls \.generate-tts-button[^}]*background:#2678ce;color:#fff/);
  includes(styles, /button\[aria-busy=true\]::before/);
});

test("Hub 03 keeps output controls compact and export progress truthful", () => {
  assert.doesNotMatch(app, /id="render-hub-title">Xuất video/);
  assert.doesNotMatch(app, /Xuất từ SyncPlan đã duyệt; thành phẩm chỉ hiện/);
  assert.equal((readFileSync(new URL("../src/ui/RenderPanel.tsx", import.meta.url), "utf8").match(/className="render-sticky-actions"/g) ?? []).length, 1);
  const render = readFileSync(new URL("../src/ui/RenderPanel.tsx", import.meta.url), "utf8");
  includes(render, /fieldset className="render-option-group"/);
  includes(render, /Đang kiểm tra thành phẩm\.\.\./);
  includes(render, /Đang lưu video\.\.\./);
  includes(render, /Đã lưu thành phẩm/);
  includes(styles, /max-height:min\(240px,32vh\);aspect-ratio:auto;object-fit:contain/);
});

test("Hub 04 uses local full timestamps and measured elapsed labels", () => {
  includes(app, /getHours\(\).*getMinutes\(\).*getSeconds\(\).*getDate\(\).*getMonth\(\) \+ 1\).*getFullYear\(\)/);
  includes(app, /if \(value < 1000\) return "<1 giây"/);
  includes(app, /Tổng thời gian xử lý thực tế/);
  includes(app, /Khoảng chạy chồng lấn chỉ tính một lần/);
});

