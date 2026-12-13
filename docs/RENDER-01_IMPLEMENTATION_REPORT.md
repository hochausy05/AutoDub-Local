# RENDER-01 Implementation Report — Staged Handoff

**Task:** RENDER-01A/01B/01B-R — Core TimeMap Render, historical Bandit qualification and adaptive original-audio ducking. **Status:** 01A core verified; Bandit runtime/qualification evidence is retained but the Product Owner rejected its real-Project quality; 01B-R implementation is undergoing final regression and owner listening remains unchecked. Technical Review/G5/G6/G7 remain open.

## Baseline and environment

- Repository root: `D:\AutoDub_Local\AutoDub_Local_vNext_ProjectRoot\AutoDub-Local`; branch `main`; baseline `4469cb98e607818a8a711040c6f851b7d5f28e91` as specified in the task. Initial Git status was clean.
- Backend runtime: existing `backend/.venv/Scripts/python.exe`, Python 3.14.2; pinned FastAPI 0.165.0 and httpx 0.28.1. PyAV 18.1.0 is already in pinned requirements. No environment/package changes planned.
- Media tools: Windows FFmpeg and FFprobe 8.1.2 (Gyan full build). No model weights have been downloaded; no VieNeu environment or model/cache changes are authorized.

## Accepted scope and slice boundaries

ADR-007 authorizes RENDER-01 as an MVP stage: the renderer must consume the current approved SyncPlan's exact TimeMap and produce a newly verified local MP4 whose planned duration comes from that plan. This does not accept SYNC-01, any RENDER slice, or G7.

This task starts with 01A only. Planned 01A work: deep SyncPlan/manifest/dependency/WAV validation; typed RenderPlan; exact PTS mapping and absolute-sample narration assembly; synthetic background fixture support; one temporary FFmpeg encode; FFprobe/decode/PTS/sample verification; synthetic portrait, landscape and VFR smoke. Bandit separation (01B), OCR/subtitle replacement (01C), durable render Job/API/UI/recovery/preview (01D), and broad qualification/gate verification (01E) remain separate and will not start until 01A evidence is recorded.

No ASR, Local Translation, prompt, VieNeu model/engine/defaults, source video, accepted revisions, historical audio, existing SyncPlan content, or user Project is changed. No production MP4 is written into a Project during core fixture checks. No commit/push.

## Source audit and implementation plan

The approved SyncPlan is persisted in `sync_plans.plan_json`, with a canonical SHA-256 and a separate `sync_plan_manifest` artifact produced before approval. Authority for approval is the database `status='APPROVED'` plus `project_active_sync_plans`; the immutable manifest's `approved` boolean is not authoritative. Plan units already contain selected audio artifact/hash/sample rate/count and absolute output sample positions. `SyncService._current_inputs()` performs useful dependency checks, but is a lightweight service method and will not be the sole render-worker gate. `ArtifactPublicationService.verify_ready()` re-hashes and reruns registered artifact validators; `MediaImportService.get_transcription_source()` verifies source file identity and hash. The existing FFprobe metadata does not enumerate every frame PTS or expose the complete display/color metadata needed for render verification. A focused render probe/PTS verifier is therefore needed.

Implementation performed:

1. Added `backend/app/render_core.py`: typed RenderPlan/RenderUnit/Evidence, deep approved-plan validator, deterministic versioned profile fingerprint, PTS compiler, streaming absolute-sample PCM assembler and temporary MP4 engine.
2. Validator confirms database approval and active pointer; canonical SyncPlan digest; verified plan-manifest artifact and byte/content identity; current source hash/generation, accepted revision/fingerprint/generation, TTS Run/manifest identity; exact TimeMap continuity/rate/coverage; every selected audio artifact's hash/format/sample count/Unit mapping; and absolute placement/gap bounds. It does not trust the light Sync status endpoint or the immutable manifest's pre-approval boolean.
3. The PTS compiler transforms source timestamps through the stored piecewise rational TimeMap using a microsecond filter time base, source format origin and VFR output mode. It encodes one video stream in one FFmpeg invocation; it does not encode and concatenate separate Unit MP4 files. Frame verification streams source/output PyAV decoders in lockstep and checks every PTS, frame count and monotonicity without storing the full timeline in memory.
4. Narration assembly re-hashes the complete verified selected WAV, checks PCM mono/s16le/48 kHz frame metadata, copies audio into absolute SyncPlan sample positions, and writes silence only between actual Unit samples. The assembled PCM count uses the CanonicalTimeMap absolute half-up sample quantizer. No VieNeu inference or tempo adjustment occurs.
5. Output is a unique MP4 under a temporary scratch directory: H.264 `libx264` CRF 18/medium and AAC 48 kHz/192 kbps; even dimensions use yuv420p, odd source dimensions retain geometry with yuv444p. Source color tags are carried to the encoder when known. Optional synthetic background stem is a test-only output-timeline fixture; source audio is not passed through as presumed-clean production background. FFprobe and full decode verify container/streams, dimensions/orientation, color/SAR where declared, every frame PTS, presentation audio samples and final duration.
6. Added four unittest cases: real approved synthetic Project → VieNeu fixture WAVs → SyncWorker/approval → RenderInputValidator → FFmpeg MP4; rejection of draft plan and tampered manifest; source-generation race rejection during Sync approval; and real portrait/landscape/VFR/rotated/non-zero-start FFmpeg fixtures. Tests delete all fixtures/MP4s after run; no output path is retained or presented as an artifact.

## RENDER-01A Windows synthetic render measurements

All cases used temporary generated video/WAV inputs, Windows FFmpeg/FFprobe 8.1.2 and the real `RenderEngine`. H.264 output kept the source frame count; frame PTS were compared one by one. Source frame quantization tolerance is derived from the larger of output container time base and source stream time base mapped through the steepest TimeMap slope. Planned-duration tolerance is the actual last output frame duration. AAC presentation length is reported from FFprobe and checked within one 1,024-sample AAC frame; PyAV decoded count is separately recorded because AAC frames include codec padding.

| Fixture | Source duration / geometry | Planned duration | FFprobe output duration | Source/output frames | Max frame PTS error / allowed tick | Audio presentation samples / decoded samples | Narration marker onset | FFmpeg wall time |
|---|---|---:|---:|---:|---:|---:|---:|
| 9:16 CFR, no source audio | 2,000,000 µs / 108×192 | 2,200,000 µs | 2,200,000 µs | 24 / 24 | 1 / 97.656 µs | 105,600 / 106,496 | expected 12,000; decoded 12,000 samples | 0.148 s |
| 16:9 CFR, no source audio | 2,000,000 µs / 192×108 | 2,200,000 µs | 2,200,000 µs | 24 / 24 | 1 / 97.656 µs | 105,600 / 106,496 | expected 12,000; decoded 12,000 samples | 0.148 s |
| 9:16 VFR, no source audio | 1,833,333 µs / 108×192 | 2,016,666 µs | 2,016,000 µs | 8 / 8 | 0.764 / 97.656 µs | 96,768 / 97,280 | expected 12,000; decoded 12,000 samples | 0.134 s |
| Rotated 90°, video begins after audio/container origin | 2,416,016 µs / source 108×192 → display 192×108; video lead-in 416,016 µs | 2,657,617 µs | 2,657,000 µs | 24 / 24 | 17.094 / 97.656 µs | 127,536 / 128,000 | not mixed in this case | 0.083 s |

The test-only synthetic background WAV was mixed with the generated narration for portrait/landscape/VFR cases. Pre-encode narration WAV sample counts exactly match absolute SyncPlan quantization. A PyAV decode/RMS marker check detected the generated narration onset at exactly sample 12,000 in all three encoded AAC cases (20 ms analysis window, 10 ms scan step; allowed error ≤1,024 samples). AAC presentation differs from planned sample count by at most 32 samples in the VFR/rotated fixtures; AAC decoder output includes packet padding. Container duration difference in those fixtures is 666 µs and 617 µs respectively, both below the measured final frame duration (83,333 µs). These are codec/container/frame-boundary measurements, not a claim of mathematically exact AAC sample payload.

The approved-plan integration fixture uses the existing temporary synthetic Project source (96×64); it completed FFmpeg render and deep-input checks. The dedicated core smokes separately cover 9:16, 16:9, VFR, non-zero video presentation start, rotation metadata, no-source-audio and Unicode paths. MP4 outputs are removed with fixture teardown and are not available for review/playback after the test.

## Verification status and limitations

- Focused `python -m unittest tests.test_render_core -v`: **PASS (4 tests)** on Python 3.14.2, rerun after adding encoded AAC narration-marker timing verification.
- Full backend unittest discovery: **PASS (178 tests, 153.346 s)** on Python 3.14.2. The prior baseline 174 tests are preserved; four render tests were added and no prior assertion was removed.
- Focused tests include exact PCM-copy/silence position assertions, active-approved-plan rendering, stale source approval race, and real format smokes with encoded narration marker decoded at its expected sample.
- Backend compile: **PASS** (`python -m compileall -q app tests`). Frontend production build: **PASS** (`tsc -b` and Vite). No frontend source changed in 01A.
- `git diff --check`: **PASS** (Git reports the existing LF→CRLF normalization notice for `backend/app/sync.py`); no schema migration was required.
- Database migration: **NOT RUN / NO SCHEMA CHANGE** (RENDER-01A uses existing schema v29).
- Real user Project/media, listening review, GPU/NVENC, CPU fallback matrix, active FFmpeg cancellation, disk-full/output-path collision, production artifact publication/recovery and browser screenshots: **NOT RUN**.
- At the 01A handoff, Bandit v2 qualification/inference/A-B was **NOT RUN**; subsequent 01B qualification is recorded below. Production separation/adaptive ducking was not ready at that handoff.
- OCR/subtitle replacement/flip, production Render Job/API/Activity/Hub 03, output picker/history/preview: **NOT RUN** (RENDER-01C/01D).
- G7, G5/G6, Product Owner Acceptance: remain open/unchecked. This 01A synthetic result is not end-to-end acceptance.

