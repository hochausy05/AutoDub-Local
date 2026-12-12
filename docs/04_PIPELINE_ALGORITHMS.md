# 04 — Pipeline Algorithms, Validation & Incremental Processing

> **Phase rule:** `14_SCOPE_BASELINE.md` defines mandatory MVP vs V1/V2 scope; advanced designs in this document do not imply MVP implementation.

**Runtime:** Local Translation implements the Canonical Unit mapping and durable cursor. The older Gemini design below documents historical Runs.

**Rule:** Time represented as integer microseconds (`*_us`) for timeline operations; audio sample/frame counts where possible. Floats only at API boundaries and diagnostic displays. Algorithms below are design targets; none are runtime-verified in the new app.

## 1. Source intake and media probing

```text
Choose source -> explicit Copy or Link -> file type/size/safety check
-> FFprobe streams/duration/frame rate/aspect/rotation/audio
-> SHA-256 fingerprint + Project source asset -> READY
```

For copied source: stream in chunks to local temp, fsync where needed, checksum and atomic publish. For linked source: never modify source; relink if missing; hash on demand with progress for large files. Show whether frame rate is VFR; do not round source fps to two decimals blindly. Estimate required disk space before extraction/render.

## 2. ASR — speech to stable Segments

**Inputs:** verified source, source language, ASR model, beam, VAD config, prompt/vocabulary, device profile.  
**Algorithm:**

1. FFmpeg extracts mono 16 kHz PCM/resamples accurately (`-vn -ac 1 -ar 16000`), or stream decode with bounded memory.
2. Probe GPU; choose Faster-Whisper/CTranslate2 device and compute type. Warm model inside Worker; on genuine CUDA error, log classification and retry once on CPU if allowed.
3. Run VAD if selected, use timestamps relative to original audio; map segment times to original media PTS, not simply contiguous VAD chunks.
4. Transcribe with bounded worker; iterate generator fully; validate ordered segments and finite timestamps. Store model/device/latency.
5. Detect likely hallucination (long repeated patterns, low/no speech, compression anomalies) as `REVIEW_REQUIRED`; **do not erase text silently**.
6. Save immutable ASR Run; user may edit transcript using draft layer; accepted run ID remains unchanged.

**Important:** Legacy `_GLOBAL_WHISPER_MODEL` is a useful cache concept but must be adapted to a supervised process, not a module-global variable inside UI. Device/beam/batch must be benchmarked against VRAM.

## 3. Segment normalization and translation grouping

Goal: maintain accurate source mapping while translating natural thoughts, not every tiny ASR fragment in isolation.

- Sort by `start_us`, `position`, stable ID; reject invalid time spans.
- Build candidate groups based on sentence boundaries, punctuation, gap <= configured threshold, topic continuity and max group duration/characters; grouping is explicitly configurable.
- The user can merge/split within limits, and each group stores `source_segment_ids` and temporal envelope.
- **Coverage invariant:** every included source segment maps to exactly one output group or is explicitly marked SKIPPED with reason; no lost IDs.
- Do not hard-code `3 segments max` unless benchmark and product requirements justify it; preserve a guard against unbounded groups.

Pseudocode:

```python
for source in verified_segments:
    assert source.end_us > source.start_us
    if can_append(group, source, gap_limit_us, duration_limit_us, text_limit):
        group.append(source)
    else:
        flush(group); group = [source]
flush(group)
assert covered_source_ids(groups) == expected_ids
```

Grouping is translation input management, not a guarantee of natural semantics. User review stays available.

## 4. Historical provider implementation (TRANS-02A)

**Historical provider policy:** TRANS-02A used Gemini `gemini-3.1-flash-lite` only. Gemini execution identity, Unit validation, checkpointing and immutable provenance remain in force. Historical Cloudflare Runs remain readable; their unfinished Jobs are retired.

Single-Pass translates each owned Unit once per successful chunk into concise Vietnamese with native structured output, strict mapping and duration-aware compact IDs.

**Run contract:** `pass_strategy` is immutable (`SINGLE_PASS` or legacy `TWO_PASS`); `normalization_policy_version` is recorded. A Single-Pass Unit stores only `final_text` and final notes; `pass1_text`/`pass2_text` remain NULL. Existing Two-Pass Runs keep their stored fields and remain readable. Never duplicate a Single-Pass value into legacy pass columns.

**Normalization:** after strict response mapping and before immutable result save, remove repeated terminal sentence punctuation while retaining balanced closing quotes/brackets. Preserve decimal/grouping separators, percentages, units and operators. Reject empty output or invalid Unicode. The versioned policy never changes the source mapping or timestamps.

**Long input:** deterministic token-estimate chunking remains Bulk-First with ordered source context and up to three neighboring Units; completed preceding translations may provide continuity context. Chunk ownership stays disjoint. Validate exact ID coverage, order-independent reconciliation, no extra/missing/duplicate IDs, non-empty output and Unicode. A failed chunk cannot publish READY; resume skips verified final outputs. Retry stays bounded and 429 never triggers quota circumvention.

**Legacy compatibility:** `TWO_PASS` Runs are read-only historical results for this slice. Their stored Pass 1/Pass 2 fields and artifacts remain valid; no rerun is required. New production Jobs use Single-Pass.

**UI:** Transcript and translation workspaces retain original and approved tabs, Gemini consent and bulk editing. Historical Runs show their recorded provider.

## 5. VieNeu Local TTS — per-Unit synthesis

