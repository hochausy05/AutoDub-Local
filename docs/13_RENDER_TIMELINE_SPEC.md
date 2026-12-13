# 13 — Sync and Render Specification (MVP / V1 / V2)

**Scope authority:** `docs/14_SCOPE_BASELINE.md`, ADR-006 and ADR-007. SYNC-01 produces the immutable plan; authorized RENDER-01 consumes only its active approved Canonical TimeMap. This document is a product/technical contract, not a claim that rendering or G7 has been accepted.

**Implementation note (2026-12-13):** Schema v30 and an initial `video_render` Job/API/managed-artifact Hub 03 path are implemented and tested on a synthetic approved Plan. Authorized read-only qualification on Project `tts-VieNeu` sampled 171 actual-PTS frames; all 95 Dynamic candidate events remain review-required, and the Fixed calibration plan is review-required with no timed events. No preview MP4 was produced because the Project SyncPlan is DRAFT and no review UI exists. The API blocks subtitle replacement until a reviewed plan is persisted. Fixed/Dynamic production preparation/review, native output-folder selection, named final-file publication, preview and full render-specific recovery remain unimplemented. Do not treat the remaining contract below as implemented or owner-accepted.

## 1. Coordinates and measurement

- Source Segment `[start_us,end_us)` refers to original video presentation timeline, in **integer microseconds**.
- Synthesized audio has measured `sample_rate`, `sample_count`, `duration_us`, actual file/hash, provider, voice and rate.
- UI displays floats only for readability. FFmpeg PTS/video frame mapping must respect rational time bases/VFR.
- No timing inferred solely from character counts when an actual WAV/MP3 artifact is available.

## 2. SYNC-01 MVP strategy — adaptive bounded retime

Input for Unit `i`: source window `[s_i,e_i)`, measured audio duration `d_i`, optional manual shift `delta_i`, allowed gap tolerance, global/unit voice rate and available free gap.

A table row shows: Unit ID, source time, source duration, TTS duration, target onset, overflow/overlap, proposed action and user decision.

Allowed proposals:

1. Shorten/edit Vietnamese text (requires approval and real resynthesis).
2. Adjust effective narration tempo from verified raw WAV, then measure the resulting samples. Historical MP3 needs its compatible decoder.
3. Shift onset into a **bounded empty gap** while preserving order and other Unit limits.
4. Leave unresolved as an explicit conflict; prevent a supposedly validated plan from hiding the conflict.

Use the SYNC-01 Adaptive Balanced solver: keep original, consume bounded available gap, audio-only tempo, then bounded balanced audio/video; extended limits require explicit opt-in. Use verified raw WAV, measure output sample count, and preserve source video bytes. Do not truncate audio, allow narration overlap, or speed video. Conflicts remain unapprovable.

An approved SyncPlan is immutable and references source identity/generation/hash, accepted translation revision/fingerprint, TTS Run/manifest and verified artifacts, policy/version, Unit placements, exact TimeMap and provenance. Draft edits produce a new version. Render must reverify all references, execute this same TimeMap and place selected WAVs at absolute sample positions. VFR/frame-boundary execution and output tolerances are implementation requirements of RENDER-01 and are not accepted until measured evidence is reviewed.

## 3. MVP rendering and audio mix

