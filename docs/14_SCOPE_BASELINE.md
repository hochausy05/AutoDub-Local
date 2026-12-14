# 14 — Accepted Scope Baseline: MVP / V1 / V2

**Status:** Accepted product-scope decision for AutoDub Local vNext. This document governs feature priority if older technical specs suggest implementing advanced features earlier; implementation and owner acceptance are tracked per stage in `TASK.md` and the change history.

## Why scope was reset

The previous blueprint put a distributed-style SQLite lease/heartbeat system, complete portable backup/restore with checksums, multitrack drag/drop editing and unbounded/advanced video retime too close to the first deliverable. ADR-006 supersedes the fixed-video MVP constraint for bounded per-Unit slowdown and canonical TimeMap under SYNC-01. Product Owner decision ADR-007 authorizes RENDER-01 to consume that approved TimeMap and produce a verified local MP4 as part of the MVP; implementation and gate acceptance remain separate.

## MVP — Core Dubbing (must work end-to-end)

1. One active local Project, file import, configurable data/output folder, FFprobe metadata and source-video player.
2. ASR with Faster-Whisper; model/language/device selection; GPU use only after capability probe and CPU fallback.
3. Translation uses the Local Translation engine and an explicit accepted revision. Historical Gemini and Cloudflare Runs remain readable.
4. VieNeu CUDA preset/tempo preview and verified per-Unit WAV playback. Regenerate changed text by Unit and reuse verified raw WAV for tempo changes. Historical MP3 playback remains supported.
5. **Adaptive per-Unit synchronization** (ADR-006 / SYNC-01): verified raw-WAV tempo adjustment, bounded local video slowdown, bounded gap/offset, numeric table editor, explicit conflict review and immutable approved SyncPlan with one canonical monotone TimeMap. Normal limits: audio max 1.45× but never below the current TTS base rate; local video min 0.85×; 0.05× audio steps; 500 ms available gap; ±500 ms manual offset. Extended bounds (1.50× / 0.75×) are opt-in. Never truncate speech, overlap narration or speed up video.
6. **Verified local rendering** (ADR-007/ADR-008 / RENDER-01): consume only the current approved SyncPlan and its exact TimeMap; output duration is the plan's `output_duration_us`, not source duration. Preserve displayed source resolution/aspect/orientation and cadence where supported. Assemble selected verified narration WAVs at canonical absolute sample positions. Production background audio uses one fixed adaptive gain envelope over the verified original soundtrack, guided by accepted ASR timestamps mapped through the Canonical TimeMap and exact narration sample placements; keep stereo where the source is stereo and use narration only for sources without audio. Mix-wide normalization/limiting is measured after AAC encode. Bandit/source-separation readiness is not a render prerequisite. Current code uses schema v33: Local Translation retains batch 80 by default with request-local 60/40/20 fallbacks; render Jobs publish verified H.264/AAC artifacts, session/project-bound named exports, immutable Fixed/Dynamic subtitle review revisions, OCR observation cache, preparation and preview Jobs. Only current explicitly approved subtitle revisions reach the RenderEngine. Output export and subtitle review are distinct from Product Owner acceptance. NVENC is selected only after a real smoke encode; otherwise controlled libx264 fallback is recorded. Native dialog/browser visual acceptance and the remaining render cancellation/restart recovery matrix are tracked in `docs/RENDER-01_IMPLEMENTATION_REPORT.md`; preserve prior verified outputs and never overwrite a destination.

7. **Workspace continuity and reviewed subtitle placement** (MVP-QA-02): workspace Hub navigation should preserve editor/review state without changing durable Project history; tab-scoped recovery state may be kept in session storage. Inactive hubs pause media/polling. Reviewed subtitle mask and caption placement share one geometry; manual Fixed geometry stays horizontally centered, moves vertically and resizes symmetrically. No browser, dialog, output or Product Owner acceptance is implied by compilation or synthetic tests.
7. SQLite persistent state, minimal single-host Job/Attempt states + cancellation and interruption recovery; atomic artifact publication. No complex lease/heartbeat or multi-host queue until evidence requires it. Safe startup recovery must never mislabel partial work READY.
8. Basic cleanup for temporary files and user confirmation for destructive actions. Keep original and verified outputs. **No complete backup/restore pipeline required in MVP**.

## V1 — Quality & Reliability

- Improved separation quality evaluation, alternate model qualification and quality refinements beyond the single approved production pipeline.
- Portable full Project backup/restore with SQLite consistent snapshot, manifest, checksums and actual restore test.
- Robust restart/retry policies and lease/heartbeat only if a real multi-process claim race or orphan-job condition requires it; enhanced provenance and resource scheduler.
- Batch Project queue and concurrency policies; advanced monitoring/profiling; render preview UI refinement; richer silence/waveform indicators as justified.

## V2 — Advanced Editing

- Multitrack interactive timeline with drag/resize, waveform and source/TTS/subtitle lanes, undo and scale/virtualization.
- Advanced non-Unit-based retime curves/keyframes, multitrack drag/drop and waveform editing. Unit-bounded retime and canonical TimeMap are MVP under ADR-006.
- Detailed effect/keyframe editing and advanced interactive mixing.

## Important constraints

- No Supabase, no cloud backup/sync, no login/multi-user server.
- New Translation and TTS Jobs run locally. VieNeu uses pinned cached resources offline with explicit CUDA readiness.
- On ordinary Windows local disk, SQLite WAL with busy_timeout and single-writer semantics is sufficient for the initial single-machine MVP. Avoid long-lived database transactions during inference, synthesis or rendering.
- Keep ASR/Translation/TTS immutable Run outputs and mutable saved drafts separated; artifacts must have input/config fingerprint.
- Do not trim/silence text or audio to make a failing unit appear successful. Every audio Unit must have a real file and measured duration.
- Do not require direct file path from browser input; native picker or loopback copy must be implemented safely.
- No implied performance numbers or guarantees without real hardware measurements.

## Acceptance gates

**MVP Gate:** One real source video completes import → ASR → translation review → VieNeu (listen to early Unit) → simple sync conflict review → validated MP4; restart preserves saved edits and completed outputs. GPU/CPU behavior is honestly reported. No Stage can claim pass on build success alone.

**V1 Gate:** Selected optional separation cases objectively compared to baseline, backup/restore exercised across directories, multi-Project recovery and failure cases tested.

**V2 Gate:** Interactive timeline and video time-remap tested for continuous synchronized media under VFR, overlapping dialogue and long durations, including no cumulative drift.
