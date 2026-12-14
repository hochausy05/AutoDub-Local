# MVP-QA-02 — Hub navigation discarded workspace state (resolved in source; browser verification pending)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** Hub panels were conditionally mounted, so switching tabs unmounted editors and reset component-local state. In addition, route navigation reused an unsaved-edit guard and could discard a draft during an in-workspace Hub switch.
- **Cause/fix:** Keep the four Hub panels mounted and hide inactive sections; scope the destructive confirmation to leaving/changing the Project, persist recoverable workspace-only state in tab-scoped session storage, and pause hidden media/polling. Live browser navigation/reload verification is unavailable, so runtime UI acceptance remains BLOCKED.

# MVP-QA-02 — Native folder picker could lose foreground/click ownership (mitigation implemented; native verification pending)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The old picker created an unowned modal with no explicit foreground owner and allowed overlapping picker requests. Its hidden PowerShell startup could leave a dialog behind the app or make repeated clicks launch competing dialogs.
- **Cause/fix:** Centralize all picker calls under a process-wide lock, enforce STA, bind dialog display to a visible owned window, attempt foreground activation using the owner thread and report Windows foreground denial explicitly. Timeout kills and reaps the child. Launcher unit tests and PowerShell parsing pass; actual native dialog interaction is NOT RUN because the desktop pipe is unavailable.

# MVP-QA-02 — Approved subtitle mask and rendered caption used different geometry (resolved in source)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** Mask polygon followed the reviewed manual/dynamic rectangle but ASS captions used a separate bottom-center style, so rendered Vietnamese captions could appear outside the cleared source subtitle area.
- **Cause/fix:** Compile both mask and caption from one orientation-aware, normalized container geometry; horizontal flip mirrors its center consistently. Manual editor preserves horizontal center, allows vertical movement and symmetric width resize, and avoids silent caption truncation. Geometry and real FFmpeg synthetic pixel regressions pass.
- **Scope:** Synthetic fixtures and temporary test data only; no user Project, model, translation or artifact was changed.

# MVP-QA-02 — Legacy API test mocked retired picker process seam (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The first full-suite run reached the synthetic named-export API integration, whose test still patched `subprocess.run` after production picker execution had moved to the centralized `run_windows_picker` launcher. The mock did not intercept the call, so the test attempted to open a native picker; the test process was stopped before any selection or Project-side effect.
- **Resolution/verification:** Updated the integration test to mock the centralized picker contract and renamed it to distinguish synthetic directory selection from native UI acceptance. Focused Render Job and picker launcher tests **12 PASS**; full discovery **240 run, 238 PASS, 0 FAIL, 2 historical skips**. This does not count as native picker verification.
- **Scope:** Temporary test Project/output only; no user Project or artifact was changed.

# ERROR_LOG ? Reproducible Incidents in the New Project

## RENDER-01C — Qualification harness RSS sampler lifecycle (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The second PaddleOCR temporal benchmark run reached result serialization but raised `NameError: stop_sampler is not defined`; the sampler had been declared inside the temporal helper and stopped in its caller. That run's JSON was incomplete and was discarded as evidence.
- **Resolution/verification:** Moved the 25 ms RSS sampler to the enclosing whole-run scope and stopped/joined it after temporal OCR. Re-ran all 12 static fixtures and temporal OCR successfully; benchmark JSON now includes the sampled peak RSS and cache replay result. This was a qualification-tool error, not a backend/runtime inference failure.
- **Scope:** Synthetic fixtures only; no Project media or data was read or changed.
# MVP-QA-03 — Historical Local Translation failures (root cause unconfirmed)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** Read-only SQLite review found four failed local Runs: two with 51 Units and two with 50; each had one request at cursor 0 and no committed Units. Stored `local_response_invalid`; input/output token counts, finish reason and HTTP status were absent. Later successful Runs in the same database completed 50 and 33 Units in one request. The stored evidence does not identify why the four earlier requests failed.
- **Source issues corrected:** The worker allowed only 80/60, treated all HTTP 400/413 as context, classified broad exceptions as invalid model responses, omitted request diagnostics on several failure paths and skipped runtime cleanup if client cleanup threw. Added narrow classification, request diagnostics and batch-specific fallback; these changes do not establish the historical Run's root cause.
- **Verification:** Synthetic 51→40→20 and 80→60→40→20 worker cases, persistence fault injection, HTTP classification, schema migration, bounded OOM restart and cleanup/GPU-lock regressions pass. Real LocalAI inference was **NOT RUN** because current free VRAM was below the GGUF file size before runtime/context allocation; historical failure reproduction remains **NOT_REPRODUCED**.
- **Preservation:** Schema migration v33 retained all eight local Runs and eight request rows in the inspected DB; integrity check `ok`, zero FK errors. The app database was queried read-only for post-migration validation; no Project text/media was read.

# MVP-QA-03 — Concurrent Render/Preview submissions could pass the active-job guard (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The full backend suite intermittently allowed concurrent `video_render` and `render_preview` submissions for one Project to both return QUEUED, violating the active-job group guard. The test assertion was retained. An isolated rerun could pass, confirming a race rather than a deterministic input failure.
- **Resolution/verification:** Serialized writes per `JobService` instance with a reentrant lock while retaining SQLite `BEGIN IMMEDIATE` as the database/cross-process boundary. The regression passed 10 consecutive isolated reruns. Full backend discovery then passed **250 tests: 248 PASS, 0 FAIL, 2 historical Bandit checks SKIPPED**.
- **Scope:** Test database only; no user Project, render, or production Job was modified.

# ERROR_LOG — Reproducible Incidents in the New Project

