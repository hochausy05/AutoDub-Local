# 08 — Practical Implementation Roadmap & Acceptance Gates

**State:** Mixed design and implementation history; see `TASK.md` and `CHANGELOG.md` for verified slices and owner acceptance. **Scope authority:** `docs/14_SCOPE_BASELINE.md`.

**RENDER-01F (2026-12-13):** UI-02 Home/four-hub shell and persisted Project Job history remain implemented; browser visual checks at 1366×768 and 1920×1080 are BLOCKED. RENDER-01 now has schema v32 production Job/export, Fixed/Dynamic subtitle review, preview and restart export reconciliation with synthetic real-FFmpeg evidence. Backend suite (228 run, 226 PASS, 2 historical Bandit SKIPPED) and frontend build pass. NVENC hardware, native picker interaction, browser visual review, active worker cancel/restart matrix and real Project A/V acceptance remain open. Product Owner speech/audio acceptance is recorded separately in `TASK.md`; it does not accept rendered A/V or G7.

## Dependency chain

```mermaid
flowchart LR
 A[ARCH-00] --> B[CORE-01]
 B --> C[MEDIA-01]
 C --> D[ASR-01]
 D --> E[TRANS-01]
 E --> F[TTS-01]
 F --> G[SYNC-01 table]
 G --> H[RENDER-01]
 H --> I[MVP-QA-01]
 I -.optional.-> J[V1 separation + backup]
 J -.optional.-> K[V2 multitrack + retime]
```

## Gate G0 — ARCH-00: Repository and contracts

Create React/TS + FastAPI skeleton, CI-ready test commands, Windows launcher design, storage and Run fingerprints, schema and API contracts. Confirm preset voice selection, source-copy vs source-link behavior, file ownership, API privacy and hardware detection criteria. **Gate:** owner accepts MVP boundaries before writing major features.

## Gate G1 — CORE-01: Local persistence

SQLite schema and migrations, WAL, minimal durable Job/Attempt progress/cancel, atomic file publishing, startup reconciliation after unexpected process exit. Use one local worker owner per active resource; no distributed-style lease/heartbeat system until concrete concurrency demands it. **Gate:** restart and aborted operation do not produce false READY or lost saved edits.

## Gate G2 — MEDIA-01: Source intake

Project Library, user folder choice, Copy/Link, FFprobe, safe HTTP Range playback, missing-source relink, Unicode path support. **Gate:** real video can be selected/played without remote upload.

## Gate G3 — ASR-01: Speech recognition

FFmpeg extraction, Faster-Whisper model/language/VAD settings, measured CUDA/CPU fallback, immutable transcript and editor. **Gate:** transcript+timing reviewed for real sample including no-audio/quiet case.

## Gate G4 — TRANS-01: Context translation

Local Translation uses durable batches and complete source mapping. Historical Gemini and Cloudflare Runs remain readable. G4 was previously accepted by PO.

**PO status:** G4 accepted on 2026-11-24, explicitly confirmed in the TTS-01A task. This acceptance does not accept G5.

## Gate G5 — TTS-LOCAL-01: VieNeu narration

Preset voice, tempo and batch settings, preview, verified per-Unit WAV artifacts and historical MP3 playback, immediate play of completed Units, selective regeneration using fingerprint, no fake audio, timeout diagnostics. **Gate:** 50-Unit mixed outcomes, retry, cancel and consistent playback verified. Product Owner accepted speech quality on a real video on 2026-12-12, approving Hải Đăng at 1.20× and Batch Size 16; mildly unnatural English pronunciation is accepted and is not an MVP blocker. Technical Review remains pending. Browser interaction remains BLOCKED and GPU OOM verification remains NOT RUN; these statuses are not upgraded by the listening acceptance. That acceptance itself did not authorize SYNC/RENDER; SYNC-01 was authorized by a later task and RENDER remains out of scope.

## Gate G6 — SYNC-01: Simple numeric table

SYNC-01 (ADR-006): source implementation covers bounded adaptive audio tempo/local video slowdown from verified raw WAV; plan/history/approval CAS and canonical TimeMap; numeric conflict table with manual rate/offset, playback and seek. **No MP4 rendering, multitrack visual editor, waveform or drag/drop.** G6 remains open until focused/full backend tests, real FFmpeg worker/API checks and browser review are run; current blocked/not-run results are listed in `docs/SYNC-01_IMPLEMENTATION_REPORT.md`.

## Gate G7 — RENDER-01: Local MP4

FFmpeg plan compiler for baseline dubbing, source mute/gain/ducking, narration mix, optional subtitles, resolution/codec/settings, hardware encoder capability probing. Render temporary → verify FFprobe/decode → publish immutable MP4. Add short-range preview after core rendering path passes. **Gate:** real portrait and landscape MP4, failures leave previous output intact.

## Gate G8 — MVP-QA-01: User end-to-end acceptance

Run and review complete input → final video, mid-stage edits, stale invalidation, interrupt and reopen, local file handling and essential resource fallback on real Windows. **Gate:** user acceptance recorded separately from automated tests.

## V1 — Quality, optional separation, reliability

- `V1-SEP-01`: evaluate Demucs or other fit-for-dialogue separation model on real voices + music/SFX. Measure listening quality, remaining voice leakage, CPU/GPU use; compare to mute/ducking. Don't promise clean stems by default.
- `V1-OPS-01`: consistent Project backup/restore package, SHA-256 manifest and tested restore to another folder.
- `V1-OPS-02`: larger batch queue, durable interruption management, selective lease/heartbeat if needed, performance profiling and richer diagnostics.

## V2 — Advanced editing and video retiming

- `V2-TIMELINE-01`: multitrack UI, waveform, drag/resize/undo, virtualized clips and performance tests.
- `V2-RETIME-01`: stretch/retime selected source region only with canonical piecewise time map applied to all audio/subtitle/video events and downstream durations; require long/VFR drift tests before inclusion.

## Stage acceptance report contract

Every gate records: files changed, measured outcome, PASS/FAIL/NOT RUN/BLOCKED for tests, actual hardware path, bugs/risks, documents updated, and explicit pending user approval. Do not mark a later-stage feature as delivered because its interface was scaffolded.
