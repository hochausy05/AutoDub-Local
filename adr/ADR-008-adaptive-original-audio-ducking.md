# ADR-008 — Adaptive Original Audio Ducking for RENDER-01

**Status:** Product Owner accepted the RENDER-01B-R audio audition on 2026-12-13; technical review and rendered A/V acceptance remain open.
**Date:** 2026-12-12; audio quality acceptance recorded 2026-12-13
**Supersedes:** ADR-007's source-separation production-background clause only.

## Context

After listening to Bandit v2 on the real `tts-VieNeu` Project, the Product Owner found residual Mandarin speech in the proposed background and the original voice masking Vietnamese narration. The Product Owner explicitly rejected that separation quality for this Project and directed AutoDub to stop optimizing Bandit or evaluating another separator for this stage.

ADR-007 remains the authority for rendering from the active approved SyncPlan, exact Canonical TimeMap, artifact verification, immutable output and 01C/01D/01E boundaries. Its separation-dependent background clause is replaced here.

## Decision

- The sole RENDER-01 production audio path is: verified source video → extract its original audio → normalize the source-audio timeline → retime through the approved Canonical TimeMap → apply an adaptive source-gain envelope → mix with verified narration at the plan's absolute sample positions → whole-mix loudness normalization and limiting → AAC encode and post-encode verification.
- Do not require Bandit/model/checkpoint/runtime readiness for render. Do not call any source-separation worker from the production render path. Preserve the Bandit qualification code, environment, reports, artifacts and listening results as historical evidence; do not delete them or relabel the quality result as PASS.
- Preserve source stereo when present. A source with no audio produces narration-only output.
- Fixed source gain is linear amplitude: idle original audio `0.15`; original ASR speech without active narration `0.05`; active narration `0.03`; narration gain `1.00`. When regions overlap, choose the lowest applicable source gain. Apply about 100 ms pre-duck, about 300 ms release and deterministic smooth ramps; merge duck regions separated by at most 120 ms. Gain automation cannot alter sample count or narration placement.
- Source-speech intervals come from the accepted ASR run attached to the accepted transcript. Map interval boundaries through the exact approved Canonical TimeMap. Narration intervals come from verified `output_start_sample` / `output_end_sample`. Do not run VAD or inference to derive masks.
- Normalize the combined mix to approximately −16 LUFS. Measure true peak and sample count from produced audio; keep true peak at or below −1 dBTP after AAC encode, with −1.5 dBTP internal PCM target as headroom. Do not separately normalize the source soundtrack or increase it in narration gaps.
- No audio-mode selector, source/dialogue volume controls, alternative mix profiles, or speculative compressor/VAD behavior. There is no change to ASR, Translation, VieNeu, SYNC, TimeMap or subtitle/OCR scope.

## Consequences and acceptance boundary

This change replaces source separation as an implementation strategy. On 2026-12-13, the Product Owner directly listened to `04_final_mix.wav` from the real `tts-VieNeu` RENDER-01B-R audition and accepted its audio quality. This acceptance covers only that audio audition and the fixed profile above. It is not acceptance of OCR, subtitle replacement, rendered A/V, G6/G7, or Technical Review. The Project SyncPlan used for the audition remains DRAFT; no approved render is implied. G5/G6/G7 remain independently tracked.

## Compatibility

RENDER-01A PTS/time-map validation and narration assembly remain. Existing Bandit setup and qualification history remain readable and unchanged. No migration is required for this audio-engine slice. Production orchestration, persistence, preview and publication continue under their existing later RENDER stages.

## RENDER-01C visual contracts (implementation; acceptance open)

- `mute_original_audio=false` remains the default. When true, source audio is not extracted, retimed, ducked or mixed. It changes the render profile fingerprint only; it does not invalidate ASR, Translation, TTS or SYNC. Verified narration keeps the same absolute samples and passes through the same final loudness/limiter and encoded-output validation.
- Horizontal flip is a render-only option and is fingerprinted. The source mask polygon is transformed to output coordinates before subtitle burn-in; Vietnamese text is authored after that transform and is not mirrored.
- OCR observations are never approval. Subtitle mask production requires a typed, source-bound, transcript-bound `SubtitleRegionPlan` with explicit VERIFIED event status and source/translation lineage. Mask source intervals and Vietnamese caption sample placements are compiled independently to ASS and rendered in the existing single FFmpeg encode.
- PaddleOCR stays in its separately installed offline CPU environment. RENDER-01C adds no model download on export and no production Job/API/UI. On current synthetic qualification the static precision was 0.600; automated subtitle detection is therefore not ready for unattended production. No real Project frame was inspected or accepted.