## MVP-QA-01 — Render AAC true peak and preview frame-count verification (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The user's distinct full `video_render` failed with `render_encoded_audio_true_peak_exceeded` after AAC decode; its options were muted original audio and subtitle replacement. The separate `render_preview` failed with `render_frame_count_mismatch`; it retained original audio and did not replace subtitles. On the approved 72-second source, the narration PCM measured **−19.8 LUFS / 0.0 dBFS sample peak** and AAC decode measured **−19.8 LUFS / −0.5 dBFS true peak**, above the unchanged −1 dBTP publication limit. The preview verifier compared its 10-second output against source frames outside the prefix; the piecewise `setpts` expression let out-of-prefix source frames fall through unchanged.
- **Resolution/verification:** Added mix-wide `loudnorm I=-16, TP=-2.5` plus a `level=false` limiter, sample-rate restoration and exact sample trimming before AAC. The output validator remains −1 dBTP. Preview video filters now select only frames in the approved source domain and use the exclusive preview `end_pts`; frame verification compares only source frames mapped inside the canonical prefix. Synthetic near-full-scale AAC and long-source preview regressions pass. Replayed both original option sets against a copied Project fixture: 10.000-second preview **300/300 frames**, **−16.1 LUFS / −2.5 dBTP**, 11.43 s; 72.000-second full render **2160/2160 frames**, **−17.1 LUFS / −2.4 dBTP**, 33.16 s. Both verified by the real FFmpeg/FFprobe render path.
- **Scope:** Investigation used read-only Project metadata and an isolated SQLite/media copy. The source Project database, media, approved SyncPlan, subtitle revision, translation, WAVs and artifacts were not modified. No ASR, Translation or VieNeu inference ran.

## MVP-QA-01 — Render/Preview duplicate submission guard and execution-time reporting (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** Render and Preview buttons could appear available while another task was active, and activity total time summed overlapping attempts twice.
- **Resolution/verification:** The frontend restores active Render/Preview/Subtitle Preparation jobs from persisted Project history, locks before submit, uses stable idempotency keys and reconciles with server jobs before submission. JobService checks the Render/Preview group under its serialized write transaction; same-key replay runs before the guard, and terminal Jobs release it. Failed concurrent Render-vs-Preview regression admits one queued Job only. Project runtime now unions actual Attempt intervals; overlapping-runtime, missing-interval and terminal-unlock checks pass. Output-folder renewal requires the same session, Project, ISSUED state and directory identity.
- **Scope:** Temporary test databases and synthetic fixtures only.

## RENDER-01F — Schema-aware export restart recovery (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** Full unittest discovery reached the historical v28→v29 migration fixture and startup recovery failed because the v32 export reconciler queried `render_export_records`, a table absent in that intentionally old schema.
- **Resolution/verification:** Export reconciliation now first checks for the table and reports zero work for schemas predating RENDER-01. The v28 fixture and a real FFmpeg/API named-export recovery test pass. Existing records are still verified against directory identity and managed-artifact size/SHA-256 before marking `EXPORTED`.
- **Scope:** Temporary synthetic databases and MP4 fixtures; no user Project database or media was accessed.

## RENDER-01F — Migration test target and recovery fixture wiring (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The v30→v31 preservation test ran the default latest migration (v32) before asserting v31; the newly added recovery test also referenced a fixture field that only existed on its local FastAPI app variable.
- **Resolution/verification:** The migration test now explicitly targets v31 and keeps its schema/history assertions. The recovery test uses its local app instance; the migration and API/export integration tests pass.
- **Scope:** Test harness corrections only; no production user data was accessed or changed.

## RENDER-01F — Render worker startup guard in API integration (resolved)

- **Date:** 2026-12-13 UTC+7.
- **Observed:** The production API/Job integration called the worker before `StartupRecovery.reconcile()`, so `JobService.claim_next_job()` correctly raised `startup_recovery_required`. After wiring recovery into the synthetic API harness, a retry with the same idempotency key exposed that collision detection ran before replay lookup.
- **Resolution/verification:** The integration now runs actual startup recovery. Render creation validates its idempotency key and replays an existing matching request before filesystem collision checks; changed payload/key reuse remains a conflict. The focused real-FFmpeg API/export test verifies same-key replay and different-key token reuse rejection.
- **Scope:** Temporary synthetic Project/API fixture and the explicitly retained synthetic qualification MP4 only; no user Project data was changed.

## SYNC-01 — Migration v29 composite foreign key (resolved)

- **Date:** 2026-12-12 UTC+7.
- **Observed:** First temporary v28→v29 migration failed `PRAGMA foreign_key_check` with `foreign key mismatch` because the approved-plan pointer referenced `(project_id, plan_id)` without a matching composite unique key on the plan table.
- **Resolution/verification:** Added `UNIQUE(project_id,id)` to `sync_plans`. Re-ran repeatable v28→v29 migration, Project-row preservation, `PRAGMA integrity_check` and `PRAGMA foreign_key_check`; all passed. Also covered by `backend/tests/test_sync_persistence.py`.
- **Scope:** Temporary test database only; no user database or Project data was accessed.

## UI-02 — Project creation retry after confirmation (resolved)

- **Date:** 2026-12-12 UTC+7.
- **Observed:** Replaying a confirmed video-to-Project request with the same idempotency key was rejected because its one-use preflight selection was already consumed.
- **Resolution:** Check the session-bound selection hash and exact idempotency digest first; replay the persisted Project/Import Job response before enforcing single-use state for a new request. Changed payloads and other sessions remain rejected.
- **Verification:** `test_project_and_import_job_commit_atomically_and_import_link_source` and the backend suite pass after the correction.

## TTS-LOCAL-01 — Windows startup and Job progress (resolved)

- **Date/time:** 2026-12-12 UTC+7.
- **Observed:** The VieNeu subprocess timed out while importing NumPy on Windows when its stdin reader was already active. Direct offline loading of the same SDK and snapshots succeeded. Synthetic batch regression also reproduced `invalid_progress` when inference and peak-memory counters reached the Job progress validator.
- **Resolution:** Start the IPC reader after SDK/model initialization. The Windows Job Object covers startup as well as inference and shutdown. Allow and validate both content-free counters in the Job progress contract.
- **Verification:** A real CUDA smoke loaded 25 presets and created verified WAV. Focused and full regressions passed after the validator fix. Sandboxed Windows fixture creation hit WinError 5 and was rerun with approval. The frontend smoke passed after its one-time bootstrap was exercised within the configured TTL.
- **API race observed in final regression:** Creating a TTS Job occasionally returned HTTP 422 while idle workers were polling the queue. The readiness probe now waits briefly for the shared lifecycle lock. An occupied GPU returns a distinct conflict only after that wait.