## RENDER-01B — Local separation and adaptive audio mix

### Scope and acceptance boundary

Implemented the 01B audio path without starting 01C: strict Bandit v2 standalone qualification; opt-in external worker adapter; verified typed stems/cache; source-timeline background mapping through the existing Canonical TimeMap; fixed internal ducking/loudness/limiter profile; verified audio-mix contract consumed by the existing render engine. The video PTS compiler, exact narration placement and deep SyncPlan validation from 01A remain unchanged. No database migration, production Job/API/UI, subtitle/OCR work, Project media processing, model activation, commit or push.

Statuses are intentionally separate:

- **CORE_RENDER_READY:** 01A approved-plan synthetic render and frame/audio verification evidence remains valid.
- **SEPARATION_RUNTIME_READY:** exact checkpoint was strictly loaded; real isolated CUDA worker inference, stem checks, cache replay and process-tree cancellation were exercised.
- **SEPARATION_QUALITY_PENDING_OWNER:** no intelligible Mandarin speech fixture was available. The synthetic tonal/formant proxy produced near-silent dialogue outputs; this does not qualify dialogue removal. Bandit is not enabled as the production model.
- **BACKGROUND_RETIME_READY:** real FFmpeg atempo tests cover identity/stereo, two retimed intervals, non-zero source audio start, short/missing source audio, absolute endpoint sample counts, bounded correction and seams.
- **AUDIO_MIX_READY:** fixed profile, ducking, loudness/limiter, stereo/sample-count/hash validation and real WAV-to-AAC render path tests pass on synthetic data.

### Bandit v2 source/runtime evidence

See [RENDER-01B_BANDIT_SETUP.md](RENDER-01B_BANDIT_SETUP.md) for the complete setup and license notes. Official source commit `d5563d9031e95fdaa3e5a73d5020b9a0df61adb6`; checkpoint `checkpoint-cmn.ckpt`, SHA-256 `76487231b14b56f072f16f5e9c4f7d0a3e353f89b8bd86e0bc808ec870a6b6ea`; model state loaded with `strict=True` (2,946/2,946 keys). Mandarin MUS64 config is 48 kHz with speech/music/sfx outputs. Runtime was Python 3.11.9, PyTorch 2.0.0+cu118, torchaudio 2.0.1+cu118, CUDA 11.8 on RTX 3060 Laptop 6 GB, compute capability 8.6. The environment is isolated at `D:\AI\Bandit-v2-manual`; weights and fixture outputs are outside the repository and user Projects. No VieNeu/backend runtime changes.

The upstream inference path was audited: upstream `strict=False` and full-input/output CUDA residency were not used. Local worker uses a process-local eager-mode shim because Windows PyTorch 2.0 rejects `torch.compile`, keeps source and accumulated output on CPU, and sends one bounded 8-second chunk at a time with 1-second hop and batch size 1. Inference actually ran on CUDA; no OOM was observed. Peak allocated/reserved VRAM measured by Torch in-process: 936,893,440 / 1,413,480,448 bytes. Peak process RAM was not captured.

| Synthetic fixture | Channels | Audio duration | Chunks per channel | Inference wall | RTF | Peak allocated / reserved VRAM | Dialogue estimate RMS | Background SDR vs clean |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Dialogue + music | 1 | 2.00 s | 51 | 20.7793 s | 10.3896 | 936,893,440 / 1,413,480,448 B | -131.83 dBFS | 0.62 dB |
| Dialogue + effects | 1 | 2.00 s | 51 | 20.7159 s | 10.3579 | same | -116.02 dBFS | -2.68 dB |
| Dialogue + music + effects | 2 | 2.50 s | 52 | 42.7647 s | 17.1059 | same | -123.01 dBFS | 3.88 dB |
| Background only | 2 | 2.00 s | 51 | 41.5173 s | 20.7586 | same | -128.52 dBFS | 41.60 dB |
| Silence | 1 | 1.00 s | 50 | 20.6266 s | 20.6266 | same | silent | n/a |
| Longer than one chunk | 2 | 8.25 s | 58 | 47.3227 s | 5.7361 | same | -125.95 dBFS | 2.79 dB |

All outputs were finite with matching rate/channel/sample counts and zero clipped samples in the fixtures. The “dialogue” source was a tonal/formant proxy, not intelligible speech, so the near-silent speech stem and mixed SDR do not establish speech-separation quality. Listening outputs are retained outside Git at `D:\AI\Bandit-v2-qualification\outputs\01_source.wav` through `07_final_mix.wav`; metadata and SHA-256 values are in the external `qualification.json`. The 06 narration is a synthetic nonlinguistic marker, not spoken Vietnamese.

### Adapter, retime and mix implementation

- Added `backend/app/bandit_worker.py` and `backend/app/separation.py`. The adapter is an offline supervised subprocess with explicit runtime/model/checkpoint identity, source/checkpoint hash checks, timeout, cancellation, Windows taskkill process-tree cleanup, nonblocking supplied GPU lock, redacted stable error codes, typed results and verified deterministic cache replay. Worker output consists of dialogue/music/effects/background PCM16 WAVs; background is music + effects only, with source channel layout retained. No-audio production shortcut is not implemented. No inference server or backend model load.
- Separation fingerprint includes source audio hash and stream identity, commit/checkpoint hash, runtime/config identity, chunk policy, sample/channel layout and processor version; it has no SyncPlan/translation/TTS dependency. Cache replay verifies current identity and the SHA-256/metadata/frame count of all stems. Corrupt cache is rejected and is not overwritten.
- Added `backend/app/render_audio.py` with absolute Canonical TimeMap sample endpoints, multiple retimed intervals, source stream start offsets and missing/short audio silence, FFmpeg atempo, actual sample measurement and ≤1,024-sample correction policy, short boundary crossfades, stereo preservation, a fixed internal mix profile, narration-driven background ducking, loudness normalization and limiting. Audio mix has a typed verified artifact with source hashes, profile fingerprint, SyncPlan hash, sample count and measurements; `RenderEngine` verifies it before encoding. Existing synthetic background path remains for regression only.
- Added `RenderEngine.render_with_background_stem()` as the one typed stem → Canonical TimeMap retime → sample-exact narration → fixed mix → existing verified MP4 render path. A real FFmpeg synthetic integration test exercises this path; there is no second renderer.
- Synthetic fixed-profile mix measured pre-processing -25.34 LUFS / -15.03 dBFS TP and output -16.00 LUFS / -5.69 dBFS TP, 0 clipped samples, 120,000 stereo samples at 48 kHz. Fresh mix render hash matched the retained `07_final_mix.wav` SHA-256 `2d3b58fd062348b88f22b811b3ca0f54b4f6cd429e73365a0f1b6b436006d616`.
- Actual Windows FFmpeg AAC encode/decode markers placed before the retimed boundary, after it and near the end of the output were detected within 1,024 samples. AAC presentation sample count is checked against the canonical output length; decoder padding is kept separate. This is synthetic timing evidence, not a real Project A/V acceptance.

### Defects found and corrected

- FFmpeg `atempo` ran long when trailing silence outside a source-audio-covered range was included as input. Retiming now processes only the source-covered interval and explicitly places the uncovered region as silence in mapped output time; the measured sample count is checked before correction.
- FFmpeg `atrim=end_sample` was incorrect for stereo because its sample counter counted channel samples differently from WAV frame count. Duration is now expressed as exact frame count/sample-rate for stereo interval output; tests assert preserved channels and exact frames.
- A cancellation test initially counted the Windows `taskkill.exe` helper launch as another Python worker launch. The test now records only the configured interpreter process; actual worker-tree cancellation and partial-output cleanup pass.

### Verification and open items

The focused RENDER audio/core tests include real FFmpeg retime/mix/MP4 encode/decode, strict typed mix hash/SyncPlan checks, approved-plan integration, AAC markers and FFmpeg cancellation. Separation contract tests run under backend Python 3.14; opt-in real-worker tests were run separately with the external Bandit Python 3.11 runtime and covered inference/artifact verification/cache replay and process-tree cancellation.

Final verification: backend `unittest discover -s tests -v` on `backend/.venv/Scripts/python.exe` Python 3.14.2 ran **189 tests in 301.723 s: 187 PASS, 0 FAIL, 2 environment-gated cases skipped by ordinary discovery**. Those two gated Bandit tests were explicitly run with the external Python 3.11 runtime and both passed (real inference/artifact/cache replay; real worker tree cancellation/cleanup). Frontend `npm run build` **PASS** (TypeScript build + Vite 8.3.8 production bundle). Backend `python -m compileall -q app tests` and external Python 3.11 `py_compile backend/app/bandit_worker.py` **PASS**. `git diff --check` **PASS**, with the existing LF→CRLF normalization notice for `backend/app/sync.py`.

At the 01B handoff, still open/not performed were Product Owner listening/quality acceptance, a clean Mandarin reference, production Job/Activity/UI, no-audio production flow, real Project media, AAC evaluation after video rendering, browser preview, 01C/01D/01E, and G5/G6/G7. The authorized real source and listening bundle were added in the 01B-Q section below. No A/V acceptance or Product Owner acceptance is claimed.

## RENDER-01B-Q — Real speech qualification and performance optimization

### Scope and data boundary

The Product Owner authorized read-only lookup of Project `tts-VieNeu` and copying its source audio to a new external qualification directory. The source video artifact was verified against its stored SHA-256 before extraction. SQLite was opened read-only with `mode=ro` and `query_only=ON`; no database, source video, translation, TTS artifact or SyncPlan was modified. FFmpeg extracted audio stream 0 to PCM16 stereo 48 kHz, 3,456,312 frames (72.0065 s), SHA-256 `1b004de7999941619c80d595e45aa3629adbf8d67340bee75b215604e1069339`.

