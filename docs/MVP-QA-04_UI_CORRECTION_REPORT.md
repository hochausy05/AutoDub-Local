# MVP-QA-04 — UI Correction: Hub 01 & Hub 02

**Status:** Source correction and automated checks complete; Technical Review pending. Product Owner acceptance is not recorded.

## Baseline and plan

- Continued on the existing working tree at `5d42654a6a562dc5cb9e8ed826a14398198a793f`; preserved all pre-existing MVP-QA-03/MVP-QA-04 edits. No reset, checkout, commit, or push.
- Read `AGENTS.md`, `RULES.md`, `TASK.md`, `CHANGELOG.md`, `ERROR_LOG.md`, `FILE_INDEX.md`, the MVP-QA-04 implementation report, current Hub source/styles, `docs/14_SCOPE_BASELINE.md`, `docs/06_UI_UX.md`, and ADR-006 because it defines the approved SYNC boundary used by Hub 02.
- Plan: consolidate Hub 01 production markup and current-revision controls; expose TTS/SYNC as persisted subtabs without unmounting either stage; tighten the shared source/workspace layout and semantic button styling; preserve state and existing service contracts; then run source-contract tests, full backend discovery, frontend build, launcher smoke if available, and diff checks.
- Changes are confined to frontend UI/styles, frontend contract tests and task documentation. No migration, API contract or backend change was needed. No ASR, translation or VieNeu inference was run; no Project media/database/artifact was read or changed.

## Root causes found

- Hub 01 already had a visually unified table, but it still rendered separate ASR/transcript and translation panels, separate transcript/translation version controls and action buttons below the table. CSS hid selected duplicate content, leaving the real workflow split across vertical groups. The history Run selector and repeated “Video đang xử lý” card took more workspace height and duplicated source metadata.
- The selected transcript and translation revisions were separate states. A single user choice could therefore show data from different lineages unless each join was checked explicitly.
- Hub 02 stacked full TTS and SYNC panels under a large repeated heading and long description. The TTS engine action and broad button selectors also competed with the intended primary button style. The workspace content scrolled as one page rather than allocating the remaining height to each stage table.
- The source filename and status appeared in the workspace header as well as the left video area.

## Implemented changes

### Shared workspace and source video

- Kept the existing two-column desktop layout: source panel targets 28% width; workspace takes the remaining width. The shared player remains in the App shell across Hub navigation and is keyed by Project plus media identity, so changing Hub does not reload the same video. Existing `currentTime` session persistence remains in place.
- Moved source status into the left source panel with the filename, dimensions, duration and COPY/LINK metadata. Removed the repeated filename/source badge from the workspace header and the duplicate processing-video card from Hub 01. The panel action now reads “Đổi video” and opens the existing Project source-management workflow.
- Set desktop workspace content to a bounded height. Hub 01, TTS and SYNC tables own the remaining scroll area; they do not grow the whole page with Unit count. Player rendering uses intrinsic aspect ratio with `object-fit: contain` so portrait/landscape sources are not cropped or stretched by the layout.

### Hub 01 — transcript and translation

- Added one compact action/status toolbar and one paired `Bản gốc` / `Bản đã duyệt` selector. Both displayed columns now use the shared selection state. The Transcription Runs dropdown was removed from the primary workflow; ASR Run history/API and persisted history remain intact. Loading now prefers only the active Run, rather than falling back to a historical Run when no active Run is available.
- Kept one production transcript/translation table. Approved translation rows require the exact approved transcript revision ID. Original-view translation cells are populated only for a single source Segment whose ID and source text match the corresponding translation Unit; otherwise the cell shows `—`. Historical or mismatched translation text is never used as a fallback.
- Moved ASR, transcript edit/save/cancel/approval, translation start/re-run/edit/save/cancel/approval, and real Job cancel/retry actions to the top toolbar. Starting a new Translation Run after a completed Run asks for confirmation; prior Runs remain in history. Real translation progress, batch/fallback details, errors and verified partial-result status appear in the toolbar.
- Added table scroll-position storage keyed by Project and media identity. Existing transcript/translation draft/editor state remains in App/session storage; video current time is retained.

