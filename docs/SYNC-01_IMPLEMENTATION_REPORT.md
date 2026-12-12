# SYNC-01 Implementation Report — SYNC-01F Runtime Verification

**Status:** Source and automated/runtime verification prepared for Technical Review. Technical Acceptance, Product Owner acceptance and G6 remain open. No commit or push.

## Scope and preserved boundaries

SYNC-01F corrected runtime verification and regression issues in the existing SYNC-01 implementation. It did not implement RENDER-01, redesign UI-02D, or change ASR, Local Translation, translation prompts, VieNeu, models, voices, or accepted TTS defaults/settings. Tests used temporary synthetic media and temporary databases; no real Project or user media was opened or modified. No generated output was published to a user Project.

SYNC worker/plan evidence below is not rendered audio/video validation. Frame-accurate output and final A/V conformance remain for RENDER-01. The UI browser host remains unavailable; Product Owner should perform manual UI review where required. No Product Owner Acceptance or gate closure is recorded here.

## Runtime environment

Commands were run from the repository root to verify the backend interpreter and its pinned runtime dependencies:

```powershell
Test-Path .\backend\.venv\Scripts\python.exe
.\backend\.venv\Scripts\python.exe --version
.\backend\.venv\Scripts\python.exe -c "import sys, fastapi, httpx; print(sys.executable); print(fastapi.__version__); print(httpx.__version__)"
```

Results: executable exists; Python **3.14.2**, `D:\AutoDub_Local\AutoDub_Local_vNext_ProjectRoot\AutoDub-Local\backend\.venv\Scripts\python.exe`; FastAPI **0.165.0**; httpx **0.28.1**. Existing environment was reused unchanged; no packages were installed/upgraded and the separate VieNeu Python 3.12 environment/model cache was not touched. Windows FFmpeg/FFprobe **8.1.2** from the installed Gyan distribution were used.

## Changes and regression fixes

- Converted pytest-only cases in `backend/tests/test_sync_domain.py` to standard-library `unittest`. The existing domain assertions were retained; discovery now executes them.
- Added real-worker integration coverage in `backend/tests/test_sync_integration.py`. Synthetic valid video/WAV inputs are created under temporary directories. The Sync worker, artifact publication/verification and Windows FFmpeg are real. VieNeu inference is intentionally not run; synthetic deterministic TTS fixture artifacts provide inputs.
- Expanded `backend/tests/test_sync_persistence.py` to migrate a temporary v28 database containing a Project, revisions, READY TTS Run and verified artifacts to v29 and verify repeatability, integrity, foreign keys and preservation.
- Fixed the worker's use of nonexistent `SyncUnitInput.start_us/end_us`; it now uses the typed `source_start_us/source_end_us` fields.
- Added actual-duration fallback: if the measured output for an estimated audio-only rate exceeds the Unit window plus usable gap, retry a valid next rate from the verified raw WAV, then use balanced feasibility as applicable. The selected rate and extended-limit provenance are preserved.
- Fixed the manual exact-0.85× video boundary being rounded outside policy; added a boundary regression assertion.

## Verification results

All commands below use the repository's Python 3.14 backend environment. No pytest dependency was introduced.

| Check | Result | Evidence |
|---|---|---|
| Focused Sync domain and persistence | **PASS** | `Push-Location backend; .\.venv\Scripts\python.exe -m unittest tests.test_sync_domain tests.test_sync_persistence -v; Pop-Location` — 23 tests passed (21 domain + 2 persistence/migration). |
| Sync runtime integration | **PASS** | `Push-Location backend; .\.venv\Scripts\python.exe -m unittest tests.test_sync_integration -v; Pop-Location` — 2 tests passed using real worker/FFmpeg and temporary synthetic media. |
| Full backend discovery | **PASS** | `Push-Location backend; .\.venv\Scripts\python.exe -m unittest discover -s tests -v; Pop-Location` — **174 tests passed**, 139.449 s. Sync tests are included in discovery. |
| v28→v29 migration | **PASS** | Included in focused/full suite; representative preexisting Project/revisions/TTS Run/verified artifacts survive repeat migration; SQLite integrity and FK checks pass. Temporary DB only. |
| Python compilation | **PASS** | `backend\.venv\Scripts\python.exe -m compileall -q app tests` from `backend`. |
| Frontend production build | **PASS** | `npm run build` in `frontend`; `tsc -b` and Vite production build succeeded. |
| `git diff --check` | **PASS** | Exit 0. Git printed only its line-ending normalization notices for existing touched files. |
| Browser visual/interaction and screenshots at 1366×768 and 1920×1080 | **BLOCKED / NOT RUN** | Browser/computer-use host remains unavailable. No screenshots are claimed; Product Owner manual review remains necessary. |
| Real Project/media listening or mutation | **NOT RUN** | Synthetic fixtures only; no user Project/media used. |
| VieNeu inference during Sync verification | **NOT RUN / OUT OF SCOPE** | No inference calls were made; integration asserts this. Existing TTS artifacts were represented with deterministic test inputs. |
| Rendered A/V, frame-boundary or final synchronization validation | **NOT RUN** | RENDER-01 is not implemented and was not started. |
| Running-process FFmpeg cancellation | **NOT RUN** | Queued cancellation and retry/recovery paths are covered; forced cancellation during an active FFmpeg process was not exercised in this run. |

