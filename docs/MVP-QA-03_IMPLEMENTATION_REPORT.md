# MVP-QA-03 — Backend & Runtime Reliability

**Status:** Implementation and automated verification complete; Technical Review pending. Product Owner acceptance is not recorded.

## Baseline and plan

- Starting branch/HEAD: `main` / `5d42654a6a562dc5cb9e8ed826a14398198a793f`; working tree clean.
- Baseline: schema v32; prompt reports 223 backend tests (221 pass, 0 fail, 2 historical Bandit skips). The current implementation and tests are rechecked below; those historical results are not substituted for reruns.
- Audited translation batch/client/validation/repository/worker/runtime/service, JobService retry/progress, startup recovery, DB migrations, Hub 01, launcher and VieNeu runtime setup.
- Plan: (1) keep a read-only investigation of saved failed runs and mark the root cause unconfirmed where evidence is absent; (2) add only migration v33 and immutable-per-request diagnostic fields, batch policy versioning, 80→60→40→20 fallback and narrow fault classification; (3) harden cleanup/retry/progress, keep old Job snapshots on their historical policy, and add only the Hub 01 status needed to show a real fallback; (4) persist validated non-secret VieNeu launcher paths locally without changing the runtime or model; (5) run focused and full regression, PowerShell/frontend/compile checks and safe runtime qualification where hardware headroom permits.

## Read-only incident investigation

The Product Owner database was opened in SQLite read-only/query-only mode. Schema v32, integrity check `ok`, and zero foreign-key errors were observed. Eight Local Translation Runs were present. Four failed requests corresponded to two runs with 51 Units and two runs with 50 Units. Each failed run had one request starting at cursor 0; zero Units were READY/committed. The stored code is `local_response_invalid`; input/output tokens, finish reason and HTTP status were NULL. Two later runs succeeded in one request (50 and 33 Units).

This history does not distinguish malformed model output, truncation, HTTP/runtime behavior or an unrelated failure that the old worker mislabeled. `ROOT_CAUSE_UNCONFIRMED`. No source text, translations, Project names, ASR output or media was read for this query. No database or Project state was written.

## Findings confirmed in source

- Existing batch state accepted only 80/60; a 51-Unit request could not downshift. Invalid/truncated output did not adapt.
- HTTP 400 and 413 were both classified as context limit without checking the response.
- A broad exception block recorded validation, persistence and progress failures as `local_response_invalid`.
- Failure paths omitted measured token/finish/HTTP/line-count data; the failure was not manually retryable.
- Runtime cleanup was skipped if client cleanup raised.
- `dev.ps1` passed VieNeu locations only when CLI arguments were present and did not reload them on the next launch.

## Implementation and verification evidence

### Code and data changes

- Added schema v33. It retains the existing `local_translation_state` rows while expanding its CHECK to 80/60/40/20, and adds nullable request measurements/decisions for requested limit, output budget, HTTP status, expected/actual line counts, sanitized reason, fallback/next-limit and restart decision. Existing terminal rows are immutable; no model response body is stored.
- New TranslationRun snapshots record the v2 policy and allowed limits. Each new Run starts at 80. The worker reads the snapshot version so a pre-v33 failed/interrupted Run continues on its original 80/60 policy; it does not silently change its execution provenance.
- Structural/context/output-budget/truncation failures may downshift only to the greatest approved limit strictly smaller than the failed actual request size. Source-language leakage, malformed runtime envelopes, generic HTTP failures, commit/progress/artifact errors, cancellation and stale inputs do not downshift. HTTP 400 needs a context-specific response marker; HTTP 413 is an explicit context signal. Confirmed inference CUDA OOM requests a bounded runtime restart only after closing the owned runtime.
- Narrowed request exception handling so persistence/internal failures are no longer written as `local_response_invalid`. Request history records measured data where available. Batch commit remains transactional with cursor advance; retry resumes at that cursor. Cleanup attempts client and runtime independently and blocks further local GPU work if either cleanup is uncertain. The shared Local Translation/VieNeu GPU lock and Windows Job Object lifecycle remain in use.
- A full regression run exposed an intermittent in-process concurrent Render/Preview job-group guard race (both submissions could pass the active check). Added one per-`JobService` reentrant write lock around its existing serialized SQLite write transaction; cross-process serialization remains SQLite `BEGIN IMMEDIATE`. The guard regression passed 10 consecutive isolated runs after the fix.
- Hub 01 progress now reports actual phase, committed Unit count, active batch, and a factual fallback reason. No fake inference progress was added.
- `dev.ps1` resolves VieNeu paths by CLI > process environment > `%LOCALAPPDATA%\AutoDub-Local\launcher-settings.json`; it validates Python 3.12 and a cache directory before use. CLI values save atomically only after validation. The local JSON contains paths only, no secret. No engine, SDK, model, cache, or synthesis defaults changed.