## TTS-01D — Retry lifecycle and artifact metadata validation (resolved)
- **Date/time:** 2026-11-26 UTC+7
- **Observed:** Focused synthetic retry tests showed transient failures stopped after one round; retrying Units never reached later rounds. Additional validation treated `ArtifactPublicationService.verify_ready()` metadata as top-level fields although it is returned under `verification_metadata`, causing READY Units to be marked unavailable. A queued-cancel test also found a missing `kind` projection in cancellation.
- **Resolution/verification:** Removed the early all-transient exit so eligible Units continue through bounded rounds, read the validator metadata from its canonical field, and included Job kind in cancel lookup. Focused retry, artifact, cancel and media logical-delete tests pass.
- **Scope:** Temporary test DataRoots and synthetic FFmpeg audio only; no live provider or user media.

## TTS-01C — Per-call diagnostic INSERT had a placeholder mismatch (resolved)
- **Date/time:** 2026-11-25 22:39 UTC+7
- **Observed:** Focused synthetic TTS retry tests intermittently ended Units as `tts_unit_failed` before the adapter call began; the per-call diagnostics INSERT supplied one extra value.
- **Resolution/verification:** Corrected the INSERT column/value mapping. The three-round retry regression now records FAILED/FAILED/READY across rounds 1/2/3; the complete 14-test TTS suite and focused recovery checks pass.
- **Scope:** Test-only synthetic adapter and temporary test databases; no provider request or user data was involved.

## TTS-01B — Edge-TTS intermittently returned no audio (observed; root cause inconclusive)
- **Date/time:** 2026-11-25 21:50–21:55 UTC+7
- **Observed:** In synthetic Windows provider qualification, direct Edge-TTS and the application adapter both intermittently raised `NoAudioReceived` / `tts_no_audio_received`. A direct NamMinh/+20% group had 10/12 valid audio files; sequential adapter had 11/12; adapter concurrency 3 had 11/12. A NamMinh/0% direct group was stopped after 11 attempts at 6 successes, 5 NoAudioReceived and three consecutive failures. No HTTP 429, HTTP status, Retry-After or WebSocket close code was exposed.
- **Recovery evidence:** Two case-specific repeats succeeded after longer waits (one after 15 seconds; another after 1 second); this does not establish an optimal retry delay. Current isolated Preview API → Worker → artifact validation/publication → result/playback path passed and did not reproduce the earlier Preview failure.
- **Scope/limitation:** Only synthetic text/audio in a temporary directory/DataRoot was used. Test E/F and browser playback were stopped/not run. No production code, dependency, configuration, user database or user audio was changed. See TTS-01B in CHANGELOG and `%TEMP%\tts01b-provider-eo1l5cin\diagnostics.json` for per-request results.

## LOCAL-01B — Runtime version probe read the wrong output stream (resolved)
- **Date/time:** 2026-11-25 16:03 UTC+7
- **Observed:** The installed `llama-server.exe --version` exits successfully and reports `build 12676` on stderr with empty stdout. The first synthetic Local Translation Job therefore failed before model loading with `local_runtime_version_mismatch`.
- **Resolution/verification:** Runtime identity validation now checks stdout and stderr. Focused regression tests pass (2); the subsequent Windows API Job loaded the installed model and completed 160/160 Units with a READY artifact. No user data was involved.

## TRANS-03A — Legacy translation tests import removed worker
- **Date/time:** 2026-11-25 12:00 UTC+7
- **Observed:** Full backend `unittest discover` ran 118 tests but reported 9 import errors. `backend/tests/test_translation.py` imports removed `TranslationWorker`; eight TTS tests load that fixture and fail at the same import. This is a test-suite compatibility issue after removing Gemini execution code; no production API error was observed.
- **Verification:** Focused translation-domain tests (2), health/API tests (13), and recovery tests (14) pass. Backend startup succeeds with Gemini credential environment variables unset. Frontend production build and development smoke tests (2) pass. Historical editor/TTS integration remains unverified until the fixture uses persisted history instead of Gemini execution.

## TRANS-02C - Recovery rejected invalid queued transition
- During focused synthetic recovery testing, SQLite rejected a direct QUEUED to FAILED update with `invalid job state transition`; the transaction rolled back.
- Corrected recovery to transition queued/cancellation-requested retired Jobs to CANCELLED and running Jobs to FAILED, preserving the existing state machine. Recovery regression PASS (14 tests), including queued, running and cancellation-requested cases. No user database was modified by this test.

## TRANS-02B — Synthetic Cloudflare qualification failed strict output acceptance
- **Date/time:** 2026-11-24 23:39 UTC+7
- **Scope/data:** Direct Workers AI requests used only a synthetic 48-Unit Chinese fixture; no Project transcript, Gemini, TTS or production Job was sent/run.
- **Observed:** On the UTF-8-correct Compact Text request (`max_completion_tokens=1024`), HTTP 200 completed in 18.646 s with `finish_reason=stop`, 836 input and 713 output tokens, but output covered only 40/48 IDs and emitted durations in the translation field. The prompt-only JSON candidate on the same fixture/settings returned HTTP 200 in 28.691 s, `finish_reason=stop`, 1,181 input and 986 output tokens; its content failed JSON parsing. A prior harness invocation transported Chinese characters as `?` due PowerShell pipeline encoding; its output is excluded from quality evidence. One separate direct-request invocation did not return its output to the tool, so its HTTP status and usage are unknown.
- **Confirmed code defect:** The adapter expected `result.response`, while the live Workers AI REST response used `result.choices[0].message.content`. The parser now uses only that observed final assistant content and never reasoning fields; adapter version advances to v2. The timeout ledger now stores the timeout exception class/phase and per-request rather than cumulative latency.
- **Remediation/limits:** Added schema v23 provider-strategy identity and redacted call diagnostics; Gemini, shared validation/persistence, chunking, prompt, current Cloudflare JSON wire, 6,000-token output ceiling and retry count remain unchanged. No Compact Text, native JSON Mode, or Thinking configuration is enabled. The observed disabled-thinking candidate received HTTP 200, but effect is unverified. These failures do not establish the prior production timeout cause or prove 48 Units are oversized.
- **Usage/charge:** Three request responses were captured: aggregate usage 2,706 input and 2,241 output tokens. At the published GLM-4.7-Flash Neuron rates this is approximately 96.46 Neurons, excluding the unrecorded invocation. The task's Cloudflare dashboard showed 0/10,000 before qualification; the known usage is within that daily free allocation. Exact usage for the unrecorded invocation is unavailable. No paid plan or account setting was changed.
- **Verification:** Focused backend translation tests **PASS** (51 tests); full backend regression **PASS** (164 tests). No Cloudflare production Job was run and no candidate is qualified for READY production use.