The focused test command and integration test command each ran independently before the full discovery. Full discovery result is the final backend regression result. Historical changelog entries describing the earlier blocked environment remain historical; this report supersedes those Sync verification statuses for SYNC-01F only.

## Windows FFmpeg integration measurements

Fixture source video duration was **2,000,000 µs**. The suite exercised six requested action classes: KEEP_ORIGINAL, USE_GAP, AUDIO_TEMPO_ONLY, VIDEO_SLOWDOWN_ONLY, BALANCED_AUDIO_VIDEO, EXTENDED_LIMITS and CONFLICT (the first two share the normal/retry fixture profile). WAV duration/sample counts were measured from actual published WAVs at 48 kHz, not inferred from estimates. Output timestamps are plan placements, not rendered frame PTS.

| Fixture/profile | Original effective WAV | Selected audio rate | Actual adjusted WAV | Video rate | Output onset | Planned output / extension | FFmpeg atempo calls | Cache hits | Wall time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Normal: KEEP_ORIGINAL + USE_GAP + AUDIO_TEMPO_ONLY retry | last Unit 293,125 µs | 1.45× (1.40× estimate did not fit) | last Unit 243,000 µs / 11,664 samples | 1.00× | 1,750,000 µs | 2,000,000 / 0 µs | 2 | 0 | 2.502 s |
| Same fixture on restart/retry | last Unit 293,125 µs | 1.45× cached | last Unit 243,000 µs / 11,664 samples | 1.00× | 1,750,000 µs | 2,000,000 / 0 µs | 0 | 2 | 3.571 s |
| Manual override + video slowdown | Unit 1 168,750 µs | 1.20× cached | Unit 1 168,750 µs / 8,100 samples | 0.850002× (250000/294117) | 150,000 µs; following Units shifted | 2,044,117 / 44,117 µs | 0 | 2 | 2.343 s |
| BALANCED_AUDIO_VIDEO | last Unit 308,875 µs | 1.30× | 285,375 µs / 13,698 samples | 0.87604× (2000/2283) | 1,750,000 µs | 2,035,375 / 35,375 µs | 1 | 0 | 2.468 s |
| VIDEO_SLOWDOWN_ONLY | last Unit 270,583 µs | 1.50× (unchanged TTS base) | 270,584 µs / 12,988 samples | 0.92391× (31250/33823) | 1,750,000 µs | 2,020,584 / 20,584 µs | 0 | 0 | 2.315 s |
| EXTENDED_LIMITS | last Unit 407,541 µs | 1.50× | 328,584 µs / 15,772 samples | 0.76086× (31250/41073) | 1,750,000 µs | 2,078,584 / 78,584 µs | 1 | 0 | 2.427 s |
| CONFLICT | last Unit 459,000 µs | 1.20× | unchanged 459,000 µs / 22,032 samples; no adjusted artifact | 1.00× | no placement | 2,000,000 / 0 µs | 0 | 0 | 1.967 s |

The normal/retry profile uses a **2,000,000 µs** source. Its Units span 100,000–350,000 µs, 500,000–750,000 µs and 1,750,000–2,000,000 µs. KEEP_ORIGINAL: source window 250,000 µs; original/effective and actual WAV **168,750 µs / 8,100 samples**, 1.20×, video 1.00×, onset **100,000 µs**. USE_GAP: source window 250,000 µs; original/effective **366,083 µs**, actual **366,084 µs / 17,572 samples**, audio 1.20×, video 1.00×, onset **500,000 µs**. Its one-microsecond discrepancy is sample quantization at 48 kHz. AUDIO_TEMPO_ONLY: original/effective **293,125 µs**; 1.40× estimate exceeded the usable Unit window, so the verified raw WAV was processed again at 1.45×; actual output **243,000 µs / 11,664 samples**, video 1.00×, onset **1,750,000 µs**. Overall planned timeline stayed **2,000,000 µs** with no video extension. The replay plan and sample results were deterministic, with two audio cache hits and zero FFmpeg invocations on restart.

SHA-256 and actual WAV sample count are verified for published/cache-reused adjusted audio by the integration assertions. Canonical TimeMap continuity/no-overlap/no-drift, downstream timestamp updates after manual offsets, normal and opt-in extended limits, explicit conflict rejection, approval CAS, stale source/translation/TTS dependencies, cancellation/retry/restart recovery, missing/corrupt artifact handling and session/CSRF/project isolation are covered in the Sync integration/domain/persistence tests. Test instrumentation counts actual FFmpeg atempo invocations; it does not replace or mock generated FFmpeg outputs.

## Remaining review items

- Technical Reviewer should inspect this uncommitted diff and source. SYNC-01F is a verification/fix handoff, not Technical Acceptance.
- Browser host remains **BLOCKED**; Product Owner should inspect the existing UI manually. No UI redesign was attempted.
- Active FFmpeg process cancellation and user-media listening remain **NOT RUN**.
- RENDER-01 has not been implemented; rendered A/V acceptance must remain **NOT RUN**.
- G5/G6 and Product Owner Acceptance statuses were not changed. No commit/push occurred.
