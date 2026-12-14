# FILE INDEX — AutoDub Local vNext (project root)

**Implemented local application slices** are tracked in `TASK.md` and `CHANGELOG.md`; no stage is owner-accepted unless explicitly stated. All user media stays outside this repository. Current scope: `docs/14_SCOPE_BASELINE.md`.

P0-FIX-01 workspace crash investigation and recovery: `docs/P0-FIX-01_WORKSPACE_BLACK_SCREEN_REPORT.md`; per-Hub Error Boundary: `frontend/src/ui/HubErrorBoundary.tsx`; Render state/API validation: `frontend/src/ui/RenderPanel.tsx`, `frontend/src/api/render.ts`, `frontend/src/api/renderResponse.js`; focused regression suite: `frontend/tests/p0-fix-01.test.mjs`.

P0-FIX-02 ASR result recovery and read-only Finish-02 forensic: `docs/P0-FIX-02_ASR_RESULT_RECOVERY_REPORT.md`; Hub 01 lifecycle and scoped result loading: `frontend/src/ui/App.tsx`; ASR Run producer/artifact/current-pointer lineage: `backend/app/asr.py`, `frontend/src/api/media.ts`; focused regression suite: `frontend/tests/p0-fix-02.test.mjs`.

MVP-QA-04 final UI polish and synthetic NVENC production-path verification: `docs/MVP-QA-04_FINAL_POLISH_REPORT.md`; previous Hub 01/02 layout correction: `docs/MVP-QA-04_UI_CORRECTION_REPORT.md`.

SYNC-01 implementation and SYNC-01F runtime-verification handoff: `docs/SYNC-01_IMPLEMENTATION_REPORT.md`; scope: `adr/ADR-006-adaptive-balanced-sync.md`.

RENDER-01 scope and staged implementation handoff (G5/G6/G7 remain open): `docs/RENDER-01_IMPLEMENTATION_REPORT.md`; Bandit source/runtime/licenses and historic qualification: `docs/RENDER-01B_BANDIT_SETUP.md`; scope decisions: ADR-007/008. Core deep validation/PTS/sample assembly/FFmpeg verification: `backend/app/render_core.py`; adaptive ducking: `backend/app/render_audio.py`; Bandit source/runtime retained but retired from production: `backend/app/separation.py`, `backend/app/bandit_worker.py`; subtitle contracts/classification/review worker: `backend/app/render_subtitles.py`, `backend/app/subtitle_analysis.py`, `backend/app/subtitle_review.py`; OCR worker tool: `tools/paddleocr_render_worker.py`; prior qualification outputs: `D:\AI\AutoDub-qualification\RENDER-01C-QD`. Production worker/API: `backend/app/render_jobs.py` and `backend/app/main.py`; Hub 03 client: `frontend/src/ui/RenderPanel.tsx`, `frontend/src/api/render.ts`; Windows output picker: `scripts/windows/picker.ps1`; schema v32 subtitle review/cache state. Current synthetic reviewed Fixed/Dynamic MP4s: `D:\AI\AutoDub-qualification\RENDER-01F\m2-m3-fixtures-20261213`. Browser/native dialog review, NVENC hardware encode, full failure matrix and owner acceptance remain open.

MVP-QA-02 workspace persistence and native picker handoff: `docs/RENDER-01_IMPLEMENTATION_REPORT.md`; locked STA picker process: `backend/app/windows_picker.py`; owned foreground dialog: `scripts/windows/picker.ps1`; project-tab workspace snapshots and shared subtitle geometry editor: `frontend/src/ui/App.tsx`, `frontend/src/ui/RenderPanel.tsx`, `backend/app/render_subtitles.py`, `backend/app/subtitle_review.py`; launcher tests: `backend/tests/test_windows_picker.py`.

SYNC planner/TimeMap: `backend/app/sync_domain.py`; worker/service: `backend/app/sync.py`; project API: `backend/app/main.py`; Hub 02 UI: `frontend/src/ui/SyncPanel.tsx` and `frontend/src/api/sync.ts`; tests: `backend/tests/test_sync_domain.py`, `backend/tests/test_sync_persistence.py`, `backend/tests/test_sync_integration.py`.