- Preserve source display resolution, aspect ratio, orientation and cadence when supported. The output's planned duration is exactly the approved SyncPlan `output_duration_us`; it can exceed source duration when the TimeMap contains retimed intervals.
- Production background processing has one mode under ADR-008: extract and retime the verified original soundtrack, then apply fixed adaptive source-gain ducking from accepted ASR source intervals and narration sample placements. Do not run source separation or require Bandit readiness. Preserve stereo sources. If no audio stream exists, mix narration only.
- Fixed linear original gain: `0.15` where neither source speech nor narration is active, `0.05` during source speech without narration, and `0.03` while narration is active; narration gain is `1.00`. Overlap uses the lowest applicable source gain. Ramp down about 100 ms before activity and release about 300 ms after; merge duck regions separated by ≤120 ms. Boundaries and envelope are sample-based. Do not normalize the original soundtrack separately or raise it in narration pauses.
- Source speech boundaries are taken from the accepted ASR run bound to the current accepted transcript and mapped through the approved Canonical TimeMap. Narration ranges come from verified absolute `output_start_sample` / `output_end_sample`; no VAD or inference is used.
- Mix-wide loudness target remains about −16 LUFS. Use −1.5 dBTP internal PCM headroom and verify the AAC decoded stream remains at or below −1 dBTP, with no clipping or sample-count/placement drift.
- Assemble verified selected narration WAVs at `output_start_sample`; verify actual sample counts and `output_end_sample`. Do not run VieNeu, repeat atempo, infer placement from displayed seconds or trim speech.
- Optional subtitle replacement: OCR produces review-required observations and a typed SubtitleRegionPlan; only explicitly reviewed VERIFIED regions may be masked. Detection confidence never auto-approves a region. Mask intervals map through the approved TimeMap; Vietnamese captions use accepted translation Unit IDs and verified narration sample positions, with independent timing. If no source subtitle is confirmed, replacement uses the safe caption area without a synthetic mask. Disabled mode performs no OCR loading, mask or caption.
- Subtitle detection modes: `FIXED_REGION` uses a normalized anchor and expanded normalized Search ROI distinct from per-event Source mask and Vietnamese caption rectangles. Fixed preparation/calibration is review-required, but manual Fixed geometry can be prepared, saved and approved without loading OCR. `DYNAMIC_REGION` uses PTS-sampled observations, image-change refinement, cache replay and grouped persistent decisions. Neither mode auto-approves events; an approved current revision is required by production render.
- FFmpeg uses a deterministic versioned editorial profile and one filter graph/encode path where timing allows. Encoder selection is internal and capability-checked; resolution, bitrate, codec and FPS menus are not exposed.
- Verify the temporary MP4 with FFprobe and a decode/playback smoke test; publish immutable verified output by atomic move. Previous good output remains.
- A short preview-range render is introduced **after** first validated full render pipeline, not a blocker for that first pipeline.

## 7. RENDER-01F implementation state

Schema v32 persists review revisions and OCR observation cache. The preparation worker is separate from the API process and cancellable; Manual Fixed review does not require OCR runtime readiness. Dynamic review stores group-level ACCEPT/REJECT/edit decisions and only approved accepted events become mask intervals. Render Jobs snapshot the approved review revision and check it again before publication. Preview uses the same production engine, canonical TimeMap prefix, narration samples, audio options, mask/caption timing and flip; it is limited to ten seconds. The native output token remains bound to session/Project/directory identity and expires after 30 minutes. Startup reconciles interrupted named exports against the verified managed artifact. Hardware encode is selected only after a real NVENC smoke encode; failed NVENC capability selects libx264 and records the encoder used. Test and acceptance state, including unavailable native/browser interaction and remaining crash/cancel cases, is maintained in `docs/RENDER-01_IMPLEMENTATION_REPORT.md`.

## 4. Separation qualification and background audio

Bandit v2 was qualified for runtime but rejected by the Product Owner for residual source dialogue and narration masking on the `tts-VieNeu` Project. Preserve those qualification results and do not mark them as quality PASS. The production path is the deterministic original-soundtrack ducking contract in §3; no alternative separator/model search is authorized by this MVP decision. Separation remains an optional V1 scope only if separately authorized.

## 5. V2 multitrack Timeline Editor

Drag/resize/seek across video, original vocal, ambience, dubbed Unit and subtitle lanes. Must be virtualized and preserve unit time coordinates, undo/redo and all constraints. No drag/drop requirement in MVP.

### V2 video retime / stretch

A piecewise monotone time-remap `T(t)` maps source PTS to output PTS. If any region is lengthened, every downstream source event, subtitle, audio background, narration and render duration must be remapped through the same function. Respect VFR PTS and rational frame conversions, ensure no negative/overlapping invalid intervals; test cumulative drift and boundary continuity. Video stretching is never silently enabled. The editor must show the consequences before approval.

## 6. Render QA examples

- 1.8-second window and 2.9-second TTS: explicit conflict requiring text/rate/gap handling, not automatic video retime.
- Two overlapping original speakers: show overlap and selected manual policy.
- Portrait clip, landscape clip, VFR source and Unicode file path: test A/V length and player compatibility.
- Audio clipping or failed FFmpeg: no verified render publication.
