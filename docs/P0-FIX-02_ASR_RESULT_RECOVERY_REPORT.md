# P0-FIX-02 — ASR Result Recovery & Lifecycle Reliability

**Status:** Source correction and automated checks completed; **Technical Review pending**. Product Owner acceptance and G5/G6/G7 are not recorded.

## Scope and preservation

- Branch `main`, initial HEAD `92ee1ec589e99017c1ce64cef933d4489a5ec7b8` matched the prompt baseline. The working tree was clean before this task. No reset, checkout, commit or push.
- Read-only Project forensic used SQLite URI `mode=ro`, `PRAGMA query_only=ON`, and a read transaction. No migration or write statement was run against the user's database.
- No ASR inference, Job creation, transcript approval, Translation, TTS, SYNC or RENDER execution. No model, prompt, ASR configuration, database/artifact, revision or downstream output was changed.

## A. Read-only database forensic

Database selected by the running application's configured default data root: `C:\Users\hocha\AppData\Local\AutoDub-Local\autodub.sqlite3` (schema v33). Project and source were found by name, not by hardcoded ID.

| Item | Observed value |
|---|---|
| Project | `Finish-02` — `422db9e4-79bb-4cdc-9636-652453032254` |
| Processing source | `FDown.vn_douyin_downloader_929c.mp4` — Asset `afd81969-a368-4bbf-9247-df7d7312f46e`, generation 1, READY |
| Source SHA-256 / size | `32ef5398444bd8439515809639f807285a0b672f0df5b5f0cfcf0b63071c8d1b` / 57,599,658 bytes |
| ASR Runs / producer Jobs / Attempts in this Project/source | **1 / 1 / 1**; prompt reports three executions |
| ASR pointer | Active artifact `6d8aecaf-6d06-4df3-915d-3fa626cbba61`; input generation 1; pointer generation 1; input fingerprint `6f834106acca50530714b895f59acef6b9a21118e5ee375a9e268a831006662e` |

The three-run audit requested by the prompt cannot be completed from the configured database: it contains only one matching Run row, not three. No second data root was configured in the current shell or launcher. The running backend command uses this repository's `backend/.venv` and default app configuration. The two additional executions are therefore recorded as **NOT FOUND IN CONFIGURED DATABASE**, not guessed or represented as stale.

| Run | Created / status | Source / fingerprint | Artifact | Producer Job / Attempt | Activation |
|---|---|---|---|---|---|
| `3965dedb-a754-452a-9e58-0653df3eeaf0` | 2026-12-13 13:13:10 UTC / READY; completed in 101,376,871 µs | Current Asset `afd81969-a368-4bbf-9247-df7d7312f46e`, source generation 1; fingerprint matches current ASR pointer and Job | `6d8aecaf-6d06-4df3-915d-3fa626cbba61`, `transcript_json`, READY; 13,733 bytes; SHA-256 `c8e2191b467daf086bcb00bedbbe390d92d642eb2ee333bfdb3fa40616e40511` | Job `fe22842b-0c53-4cac-8284-d45316dec946`, READY; Attempt `b3bd6009-9cc1-43eb-b7db-b284c9346fc5`, #1, SUCCEEDED | `ACTIVE`; pointer references artifact; Run is current for the selected source |

The actual managed artifact file was safely resolved under the configured data root and read only. Its SHA-256 and size match artifact metadata. Run contains 50 Segments. Transcript Revision `50dd7e96-1bd6-4461-84e6-2725c8c19749` is ACCEPTED, active generation 1, tied to this Run. Transcript text was not copied into this report or logs. Thus one valid active result is present; **no recovery write or pointer CAS was needed**. There is no evidence from this database of a Run missing its artifact, a stale Run, or a current active Run hidden by the backend `is_active` query.

## B. Root cause and correction