## TTS-01A — Edge-TTS chunk iterator exhausted before synthesis
- **Date/time:** 2026-11-24 20:33 UTC+7
- **Observed:** A live smoke with synthetic Vietnamese text returned from `Communicate.save()` without raising, but the generated MP3 was 0 bytes; the artifact validator correctly rejected it as `tts_audio_empty`, so it was not published or marked READY. The adapter's integrity check had consumed the one-shot `Communicate.texts` generator before calling `save()`.
- **Correction:** Buffer the library's lossless text chunks, validate token order after XML entity decoding, then restore the chunks for the library save call. Added a regression test proving the generator remains available to `save()`.
- **Verification:** TTS synthetic integration tests passed. Within the authorized five-synthesis live-smoke limit, a later one-sentence synthetic request produced a non-empty MP3; FFprobe/FFmpeg verification measured 54,720 samples at 24 kHz mono and rejected no silence. One separate provider request returned `NoAudioReceived` and remained an explicit failure. No user translation/video/audio was sent; no empty artifact was published.

## TRANS-01B — Draft editor retained leading whitespace
- **Date/time:** 2026-11-24 19:40 UTC+7
- **Observed:** The focused translation-revision test submitted an edited Unit with surrounding spaces; the saved response retained leading spaces while trailing spaces were removed by the existing punctuation normalizer.
- **Correction:** Trim surrounding whitespace at the draft-save boundary before invoking the shared punctuation normalizer; provider output normalization behavior remains unchanged.
- **Verification:** The focused migration, revision integrity, atomic save, 100/500/1000-unit fixture, and API session/CSRF tests passed after correction; the full backend suite (144 tests) and frontend production build also passed.

## TRANS-01A-FINAL-FIX — Translation resume and provenance contract defects
- **Date/time:** 2026-11-24 19:04 UTC+7
- **Observed:** Code review found Single-Pass omitted the Unit duration from its provider payload; worker resume checked only the current wire version; the final artifact used only the current provider object's in-memory call history. Translation request/persistence tests now verify these failure paths with captured payloads and simulated retries across two provider instances. No live Gemini call or user-data incident is claimed.
- **Correction:** Validate timing and include `duration_ms` for Single-Pass; version the changed wire contract; gate unfinished Runs against their immutable execution snapshot before provider creation; build manifest call provenance from the ordered SQLite ledger and Run configuration. Frontend async commits now validate selected Project/media/revision/run/job identity and respect consent state.
- **Verification:** Six focused backend regression tests **PASS**; frontend production build **PASS**. Real Gemini and browser interaction **NOT RUN**.

## TRANS-01A-UX-REFINE-001 — ASR result requires browser reload to appear
- **Date/time:** 2026-11-24 18:06 UTC+7
- **Observed:** Product Owner reported that a newly completed ASR Job showed no transcript until browser reload. The same report requested checking translation completion synchronization.
- **Root cause confirmed by source control flow:** The ASR polling effect called `setAsrJob(READY)` before awaiting ASR Runs and transcript revisions. Its dependency included the full `asrJob` object, so the state update caused React cleanup (`stopped = true`) while those fetches were still pending; subsequent state commits were discarded. Translation polling similarly committed the Job before fetching the Translation Run, and its effect depended on the full Run/Job state, allowing cleanup before the paired data was committed. This establishes a deterministic race from the source; interactive reproduction is **BLOCKED** while the existing UI/backend listeners occupy 127.0.0.1 ports 5173 and 8000.
- **Correction:** Fetch Job, matching Run and revisions first; validate Project/source identity against the currently selected context; then commit related state together. Polling effects are keyed to stable identities rather than whole mutable objects. Automated UI interaction remains NOT RUN.
- **Status:** Frontend production build passed; backend contract tests cover the service state but cannot directly prove browser rendering. Windows UI acceptance remains pending.

## TRANS-01A-ENGINE-COMPLETION-001 — Credential value surfaced by diagnostic command; Gemini Free Tier returned 503
- **Date/time:** 2026-11-24 15:45 UTC+7
- **Task/environment:** TRANS-01A-ENGINE-COMPLETION; Windows; configured local `.env`; Gemini API calls used only synthetic dialogue and the documented Free Tier model.
- **Observed security incident:** A repository search command included the root `.env` file and its configured credential value appeared in command output. The value was not copied into source, diagnostics, this log, or the change record. Because the conversation/tool output may be retained, the Product Owner should rotate that credential after review. No account or provider settings were changed by this task.
- **Observed provider incidents:** With valid Unicode input and one HTTP attempt per adapter call, Interactions returned HTTP 503 once in the 8-Unit comparison. Generate Content completed the same 8-Unit structured request in one physical HTTP request with exact IDs. In the 100-Unit synthetic run, Pass 1 returned 503 once, then succeeded on a separate bounded retry; Pass 2 returned 503 once. These observations identify no provider-side cause. No model fallback was enabled.
- **Request budget:** The valid-Unicode A/B used 2 measured HTTP requests. Three earlier route/schema probes and the first 100-Unit attempt added 4 observed requests; the final 100-Unit Pass 1 retry and Pass 2 added 2. An earlier preliminary harness did not return its transport summary and could have used at most 4 requests. Conservatively, the entire sweep used no more than 12; no live calls were made afterward.
- **Assessment:** Generate Content is the only route with successful valid-Unicode A/B evidence. Long-run Pass 2, an end-to-end persisted Job restart, and G4 remain unverified.