The selected persistent SyncPlan is `f0e59bb3-966f-4f99-b1d0-e49dc54aaa88`, **DRAFT**, not approved, with zero conflicts and an identity 72,000,000 µs map over 33 Units. It was used only to assemble the existing verified per-Unit TTS WAVs at absolute sample positions into the listening narration. Translation revision `f6bec23b-5cf3-4996-acb2-68a50a15e81c` is ACCEPTED and existing TTS Run `ef50fb48-df89-4c02-a78f-9277f95696d3` is READY; neither was rerun. The resulting mono narration is exactly 3,456,000 samples at 48 kHz, SHA-256 `2e8f4e121af559702791ba7f0a8ace7d78ee35c475d5b1cf2d3c8c454747dfec`.

No clean dialogue/music/effects references exist for the source recording. The real speech source therefore enables real-media inference and human listening, but objective suppression/SDR and source attribution scores cannot be computed. RMS and peak counts below are integrity/level measurements only, not separation-quality criteria. **SEPARATION_QUALITY_PENDING_OWNER** remains the status; no production Bandit selection or acceptance is claimed.

### Upstream chunk-padding audit and bounded optimization

At upstream commit `d5563d9031e95fdaa3e5a73d5020b9a0df61adb6`, the standard handler computes front padding `P = 2 × (chunk − hop)`, end padding, unfolds the padded signal, then overlap-add folds and crops back to `[P, P + N)`. A chunk contributes only if its half-open interval `[kH, kH + C)` intersects that retained crop. Chunk selection uses this exact crop geometry; it does not reduce boundary padding or change the fold normalization. Omitted windows are represented by zero windows at their original indices so the upstream fold denominator, positions and crop remain unchanged. A regression compares the reduced and full overlap-add result sample-for-sample.

For a two-second, 48 kHz input with 8-second chunks and 1-second hop: `N=96,000`, `C=384,000`, `H=48,000`, `P=672,000`; upstream unfolds **51** windows. The retained crop is `[672,000, 768,000)`. Only indices 7–15 intersect it, so 9 windows can affect the returned samples and 42 are padding-only for that crop. On the authorized 72.0065-second source, the full handler created 122 windows/channel at hop 1, of which 80 intersect the crop; hop 2 selects 40 and hop 4 selects 20. Input remains CPU-resident and stereo is processed per channel. No sample boundary or TimeMap was changed.

The worker processor fingerprint changed to `bandit-contributing-windows-batched-overlap-add-v2`, and cache identity includes chunk/hop/batch configuration. This prevents reuse of artifacts made under the earlier chunk policy. FP32 is retained. FP16/autocast was **NOT RUN** because no clean speech reference/accepted quality threshold was available to verify numerical changes; the tested FP32 configurations already met the RTF target.

### Real source timing results

All six runs used the same 72.0065 s stereo source, exact checkpoint, 8 s chunks and FP32 on Python 3.11.9 / PyTorch 2.0.0+cu118 / CUDA 11.8 / RTX 3060 Laptop 6 GB. Each result has 3,456,312 frames in all four verified stems. The table's startup/inference/wall readings for the first six runs came from the saved worker reports; the earlier `model_load_seconds` started after architecture construction. A fresh, non-cache batch 2/hop 1 run below corrects this reporting boundary and matches the prior stem hashes exactly.

| Configuration | Full windows → executed windows/channel | Model calls/channel | Startup* | Inference | Adapter wall / RTF | Inference RTF | Peak allocated / reserved VRAM |
|---|---:|---:|---:|---:|---:|---:|---:|
| Baseline b1/h1 | 122 → 80 | 80 | 0.965 s† | 70.710 s | 83.268 s / 1.156 | 0.982 | 0.94 / 1.32 GiB |
| Candidate b2/h1 | 122 → 80 | 40 | 0.707 s† | 44.362 s | 50.016 s / 0.695 | 0.616 | 1.58 / 2.45 GiB |
| Candidate b4/h1 | 122 → 80 | 20 | 0.672 s† | 35.610 s | 41.199 s / 0.572 | 0.494 | 2.99 / 4.71 GiB |
| Candidate b1/h2 | 58 → 40 | 40 | 0.662 s† | 32.365 s | 37.932 s / 0.527 | 0.450 | 0.94 / 1.32 GiB |
| Candidate b1/h4 | 26 → 20 | 20 | 0.666 s† | 16.401 s | 22.028 s / 0.306 | 0.228 | 0.94 / 1.32 GiB |
| Candidate b4/h4 | 26 → 20 | 5 | 0.663 s† | 8.951 s | 14.393 s / 0.200 | 0.124 | 2.99 / 4.71 GiB |

\* Startup is measured from model construction onward in the fresh b2/h1 validation; the earlier six run startup values marked † exclude architecture construction and should not be used as cold-start comparison. The complete adapter wall includes worker process startup, model initialization, inference, stem encoding and verification. † Prior measured field.

Fresh cache-bypassing b2/h1 validation: model construction + checkpoint strict-load + CUDA transfer **0.845 s**; inference **44.063 s**; adapter wall **49.605 s**; inference RTF **0.612**, total RTF **0.689**. Peak allocated/reserved memory was **1,692,851,200 / 2,629,828,608 bytes**. All four stem SHA-256 hashes exactly matched the earlier b2/h1 run; worker report is `cold-validation-b2-h1.json`. The 3.45 GiB reserved headroom on b2 is healthier for this 6 GB GPU than b4, whose reservation reaches about 4.71 GiB. No single production configuration is selected because speech quality remains pending owner listening.

All verified WAVs were finite and correctly aligned at source frame count and stereo layout. The real fixture had 24–56 full-scale samples per stem depending on configuration, attributable to PCM16 quantization/peaks; this does not establish audible clipping or quality. Final-mix limiter output was stereo 48 kHz, 3,456,000 samples, −1.0 dBTP and zero clipped samples in the analyzed mix. Batch 2/hop 1 stem outputs were numerically close to batch 1/hop 1; larger hop changes have larger output differences and remain unqualified for quality.

### Listening bundle and verification boundary

