# MVP-QA-04 — Pipeline Workflow, UI/UX & Production Stabilization

**Status:** Implementation and automated verification complete; Technical Review pending. Product Owner acceptance is not recorded.

## Baseline and scope

- Continued on `main` at baseline `5d42654a6a562dc5cb9e8ed826a14398198a793f`. The working tree already contained uncommitted MVP-QA-03 changes; those changes were preserved and no reset/checkout/commit/push was performed.
- Read `AGENTS.md`, `RULES.md`, `TASK.md`, `docs/14_SCOPE_BASELINE.md`, ADR-006/007/008, the applicable system/UI docs, and the full MVP-QA-04 task attachment. Scope was limited to workflow/status correctness, Hub 01 content consolidation, theme/variant cleanup, actual encoder reporting, startup reliability, regression tests and documentation.
- No schema migration was added, no ASR/Local Translation/VieNeu inference was run, and no Project media was read. No model/prompt/config change, history/artifact cleanup, SYNC/RENDER algorithm change or acceptance/gate update was made.

## Findings and changes

### Project workflow and SyncPlan currentness

- The App already owns one sequential Project Job poll (1 second when a Job is active, 8 seconds idle, 5 seconds after request failure). SyncPanel previously ran a separate readiness/history poll only while its own Sync Job was active; it therefore did not observe TTS finishing in the background. Hub navigation appeared to repair readiness because remount/activation triggered another fetch.
- Shared Job snapshots are now the status source for media import, ASR, Local Translation, TTS, SYNC and RENDER. Removed independent Import/ASR/Translation active-Job polling; TTS and SYNC also no longer run their own active-Job status interval. Stage create/cancel/retry actions notify App to refresh immediately; stage panels fetch richer domain results on terminal transitions. Context/sequence guards prevent stale responses from replacing newer Project state or dirty manual edits.
- SYNC plans expose their producer Job ID in the existing plan query. A terminal SYNC Job selects only the plan produced by that exact Job. While manual overrides recalculate, the old Plan is removed from the active editor and approval stays locked until the new Job is terminal and revalidated.
- Backend Sync status previously marked an approved Plan stale when an upstream read was unavailable or raised a transient error. It now preserves the approved Plan on unknown reads and marks it stale only after a dependency identity change is positively observed. Approval/render admission continues full authoritative validation. Added a synthetic real-worker regression for transient read and confirmed source-generation change.

### Hub 01 and shared visual system

- Hub 01 had a main transcript/translation table plus duplicate transcript `<ol>` content and a second translation table hidden only with CSS. Removed the duplicate production JSX; the one unified table retains seeking and transcript/translation editing.
- Removed the unused light prototype stylesheet. Consolidated dark tokens into one `:root` and replaced primary button styling based on `:first-child`/`:last-child` with explicit classes. No prototype simulation data or logic was copied into production.
- Follow-up Hub 01/02 UI correction is documented separately in `docs/MVP-QA-04_UI_CORRECTION_REPORT.md`; its source-contract/build checks do not resolve the browser visual-review blocker below.

### Render status and launcher reliability

- Hub 03 previously displayed “automatic · CPU profile” regardless of the actual render path. It now labels the encoder saved with the verified render record (NVENC or libx264) and shows the persisted, sanitized fallback reason. NVENC capability smoke cache expires after 60 seconds; an encode failure still falls back once to libx264 and does not retry NVENC indefinitely.
- First real `dev.ps1 -SmokeTest -NoBrowser` run returned HTTP 410 during session bootstrap. The bootstrap's 60-second deadline was set when the app object was constructed, before slow database initialization/recovery. The same deadline now resets after runtime startup and worker startup complete; a creation-time deadline remains for established direct `TestClient` fixtures that intentionally bypass ASGI lifespan. Session, CSRF, origin/host, loopback, rate-limit and one-time-use checks remain in place.
- A full suite run then exposed that `test_project_api_directory_selection_real_ffmpeg_and_atomic_named_export` uses that direct non-lifespan TestClient path; a `None` initial deadline caused 410. Preserving the creation-time fallback and resetting it inside runtime lifespan fixed both paths. The named-export test and delayed-start regression passed on focused rerun.

