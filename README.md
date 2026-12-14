# AutoDub Local vNext — Project Root (Design + Repository Skeleton)

**Status:** Windows loopback app with durable Projects, media import, ASR, Local Translation, VieNeu Local TTS, SYNC and staged RENDER-01. Product Owner accepted TTS-LOCAL-01 speech quality and the RENDER-01B-R audio ducking audition; this does not accept rendered A/V. RENDER-01F implementation has schema v32 Fixed/Dynamic subtitle review, preview, named export retry and export restart reconciliation, with synthetic real-FFmpeg production evidence. G5/G6/G7, browser/native dialog review, NVENC hardware encode, real-media subtitle quality and final owner A/V acceptance remain open.
**Target:** Windows 10/11, single-user webapp on `127.0.0.1`, all persistent Project data on local disk; **NO Supabase**.
**Purpose:** A user-controlled workflow to dub permitted video sources into Vietnamese: source → ASR → edit → Local Translation → edit → VieNeu → measured sync → FFmpeg render.

## Product boundaries (approved direction)

- **MVP — Core Dubbing:** single Project at a time, selectable source/output paths, Faster-Whisper ASR, Local Translation + bulk edit, VieNeu voice/speed + per-Unit retry/playback, approved SyncPlan table and Canonical-TimeMap render. Render duration follows the approved plan and may extend beyond source duration. Production mixed-dialogue audio uses Adaptive Original Audio Ducking. A small durable SQLite Job model is needed so edits, results and failures survive restart; **distributed-style lease/heartbeat is not required in MVP**.
- **V1 — Quality & Reliability:** separation refinements/alternate quality evaluation, full Project backup/restore with checksum, enhanced crash recovery, batch queue and performance profiling.
- **V2 — Advanced Editing:** multitrack drag/drop timeline, local **video stretch/retime**, advanced video/audio/subtitle mapping with dedicated drift tests.
- Bandit v2 quality was rejected by the Product Owner and is not in the render path; its source/runtime/history remain preserved. Adaptive Original Audio Ducking is the single production audio path. See ADR-008 and render report.
- Videos, translations, audio and renders stay local. Gemini, Cloudflare and Edge-TTS are historical providers.
- The user can configure each stage (source/folder, ASR profile, translation/editing, TTS voice/rate, simple synchronization, and render). No external cloud database/storage.

## Repository layout

```text
AutoDub-Local-vNext/
├── README.md, AGENTS.md, RULES.md, PLAN.md, TASK.md
├── CHANGELOG.md, UPDATES.md, ERROR_LOG.md, FILE_INDEX.md
├── .gitignore, .env.example
├── backend/             # FastAPI local session, SQLite Project and Job APIs/services
├── frontend/            # React + TypeScript Project UI and Vite proxy
├── scripts/             # Windows development launcher
├── tests/               # Stage fixtures and test guidance
├── docs/                # Detailed specifications and architecture reports
│   ├── 01_PRODUCT_REQUIREMENTS.md ... 14_SCOPE_BASELINE.md
│   └── reports/          # Editable Word and PDF design reports
├── adr/                 # Architecture decisions
└── assets/              # Proposed diagrams
```

## Run the development skeleton (Windows)

Prerequisites: Python 3.14 and Node.js 22.12+ (Vite 8 requirement); npm is included with Node. From the repository root:

```powershell
.\scripts\windows\dev.ps1
```

The launcher binds both services to `127.0.0.1`, creates/uses `backend/.venv`, installs pinned backend packages and runs `npm ci` when dependencies are absent. It opens the UI with a one-time bootstrap token in the URL fragment; the frontend clears the fragment before establishing the session. Use Ctrl+C in the launcher to stop. Run the actual local integration smoke suite with `.\scripts\windows\dev.ps1 -SmokeTest`. Direct backend tests: `Push-Location backend; .\.venv\Scripts\python.exe -m unittest discover -s tests -v; Pop-Location`; frontend production build/type check: `npm --prefix frontend run build`.