Three new bundles are available outside the repository under `D:\AI\Bandit-v2-qualification\RENDER-01B-Q\real-project-tts-VieNeu\listening\`:

- `baseline-b1-h1\01_source.wav` through `07_final_mix.wav`
- `candidate-b2-h1\01_source.wav` through `07_final_mix.wav`
- `candidate-b4-h4\01_source.wav` through `07_final_mix.wav`

Every bundle contains the original source-audio copy, dialogue/music/effects/background stems, the existing Vietnamese narration and final mix. The `listening-bundles.json` and `real-speech-performance.json` files record hashes, measurements, run configurations and DRAFT SyncPlan identity. The one-off cold-run stems live under `cold-validation-b2-h1\` and are a runtime/hash repeat check. These WAV mixes are audition material only: they are not rendered video, do not pass approved-plan validation and do not imply A/V or SyncPlan acceptance.

Runtime regression after the worker changes: chunk geometry/equivalence tests **3 PASS**; real isolated Bandit inference + artifact verification + deterministic cache replay **PASS**; actual Windows process-tree cancellation and partial-output cleanup **PASS**. The cancellation test exposed and fixed a Windows file-lock issue: the parent redirected child stdout/stderr to `worker.log`, and a terminated child could keep the file open during cleanup. The worker now redirects output to `DEVNULL`; failures remain represented by stable error codes in the result manifest. This removes the locked-file cleanup race without writing diagnostic content. Final full suite: **192 tests in 157.033 s; 190 PASS, 0 FAIL, 2 environment-gated skips**. Both gates separately passed with the isolated Bandit runtime. Frontend build, backend compileall, external worker py_compile, and `git diff --check` **PASS**. A read-only rehash confirmed the Project source video artifact is unchanged; all 21 WAV bundle files match their manifest SHA-256 and have expected rate/frame counts.

Source video path/hash and full artifact provenance remain only in the external qualification manifest. No source video copy, Project database, artifact or accepted data was edited. Browser/manual listening, clean-reference metrics, FP16, production worker activation, RENDER-01C, G5/G6/G7 and Product Owner acceptance remain pending/not run.

## RENDER-01B-R — Adaptive Original Audio Ducking

### Product decision and implementation plan

After listening to the real Project Bandit bundle, the Product Owner rejected Bandit v2 quality because Mandarin remained in the background and masked Vietnamese narration. ADR-008 records the decision and supersedes ADR-007's source-separation requirement only. Existing Bandit source, model/runtime, caches, results, benchmarks and previous quality statements remain preserved. No separator/model was further optimized or searched.

The render engine now has one original-audio production helper and no `StemArtifact`/Bandit entry point: extract soundtrack from the verified source video; normalize stream start relative to the video timeline; retime via the existing `CanonicalTimeMap`; derive source-speech output samples from accepted ASR timestamps; derive narration regions from verified absolute Unit sample positions; apply fixed original gain envelope; mix with narration; run the existing combined loudness/limiter path; then use the unchanged RENDER-01A FFmpeg/FFprobe verification. `RenderInputValidator` binds speech intervals to the active accepted transcript revision and its immutable ASR Run. The renderer does not invoke ASR/VAD/inference. With no source audio, the mixer receives only the narration WAV. Stereo is retained for stereo source audio.

### Fixed profile

| Activity | Original soundtrack linear gain |
|---|---:|
| No accepted ASR speech or active narration | 0.15 |
| Source ASR speech, narration inactive | 0.05 |
| Narration active | 0.03 |
| Narration | 1.00 |

Overlap uses the lowest applicable source gain. Down-ramp begins 100 ms before each interval; return ramp takes 300 ms. Duck intervals within 120 ms are merged to reduce pumping. The envelope is sample-based and does not change signal length or narration positions. The original soundtrack is not normalized independently; no gain is restored specifically in pauses. Whole-mix target remains −16 LUFS. PCM true-peak internal limit is −1.5 dBTP to retain headroom; actual output is measured after all PCM filters and after AAC encode, with a −1 dBTP ceiling.

### Regression defect found and corrected

The initial audition caught FFmpeg `alimiter` auto makeup (`level=true`) after `loudnorm`: loudnorm diagnostics reported −1.5 dBTP while the saved PCM file reached near 0 dBFS. The limiter now uses `level=false`; `ebur128=peak=true` measures the completed file and the WAV mix rejects output over the profile limit. `RenderEngine` also decodes/validates sample presentation and measures AAC integrated loudness/true peak, rejecting encoded true peak over −1 dBTP. Details are in ERROR_LOG.

### Real Project audition evidence

Read-only lookup of Project `tts-VieNeu` reused the previously authorized source. SQLite was opened with `mode=ro` and `query_only=ON`. The persisted SyncPlan remains DRAFT, not approved, so every output below is audio-only audition material and is not an approved render or A/V acceptance. Existing accepted ASR Run and its 33 immutable source segments and 33 verified TTS WAV placements were read; no ASR, Translation, VieNeu or Sync inference reran. Source video SHA-256 before/after remained `4a3a23bec9b39240edafbc0fcbce535d1e91f1420bad75194347cac40dde6285`.

WAV exports are under `D:\AI\AutoDub-qualification\RENDER-01B-R\`:

- `01_source.wav` — PCM16, 48 kHz stereo, 3,456,312 samples (72.0065 s), SHA-256 `1b004de7999941619c80d595e45aa3629adbf8d67340bee75b215604e1069339`.
- `02_original_ducked.wav` — PCM16, 48 kHz stereo, 3,456,000 samples; original soundtrack retimed to the DRAFT TimeMap and attenuated from accepted ASR/narration intervals.
- `03_vietnamese_narration.wav` — existing narration copy, mono 48 kHz, 3,456,000 samples; SHA-256 matches the previously qualified file. No VieNeu inference.
- `04_final_mix.wav` — PCM16, 48 kHz stereo, 3,456,000 samples; measured **−15.9 LUFS integrated, −1.5 dBTP, zero clipped samples**.

Processing wall time for the complete WAV build was **2.792 s**: soundtrack extraction **0.128 s**, TimeMap retime **0.139 s**, gain-envelope generation/write **0.186 s**, mix/normalization/final peak measurement **2.339 s**. The identity map required no atempo intervals or boundary crossfades; source duration was 72.0065 s and TimeMap output duration 72.0000 s. The 312 trailing samples were excluded by absolute endpoint sample quantization; final mix and narration placements remain at 3,456,000 samples.

An audio-only AAC validation is retained at `D:\AI\AutoDub-qualification\RENDER-01B-R\aac-validation\04_final_mix_aac.m4a` with `validation.json`: FFprobe reports 48 kHz stereo and exactly 3,456,000 presentation samples / 72.000 s; measured **−15.9 LUFS and −1.5 dBTP**. Encode wall time **1.410 s**. The decoded AAC has 3,456,000 samples. Normalized correlation over the highest-energy 240 ms comparison section found **0 sample offset** and correlation **0.999987** against the audition WAV. The existing synthetic final AAC marker test checks three narration markers around retime boundaries/end within 1,024 samples. This is audio-only/AAC measurement, not video frame or approved-SyncPlan validation.

### Current verification status

Focused `tests.test_render_audio tests.test_render_core -v`: **19 PASS** on backend Python 3.14.2, with real FFmpeg/FFprobe integration, including source-only/no-audio, stereo preservation, ASR/TimeMap boundary mapping, exact sample counts, stream starts before/after the video origin, adjacent narration Unit merge, transition slopes, active source speech longer than narration, cancellation and AAC marker/true-peak checks. Both original-audio render integration cases ran with the `app.separation` module deliberately unavailable; Bandit is not needed by this path.

Full backend discovery: `backend\\.venv\\Scripts\\python.exe` (Python **3.14.2**), **200 tests ran, 198 passed, 2 skipped/NOT RUN**. The two skips are the existing opt-in real Bandit worker/runtime tests, which require the separate qualification environment; they were not changed or represented as PASS. The v28→v29 migration-with-realistic-data test passed within this discovery. Frontend production build (`tsc -b && vite build`) **PASS**; backend app/tests `compileall` **PASS**; `git diff --check` **PASS** (Git emitted only its existing LF→CRLF working-copy notice for `backend/app/sync.py`). No database schema change on the user Project, Project artifact write, TTS resynthesis, RENDER-01C/OCR, G5/G6/G7 closure, Product Owner acceptance of this new mix, commit or push is claimed.

## RENDER-01C — Subtitle Replacement & Visual Post-Processing

### Scope and decision status

**Implementation slice:** complete for mute/flip render contracts, review-gated SubtitleRegionPlan and ASS rendering, isolated PaddleOCR setup/qualification, and synthetic FFmpeg evidence. Product Owner visual acceptance, real-media quality qualification and overall Technical Review remain open. This does not implement RENDER-01D Jobs/APIs/UI/output publication, nor close G5/G6/G7. The separate 2026-12-13 Product Owner audio audition acceptance remains only for the real `tts-VieNeu` RENDER-01B-R `04_final_mix.wav`; it does not accept OCR or rendered A/V. See ADR-008, TASK.md and CHANGELOG.md.

No Project image frames were read. The prior user authorization covered a read-only video path and extraction/use of Project audio/WAV/SyncPlan. It did not authorize inspection of private video images. The real-media visual qualification remains **BLOCKED** for that missing permission; synthetic checks were completed.

### Implemented contracts

- `RenderOptions.mute_original_audio` defaults false. True skips source audio probe/extract/retime/ducking and mixes the exact assembled verified narration only. The same final normalization/limiter and AAC validation remain active. The option is part of the render fingerprint only; upstream ASR/Translation/TTS/SYNC identities are unchanged. A no-audio source already follows narration-only.
- `RenderOptions.horizontal_flip` defaults false, flips video in the same filter graph, preserves frame geometry and TimeMap, and participates only in render fingerprinting. Subtitle mask coordinates flip before the ASS mask is drawn; caption glyphs are rendered afterward and remain readable.
- SubtitleRegionPlan is typed/versioned and source-hash/geometry/model/runtime/sampling/transcript dependent. Observation and transcript-classification cache identities are separated. Text matching tolerates Chinese punctuation/spacing and partial phrase matches. Events always start `REVIEW_REQUIRED`; OCR confidence never sets VERIFIED. Verified masks require source segment and translation Unit lineage. Render refuses REVIEW_REQUIRED/UNSUPPORTED plans.
- Existing accepted Vietnamese `final_text` is bound to Unit identity; there is no translation or VieNeu inference. Masks map source boundaries through Canonical TimeMap. Captions use absolute narration samples, can persist to the source mask end but cannot overlap the next Unit. Long captions wrap to at most two lines or fail explicitly without truncation. No detected-source-subtitle plan emits the safe-area caption without a fake mask. FFprobe records source subtitle-stream index/codec/time base/start/duration and the replacement output excludes those original streams.
- Noto Sans is bundled with OFL 1.1. Font name/hash enter render fingerprint. Mask and caption ASS events share one libass filter and one encode with the existing rendering/validation path. Replacement-disabled mode does not load OCR or add mask/caption filters.

### Isolated PaddleOCR setup and actual inference

Setup, exact lock, model archives/hashes, licenses, configuration, commands and limitations: [`docs/RENDER-01C_PADDLEOCR_SETUP.md`](RENDER-01C_PADDLEOCR_SETUP.md). Isolated runtime: Windows Python 3.11.9 at `D:\AI\PaddleOCR-manual\.venv`, PaddlePaddle 3.2.0 CPU, PaddleOCR/PaddleX 3.8.0. Explicit PP-OCRv5 mobile detector and recognizer local directories. Backend remained Python 3.14.2 and VieNeu's environment was untouched. Inference succeeded offline after model setup.

Actual CPU synthetic benchmark artifacts are under `D:\AI\AutoDub-qualification\RENDER-01C\`:

- 13 image fixture types, including simplified and traditional Chinese; one/two line, outlined/colored/small/position-shifted text, complex background, scientific diagrams, formula, logo/credit and no-subtitle.
- 15 true positives, 10 false positives, 0 false negatives: precision **0.615**, recall **1.000**; CER **6/105 = 5.71%**. Do not report this as 100% recognition. False positives make automatic masking **NOT READY**.
- Model initialization **0.862 s**, 13-image inference **5.639 s total / 0.434 s per image**. Peak process RSS sampled at 25 ms: **814.0 MiB**. Process CPU time includes concurrent library threads; see raw `benchmark.json`.
- Synthetic 3 s / 90-frame temporal video: 6 base and 4 refinement OCR samples using actual PTS and top/center/bottom frame-difference bands; inference **3.393 s / 0.339 s per sampled frame**, tracking/planning **0.00053 s**. The two generated text events were measured at exact fixture boundaries (0 ms error); both remain `REVIEW_REQUIRED`. This clean CFR sample does not qualify real-video temporal recall, VFR/rotation/compression, or logo/subtitle overlap.
- Cache replay loaded five persisted OCR observations without any OCR calls in **0.01001 s** and regenerated the same plan fingerprint. The runner saves frames/overlays, prediction metrics, temporal plan and cache in the external qualification folder.

### Real FFmpeg synthetic render evidence

`tools/build_render_01c_fixture_preview.py` produces the manually annotated fixture-only preview and does not invoke OCR. Actual files:

- Before/after comparison: `D:\AI\AutoDub-qualification\RENDER-01C\integration-preview\before-after.png`.
- Individual frames: `before.png`, `after.png` in the same folder.
- Encoded preview: `synthetic-subtitle-replacement-preview.mp4`.
- ASS, plan, FFprobe/decode evidence and hashes: `subtitle-replacement.ass`, `subtitle-region-plan.synthetic-manual-ground-truth.json`, `render-evidence.json`.

Measured output: **1280×720**, 24 source/output frames, source duration **2,000,000 µs**, TimeMap planned/output duration **2,200,000 µs**, **105,600** audio presentation samples, **−15.9 LUFS**, **−5.8 dBTP**. Source mask maps to **0.20–1.42 s**; narration placement starts at sample 12,000 (0.25 s), and the caption has an independent sample-derived interval. ASS generation took 0.00015 s and FFmpeg render/verification took 0.260 s. The preview's ground-truth plan was manually annotated only to exercise mask/caption FFmpeg rendering. It is not OCR output, Project media, approved SyncPlan evidence or A/V acceptance.

### Readiness at the original RENDER-01C handoff (historical, before Project-frame authorization)

| Readiness | Status | Evidence / limitation |
|---|---|---|
| `AUDIO_DUCKING_OWNER_ACCEPTED` | **PASS — limited scope** | Owner accepted only the RENDER-01B-R real-Project audio audition, recorded in ADR-008. |
| `ORIGINAL_AUDIO_MUTE_READY` | **PASS — synthetic integration** | Real FFmpeg source-audio bypass; exact narration onset/sample preservation and render fingerprint tested. |
| `OCR_RUNTIME_READY` | **PASS — isolated synthetic CPU** | PaddleOCR 3.8/PaddlePaddle 3.2 initialized and inferred offline with explicit local models. |
| `SUBTITLE_DETECTION_READY` | **NOT READY for unattended masking** | Static precision 0.615 with 10 false positive boxes. Every inferred event remains review-required. |
| `SUBTITLE_REPLACEMENT_READY` | **PASS — synthetic reviewed-plan render only** | Real FFmpeg pixel inspection, mask/caption timing, Unicode sample, no-subtitle safe caption, AAC measurements. Real media remains blocked. |
| `HORIZONTAL_FLIP_READY` | **PASS — synthetic** | Decoded output pixel comparison, unchanged dimensions/TimeMap, flipped mask and readable captions in render path. |
| `REAL_MEDIA_QUALITY_PENDING_OWNER` | **BLOCKED / NOT RUN** | Explicit image/frame permission and later visual owner review are absent. No Project frames accessed. |

### Verification summary at the original RENDER-01C handoff (historical)

Focused `tests.test_render_subtitles tests.test_subtitle_analysis tests.test_render_core tests.test_render_audio -v`: **34 PASS** using real FFmpeg/FFprobe and decoded synthetic pixels. Full backend `unittest discover -s tests -v` on `backend\\.venv\\Scripts\\python.exe` (Python 3.14.2): **215 tests, 213 PASS, 0 FAIL, 2 historical opt-in Bandit checks SKIPPED**. Frontend production build (`npm run build`): **PASS**. Python 3.14.2 `compileall` for backend app/tests and both qualification tools: **PASS**. `git diff --check`: **PASS** (only working-copy LF→CRLF notices for existing text files). Historical Bandit skip status remains unchanged and is not represented as a new PASS. No Project DB/artifact/source was written; no ASR, Translation or VieNeu was rerun; no RENDER-01D, G5/G6/G7 closure, Product Owner OCR/rendered-A/V acceptance, commit or push.


## RENDER-01C-Q / 01D / 01E ? Subtitle and production export integration (2026-12-13)

### Change plan and scope

Preserve all pre-existing RENDER-01A/B/B-Q/B-R/C work. First add deterministic fixed-region geometry and keep all OCR detections review-gated; then wire one render Job through current JobService/Attempt/artifact publication/recovery and render-stage CAS; finally verify migration, synthetic approved-plan MP4 output and real-Project OCR qualification. Do not change ASR, Local Translation, VieNeu, SyncPlan, audio ducking, or any Project data. A Project DRAFT plan is never approved or used to bypass the production render guard.

### Implemented slice

- `SubtitleRegionPlan` now carries detection mode (default `FIXED_REGION`), normalized anchor and Search ROI, calibration metadata and provenance. `calibrate_fixed_region` deterministically clusters repeated OCR rectangles, uses evidence support/confidence rather than largest-box selection, keeps Search ROI wider than the observed mask, and always returns REVIEW_REQUIRED. Existing temporal observation tracking labels its output `DYNAMIC_REGION`; OCR confidence still never sets VERIFIED.
- Schema v30 adds `render_runs` as additive immutable output history. Production service reuses `RenderInputValidator`, `RenderEngine`, `JobService`, `ArtifactPublicationService` and `StartupRecovery`; no second queue was introduced. Render worker performs deep preflight, FFmpeg encode/audio processing, H.264/AAC profile verification, actual video frame decode, immutable artifact publication, and render-stage activation CAS. Snapshot references SyncPlan/source/translation/TTS identities, generations, options and profile fingerprint. The worker does not call ASR, translation or VieNeu.
- Added `/render/readiness`, `/render/history`, `/render/jobs`, and project-scoped verified render-artifact video playback. Mutation is session/CSRF/idempotency protected. Hub 03 now reads live readiness and history, exposes horizontal flip/original-audio mute/filename, reports Job state and plays the verified output.
- Subtitle replacement cannot be queued: API returns `subtitle_plan_preparation_not_available` and UI says preparation/review is unavailable. No fake READY is shown. Current render output is kept in managed artifact storage; native destination-folder selection, final named export publication, Fixed/Dynamic OCR worker/cache, review/manual rectangle UI, preview, Activity phase detail and NVENC smoke/fallback are not implemented. Therefore the requested full production pipeline remains incomplete.

### Runtime / evidence

- Python executable: `backend\.venv\Scripts\python.exe`, Python 3.14.2.
- Migration: temp DB initialized at v29 then upgraded to v30; Project row unchanged; `integrity_check=ok`; `foreign_key_check=[]`. The existing realistic v28 migration fixture plus v28?v29 suite also passed under the new current schema.
- `tests.test_render_jobs`: 2 PASS. The approved synthetic Project integration performs real FFmpeg original-audio duck render, H.264/AAC validation, complete video frame decode, artifact integrity/publication and render-stage CAS. A DRAFT SyncPlan is rejected and replacement without a reviewed plan is rejected. No mock FFmpeg/worker was used for this PASS.
- `tests.test_render_core tests.test_render_subtitles tests.test_subtitle_analysis`: 23 PASS (the core suite includes real FFmpeg/FFprobe synthetic portrait/landscape/VFR, mute/flip/audio/subtitle output). `tests.test_subtitle_analysis tests.test_sync_persistence tests.test_render_jobs`: 14 PASS, including the new fixed geometry and v29?v30 cases. Frontend `npm run build` PASS. Backend app/tests `compileall` PASS. Initial npm invocation from `backend` failed only because package.json is in `frontend`; rerun from `frontend` passed.
- A real Project read-only inspection used SQLite URI `mode=ro` and `PRAGMA query_only=ON`. Project `tts-VieNeu` ID `df922a32-31ae-4d8a-85a5-ab0145fd5b60`, active source SHA-256 `4a3a23bec9b39240edafbc0fcbce535d1e91f1420bad75194347cac40dde6285`, 1080?1920, approximately 72 s; accepted transcript/translation and 33 source speech segments / 33 translation units exist. SyncPlan `f0e59bb3-966f-4f99-b1d0-e49dc54aaa88` remains DRAFT. No Project data was changed.
- **Superseded by the final qualification addendum below:** actual Project frame extraction and OCR completed read-only. No full-length production render or real Project A/V result is claimed.

### Status (partial; not owner acceptance)

| Handoff status | Evidence state |
|---|---|
| FIXED_REGION_READY | PARTIAL ? geometry contract/calibration unit-tested; OCR sampling/cache/tracker/manual confirmation path absent |
| DYNAMIC_REGION_READY | PARTIAL ? conservative PTS observation classification exists; production sampler/boundary refinement/review UI absent |
| SUBTITLE_REVIEW_READY | NOT READY ? no preparation/review endpoints/editor |
| SUBTITLE_RENDERING_READY | CORE ONLY ? ASS/libass path passes synthetic frames; full reviewed Project mapping unavailable |
| ORIGINAL_AUDIO_MUTE_READY | SYNTHETIC PASS ? unchanged render core regression |
| RENDER_JOB_READY | PARTIAL ? synthetic approved-Plan encode/job/artifact/CAS passed; native output path and full stale/cancel/retry matrix not verified |
| OUTPUT_PUBLICATION_READY | ARTIFACT ONLY ? verified managed artifact works; native user folder and collision-safe named export absent |
| RENDER_HUB_READY | PARTIAL ? production render settings/readiness/history/playback exist; folder picker and subtitle review/preview absent; browser screenshots not run |
| PREVIEW_READY | NOT RUN |
| RECOVERY_READY | NOT RUN for render-specific crash points; generic StartupRecovery is reused |
| REAL_MEDIA_QUALITY_PENDING_OWNER | **PENDING** — read-only OCR qualification completed; no reviewed subtitle plan or approved SyncPlan render exists, and Product Owner has not judged OCR/rendered A/V |

G5/G6/G7 remain open. No Product Owner acceptance is recorded. No commit/push.

### RENDER-01C-Q real Project qualification addendum (2026-12-13)

The Product Owner explicitly authorized read-only access to Project `tts-VieNeu` for frame extraction and subtitle qualification. The source artifact SHA-256 was verified before and after as `4a3a23bec9b39240edafbc0fcbce535d1e91f1420bad75194347cac40dde6285`; project DB access used SQLite read-only mode and `query_only`. The stored SyncPlan remains DRAFT. Existing accepted ASR and translation data were read only; ASR, Translation, VieNeu and SYNC inference were not rerun. All derived images, OCR data, plans and contact sheets are external to the repository and Project at `D:\AI\AutoDub-qualification\RENDER-01C-QD`.

The isolated OCR runtime was Windows CPython 3.11.9, PaddlePaddle 3.2.0 CPU, PaddleOCR/PaddleX 3.8.0 with locally installed PP-OCRv5 mobile models. The actual 1080×1920 source yielded 171 decoded PTS frames (2 fps plus accepted ASR boundaries). Full Dynamic-style OCR recognized 289 text observations, retained 13 detections without recognized text for review, and generated 95 candidate events; all 95 are `REVIEW_REQUIRED`. 52 candidates had weak or no accepted-transcript match. Visual contact sheets show non-subtitle labels (including scientific labels and a floating “粗盐” label) among candidates. This confirms the review gate is necessary; the Dynamic detector/classifier is not suitable for unattended replacement.

Fixed calibration over the first 10 seconds used 24 full-OCR frames and selected an anchor at normalized `(0.4986, 0.7896)` with a broad normalized Search ROI `[0.07861, 0.68573, 0.91861, 0.85958]`; the observed subtitle mask was about 698×94 px. Its plan has zero timed events and remains `REVIEW_REQUIRED`. The overlay `before-after-evidence\frame-0000000000us-before-after.jpg` was visually inspected; it is frame-level geometry evidence, not a rendered preview.

| Real-media OCR work | Frames / results | Wall time |
|---|---:|---:|
| Fixed calibration full OCR | 24 frames | 16.534 s |
| Fixed refined detector-only pass in Search ROI | 147 frames; 146 boxes; 8 sparse full-frame safety scans | 69.723 s (includes those safety scans) |
| OCR runtime initialization | — | 0.899 s |
| Detector initialization | — | 2.142 s |
| Fixed measured total | — | **89.298 s** (component sum; excludes frame extraction and visual inspection) |
| Full Dynamic-style OCR | 171 frames | 124.327 s including OCR initialization |
| Auxiliary full-frame detection-score pairing pass | 171 frames | 101.412 s; qualification-only and excluded from both totals above |

The refined runtime JSON initially added the 4.727 s sparse safety-scan duration twice. It has been corrected: those scans are already included in the 69.723 s fixed detector-only wall time. Fixed was about 29% faster than full Dynamic-style OCR for this one source, but neither result is a throughput guarantee. No Fixed/Dynamic preview MP4 was produced. Subtitle events remain review-gated and the SyncPlan is DRAFT, so proceeding would bypass reviewed-plan and approved-plan guards. `PREVIEW_READY`, reviewed subtitle replacement and rendered A/V validation remain NOT RUN/BLOCKED.

This task's production slice is incomplete: no production Fixed/Dynamic sampler/cache worker, subtitle editor/review API/UI, native output-directory picker/named export, shared-contract preview, detailed Activity phase UI, NVENC fallback matrix, or render-specific cancellation/recovery matrix has been delivered. Owner acceptance of OCR quality remains pending. G5/G6/G7 remain open; no commit/push.

### Final verification rerun

- Backend executable: `backend\.venv\Scripts\python.exe`, Python **3.14.2**.
- `python -m unittest discover -s tests -v`: **221 tests; 219 PASS, 0 FAIL, 2 SKIPPED** in 212.182 s. The skips are unchanged opt-in Bandit runtime tests requiring the separate qualification environment.
- Focused `tests.test_render_subtitles tests.test_subtitle_analysis tests.test_render_core tests.test_render_audio tests.test_render_jobs -v`: **38 PASS**, including real FFmpeg encode/decode and approved synthetic SyncPlan Job publication/CAS.
- Frontend `npm run build`: **PASS**. Backend/app/tests/tools Python 3.14.2 compileall: **PASS**. `git diff --check`: **PASS** (Git reports only working-copy LF→CRLF notices).
- The first discovery exposed a test setup ordering defect in the new session guard test: its helper bootstrapped a session before the anonymous request. The request now runs before bootstrap; the focused test and final full discovery both pass. No production security assertion was weakened.
- Browser/UI screenshot check at 1366×768 and 1920×1080: **BLOCKED**. CUA reported `Computer Use native pipe is unavailable` and `The browser access host is unavailable` on two attempts. Frontend compilation is not UI acceptance.
- Real-media render, Fixed/Dynamic preview MP4, reviewed subtitle plan, NVENC smoke/fallback, native output path/collision/cross-volume publication, and render-specific cancellation/restart/retry matrix: **NOT RUN / NOT READY**. The Project SyncPlan is DRAFT and was not approved.

## RENDER-01F — Production export and subtitle review workflow

### Change plan (Milestone 1 first)

Continue from the existing schema-v30 RenderJob/managed-artifact path without replacing it. Reuse `scripts/windows/picker.ps1`'s trusted STA Windows Forms dialog and the existing session/CSRF/Idempotency conventions. Add a directory-selection token bound to Project, session, purpose, expiry and directory identity; never accept a client-provided path. Extend the render Job snapshot with that token's immutable server-side export destination. Keep the verified managed artifact authoritative, then copy into a same-directory temporary file, verify size/SHA-256 and atomically rename without overwrite. Persist render/export outcomes independently so an export failure does not erase a verified artifact or misreport FFmpeg failure. Evaluate export retry from a verified artifact; it is not required for Milestone 1 and is not yet implemented. Prove this through project-scoped API → durable Job → real FFmpeg → artifact verification → destination publication on synthetic approved-Plan fixtures before starting subtitle review work.

Milestone 2 will persist versioned subtitle review revisions with source/transcript dependency checks and manual Fixed geometry as a no-OCR path, then connect only current explicitly reviewed plans to RenderEngine. Milestones 3–4 (Dynamic grouped review, shared-contract preview, NVENC fallback, Activity phase detail, render-specific recovery) remain separate slices. No OCR is loaded when replacement is off. No ASR/Translation/VieNeu/SYNC behavior or accepted audio profile changes.

### Milestone 1 implementation and runtime evidence (2026-12-13)

- Schema v31 is additive: `render_output_selections` keeps the selected directory server-side with session/project binding, five-minute issuance expiry, directory identity and single-use reservation; `render_export_records` tracks the named export independently of `render_runs` and Job state. v30→v31 migration preserves the existing Project and render history and passes integrity/foreign-key checks.
- The native Windows picker contract now accepts `render_output` in the existing STA PowerShell Forms helper. API integration uses a fake picker subprocess response at that boundary, then the real production API, StartupRecovery, JobService/Attempt, FFmpeg render, H.264/AAC validation, managed artifact publication, stage CAS and no-overwrite named export. Thus directory-token/API/export behavior and real encode are exercised; clicking the actual native dialog and using Hub 03 in a browser were NOT RUN.
- A same-key retry returns the original Job before destination collision checks. Reusing a claimed token with a different key is rejected. Export verifies directory identity, managed artifact status, byte count and SHA-256, writes a destination-local temporary file, flushes it, then atomically publishes without overwriting. The failure handler records export error independently and retains the verified managed artifact/READY render Job; failure injection is NOT RUN. Open actions recheck directory identity and file hash; missing/changed output is not reported as available.
- Retained synthetic production-API export: `D:\AI\AutoDub-qualification\RENDER-01F\api-export-smoke\cổng-tải-thử.mp4`; size **39,726 bytes**, SHA-256 `7e96f4dd1f03acea802651fed0e9198fad46ed1bfda706be6f956f37f5d48b24`. FFprobe 8.1.2 reports H.264 video **96×64**, AAC mono **48 kHz**, actual output duration **2.000 s**. Fixture source and approved plan duration: **2.000 s**. The API integration test took **15.112 s end-to-end**, including synthetic Project/TTS/SYNC setup, session, API, recovery, encode and export; worker-only FFmpeg elapsed time was not separately instrumented. This is synthetic qualification media, not a user Project output.
- Backend executable: `backend\.venv\Scripts\python.exe`, Python **3.14.2**, FastAPI 0.165.0, httpx 0.28.1. Full `python -m unittest discover -s tests -v`: **223 run, 221 PASS, 0 FAIL, 2 SKIPPED** in 231.650 s. The two skips are unchanged opt-in historical Bandit runtime checks. The full run includes real FFmpeg render tests, production API export, migrations v29→v30 and v30→v31, and all prior backend regressions. One preceding focused run exposed an outdated v29→v30 assertion that had called the default latest migration (thereby reaching v31) before asserting v30; it was corrected to rerun target v30 explicitly. Both isolated migration tests then passed, and the complete discovery passed.
- Focused `tests.test_render_core tests.test_render_audio tests.test_render_subtitles tests.test_render_jobs tests.test_sync_persistence -v`: **34 PASS** in 75.232 s, including real FFmpeg, API export, and v30→v31 preservation.
- Frontend `npm run build`: **PASS**. Backend app/tests/tools Python 3.14.2 `compileall`: **PASS**. `git diff --check`: **PASS** (only Git's existing LF→CRLF working-copy notices).
- The integration invokes the real worker and FFmpeg; only native picker UI is stubbed. Direct Windows folder dialog, browser interaction/screenshots, export-copy failure injection, export retry, and render-specific crash/restart recovery are NOT RUN. The retained artifact was output on the synthetic approved fixture only. Project `tts-VieNeu` remains untouched; its SyncPlan remains DRAFT.

### RENDER-01F status at the original Milestone 1 handoff

| Status | Evidence |
|---|---|
| `FULL_RENDER_WITHOUT_SUBTITLE_READY` | **API/worker slice PASS on synthetic approved fixture**: actual FFmpeg H.264/AAC output and verified managed artifact. UI manual/browser acceptance remains BLOCKED. |
| `OUTPUT_EXPORT_READY` | **Synthetic production API PASS**: selected server-side folder token, atomic named output, SHA/size and same-key replay. Native picker visual interaction and export failure/recovery matrix NOT RUN. |
| `RENDER_HUB_READY` | **PARTIAL**: UI controls/history/open actions are wired and frontend compiles; browser screenshots and interaction BLOCKED by unavailable host. |
| `MANUAL_SUBTITLE_REVIEW_READY` | **NOT READY**: no persistent review revision/editor yet. |
| `FIXED_REGION_READY` | **PARTIAL / NOT production-ready**: deterministic calibration/geometry contract exists; user manual rectangle and renderable timing review are not persisted or exposed. |
| `DYNAMIC_REGION_READY` | **NOT READY**: qualification candidates remain review-gated; production preparation and grouped review absent. |
| `SUBTITLE_RENDERING_READY` / `FULL_RENDER_WITH_REVIEWED_SUBTITLE_READY` | **NOT READY**: production render rejects replacement until a reviewed current plan exists. |
| `PREVIEW_READY` / `NVENC_READY` | **NOT RUN / NOT READY**. |
| `RECOVERY_READY` | **NOT RUN** for export copy/retry and render-specific recovery/cancel scenarios; generic StartupRecovery ran in the synthetic API test only. |

## RENDER-01F — Milestones 2–5 continuation (2026-12-13)

Milestone 1 was not reimplemented. Its accepted continuation authorization is not UI/rendered A/V acceptance. The existing working tree was preserved and extended through schema v32.

### Implementation

- **Milestone 2 — Fixed subtitle production:** added cancellable preparation Jobs running offline PaddleOCR in the separate local OCR environment; Fixed calibration samples the initial source interval and returns an anchor/Search ROI for review. Manual rectangle editing, interval editing and immutable Fixed review revisions work without OCR runtime readiness. Manual regions are allowed when adaptive confidence is insufficient. Review revisions bind the source hash, transcript fingerprint and approved SyncPlan fingerprint/generation; save/approve use CAS. Caption line fitting wraps to two lines and rejects overflow without truncation. Subtitle masks are independently timed and map through the approved TimeMap. Only a current approved review revision can be captured by a production render Job.
- **Milestone 3 — Dynamic subtitle production:** added PTS sampling, lightweight multiband image-change refinement, OCR observation cache, event grouping/classification and persistent group-level ACCEPT/REJECT/geometry edit decisions. The UI can seek to an event. Rejected candidates remain in review history and never produce mask intervals. No previous 95 qualification candidates were auto-approved, and no new OCR model was researched.
- **Milestone 4 — Preview and reliability:** added a ≤10-second Preview Job using the same RenderEngine, TimeMap prefix, audio processing, flip and subtitle plan as full render; it does not activate the render stage or add a full render run. Added encoder smoke selection, controlled libx264 fallback, export retry from verified managed artifacts without re-encoding, and StartupRecovery reconciliation for `PENDING` exports. Output folder selection remains single-use, session/project/directory-bound and expires after 30 minutes, covering OCR preparation/review/preview. Existing Job phases and cancellation are used.
- **Milestone 5 — integrated synthetic verification:** real FFmpeg/API/worker tests cover no-replacement and named export, Fixed subtitles, Dynamic accepted/rejected groups, Preview, original audio ducking, original-audio mute, horizontal flip, AAC output, export retry and restart reconciliation. Existing real FFmpeg process-tree cancellation test confirms child termination and partial-output cleanup. Synthetic approved plans only; no Project `tts-VieNeu` data was rendered or modified.

### Runtime evidence

- Backend executable: `D:\AutoDub_Local\AutoDub_Local_vNext_ProjectRoot\AutoDub-Local\backend\.venv\Scripts\python.exe`, Python **3.14.2**, FastAPI **0.165.0**, httpx **0.28.1**. Final full backend discovery: **228 tests run, 226 PASS, 0 FAIL, 2 SKIPPED** in **325.864 s**. The two unchanged skips are historical opt-in Bandit runtime tests. The first full attempt exposed a v28 compatibility issue in the new recovery query; recovery now checks for schema availability, and the final full run passes. The v30→v31 test explicitly targets version 31; v31→v32 migration preservation passes.
- Frontend `npm run build`: **PASS**. Backend app/tests/tools compilation with the Python 3.14.2 executable: **PASS**. `git diff --check`: **PASS** (Git reports existing LF→CRLF working-copy notices only).
- Real isolated PaddleOCR preparation for Fixed and Dynamic modes ran in the separate local Python 3.11.9 environment on synthetic approved fixtures and produced valid cached observation artifacts. The full suite's test duration included the real worker and FFmpeg cases; this does not measure recognition quality on the Project user's video.
- Retained reviewed production MP4s (synthetic approved Plan):
  - `D:\AI\AutoDub-qualification\RENDER-01F\m2-m3-fixtures-20261213\fixed-reviewed.mp4` — 40,963 bytes; SHA-256 `5f9b69b6ea0bef58b70e081e483c485a7ebf0874d845c293b475fa39072779fd`.
  - `D:\AI\AutoDub-qualification\RENDER-01F\m2-m3-fixtures-20261213\dynamic-reviewed.mp4` — 40,273 bytes; SHA-256 `616f8abeb20906df86861e192bc69c5ac16d81361d1a3298648195870a5df243`.
  - FFprobe 8.1.2 reports both as H.264 96×64 + AAC mono 48 kHz, actual duration **2.000 s**. The API native-export integration additionally exercises real Job→FFmpeg→verified managed artifact→atomic Unicode-named MP4 publication; its folder-picker subprocess response is stubbed.
- Encoder probe result: **libx264 selected**. Actual NVENC smoke failed because this FFmpeg requires NVENC API **13.1** while the installed driver exposes **12.2** (the FFmpeg message says minimum NVIDIA driver 610.00; installed driver was 552.44). Production render then successfully uses the controlled CPU fallback. NVENC hardware encode is **BLOCKED**, not PASS.
- Export failure/restart evidence: injected copy failure retains the verified managed artifact and retry publishes it to a new destination without another render run; startup recovery recognizes a complete destination by directory identity + SHA-256/size, while incomplete `PENDING` records become retryable `FAILED`. This is tested on synthetic temp output. Native picker dialog interaction is **NOT RUN**.

### Milestone status / remaining acceptance

| Milestone | Status | Evidence / remaining |
|---|---|---|
| 2 — Fixed | **PASS (implementation + synthetic integration)** | Manual Fixed mode avoids OCR; real FFmpeg MP4 with Vietnamese captions and verified H.264/AAC. Browser/editor visual review and real-media subtitle quality **NOT RUN**. |
| 3 — Dynamic | **PASS (implementation + synthetic integration)** | Real FFmpeg MP4 from an explicitly reviewed Dynamic plan; accepted event is masked, rejected event is retained but omitted. Project-video quality and review UX **NOT RUN**. |
| 4 — Preview/reliability | **PARTIAL** | Preview, CPU fallback, export retry and pending-export restart reconciliation **PASS**. NVENC hardware **BLOCKED**; native picker dialog and active render/OCR cancel + crash/restart/retry matrix **NOT RUN**. Generic FFmpeg process cancellation **PASS**. |
| 5 — Integrated verification | **PARTIAL** | Full backend **228/226/0/2**, build/compile/diff **PASS**. Browser screenshots 1366×768 and 1920×1080 **BLOCKED** by unavailable browser host; native picker **NOT RUN**; user Project rendered A/V/listening **NOT RUN**. |

### Product Owner handoff

Exact Windows startup command from repo root:

```powershell
.\scripts\windows\dev.ps1
```

In Hub 02, approve the current SyncPlan. In Hub 03, choose no replacement, Fixed or Dynamic subtitle mode; run preparation if using OCR; review/edit and approve the subtitle revision; enter the MP4 name and choose the output folder; create and play the ≤10-second preview; export; then open the verified video/folder. A subtitle replacement render requires a current explicitly approved review revision. Use a synthetic approved fixture for reviewer acceptance until the Product Owner approves a current real Project SyncPlan. Project `tts-VieNeu` remains read-only here and its SyncPlan remains DRAFT.

No screenshot was produced because browser control remains unavailable. No rendered A/V validation PASS, Product Owner acceptance or G5/G6/G7 closure is claimed. No ASR, Translation, VieNeu, SYNC or model inference was rerun against the Project. No commit/push was performed.

## MVP-QA-01 — Render bug fixes and Hub 03/04 UX (2026-12-13)

### Project failure investigation and reproducibility

The source Project database was inspected using read-only SQLite (`mode=ro`, `query_only=ON`); the target Project media, approved plan and existing subtitle revision were copied into `D:\AI\AutoDub-qualification\MVP-QA-01\repro-2026-12-13`. All reproductions below ran against that isolated copy. No Project database or existing artifact was changed, and no ASR, Translation or VieNeu inference ran. The active SyncPlan found during this read-only investigation is **APPROVED**; the older DRAFT status recorded in earlier RENDER reports describes the state at those earlier handoffs.

The two errors came from distinct Jobs:

| Job | Type/options | Failure | Measured cause |
|---|---|---|---|
| `a6c823ad-df39-4a15-bcaf-d83800c5f873` | Full `video_render`; original audio muted; subtitle replacement enabled | `render_encoded_audio_true_peak_exceeded`, phase `encode_video_audio` | Assembled narration measured **−19.8 LUFS / 0.0 dBFS PCM sample peak**. AAC decode measured **−19.8 LUFS / −0.5 dBFS true peak**, exceeding the retained −1 dBTP threshold. This path did not enter the original-audio ducking mixer. |
| `b088b130-1136-47dd-b688-9e508c3e56de` | `render_preview`; original audio retained; subtitle replacement disabled; 10,000,000 µs | `render_frame_count_mismatch`, phase `preview_encode` | Preview output was trimmed to 10 seconds, but the verifier paired it with the entire 72-second source. In addition, source frames beyond a prefix's TimeMap domain fell through the piecewise `setpts` expression with unchanged timestamps. |

### Fixes and real FFmpeg evidence

- `backend/app/render_core.py`: applied `loudnorm=I=-16:TP=-2.5:LRA=11` and `alimiter` with auto makeup disabled to the complete output mix, then restored the plan sample rate and trimmed to the exact approved sample count. AAC output validation remains unchanged at **≤−1 dBTP**. No ducking gain profile values changed. The preview verifier now selects only source frames inside the plan's source domain, limits preview video at the exclusive `end_pts`, and compares the frames mapped inside the canonical TimeMap prefix. No CFR conversion or expected-count substitution was added.
- `backend/tests/test_render_core.py`: added real FFmpeg tests for near-full-scale narration AAC true peak and a source longer than the preview interval. `python -m unittest tests.test_render_core -v`: **14 PASS**, including real portrait/landscape/VFR, subtitle, cancellation, stereo ducking and the new regressions.
- Isolated production-engine replay, using existing WAV/SyncPlan/subtitle data only: **Preview** 1080×1920, 72-second source, **300/300 frames**, 10.000 s planned and actual, **−16.1 LUFS / −2.5 dBTP**, **11.43 s** wall time, SHA-256 `db5e2face32698713fb19d5fe7de89e98d4d19fefd7101b117e686c2a4ad00ee`; **Full muted-original/subtitle render** **2160/2160 frames**, 72.000 s planned and actual, **−17.1 LUFS / −2.4 dBTP**, **33.16 s**, SHA-256 `40b465c113112adaeb400baa674d6076987f3d44ee7e67fcbe2a675fc6a3bde4`. Outputs are retained under `D:\AI\AutoDub-qualification\MVP-QA-01\repro-2026-12-13\verified-after-fix-2\`. These are technical qualification MP4s from the isolated copy, not named user exports or Product Owner listening acceptance.

### Job lifecycle, directory selection and UI changes

- `backend/app/jobs.py` adds an optional atomic active-kind guard executed inside JobService's serialized SQLite write transaction, after same-key replay lookup. RenderJobService applies it to the Project's `video_render` + `render_preview` group. A failed competing Render request releases its directory reservation. `backend/tests/test_jobs.py` and `test_render_jobs.py` cover concurrent Render-vs-Preview submission, same-key replay, terminal unlock and folder-renewal session/path identity.
- `backend/app/render_jobs.py` and `backend/app/main.py` add safe renewal of an unclaimed selection after checking session, Project and directory identity. `frontend/src/ui/RenderPanel.tsx` keeps the opaque selection in tab-scoped `sessionStorage`, renews near expiry, restores active Jobs on remount, acquires an immediate submit lock and reconciles with persisted Project Jobs before another request. Stable idempotency keys are retained after an uncertain network response. The existing 30-minute expiration and single-use claim remain.
- Hub 03 now uses the Vietnamese labels **Phụ đề vị trí cố định** and **Phụ đề thay đổi vị trí**. Fixed review uses one **Xác nhận vùng che** action that saves and approves that same revision; a matching saved draft is reused after an approval error. Dynamic review requires explicit accept or reject per event and the single confirmation action saves then approves. Errors and success appear in Hub 03. The editor keeps portrait aspect ratio and reports source loading/unavailable state separately.
- Hub 04 now has one table grouped by stage, actual Attempt start/end timestamps, elapsed execution time, expansion for retry attempts and click-to-open error codes. The total runtime merges overlapping Attempt intervals, counting retries and failed execution without counting concurrent time twice. Missing execution timestamps remain blank.

### Verification status

| Check | Status | Evidence / limitation |
|---|---|---|
| Focused render-core FFmpeg tests | **PASS** | 14 tests. |
| Active Render/Preview concurrency, same-key replay, interval union and directory renewal | **PASS** | 4 focused tests after the terminal-state test correction; all pass. |
| Actual 72-second Preview and Full Render | **PASS** | Isolated copies and metrics above. |
| Frontend production build | **PASS** | `npm run build` completed after the Hub updates. |
| Full backend unittest discovery | **PASS** | Backend `.venv` Python **3.14.2**: **234 run, 232 PASS, 0 FAIL, 2 historical Bandit checks SKIPPED**, 291.663 s. Baseline 228 tests preserved; six new regression tests added. |
| Frontend production build | **PASS** | Final Hub updates compiled with `npm run build`. |
| Python compilation | **PASS** | `backend\.venv\Scripts\python.exe -m compileall -q app tests`. |
| `git diff --check` | **PASS** | Rerun after removing the extra final blank line in CHANGELOG. Existing LF→CRLF notices are working-copy normalization warnings. |
| Browser/desktop visual interaction and 1366×768/1920×1080 screenshots | **BLOCKED** | Native pipe and browser access host are unavailable; frontend build is not UI acceptance. |
| Native Windows folder picker click | **NOT RUN** | No desktop UI host. Safe token renewal is covered by backend tests only. |
| Product Owner output listening, output acceptance and G5/G6/G7 | **NOT RUN / OPEN** | The user has not given this task's output acceptance; no gate was closed. |

## MVP-QA-02 — Workspace state, picker reliability and subtitle geometry (2026-12-13)

### Change plan and scope

Kept the existing schema v32 and the accepted ASR, Local Translation, VieNeu, Sync and adaptive audio-ducking contracts. This slice changes workspace state restoration, native picker lifecycle and reviewed subtitle geometry only. No user Project database, video, translation, accepted revision, TTS audio or existing render artifact was changed. No model inference, SYNC algorithm, RENDER feature, schema migration, Product Owner acceptance or gate closure was performed.

### Implemented changes

- **Workspace continuity:** Hub 02/03/04 remain mounted when hidden; inactive panels stop polling and pause media. Hub switches inside a Project bypass the destructive leave-workspace guard; changing Project/leaving still invokes it. Tab-scoped project snapshots preserve Hub scroll, player position, and local editor/review/export controls. Backend Projects, revisions, Jobs, artifacts and history remain authoritative; no draft is promoted or approved by restoration. Project job polling is centralized in App and passed into Hub 03; render/preparation/preview status does not start a duplicate job polling loop.
- **Picker lifecycle:** a shared backend launcher serializes picker calls, starts an STA PowerShell child, times it out and reaps it. The PowerShell helper creates a visible owned foreground window for folder/file dialogs, checks foreground activation and returns a specific failure when Windows refuses it. UI locks repeated clicks and preserves the previously selected valid folder on cancellation. Only the opaque session/project-bound selection id, directory label and expiry are stored in session storage; the raw output path is never stored there.
- **Subtitle geometry:** an orientation-aware normalized container is compiled once for the rendered mask and caption. Geometry follows the approved polygon, safe bounds and caption line policy; horizontal flip mirrors the caption/container together. Fixed and Dynamic review UI keeps center X, permits vertical placement and symmetric width resize, and has a center reset. The font-metric wrapper rejects text that cannot fit rather than truncating it. No independent bottom caption area is synthesized when no reviewed mask exists.

### Verification

| Check | Status | Evidence / limitation |
|---|---|---|
| Focused picker/subtitle/render tests | **PASS** | `tests.test_windows_picker`, `tests.test_render_subtitles`, `tests.test_render_core`: **24 tests across two runs**, including real decoded FFmpeg mask/caption pixels for portrait, landscape, square, 4:3 and flipped geometry; no user media. |
| Focused production Render Job/picker tests | **PASS** | **12 tests** in 119.775 s; synthetic directory picker contract, reviewed Fixed/Dynamic MP4s, OCR job and named export run; no native dialog was accepted. |
| Frontend production build | **PASS** | `npm run build` after the Hub mount and RenderPanel single-poll changes. |
| Backend Python compilation | **PASS** | `backend\\.venv\\Scripts\\python.exe -m compileall -q app tests`, Python environment retained from the project. |
| Picker script syntax | **PASS** | Windows PowerShell AST parse of `scripts/windows/picker.ps1`; this does not exercise a GUI. |
| `git diff --check` | **PASS** | No whitespace errors; existing line-ending normalization notices only. |
| Full backend unittest discovery | **PASS** | Backend Python **3.14.2**, exact executable `D:\\AutoDub_Local\\AutoDub_Local_vNext_ProjectRoot\\AutoDub-Local\\backend\\.venv\\Scripts\\python.exe`: **240 tests run in 293.551 s; 238 PASS, 0 FAIL, 2 historical Bandit SKIPPED**. Both skips remain skips. |
| Native folder/file dialog foreground behavior | **BLOCKED / NOT RUN** | Computer-use native pipe is unavailable on this host; launcher test mocks process creation and is not native UI evidence. |
| Workspace navigation/reload and screenshots at 1366×768 / 1920×1080 | **BLOCKED / NOT RUN** | No browser/native desktop host. Build and tests are not screenshot or visual acceptance. |
| Frontend live interaction smoke (`npm run test:smoke`) | **NOT RUN** | It requires an active Vite/backend session and bootstrap secret; no live UI host was available. No real Project/session was bootstrapped for this check. |
| User output playback, Product Owner acceptance, G5/G6/G7 | **NOT RUN / OPEN** | No new output was produced/listened to for this task; gates remain open. |

**Technical review status:** implementation and automated checks are prepared for review. Native picker foreground behavior and visual interaction remain open evidence; do not treat this report as UI or Product Owner acceptance.