1. **Frontend race (source-confirmed):** terminal ASR handling depended on `selectedProjectJobs`, a new `filter()` array on each render, and transcript dirty/edit booleans. It recorded `${job}:${status}` as handled before the asynchronous Run/revision reads completed. Unrelated renders triggered cleanup, discarded the response, and later effect passes returned permanently on the handled marker.
2. **Job versus activation:** Job READY did not prove that the attempt activated a current Run. Before this correction, the ASR Run list exposed `is_active` but not producer/attempt/artifact activation lineage. Backend `complete_attempt()` already applies the input/pointer CAS and may correctly leave a READY Job with a STALE Attempt; that behavior was preserved.
3. **Run selection and API:** Hub 01 now requires one unique Run for the exact Project/source with active/current pointer and source generations, matching artifact fingerprint and READY state, producer Job READY, Attempt SUCCEEDED and activation ACTIVE. Run detail identity and producer lineage are rechecked before installing Segments or revisions. API response checks reject malformed list/detail identity. `is_active` retains its prior meaning.
4. **Artifact and source mismatch:** No mismatch was found in the only persisted Run. Artifact metadata/hash and source snapshot matched. Browser runtime behavior was not independently reproduced because the browser host was unavailable.

Implementation details:

- The startup Project/source result read and terminal Job reconciliation call the same deduplicated in-flight loader. Stable Job/Attempt scalar fields, Project and source identities drive reconciliation; filtered-array identity and transcript editor state no longer trigger cleanup.
- Responses are ignored if the selected Project/source changed. A result is marked `RESOLVED_ACTIVE` only after the unique Run, detail lineage and revision request pass. Dirty or actively edited transcript content is not replaced.
- Result lifecycle distinguishes `NOT_STARTED`, `LOADING`, `RETRYABLE_ERROR`, `RESOLVED_ACTIVE`, `RESOLVED_STALE` and `NO_VALID_RESULT`. Read errors retry with bounded exponential delays and an explicit **Thử tải kết quả lại** action. Retry performs GET/reconciliation only; it does not create a Job or run inference.
- There is no Run-history dropdown, UI redesign, migration, stale activation, approval, new revision or backend pointer mutation.

## C. Recovery and data effects

- The single observed Run was already ACTIVE/current and its artifact and accepted revision were intact. It is loaded by the corrected Project-open flow; this is read-only recovery at the UI/API layer.
- No CAS, database update, new Job, new Attempt, Faster-Whisper, Translation or downstream execution occurred.
- All existing Runs, artifacts and revisions remain in place. The unobserved two reported executions remain unclassified pending Technical Review of the data-root discrepancy.

## D. Verification

| Check | Result |
|---|---|
| Backend focused ASR + Jobs + Artifacts + Transcript + Translation tests | **91 PASS** |
| Frontend `npm run test:p0-fix-02` | **4 PASS** (source-contract and deferred-context regression checks; not a mounted React/browser test) |
| Frontend `npm run test:p0-fix-01` | **7 PASS** |
| Frontend `npm run test:workspace-contracts` | **7 PASS** |
| Frontend TypeScript + Vite production build | **PASS** |
| Full backend `unittest discover -s tests -v` with `backend\.venv\Scripts\python.exe` (Python 3.14.2) | **253 run, 251 PASS, 0 FAIL, 2 historical Bandit runtime checks SKIPPED**; 364.011 s |
| Python `compileall -q app tests` with `backend\.venv\Scripts\python.exe` (Python 3.14.2) | **PASS** |
| Frontend direct launcher smoke | **NOT RUN** — needs `AUTODUB_SMOKE_BOOTSTRAP_SECRET` from `dev.ps1`; existing task history records direct invocation without that launcher secret returns HTTP 410. Browser host also unavailable. |
| `git diff --check` | **PASS** (Git reports existing LF→CRLF working-copy notices only) |
| Browser Project open, Hub switch, reload/reopen, approved/original view | **BLOCKED / NOT RUN** — Computer Use reports native pipe unavailable and browser access host unavailable |

Browser failure evidence: `Computer Use native pipe is unavailable: failed to connect native pipe: The system cannot find the file specified. (os error 2)` and `The browser access host is unavailable`. Compilation, source-contract tests and backend/API tests are not browser acceptance. No screenshot or manual interaction pass is claimed.

## E. Remaining limits and handoff

- Technical Review should confirm whether the user's three reported ASR executions were made against another configured data root/database. Current forensic evidence is exact only for the application's configured database described above.
- End-to-end workflow in an actual browser (open/reopen/reload, Hub switching, source isolation, original/approved view and no duplicate ASR Job) remains **BLOCKED / NOT RUN**.
- Product Owner acceptance and gates G5/G6/G7 remain open.

**P0-FIX-02 — TECHNICAL REVIEW PENDING**