## Verification evidence

| Check | Result |
|---|---|
| Focused SYNC integration and render-core tests, backend `.venv` Python 3.14.2 | **19 PASS** (64.824 s) |
| Named export real-FFmpeg integration + delayed-start bootstrap regression | **2 PASS** (30.974 s) |
| Launcher `dev.ps1 -SmokeTest -NoBrowser` after correction | **2 PASS** (UI/proxy/session and foreign-origin/anonymous rejection) |
| Frontend production build (`npm run build`) | **PASS** (TypeScript + Vite 8.3.8) |
| Python compilation (`backend/.venv/Scripts/python.exe -m compileall -q app tests`) | **PASS** |
| `git diff --check` | **PASS**; Git printed only LF-to-CRLF working-copy notices |
| Full backend unittest discovery (`backend/.venv`, Python 3.14.2) | **253 run: 251 PASS, 0 FAIL, 2 historical Bandit checks SKIPPED**; 646.452 s. The final run passed, including the actual FFmpeg named-export case and startup-delay regression. The two skips remain skipped under their existing opt-in runtime gates. |

Actual launcher startup and proxy session bootstrap were exercised on Windows using the repository's backend `.venv` Python **3.14.2**. Its pinned backend requirements were already satisfied. No `py -3.11` or VieNeu interpreter was used for backend tests; no model inference was run.

The full suite did execute its pre-existing `test_real_paddle_fixed_and_dynamic_preparation_jobs` against a synthetic video fixture and the already-installed offline PaddleOCR runtime/models; it passed. This was not qualification on user media and did not change model files/cache.

## Visual/runtime review and remaining limits

- The CUA inventory reported `Native apps: ... native pipe is unavailable` and `Browsers: ... browser access host is unavailable`; no browser tab/window was available. Therefore manual UI interaction, Hub state transitions, and real screenshots at **1366×768** and **1920×1080** are **NOT RUN/BLOCKED**. No generated or prototype screenshot is represented as runtime evidence. Product Owner/Technical Reviewer must inspect the actual application once a browser host is available.
- NVENC hardware encoding was not separately forced; the UI reflects actual encoder evidence when a render completes. Render test fixtures cover the existing real FFmpeg production paths, but this task does not claim visual acceptance of final MP4 output.
- No ASR/Local Translation/VieNeu inference or user-media qualification was run. The existing isolated PaddleOCR test above is the only OCR model execution. Approved voice/model/prompt/settings remain unchanged. The local launcher ran its normal startup recovery; QA-04 submitted no Jobs or mutations, and made no intentional edits to Project data, TTS WAVs, Bandit history or verified exports.
- Historical NOT RUN/BLOCKED and Bandit SKIPPED results in prior reports remain as recorded. G5/G6/G7, Product Owner acceptance and Technical Review remain open.

## Handoff

The later Hub 01/03/04 polish and synthetic NVENC production-path verification are recorded in `docs/MVP-QA-04_FINAL_POLISH_REPORT.md`. That follow-up updates the earlier NVENC NOT VERIFIED status with synthetic-only hardware evidence; it does not claim user-media render or visual acceptance.

- Start locally with `.\scripts\windows\dev.ps1` from repository root.
- Technical review should verify the end-to-end TTS-completion → SYNC-readiness transition, exact Plan-to-Job mapping, Hub 01 single-table editing, Hub 03 encoder/fallback disclosure, and screenshots at both requested resolutions.
- Full backend results, including the two preserved historical Bandit skips and 646.452-second elapsed time, are recorded above. Technical review remains pending the blocked visual check.

**MVP-QA-04 — TECHNICAL REVIEW PENDING**