1. Snapshot the active accepted revision and its generation. Retain ordered Canonical Unit IDs, segment IDs, text hashes, stable logical keys and timing.
2. Run one owned CUDA subprocess per Job when raw audio is missing. Call SDK `infer_batch()` with unchanged Vietnamese text. It splits and rejoins long text per Unit. Validate both internal chunk coverage and returned waveform count/identity before publication. Reduce batch size only for CUDA OOM.
3. Publish verified mono 48 kHz PCM WAV. Raw synthesis identity covers exact text, logical Unit, canonical preset, model/tokenizer revisions and generation policy. Effective audio adds tempo and processor version. FFmpeg `atempo` always reads the raw WAV and 1.00× uses its samples directly.
4. Record decoded sample counts and durations. Stream published Units during the Job. A revision/generation check and stage CAS bind the manifest to the current input. Failed, cancelled or stale Units never masquerade as current speech.
5. Retry only missing or failed work. Historical 24 kHz mono MP3 retains its original verifier and playback contract.

## 6. Incremental invalidation

For any changed Unit:

```text
new Unit revision -> compute input fingerprint
same fingerprint + existing verified artifact? reuse
otherwise queue only affected Unit -> produce new artifact
then rebuild sync plan (cheap) -> invalidate render output only
```

Changes in voice/rate globally affect all Units by design; per-Unit overrides only affect selected Units. No delete-before-replace; old artifacts remain referenced until a new Run is explicitly accepted.

## 7. AV synchronization constraints

### SYNC-01 — Adaptive Balanced plan (ADR-006)

Use canonical Translation/TTS Units and verified WAV sample counts. Available gap comes only from the next source Unit start or verified source presentation end, capped at 500,000 µs; it is not silence detection. The default solver order is keep → consume gap → audio-only tempo for overflow up to 20% when a normal candidate fits → deterministic bounded audio/video balance → opt-in extended bounds → explicit conflict. Audio rates are absolute 0.05× steps and never below the current TTS base rate; normal max is 1.45×, video minimum 0.85×, beta 0.50; extended bounds are 1.50×/0.75×. Never truncate, overlap narration or speed video.

For balanced ranking, let `B=W+G`, `E=max(0,A-B)`, `H_target=B+beta*E`. Candidate duration is a conservative integer-microsecond estimate from raw WAV; rank feasible candidates by `abs((L+G)-H_target)`, then audio-rate change from base, video extension, audio rate and local duration. Materialization must then use actual decoded sample count and revalidate; this is a bounded deterministic search, not a global optimum claim. TimeMap stores exact integer source/output endpoints; rate is the rational `source_duration/output_duration`. Forward/inverse mappings are piecewise linear. Frame PTS realization remains a RENDER-01 verification responsibility.

Define each Unit `i`: source window `[s_i,e_i)`, measured selected WAV samples, absolute audio rate `r_i`, bounded manual output offset `Δ_i`, and local output video duration `L_i`. `W_i=e_i-s_i`, `G_i` is bounded source gap, `D_i` is actual WAV duration. Required invariants: `D_i <= L_i+G_i`, `L_i >= W_i`, `0 < W_i/L_i <= 1`, no speech overlap, and no output-boundary overflow. Text edits remain in Translation and require explicit review; SYNC never rewrites text. Manual overlap is not accepted.

subject to `r_min <= r_i <= r_max`, monotonic source event order and no narration overlap. SYNC-01 materializes/reuses verified adjusted audio and produces the immutable plan/TimeMap; it does not render video. Plan generation and approval are implemented in source, with runtime verification still open; see the SYNC-01 report. V2 keeps multitrack editing and advanced retime controls.

Caveat: if source has overlapping speakers, monophonic voiceover policy cannot always satisfy all spans. Flag rather than forge impossible timing.

## 8. Audio compositing and mixing

- Decode each TTS artifact to common sample rate/format only for the final mix; position at rounded sample index from plan `round(t_us * sample_rate / 1e6)`.
- Apply equal-power or selected gain crossfade on overlapping clips; detect peaks/clipping and loudness, use limiting if enabled.
- Original audio mix options: mute original dialogue, mix original audio at configurable gain, duck original around synthesized speech using sidechain if selected.
- MVP uses mute/gain/ducking; preserve ambience where possible but note that voice and music are mixed together. V1 may add **optional** model-based Vocal Separation after real listening/hardware evaluation; do not claim perfect separation.
- Render intermediate `voice_mix.wav` with origin metadata and sample count; compare predicted vs measured duration.

## 9. Subtitle generation

- Render separate `.ass` with `PlayRes`, font/size/outline/background/position and exactly chosen timeline. Escape ASS syntax and Unicode correctly.
- UI offers subtitle toggle, placement, color, font, margins and optional OCR suggestion to avoid overlaying existing subtitle areas.
- OCR outputs are suggestions, with bounding boxes and preview; never automatically obscure important visual content.

## 10. Render and validate

1. Build immutable `RenderPlan` containing source hash, Sync Plan fingerprint, subtitle style, audio gains, video filter list, output codec/quality and paths.
2. Probe capabilities. Use no forced GPU path. Determine a compatible filter chain; if CPU subtitle filter is required, account for frame transfer.
3. Use FFmpeg arguments built as an argv list; long filter graph stored in `-filter_complex_script` file (legacy WinError 206 insight).
4. Render short range preview first on demand; full render in scratch, parse `-progress pipe:1` for real progress.
5. On encoder failure, controlled fallback only if user allows; report actual codec and hardware path used; do not hide quality change.
6. FFprobe output; validate video/audio stream, duration/rate/rotation, expected subtitle/audio, nonzero payload and checksum. Publish to chosen output folder atomically (cross-volume copy+verify if necessary).
7. Render failure leaves previous verified MP4 intact and an actionable log.

## 11. Inference/performance telemetry

Every stage writes elapsed times and resources: decode, model warm-up, inference, network wait, synth, disk, mix, encode, verify. No actual video transcript text or secrets in logs by default. Benchmark results separate cold/warm starts and Auto/Balanced/Fast profiles.