### Hub 02 — TTS and SYNC

- Replaced the repeated large heading and vertically stacked panels with a compact Hub identifier and persistent `01 · Tạo giọng` / `02 · Đồng bộ` tabs. Both TTSPanel and SyncPanel stay mounted; they continue consuming the shared Job tracker while hidden. A separate visibility signal pauses a hidden audio preview without disabling Job updates or discarding panel state.
- Removed “Kiểm tra lại engine”; the existing lifecycle readiness result is presented compactly, without loading a model for tab display or probing on every subtab switch.
- Preserved Project settings and defaults: Hải Đăng, 1.20×, Batch Size 16. TTS controls wrap as needed; the primary action has a blue background, readable white text, a visible disabled reason and a loading indicator. Active batch Jobs disable duplicate submission.
- Grouped “Thiết lập đồng bộ” and “Tự động đồng bộ” together. Readiness/blocked reason remains visible, settings stay in the existing compact disclosure, and the Sync table gets its own scroll area. Existing plan selection, manual override, playback, approval and Job logic remain unchanged.
- Replaced Hub 01/02 layout dependence on broad/positional button styles with scoped semantic classes for primary and secondary actions and readable disabled states. Removed stale CSS for the deleted duplicate source card.

## Verification

| Check | Result |
|---|---|
| Backend full discovery, `backend/.venv/Scripts/python.exe -m unittest discover -s tests -v` (Python 3.14.2) | **253 run; 251 PASS; 0 FAIL; 2 historical Bandit checks SKIPPED**; 319.495 s |
| Frontend Hub source-contract tests (`npm run test:workspace-contracts`) | **4 PASS**. These verify source structure/default/style contracts; they are not browser interaction or visual tests. |
| Frontend TypeScript + Vite production build (`npm run build`) | **PASS** (Vite 8.3.8) |
| Backend-focused Hub 01/02 interaction tests | **NOT RUN** — no existing UI interaction test harness; no backend code changed. |
| Browser/manual interactions and screenshots at 1366×768 and 1920×1080 | **BLOCKED / NOT RUN** — CUA inventory returned `Browsers: The browser access host is unavailable` and `Native apps: Computer Use native pipe is unavailable`. |
| Actual viewport measurement, portrait/landscape/square source playback visual review, loading/disabled screenshots | **BLOCKED / NOT RUN** with the same browser host limitation. CSS targets desktop side-by-side layout, but no measured result is claimed. |
| Launcher `dev.ps1 -SmokeTest -NoBrowser` | **BLOCKED** — ports 5173 and 8000 were already occupied. The launcher stopped safely rather than connecting to an unknown service; no process was terminated. |
| `git diff --check` | **PASS**; Git emitted only LF→CRLF working-copy notices. |

The full backend suite exercised the existing job, transcript, translation, TTS, SYNC and render regressions; it does not prove the redesigned React UI or replace visual inspection. Historical Bandit skips remain skipped.

## Data and behavior preservation

- No backend source, API, database or Project data was modified by this correction. No model, engine, prompt, accepted voice/rate/batch setting, translation fallback policy, SYNC policy, Canonical TimeMap, Adaptive Original Audio Ducking, subtitle geometry, RenderEngine or existing Job/history behavior was changed.
- Run history remains in backend storage. The UI simply no longer exposes historical ASR Runs in the main Hub 01 workflow.
- No Product Owner acceptance, G5/G6/G7 closure, or screenshot-based visual acceptance is asserted.

## Reviewer handoff

- Start the app from repository root with `.\scripts\windows\dev.ps1`.
- Review Hub 01 in both versions and exercise transcript/translation edit, save, cancel, approval, cancel/retry, lineage changes and active ASR Run selection.
- Review Hub 02 on both subtabs; confirm defaults, disabled reasons, TTS/SYNC progress while hidden, settings persistence, no duplicate Job submission and audio pause on subtab change.
- Capture real screenshots at 1366×768 and 1920×1080, including loading/disabled states, and verify landscape, portrait and square source video. The Technical Reviewer/owner must perform these checks when the browser host is available.

**MVP-QA-04 UI CORRECTION — TECHNICAL REVIEW PENDING**
