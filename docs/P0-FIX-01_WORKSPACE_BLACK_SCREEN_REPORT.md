# P0-FIX-01 — Project Workspace Black Screen & RenderPanel Runtime Crash

**Status:** Source correction and automated checks completed; Technical Review pending. Product Owner acceptance and G5/G6/G7 are not recorded.

## Baseline and scope

- Continued on `main` at HEAD `5d42654a6a562dc5cb9e8ed826a14398198a793f`; retained the existing MVP-QA-03/MVP-QA-04 dirty working tree. No reset, checkout, commit or push.
- Read `AGENTS.md`, `RULES.md`, the P0-FIX-01 prompt, current task queue, CHANGELOG/ERROR_LOG/FILE_INDEX and the MVP-QA-03, MVP-QA-04 and final-polish reports. The workspace report was needed to preserve the tested launcher, Python version and existing open UI verification status.
- Scope: RenderPanel state/API safety, four Hub-local Error Boundaries, regression checks and reporting. No backend/render engine, schema, database, media, AI, SYNC, subtitle or encoder changes.

## A. Root cause

The supplied browser console identified `RenderPanel.tsx:443`. The failing expression was:

```tsx
current?.job_id === job?.id && ["FAILED", "MISSING"].includes(current.export_status ?? "")
```

`current` is `history[0]`; `history` starts as `[]` and a Project may have no render history. `job` starts as `null` and is independently populated later from the shared Project Job snapshot. On first render, both sides of the optional-chain comparison evaluate to `undefined`, so `undefined === undefined` is true and the following unguarded `current.export_status` throws. Hub panels remain mounted while hidden; opening a Project therefore mounts Hub 03 before its first history fetch even when the selected Hub is 01. No Render readiness/history API result is needed to reproduce this state.

The client API contract is `GET /api/v1/projects/{project_id}/render/history` → `{ items: [...] }`; backend joins export columns into each history row and may return an empty list for a Project with no render. Export status can be null or absent for a row without named-export details. The former API client trusted `items` and cast JSON directly. The supplied uncaught error means no boundary contained the render exception; it escaped the workspace React tree. That explains the reported black workspace and why in-tree navigation could also be unavailable after React removed the failed tree.

## B. Implementation

- Added `belongsToCurrentRender`, which requires both a real current history row and a real Job identity before comparing them. This fixes the exact undefined-equals-undefined path without inventing an export state.
- Added runtime shape checks for Render readiness, history and subtitle-review responses. Empty history and omitted optional export columns are valid; null containers, malformed items and unknown export status values fail as a local request error.
- Render status now distinguishes initializing/loading, ready, empty and error. A history-empty Project displays the existing empty message, failed loads expose a retry action, and already loaded history remains intact on refresh failure.
- Added a monotonically increasing refresh generation and invalidated it on unmount/project change so an older response cannot overwrite a newer one. RenderPanel remains keyed by Project in App; shared Project Job tracking and its source are unchanged.
- Added `HubErrorBoundary` around Hub 01, 02, 03 and 04 content. A caught error replaces only that Hub's content, offers retry and Home navigation, and logs Hub/Project identity, error message, stack and timestamp to the local console. User fallback hides stack traces; details are opt-in and show only the error message. Boundaries reset on Project change and retry once when returning to a Hub after leaving it. Home navigation unmounts the workspace branch and does not clear Project data or browser storage.
- Kept workspace route/header/navigation outside the boundaries. No fake Job/Export was created and no Job starts during mount.

## C. Verification

| Check | Result |
|---|---|
| P0 helper/API response regression tests | **7 PASS** |
| Existing frontend workspace contracts | **7 PASS** |
| Frontend TypeScript + Vite production build | **PASS** |
| Full backend `unittest discover -s tests -v` with `backend/.venv/Scripts/python.exe` (Python 3.14.2) | **253 run, 251 PASS, 0 FAIL, 2 historical Bandit checks SKIPPED**; 331.838 s |
| `backend/.venv/Scripts/python.exe -m compileall -q app tests` | **PASS** |
| `frontend npm run test:smoke` direct invocation | **1 PASS, 1 FAIL** — session bootstrap returned HTTP 410 because this direct invocation did not receive the one-time secret supplied by `dev.ps1`; foreign-origin/anonymous rejection passed. This is not treated as a UI pass. |
| Browser runtime, opening the named Projects, Hub switching, Home, back/forward and reload | **BLOCKED / NOT RUN** — Computer Use host returned `Computer Use native pipe is unavailable: failed to connect native pipe: The system cannot find the file specified. (os error 2)` |
| Real React error injection and API 500/timeout lifecycle in a browser | **NOT RUN** — browser host unavailable; existing frontend has no component test renderer/DOM test dependency. Pure identity and response-shape regressions plus source contracts ran instead. |
| `git diff --check` | **PASS** (Git emitted only existing LF→CRLF working-copy notices) |

The Product Owner supplied the exact browser console failure; it was not independently reproduced in this session. A successful production build and source tests are not browser acceptance. Use `.\scripts\windows\dev.ps1`, then test Home, open a new/old Project, visit all four Hubs, return Home, reopen and reload. Confirm no uncaught Console exception and that Hub-local fallback/retry remains usable.

The actual backend interpreter was `D:\AutoDub_Local\AutoDub_Local_vNext_ProjectRoot\AutoDub-Local\backend\.venv\Scripts\python.exe` (`Python 3.14.2`). Commands run:

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q app tests
Pop-Location
Push-Location frontend
npm run test:p0-fix-01
npm run test:workspace-contracts
npm run build
Pop-Location
git diff --check
```

## D. Data preservation and limits

No Project database, Project, artifact, history, translation, TTS or user media was read or modified. No browser storage was cleared. No ASR, Translation, VieNeu or other model inference ran. No model/prompt, voice default, SYNC/RENDER algorithm, encoder or approval state changed. No Product Owner acceptance or gate closure is claimed.

## E. Reviewer notes

Automated coverage directly exercises the undefined-job/empty-history comparison, valid matching/stale Job identities, null/malformed/empty response shapes, all allowed optional export states, HTTP 500, invalid JSON and rejected/timeout requests. Source contracts confirm all four Hub boundaries, fallback actions, log fields and Render retry/loading states. This does not execute the React component tree or replace a browser integration run; opening Finish-02/Finish-01/tts-VieNeu, direct URL, back/forward, reload, injected Hub failures, recovery clicks and checking the actual Console remain blocked as listed above.