## TRANS-01A-ENGINE-OPTIMIZATION-001 — Small translation payload returned 503; separate output mapping rejected
- **Date/time:** 2026-11-24 13:41 UTC+7 (local diagnostic event time)
- **Task/environment:** Existing Windows local app diagnostics for `gemini-3.5-flash-lite`; inspected only allow-listed metadata, not transcript or response bodies.
- **Observed:** One 10-Unit request (2,319 prompt characters; local estimate 580 tokens) returned HTTP 503 on both bounded provider attempts. The diagnostic did not observe physical HTTP count. A separate 10-Unit request returned HTTP success but failed strict `gemini_response_mapping_invalid` validation.
- **Assessment:** The 503 occurred on a small request, so excessive payload size is not supported as its cause. The evidence does not identify Google's internal capacity cause. A successful HTTP response can still be unusable when output IDs/mapping fail validation; such a run must stay failed/reviewable and must not publish READY.
- **Verification:** Metadata was present in the existing local diagnostic JSONL. No live requests were sent during this task because PO set the live-test budget to $0. Automated mapping/503 regressions pass.
- **Remaining:** No model/API A/B evidence or real long transcript. Do not claim 503 resolved; G4 remains unaccepted.

## TRANS-01A-RETRY-FIX-001 — Interactions SDK nhân đôi request 503 với retry của adapter
- **Date/time:** 2026-11-24 13:34 UTC+7
- **Task/environment:** TRANS-01A-RETRY-FIX; Windows; ứng dụng pin `google-genai==2.34.0`, model `gemini-3.5-flash-lite`. PO báo AI Studio có 6 request, cả 6 lỗi HTTP 503, 0 output token cho lần dịch Demo2 gồm 10 câu.
- **Reproduction:** Với SDK 2.34.0, `HttpRetryOptions(attempts=1)` trên Interactions thực hiện thêm 1 retry. Transport mock qua SDK ghi nhận 2 HTTP request cho một `interactions.create`. Trong source, `GeminiProvider.translate` gọi SDK tối đa 3 lần cho cùng pass.
- **Root cause:** Retry multiplication `3 adapter calls × 2 HTTP requests/SDK call = 6 HTTP requests` khi Pass 1 luôn trả 503. Worker chỉ gọi Pass 2 sau khi Pass 1 đã trả về và qua mapping validation; do đó không có Pass 2 trong trường hợp này. Số request thực tế PO báo khớp đường gọi tái hiện; do lần chạy cũ không có request ID/log chi tiết nên không thể liên kết từng request lịch sử với JobAttempt cụ thể. Không có bằng chứng cho giả thuyết “retry quá nhanh gây 503”; 503 là response của Gemini.
- **Remediation:** Nâng pin lên `google-genai==3.6.1` — release chính thức sửa `Interactions retries = attempts - 1` — và đặt `attempts=1`, chọn API `v1beta` tường minh. Chỉ adapter quản lý retry: tối đa một lần cho 503/lỗi kết nối tạm thời; quota 429 dừng ngay. Job/Attempt không tự chạy lại FAILED; manual retry giữ các pass/chunk đã hoàn tất, áp dụng cooldown theo metadata Retry-After đáng tin cậy. Xem CHANGELOG TRANS-01A-RETRY-FIX.
- **Regression/verification:** SDK 3.6.1 HTTP transport mock xác nhận 503 tối đa hai HTTP request cho Pass 1 và không gọi Pass 2; 503 một lần rồi thành công hoàn tất hai pass dùng 3 HTTP request; 429, lỗi 400/401/403/404, timeout/cancel, redaction, cooldown, Bulk-First và duplicate Job được kiểm tra. Backend **PASS** (120 tests), frontend build **PASS**, Windows launcher smoke **PASS** (2/2). Một mẫu tiếng Trung tổng hợp qua Gemini thật hoàn tất 2 pass với 2 generation SDK calls và mapping/schema hợp lệ; không dùng transcript Demo2.
- **Remaining:** Demo2 translation qua UI, kết quả lưu qua restart sau Gemini thật và browser review **NOT RUN**. G4 vẫn chưa được PO nghiệm thu.

## ASR-01A-INFERENCE-FIX-001 — Faster-Whisper truyền tham số PyAV đã bị loại bỏ
- **Date/time:** 2026-11-23 19:43 UTC+7
- **Task/environment:** ASR-01A-INFERENCE-FIX; Windows, Python 3.14.2, Faster-Whisper 1.2.1, PyAV 19.0.2, CTranslate2 4.9.1; Demo2.mp4 là MediaAsset COPY READY.
- **Reproduction:** Chọn MediaAsset READY, tạo ASR Job với model base, CPU, không tải model; FFmpeg tạo WAV mono PCM 16 kHz hợp lệ, sau đó Faster-Whisper bắt đầu inference.
- **Observed:** Adapter chuyển lỗi thành `asr_inference_failed`; exception gốc là `TypeError: open() got an unexpected keyword argument 'metadata_errors'` tại `faster_whisper/audio.py` khi gọi `av.open`.
- **Root cause:** PyAV 19 đã loại bỏ đối số `metadata_errors`, trong khi Faster-Whisper 1.2.1 vẫn truyền đối số đó.
- **Remediation:** Ghim PyAV `18.1.0` trong `backend/requirements.txt`. Thêm regression giải mã qua `faster_whisper.audio.decode_audio` và diagnostic local có lọc, liên kết Job/Attempt/phase mà không lưu traceback, đường dẫn hay nội dung media.
- **Regression/verification:** PyAV decode test PASS. Faster-Whisper thật chạy CPU/int8 với Demo2 COPY: Job READY, 10 Segment có timestamp; transcript đọc lại sau khi khởi tạo DB/service mới. Backend suite PASS (85 tests), frontend build PASS.
- **Remaining:** UI interaction/browser visual test NOT RUN; launcher smoke BLOCKED bởi cổng 5173/8000 đang được tiến trình hiện hữu giữ. G3 chưa được PO nghiệm thu.

# ERROR_LOG — Reproducible Incidents in the New Project

