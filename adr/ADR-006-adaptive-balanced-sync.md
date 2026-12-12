# ADR-006 — Adaptive Balanced Audio-Video Sync in MVP

**Status:** Accepted product scope decision; implementation and technical/owner acceptance remain pending.
**Date:** 2026-12-12

## Context

The accepted MVP baseline in ADR-002 and `docs/14_SCOPE_BASELINE.md` limited synchronization to unchanged source-video duration and deferred local retime to V2. Product Owner has explicitly revised that scope for SYNC-01: MVP now includes per-Unit bounded audio tempo, bounded local video slowdown, numeric editing, conflict review, and one canonical source-to-output TimeMap. This decision authorizes implementation of SYNC-01 only; it is not acceptance of its implementation and does not authorize production MP4 rendering.

## Decision

Implement deterministic Adaptive Balanced Sync using verified raw VieNeu WAVs, measured output samples, a bounded rate solver, and a piecewise-linear monotone TimeMap. Normal defaults are max audio rate 1.45× (never lower than the current TTS base rate), min local video rate 0.85×, 0.05× candidate steps, balanced weight 0.50, up to 500 ms of actual available gap, and ±500 ms manual onset offset. Extended bounds (1.50× audio / 0.75× video) are opt-in. Audio truncation, narration overlap, and automatic video speedup remain disabled.

Approved plans are immutable and current only while their source, accepted translation, TTS manifest, artifacts, policy, and generations still match. RENDER-01 must consume this exact plan and TimeMap; SYNC-01 does not export MP4 or implement V2 timeline editing.

## Supersession and boundaries

This ADR supersedes **only** the fixed-video/no-retime MVP decision in ADR-002 and the corresponding bullets in the scope baseline, for the listed SYNC-01 capabilities. ADR-002 history and all unrelated scope decisions remain intact. V2 multitrack editing, waveform lanes, drag/drop, advanced retime curves/keyframes, and advanced mixing remain deferred. No change is made to ASR, translation engine/prompt, VieNeu model/SDK/default voice/speed/batch, or historical playback. RENDER-01 remains a separate task.

## Consequences

SYNC requires additive persistence, durable jobs, verified adjusted-audio artifacts, CAS approval, stale dependency checks, and render-facing timing contracts. TimeMap/frame quantization must be verified in RENDER-01 before any end-to-end synchronization claim. Unresolved conflicts prevent approval. The task report must distinguish pure/integration checks from real Project and render verification.