### Product data and runtime evidence

- Read-only investigation: 4 failed Local Translation Runs (2 × 51 Units, 2 × 50 Units), one request each at cursor 0, zero committed/READY Units. Stored `local_response_invalid`; token counts, finish reason and HTTP status were not captured. Later successful Runs had 50 and 33 Units. `ROOT_CAUSE_UNCONFIRMED`; historical evidence cannot identify model content failure versus truncation/runtime/HTTP or an old generic-handler misclassification.
- The normal development startup applied schema v33 to the local app database. A follow-up read-only check reported schema 33, integrity `ok`, 0 FK errors, 8 Local Translation Runs, 8 existing request-history rows, and 0 active Jobs. Run count matched the pre-startup observation; all request rows remained present. No Project text or media was read for this check.
- Current model/runtime SHA-256 and prompt fingerprint matched all stored Local Translation snapshots. Snapshot checks also confirmed default batch 80, context 4096, GPU layers 99 and parallel slots 1. The prompt source/fingerprint, model, runtime, ASR/TTS/SYNC/RENDER implementation and user artifacts were not edited.
- LocalAI build probe: llama.cpp build 12676. VieNeu environment probe used its existing Python 3.12.16 and cache; reported ready, CUDA true, 25 voices, default Hải Đăng; probe process exited cleanly. No VieNeu inference was run.
- LocalAI model inference qualification: **NOT RUN / BLOCKED for this session**. At preflight the RTX 3060 Laptop reported 1,321 MiB used / 4,676 MiB free of 6,144 MiB while the existing GGUF file is 5,145,531,232 bytes (~4,906 MiB), before context/runtime allocations. No model load, OOM injection against the GPU, user Project inference, ASR, Translation, or TTS inference was run. The real 51-Unit incident is therefore **NOT_REPRODUCED**.

### Test results

- Focused Local Translation suite on the final source: **25 PASS** in 26.613 seconds.
- The test matrix covers 51→40→20, full 80→60→40→20 with limit retained, 95 Units in 80+15, stop/retry at 20, confirmed OOM close-before-restart, token/HTTP/response classification, persistence failure separation, migration v32→v33, cancellation, timeout restart, recovery and shared GPU lock.
- Launcher config test script validates PowerShell parsing, CLI/env/saved precedence, valid/invalid paths, invalid-value non-overwrite, a Unicode/space-containing configuration/cache path, and reload in a fresh PowerShell process.
- Development launcher smoke without VieNeu CLI arguments used the saved configuration and passed its two backend/frontend-origin/session smoke cases.
- Backend executable: `D:\AutoDub_Local\AutoDub_Local_vNext_ProjectRoot\AutoDub-Local\backend\.venv\Scripts\python.exe`, Python **3.14.2**.
- Full backend unittest discovery: **250 tests in 364.275 seconds; 248 PASS, 0 FAIL, 2 historical Bandit checks SKIPPED**. The first full run had exposed the active Render/Preview concurrency race described above; its assertion was preserved, the guard fix passed **10/10** isolated reruns, and the complete rerun passed.
- Frontend production build (`npm run build`): **PASS** (final rerun, Vite 8.3.8). Backend Python compilation (`compileall -q app tests`): **PASS**. Launcher configuration PowerShell test, including parser, precedence, validation, invalid-overwrite protection and fresh-process reload: **PASS**. `git diff --check`: **PASS** (Git emitted only expected LF-to-CRLF working-copy notices).

## Handoff and limitations

Start the app with `.\scripts\windows\dev.ps1`. Re-run Local Translation on the same Project from Hub 01 and review progress/request history for the actual fallback path; compare VRAM before/during/after on the Product Owner's machine. Confirm VieNeu remains available. Existing Project failure root cause is not claimed fixed until a real LocalAI inference reproduces or completes safely. Native browser/manual UI acceptance and actual LocalAI inference remain **NOT RUN/BLOCKED**. Final handoff status: **MVP-QA-03 — TECHNICAL REVIEW PENDING**; Product Owner acceptance is unchecked.
