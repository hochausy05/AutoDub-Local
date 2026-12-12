# UI-02 implementation report — 2026-12-12

## Scope delivered to Technical Review

- **UI-02A:** Home reads persisted Project/source/Job summaries. Creating a Project starts with a Windows picker + FFprobe preflight; Project, processing-source selection, and Import Job are created atomically only after confirmation. Added a persistent hash-routed four-hub Workspace and unsaved-edit navigation guards.
- **UI-02B:** Reshaped existing transcript and translation review into the first hub, retained saved draft/revision APIs and source lineage, moved the existing VieNeu controls and audio history into the voice hub, and showed disabled explanatory SYNC/RENDER interfaces. No TTS engine/model/prompt/settings were changed.
- **UI-02C:** Added a paginated Project Job/Attempt read API and filterable local activity view. Project-wide summary counts and total Attempt runtime cover all stored Jobs even when the visible list is paged. Events and durations use persisted timestamps; no guessed phase events, transcript text, private paths, or process output are rendered.
- **UI-02D:** Documentation, production frontend build, regression suite, Python compilation, and picker script parse passed as recorded below. Actual browser screenshots and visual/manual review at 1366×768 and 1920×1080 remain blocked. The prototype source was inspected, but the browser host was unavailable and Brave control was refused. Its simulated records and handlers are not in production.

## Data and compatibility

Migration v28 is additive. It stores short-lived session-bound preflight tokens and private picker identity until confirm/cancel/expiry. Existing Projects, revisions, Job history and audio artifacts are retained. Import still uses the established COPY/LINK worker. SYNC and RENDER remain non-executable UI only.

## Verification

- `npm run build`: **PASS** (TypeScript and Vite production build).
- Backend full unittest suite: **PASS**, 149 tests (`.venv\Scripts\python.exe -m unittest discover -s tests`).
- Focused media tests: **PASS**, 21 tests.
- Focused Job/API tests: **PASS**, 17 tests.
- `python -m compileall -q app`: **PASS**.
- PowerShell parser for `scripts/windows/picker.ps1`: **PASS**.
- `git diff --check`: **PASS**.
- Windows browser interaction/screenshots at the requested resolutions: **BLOCKED** (CUA browser host unavailable; Brave control refused). No screenshots are claimed.

## UI-01–06 regression mapping

| Finding | Correction | Evidence |
|---|---|---|
| UI-01 transcript draft hidden/accept short-circuit | Selected saved draft is shown and can be accepted against the expected active revision; old accepted data stays immutable. | Existing transcript revision/CAS backend suite passes; browser edit/accept interaction **BLOCKED**. |
| UI-02 viewed transcript used for translation | Translation work and response acceptance stay bound to the current accepted transcript revision and run context. | Existing translation identity/state regressions included in 149-test suite; browser race/reload interaction **BLOCKED**. |
| UI-03 Local Translation readiness lost on Project delete | App-wide local translation readiness is not reset by deleting the selected Project. | Production build **PASS**; multi-Project browser interaction **BLOCKED**. |
| UI-04 dirty refs leak across contexts | Project/source changes clear editor draft state after guard confirmation; stale async results are ignored. | Production build **PASS**; A→B manual interaction **BLOCKED**. |
| UI-05 beforeunload missed transcript edits | Unsaved transcript and translation edits both participate in leave guards. | Production build **PASS**; browser navigation interaction **BLOCKED**. |
| UI-06 preview READY without artifact stays locked | Terminal READY without artifact clears pending state and reports an actionable playback error; audio element reports playback failure. | Production build **PASS**; missing/corrupt preview browser case **BLOCKED**. |

The repository has no frontend component/browser test runner, so no new UI test framework or dependency was added. UI-specific interactions remain manual review items.

## Review boundary

UI-02D remains open pending visual/manual review. No G5 state was changed or inferred, no Product Owner acceptance was added for UI-02, and SYNC/RENDER were not implemented. Changes are uncommitted and have not been pushed.