## MEDIA-01A-FIX-001 — Import POST rejected because body model was parsed as query
- **Date/time:** 2026-11-23 16:56 UTC+7
- **Task/environment:** MEDIA-01A-FIX; Windows development environment, exact Windows build not recorded.
- **Reproduction:** Open an existing Project, select COPY, choose a video, then let the UI POST JSON `{selection_id, mode}` to `/api/v1/projects/{project_id}/media/imports` with its existing session/CSRF/Host/Origin headers.
- **Observed before fix:** HTTP 422 `validation_error`, sanitized detail `[{"field":"query","type":"missing"}]`. Reproduced with TestClient using the same method, URL shape, body and security headers.
- **Expected:** FastAPI validates JSON fields `selection_id` and `mode`, then validates the supplied selection and creates the durable import Job only when the selection is valid.
- **Root cause:** `ImportRequest` was declared inside `create_app`, while `main.py` uses postponed annotations. FastAPI observed `body` as `ForwardRef('ImportRequest')` outside the local class scope and classified it as a required query parameter. Route inspection showed one required query field named `body` and no body fields.
- **Remediation:** Move `ImportRequest` to module scope. Keep both fields required and `extra="forbid"`; do not weaken session, CSRF, Origin/Host or selection validation. Also make the `MediaAsset READY` transition and Job READY commit atomic so the API/UI cannot observe a successful Job while its asset is still PENDING.
- **Regression/verification:** The regression POST with valid JSON now reaches selection validation and receives 404 `selection_invalid` for a deliberately invalid token; omitting `mode` still returns 422 with field `mode`. Real FFmpeg fixture integration through FastAPI completed COPY and LINK Jobs, verified FFprobe metadata, preserved the source hash and returned both MediaAssets after reopening the database. Full backend suite: PASS (60 tests); frontend build: PASS.
- **Windows manual status:** Native picker and UI verification NOT RUN/BLOCKED. Launcher smoke was blocked because ports 5173/8000 were occupied by existing Node/Python processes owned by the current Windows account; neither process was stopped.

For known failure patterns from the reference ZIP, use `docs/09_LEGACY_REUSE_AUDIT.md`. Do not import them as incidents in the new project.

Each future incident should record: ID, date/time UTC+7, Task ID, environment, reproducible steps, observed/expected result, sanitized trace, root cause, remediation, regression test, and verified state.
## SYNC-01 — Manual override gap bound evaluated before initialization (resolved)

- **Observed:** Source review found the explicit manual override branch read `gap_limit` before the per-Unit bounded gap was calculated. Any manual override could raise `UnboundLocalError` in planning.
- **Correction:** Compute the next Unit/source-boundary gap and its policy cap before either override or automatic planning. Added a regression case for an override that consumes only the available 200 ms gap.

- **Verification:** `backend/.venv` Python 3.14.2 unittest domain suite and real-worker integration pass; pytest is not required. The exact-boundary manual video slowdown and downstream timestamp movement are covered. See `docs/SYNC-01_IMPLEMENTATION_REPORT.md`.

## SYNC-01F — Worker used non-existent Unit timestamp fields (resolved)

- **Observed:** First real SyncWorker/FFmpeg integration run raised `AttributeError` before processing a Unit because the worker read `SyncUnitInput.start_us/end_us`; the typed domain contract exposes `source_start_us/source_end_us`.
- **Correction:** Use the canonical source timestamp fields at the worker's Unit duration calculation.
- **Verification:** Focused Sync integration and full backend unittest discovery pass under backend Python 3.14.2. No test assertions were removed.

## SYNC-01F — Manual minimum video rate rounded below policy (resolved)

- **Observed:** A requested manual video rate of exactly 0.85× was converted to an integer-microsecond duration using ceiling; recomputing the rational rate yielded a value infinitesimally below 0.85× and incorrectly flagged a conflict.
- **Correction:** Floor manual duration conversion so its realized rational rate remains within the requested lower bound; added an exact minimum boundary assertion.
- **Verification:** Domain and real-worker integration suites rerun under `backend/.venv` Python 3.14.2; see SYNC-01F report.

## SYNC-01F — Estimated audio tempo exceeded the actual Unit window (resolved)

- **Observed:** Windows FFmpeg produced an atempo WAV whose measured sample duration exceeded the available Unit window plus gap even though the estimated candidate fit. The worker rejected that candidate instead of selecting the next viable rate.
- **Correction:** Re-run atempo from the verified raw WAV with the next valid audio rate; if audio-only candidates do not fit, continue through balanced feasibility. Persist the realized selected rate/extended-limit provenance and place from the measured sample count.
- **Verification:** Synthetic real-worker integration measured 1.40× output, detected overrun, regenerated at 1.45× and verified 11,664 samples / 243,000 µs, hash, plan placement and deterministic cache replay. Full backend unittest discovery passes (174 tests) under Python 3.14.2.

## RENDER-01A — WAV verification compared PCM frames with whole-file hash (resolved)

- **Date/environment:** 2026-12-12; Windows, Python 3.14.2, PyAV 18.1.0, FFmpeg/FFprobe 8.1.2.
- **Observed:** Core narration assembly rejected a valid selected WAV because it compared the SHA-256 of PCM frame payload bytes with the artifact SHA-256, which covers the complete RIFF/WAV file.
- **Correction:** Re-hash and compare the complete selected WAV artifact before streaming its PCM frames; validate channels, format, sample rate and frame count separately while assembling.
- **Verification:** Synthetic approved-SyncPlan render and portrait/landscape/VFR render tests pass; assembled 48 kHz output frame count equals absolute SyncPlan sample quantization.

## RENDER-01A — Deep dependency comparison used the wrong snapshot shape (resolved)

- **Observed:** Initial render-input validation compared the worker's reduced job-creation dependency identity to the persisted plan's full source-probe snapshot, causing a valid approved plan to be rejected.
- **Correction:** Re-read current inputs through the Sync dependency verifier and compare the full source/translation/TTS identity structure persisted with the immutable SyncPlan; separately cross-check database fields, manifest digest and plan JSON.
- **Verification:** Actual TTS → SyncWorker → approve → deep render validation → FFmpeg MP4 fixture passes; draft and tampered-manifest cases are rejected.

## RENDER-01B — Background tempo included uncovered trailing silence (resolved)

- **Date/environment:** 2026-12-12; Windows, FFmpeg 8.1.2, backend Python 3.14.2.
- **Observed:** Real `atempo` output could differ from the mapped target by more than the allowed sample correction when source WAV ended before its TimeMap interval; trailing synthetic silence was being stretched with covered audio.
- **Correction:** Retiming now passes only the absolute source-covered samples through FFmpeg and places uncovered leading/trailing portions as silence on the output timeline; actual samples are measured and checked before boundary correction.
- **Verification:** Multi-interval fixture with non-zero audio start and source audio shorter than video passes exact total sample count, bounded corrections, stereo preservation and seam checks.

## RENDER-01B — Stereo FFmpeg trim counted channel samples (resolved)

