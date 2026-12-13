# ADR-007 — Verified Local Rendering from Approved SyncPlan

**Status:** Product Owner scope decision accepted; implementation is staged under RENDER-01 and technical/owner acceptance remain open.
**Date:** 2026-12-12

## Context

ADR-006 authorized bounded SyncPlan generation and explicitly left MP4 rendering separate and unauthorized at that time. The Product Owner has now authorized RENDER-01 and selected the rendering contract described in the RENDER-01 task prompt. This decision supersedes that earlier authorization boundary only; it does not treat SYNC-01 as accepted or claim rendered media validation.

## Decision

- RENDER-01 is an MVP stage and must consume the currently active, database-approved SyncPlan and its exact Canonical TimeMap. Output duration is the plan's mapped duration. Never recalculate unit placement from rounded UI values or create a second time map.
- The renderer deep-verifies current source identity/hash/generation, accepted translation and TTS dependencies, approved plan state/pointer, canonical plan digest and manifest, and every selected narration artifact before work and again at publication/activation boundaries.
- Keep source display resolution, aspect ratio, orientation and cadence where technically supported. Encode to a new temporary output, probe and decode it, then publish an immutable output without overwriting source or prior verified output.
- Narration is assembled from verified selected WAV samples at absolute plan sample positions. No VieNeu inference or second tempo adjustment occurs during render.
- Production background audio now follows ADR-008: adaptive gain ducking of the verified original soundtrack from accepted ASR intervals and exact narration sample ranges. ADR-008 supersedes this ADR's earlier dialogue-separation requirement after the Product Owner rejected Bandit v2 quality on the real Project. Bandit qualification evidence remains historical and is not erased or converted to PASS.
- Subtitle replacement and optional horizontal flip follow the prompt and are isolated to RENDER-01C. Durable Job/API/UI, output picker/history/recovery and preview wiring are RENDER-01D. Qualification and end-to-end gate verification are RENDER-01E.
- No multitrack editor, AI interpolation/enhancement, watermark removal, anti-identification transforms, cloud service or batch Project queue.

## Scope and acceptance

This ADR changes product scope only. It does not mark RENDER-01A or G7 complete. Each slice must have concrete implementation and verification evidence before the next begins. Full MVP/G7 remains open until real portrait/landscape MP4 output, dependency failure/recovery and playback validation are reviewed. RENDER evidence and PO Acceptance remain separate.

## Compatibility

ASR, Local Translation, translation prompts, VieNeu model/runtime/default voice/rate/batch and historical artifacts remain unchanged. SYNC-01 plans remain immutable; any prerequisite correction must preserve their provenance and include regression tests. Database changes, if required by later render persistence, are additive.