## Root controls

- `README.md`: status, quick orientation, decisions and root directory map.
- `AGENTS.md`, `RULES.md`: Codex instructions, safety, docs conventions and scope boundaries.
- `PLAN.md`, `TASK.md`: MVP-first milestones and unchecked checklists.
- `CHANGELOG.md`, `UPDATES.md`, `ERROR_LOG.md`: factual status histories (no fake implementation).
- `.gitignore`, `.env.example`: initial safety and config examples.
- `PROJECT_BLUEPRINT.md`: consolidated technical specification (source for detailed report).
- `BAO_CAO_DU_AN_VI.md`: readable Vietnamese overview (source for Vietnamese report).

## Runtime source

- `backend/app/`: FastAPI, SQLite, Jobs/recovery, media, ASR, Local Translation package, translation history/editor, TTS and artifact services.
- SQLite schema is v32; RENDER-01 adds render/export history, subtitle review revisions and OCR observation cache; MEDIA-01C logical Project/video deletion preserves media files and historical Job/Run data; UI-02 adds expiring preflight tokens before Project creation; SYNC-01 adds additive plan history and active-plan pointer tables.
- `backend/tests/`: backend unit and integration tests.
- `frontend/src/`: React UI and local API clients; `scripts/windows/`: Windows development launcher.

## Primary scope and specs

- `docs/14_SCOPE_BASELINE.md`: **MVP/V1/V2 authoritative split**; Local Translation execution is implemented in LOCAL-01A; real model inference acceptance is tracked separately in LOCAL-01B.
- `docs/01_PRODUCT_REQUIREMENTS.md`: MVP product contract.
- `docs/02_SYSTEM_ARCHITECTURE.md`: architecture details.
- `docs/03_DATA_AND_STORAGE.md`: SQLite/artifacts; full portable backup is V1.
- `docs/04_PIPELINE_ALGORITHMS.md`: ASR/translation/TTS and bounded MVP sync algorithms; advanced retime editing is V2.
- `docs/05_HARDWARE_PERFORMANCE.md`: CPU/GPU capacity and profiling.
- `docs/06_UI_UX.md`: step-wise editor; sync table MVP / multi-track V2.
- `docs/UI-02_IMPLEMENTATION_REPORT.md`: UI-02 slice status, verification and visual-review blocker for Technical Review.
- `docs/MVP-QA-04_UI_CORRECTION_REPORT.md`: Hub 01/02 workspace correction, lineage constraints, automated verification and the still-blocked browser/viewport review.
- `docs/07_JOBS_AND_API.md`: local Job/API; V1 advanced recovery.
- `docs/08_IMPLEMENTATION_ROADMAP.md`: gates G0–G8 and V1/V2.
- `docs/09_LEGACY_REUSE_AUDIT.md`: reference code audit.
- `docs/10_QA_SECURITY_RECOVERY.md`: test, privacy and backup V1.
- `docs/11_TECH_REFERENCES.md`: references and dependencies.
- `docs/12_USER_CONFIG_CONTRACT.md`: choices per stage.
- `docs/13_RENDER_TIMELINE_SPEC.md`: approved SyncPlan/Canonical TimeMap contract; MP4 execution remains RENDER-01.

## Architecture and reports

- `assets/architecture.dot/.png`, `assets/pipeline.dot/.png`.
- `docs/reports/AutoDub_Local_vNext_BaoCao_VI.docx/.pdf`.
- `docs/reports/AutoDub_Local_vNext_ChiTiet.docx/.pdf`.
- `adr/ADR-001-local-only-and-edge-tts.md` (historical), `adr/ADR-002-mvp-scope-reset.md`, `adr/ADR-005-vieneu-local-tts.md`.
- `backend/app/vieneu_runtime.py` supervises the SDK subprocess. `backend/app/vieneu_worker.py` runs inside the separate VieNeu Python environment.

No secrets, previous codebase, model weights or real media are included.