- **Date/environment:** 2026-12-12; Windows FFmpeg 8.1.2.
- **Observed:** `atrim=end_sample` did not produce the expected stereo WAV frame count because FFmpeg's sample counter did not correspond to WAV frames in the assumed way.
- **Correction:** Use exact duration derived from target frame count/sample rate for the affected stereo interval operation; verify decoded channel count and frame count after processing.
- **Verification:** Identity-map stereo fixture retains source samples exactly; multi-retime stereo fixture has the canonical 180,000 output frames.

## RENDER-01B — Cancellation harness counted taskkill helper (resolved)

- **Date/environment:** 2026-12-12; Windows process-tree cancellation test.
- **Observed:** Real Bandit cancellation test reported two launched processes because its `Popen` spy also counted `taskkill.exe`, a child-cleanup helper, as a second inference launch.
- **Correction:** Restrict the spy to the configured Bandit Python executable. No production process behavior was changed.
- **Verification:** Actual Bandit subprocess cancellation exits the worker tree and removes partial result artifacts; actual throttled FFmpeg cancellation also exits and removes its partial MP4.

## SYNC-01 approval race before active-plan transaction (resolved)

- **Observed:** Upstream source/translation/TTS identities and selected WAVs were checked before `BEGIN IMMEDIATE`; an upstream pointer could change between those checks and transaction-time approval.
- **Correction:** Under the approval transaction, compare source identity/generation/status, accepted translation revision/fingerprint/generation, active TTS Run/manifest, and active SyncPlan pointer generation/lock version using database reads only. File hashing and FFmpeg remain outside the transaction.
- **Verification:** A regression changes source generation in the pre-transaction verification window; approval rejects the stale plan. SYNC approval CAS and real RENDER deep-validation tests pass.

# MVP-QA-04 — bootstrap expired during slow startup (resolved)

- **Date/environment:** 2026-12-14; Windows launcher, backend Python 3.14.2, existing local data root.
- **Observed:** First `dev.ps1 -SmokeTest -NoBrowser` run had backend health become reachable, but the session bootstrap returned HTTP 410 `bootstrap_expired`; smoke result was 1/2 pass. Backend startup included database initialization/recovery before the 60-second secret window elapsed.
- **Root cause:** `secret_deadline` was calculated while constructing the app, before FastAPI lifespan startup completed. A slow startup consumed the one-time token lifetime before the UI could use it.
- **Correction:** Keep the same 60-second deadline as a fallback for direct non-lifespan `TestClient` use, and reset the one-time window after database initialization, recovery and worker startup in the real API lifespan. Session binding, exact origin/host checks, CSRF, loopback, rate limiting and one-time consumption remain unchanged.
- **Verification:** A delayed-start clock regression passes. Re-run `dev.ps1 -SmokeTest -NoBrowser`: both the development UI/proxied session smoke and foreign-origin/anonymous rejection pass (2/2). The real-FFmpeg named-export API test passed on focused rerun after preserving direct TestClient compatibility.
- **Full-suite discovery:** The first 253-test run exposed that `test_project_api_directory_selection_real_ffmpeg_and_atomic_named_export` constructs TestClient without lifespan. `secret_deadline=None` blocked that established fixture with 410. Reinitialized the deadline at app construction and retained post-start reset for runtime. Focused named-export and delayed-start tests passed. Final backend discovery then passed: **253 run, 251 PASS, 0 FAIL, 2 historical Bandit checks SKIPPED**. No retry, test removal or weakened assertion was used.

## RENDER-01B-Q — Non-contributing Bandit padding windows and Windows cancel cleanup (resolved)

- **Date/environment:** 2026-12-12; Windows, backend Python 3.14.2; isolated Bandit Python 3.11.9 / PyTorch 2.0.0+cu118 / CUDA 11.8.
- **Observed:** The upstream standard handler unfolded 51 windows for 2 seconds although only 9 intersect its retained output crop; on a 72.0065-second source it unfolded 122 windows/channel while 42 could not affect the output. Separately, a real process-tree cancel test left `worker.log` locked and TemporaryDirectory cleanup raised `PermissionError`.
- **Root cause:** Padding and end-padding windows outside `[front_pad, front_pad + samples)` still entered model inference even though overlap-add crops them away. Worker stdout/stderr redirection to a file could leave the file handle inherited/held during Windows process-tree termination.
- **Correction:** Select windows by exact intersection with the unchanged fold crop, retain omitted indices as zero windows for the original fold normalization and positions, and version the processor fingerprint. Redirect worker stdout/stderr to `DEVNULL`; stable worker status/error codes remain in the result manifest.
- **Verification:** Full vs reduced crop overlap-add numerical test is sample-identical; fixture counts 2s 9/51, 2.5s 10/52, 8.25s 16/58 and 72.0065s 80/122 pass. Real isolated worker inference/artifact verification/cache replay and actual Windows process-tree cancel/partial-output cleanup pass. Same-source cold b2/h1 repeat produced identical four stem hashes.
- **Quality boundary:** Optimization does not change boundary padding or establish speech-separation quality. Real media has no clean dialogue/background references; owner listening remains pending.

## RENDER-01B-R — FFmpeg limiter auto makeup violated true-peak ceiling (resolved)

- **Date/environment:** 2026-12-12; Windows, FFmpeg 8.1.2, backend Python 3.14.2; real Project audition audio was written only to `D:\AI\AutoDub-qualification\RENDER-01B-R`.
- **Reproduction:** Build an adaptive-ducted source plus verified narration mix, normalize/limit using the existing filter `loudnorm=... , alimiter=limit=0.841395`, then inspect the completed PCM WAV's sample peak and `ebur128=peak=true` report.
- **Observed:** `loudnorm` diagnostics reported approximately −1.5 dBTP, but the saved final WAV reached 32767/−32767 (approximately 0 dBFS); post-output `ebur128` reported 0.0 dBFS. The AAC encode inherited that unsafe ceiling.
- **Root cause:** FFmpeg `alimiter` defaults to `level=true`, applying automatic output level after limiting. The loudnorm JSON was being treated as final output evidence even though later filters changed the signal.
- **Correction:** Set `alimiter=...:level=false`. Re-measure loudness and true peak from the finished PCM WAV itself and fail when it exceeds the fixed profile limit. Add post-AAC decoded-stream measurement and render rejection above −1 dBTP.
- **Verification:** Real Project final mix now measures −15.9 LUFS, −1.5 dBTP, zero clipped samples, 3,456,000 stereo samples. Audio-only 48 kHz AAC measures −15.9 LUFS / −1.5 dBTP with 3,456,000 presentation samples; WAV/AAC correlation offset was 0 samples. Focused audio/render tests pass, including true-peak assertion after AAC synthetic renders.
## RENDER-01C-Q — Fixed-region runtime total double-counted safety scans (resolved)

