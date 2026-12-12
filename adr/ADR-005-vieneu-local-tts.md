# ADR-005 — VieNeu Local TTS and Edge-TTS retirement

**Product decision and real-video Product Owner Acceptance recorded 2026-12-12; Technical Review pending.** This supersedes the TTS provider decision in ADR-001. The local storage and loopback API decisions still apply. The acceptance confirms Hải Đăng at 1.20× with Batch Size 16; slightly unnatural English pronunciation is accepted and is not an MVP blocker. Previously recorded NOT RUN/BLOCKED verification results remain unchanged.

## Decision

New TTS work uses the separately installed VieNeu-TTS v3 Turbo SDK in an AutoDub-owned CUDA subprocess. The Product Owner approved the Hải Đăng and Minh Đức presets and a default effective speed of 1.20× after listening in VieNeu Studio. AutoDub defaults to Hải Đăng with Batch Size 16 and exposes the installed preset catalog. Its integration benchmarks are recorded separately in CHANGELOG.

| Runtime component | Verified installation |
|---|---|
| SDK and checkout | VieNeu 3.8.7, source commit `e5013a1cadc2c754e292edc89bc7da0abfb42c96` |
| Interpreter and accelerator | Python 3.12.16, torch and torchaudio 2.8.0+cu128, RTX 3060 Laptop GPU |
| Turbo model | `pnnbao-ump/VieNeu-TTS-v3-Turbo`, snapshot `b5daee790bf7f94da74232259b4d8388dd2b80a7`; root config, denoiser and speaker encoder ONNX, plus `update` config, weights and tokenizer files |
| Audio tokenizer | `OpenMOSS-Team/MOSS-Audio-Tokenizer-Nano`, snapshot `6aa02b01e445cc585582cf0ba480bc3ea6c8dd68`; configuration, model weights/index and model/configuration Python |
| Presets | 25 from the installed SDK catalog, including canonical IDs `Hải Đăng` and `Minh Đức` |
| Media tools | FFmpeg and FFprobe, verified with FFmpeg 8.1.2 |

## Execution and compatibility

- Configure `AUTODUB_VIENEU_PYTHON` and `AUTODUB_VIENEU_CACHE` per machine. The worker uses explicit cached snapshots, enables offline mode, blocks Python network access and loads only the pinned local MOSS model class. A readiness probe validates SDK, files, presets and CUDA. The first inference needed by a Job loads the model. Local Translation and VieNeu share an exclusive GPU lifecycle lock.
- The backend uses validated JSON over stdin/stdout and an isolated scratch directory. On Windows the Python worker joins a kill-on-close Job Object before importing the SDK. Each Canonical Unit has its own stable mapping, raw identity and effective audio artifact. SDK batch outputs must match request identity and order. Only CUDA OOM can trigger automatic batch-size reduction.
- Raw audio is mono 48 kHz PCM WAV at natural speed. Effective artifacts use `atempo` on raw audio, with a direct sample path at 1.00×. FFprobe, FFmpeg decode, sample counts, non-silence checks and content hashes gate publication. Effective identity binds raw synthesis, speed and the FFmpeg processor version. The fully verified manifest exposes effective sample count and duration for future SYNC.
- Migration v27 adds project settings, WAV lineage and an indexed cache. Startup retires unfinished Edge-TTS Jobs. Their Job, Attempt, Run, Unit, MP3 and diagnostic history remain readable and the old provider cannot be created, claimed or retried. Historical MP3 uses its original verifier and MIME type. Translation changes invalidate TTS activation through revision checks and stage CAS.
- Cancel closes the owned process and keeps already published Units. Restart preserves verified artifacts and recorded cancellation. A retry or replacement Job reuses valid audio by fingerprint and synthesizes missing speech.

SDK background: [VieNeu SDK documentation](https://docs.vieneu.io/docs/sdk/overview/).