Local Translation uses the configured llama-server and GGUF model. Historical Gemini and Cloudflare Runs remain readable.

Configure VieNeu once by passing `-VieNeuPython` and `-VieNeuCache` to `scripts/windows/dev.ps1`; validated paths are stored in `%LOCALAPPDATA%\AutoDub-Local\launcher-settings.json` for later launches. CLI values override process environment, which overrides saved local settings. Alternatively set both `AUTODUB_VIENEU_PYTHON` and `AUTODUB_VIENEU_CACHE` in the launcher environment. Set Python to the supported VieNeu 3.12 environment and cache to its Hugging Face root. The settings file contains paths only. AutoDub uses the pinned Turbo and MOSS snapshots offline via an owned CUDA worker. The backend does not need VieNeu Studio, VieNeu packages or PyTorch installed into its own environment.

Under **Bản đã duyệt**, check VieNeu engine status, select a preset, speed and batch size, then choose **Nghe thử** or **Tạo giọng đọc**. Defaults are Hải Đăng, 1.20× and 16. Unit playback and measured duration use verified mono PCM WAV. Select **Lần tạo giọng** to open older Runs, including MP3, independently of engine readiness. See [the ADR](adr/ADR-005-vieneu-local-tts.md) for the pinned models and runtime policy.

Project API/UI support local create/list/read, source-video import, ASR, transcript and Local Translation editing. SQLite defaults to `%LOCALAPPDATA%` on Windows or a configured local `AUTODUB_DATA_ROOT`; WAL and localhost session protections apply.

CORE-01B adds internal durable Job creation/claim/failure/completion/progress/retry/cancel operations. CORE-01C/D add atomic Artifact publication, startup reconciliation, typed stage generations and activation CAS. MEDIA-01A adds a local media import worker and session/CSRF guarded selection/import/media endpoints. Job input snapshots keep private source references out of API responses; errors and logs do not include the path. Native Windows dialog visual/manual checks remain required. Retry stays explicit and capped at three Attempts.

Project persistence checks use an isolated temporary database:

```powershell
Push-Location backend; .\.venv\Scripts\python.exe -m unittest discover -s tests -v; Pop-Location
npm --prefix frontend run build
```

Project and Media panels read real API data. Source streaming, relink, ASR and per-Unit audio playback are implemented. G2 remains pending Windows manual acceptance and PO review.

The working media directory is **outside the repository**, chosen by the owner. Do not create or commit actual user data under the source tree.

## Reading order

1. `AGENTS.md` and `RULES.md` — Codex and engineering discipline.
2. `docs/14_SCOPE_BASELINE.md` — **scope precedence** for MVP/V1/V2; supersedes older feature suggestions.
3. `docs/01_PRODUCT_REQUIREMENTS.md` and `docs/08_IMPLEMENTATION_ROADMAP.md` — deliverables/gates.
4. `docs/02_SYSTEM_ARCHITECTURE.md` through `docs/13_RENDER_TIMELINE_SPEC.md` — detailed design references. Later-stage details there are **not MVP obligations**.
5. `PLAN.md` and `TASK.md` — implementation, test and acceptance tracking.
6. `docs/reports/` — Word and PDF design documents; `PROJECT_BLUEPRINT.md` is the corresponding technical Markdown source.

## Source inheritance

`video-dubbing-automation.zip` was **reviewed as a legacy reference**. Do not copy its `.env`, binaries, caches or user data into this repository. Reuse algorithms through isolated adaptations/tests only; see `docs/09_LEGACY_REUSE_AUDIT.md`.

## Implementation status / next action

See TASK.md for implemented and tested checkpoints. SyncPlan and render are planned. Browser and G5 acceptance are tracked separately from build and regression results.

For an opt-in CUDA smoke on 50 synthetic Units, set the two VieNeu paths and run `python -m tests.smoke_vieneu` from `backend` using the backend virtual environment. It creates a separate temporary Project and prints counts, measured durations and batch diagnostics.