- **Date/environment:** 2026-12-13; Windows, isolated PaddleOCR CPython 3.11.9 CPU; authorized Project frame qualification only.
- **Observed:** The refined Fixed-region summary reported 90.984 s by summing the 16.534 s calibration recognition, 69.723 s detection-only wall, and 4.727 s sparse safety scans, even though the safety scans execute inside that detection-only wall interval.
- **Root cause:** Component durations from nested work were summed as if they were independent wall-clock phases.
- **Correction:** Recorded sparse safety-check time as a diagnostic subset, not an additive phase. Correct Fixed total is 0.899 s OCR initialization + 2.142 s detector initialization + 16.534 s calibration + 69.723 s refined detection wall = **89.298 s**. Auxiliary 101.412 s full-frame detection-score pairing pass remains excluded from both mode comparisons.
- **Verification:** Recomputed from recorded run timings and updated `D:\AI\AutoDub-qualification\RENDER-01C-QD\fixed-region-runtime-refined.json` and the implementation/setup reports. No inference, Project data or artifact was modified by this correction.
# MVP-QA-04 — NVENC smoke fixture below encoder minimum (resolved)

- **Date:** 2026-12-14 UTC+7.
- **Observed:** After the Product Owner updated the NVIDIA driver, a synthetic 320×240 H.264/AAC encode using the installed FFmpeg succeeded, but RenderEngine selected `libx264`. Its capability smoke failed with `Frame Dimension less than the minimum supported value` because the smoke frame was only 96×64.
- **Resolution/verification:** Raised only the tiny synthetic smoke fixture to 320×240, retaining the current `h264_nvenc` preset/rate-control/pixel-format arguments and 60-second cache. The smoke and production encoder-selection path then selected `h264_nvenc`; a 2-second synthetic render produced 60 H.264 frames plus 48 kHz AAC, passed FFprobe and full decode, and reported the verified SHA-256 in `docs/MVP-QA-04_FINAL_POLISH_REPORT.md`.
- **Scope:** Synthetic qualification files only under `D:\AI\AutoDub-qualification\MVP-QA-04-FINAL-POLISH`; no driver, FFmpeg binary, user Project or artifact changed.

## MVP-QA-04 — Cancellation regression assumed CPU-only encoding (resolved)

- **Date:** 2026-12-14 UTC+7.
- **Observed:** After the corrected NVENC smoke began selecting hardware on supported media, the process-tree cancellation test's 108×192 synthetic input first launched NVENC and then the expected single fallback, so its unchanged assertion that one FFmpeg process launches failed before reaching the intended cancellation check.
- **Resolution/verification:** Made that lifecycle test explicitly request `libx264`; it now isolates cancellation from encoder capability/fallback while retaining assertions that the active FFmpeg process exits and no partial MP4 survives. Cancellation plus NVENC cache/fallback passed in isolation; the corrected full focused suite passed **60 tests**, and full unittest discovery passed **253 (251 PASS, 0 FAIL, 2 historical skips)**.
- **Scope:** Synthetic test fixtures only; no production encoder selection or fallback behavior changed.

## P0-FIX-01 — Empty Render history caused Project workspace crash (resolved in source; browser verification blocked)

- **Observed evidence:** Product Owner supplied Console error `Cannot read properties of undefined (reading 'export_status') at RenderPanel.tsx:443`, occurring when opening a Project. The exact browser failure was not independently reproduced in this session.
- **Root cause:** `current` was `history[0]` with `history=[]`; `job` was `null`. The condition `current?.job_id === job?.id` evaluated `undefined === undefined`, then accessed `current.export_status`. Hub panels mount while hidden, so this occurred on Project open before Hub 03's first fetch. No per-Hub boundary contained the exception.
- **Correction:** Match only when both Job and current history objects exist; validate Render readiness/history response shapes; retain valid history on refresh failure, expose retry, and discard out-of-order refresh responses. Add Hub-local fallback/retry/Home boundaries for Hubs 01–04.
- **Verification:** P0 frontend regressions **7 PASS**, workspace source contracts **7 PASS**, production build **PASS**. Backend full unittest and final static checks: see `docs/P0-FIX-01_WORKSPACE_BLACK_SCREEN_REPORT.md`. Native Computer Use pipe unavailable; real browser workflow and error injection remain **BLOCKED / NOT RUN**.
- **Scope:** No database, Project, artifact, history, browser storage, AI model/prompt/settings, SYNC/RENDER algorithm or gate/acceptance state changed.

## P0-FIX-02 — ASR result fetch was cancelled by unrelated renders (corrected in source; browser verification blocked)

- **Observed:** Product Owner reported no transcript after three successful recognition executions. Read-only inspection of the configured database found one Run/Job/Attempt for the named Project/source. That Run is current and active, has a READY artifact whose file hash matches recorded metadata, and one ACCEPTED transcript revision. The database evidence does not support auditing the two additional reported executions.
- **Root cause:** The terminal ASR effect depended on `selectedProjectJobs`, a new filtered array each render, and transcript dirty/edit state. It set a terminal handled marker before awaiting result reads. An unrelated render ran cleanup and discarded the in-flight result; subsequent passes saw the marker and skipped loading.
- **Correction:** Current/stale lineage is now returned with Run metadata and validated by the client. Startup and terminal Job reconciliation share an in-flight-keyed loader; unrelated Job/progress/editor renders do not cancel it. Read failures remain retryable with bounded retries and a read-only retry action.
- **Verification boundary:** Focused tests and full suite results are in `docs/P0-FIX-02_ASR_RESULT_RECOVERY_REPORT.md`. Browser open/reload/Hub navigation remains **BLOCKED / NOT RUN** if the local Computer Use host is unavailable. No new inference or mutation of Project data was performed.
