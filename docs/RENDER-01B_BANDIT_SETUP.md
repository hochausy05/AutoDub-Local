# RENDER-01B — Bandit v2 Qualification Setup

**Status:** standalone CUDA runtime qualified; the Product Owner subsequently rejected Bandit v2 separation quality on the real `tts-VieNeu` Project. This setup is retained as historical qualification evidence and does not activate Bandit in production.

## Source, checkpoint and licenses

- Official source: [kwatcharasupat/bandit-v2](https://github.com/kwatcharasupat/bandit-v2), exact commit `d5563d9031e95fdaa3e5a73d5020b9a0df61adb6`.
- Code license: Apache-2.0, as declared by the repository.
- Mandarin checkpoint: [Zenodo record 12701995](https://zenodo.org/records/12701995), `checkpoint-cmn.ckpt`, 446,680,129 bytes, published MD5 `8e57ed0ad89217342482d74ddefa4f25`.
- Weights license: CC BY-SA 4.0 as declared by the Zenodo record. Redistribution must retain attribution and the same license; review the license terms before redistribution.
- Downloaded checkpoint SHA-256: `76487231b14b56f072f16f5e9c4f7d0a3e353f89b8bd86e0bc808ec870a6b6ea`.
- Architecture/config: Bandit MUS64, 48 kHz, 64 bands, 8 SQM, GRU; Mandarin config exposes speech/music/sfx stems.

Repository inference uses `strict=False` and places full inputs/chunk results on CUDA. Qualification does not use that permissive loading path: it extracts model weights and requires a strict state-dict load. The Windows qualification worker uses CPU-resident input/output buffers and bounded batches of contributing 8-second chunks (tested batch sizes 1, 2 and 4). Windows PyTorch 2.0 does not support `torch.compile`; a process-local `torch.compile` identity shim selects eager execution. This compatibility path was exercised by the actual inference run.

## RENDER-01B-Q real-media qualification

The Product Owner authorized read-only lookup of Project `tts-VieNeu` and extraction of its source audio into `D:\AI\Bandit-v2-qualification\RENDER-01B-Q\real-project-tts-VieNeu\01_source.wav`. No database, source video, accepted translation, TTS run or persisted artifact was changed. Audio stream 0 was extracted as 48 kHz stereo PCM16, 3,456,312 frames (72.0065 s). The source hash, original artifact identity and extraction measurements are recorded in the external `real-speech-performance.json` qualification file.

The current persisted SyncPlan used for listening is DRAFT and not approved. It has 33 Units and an identity 72-second map. Existing verified Unit WAVs were assembled into `06_vietnamese_narration.wav`; no VieNeu inference ran. Three listening comparisons and their exact paths are listed in the implementation report. They are WAV audition bundles, not rendered video or A/V acceptance.

The standard handler's padded `unfold` includes windows outside the final fold crop. The worker now selects only windows intersecting the exact retained crop, leaves omitted indices zero for the unchanged upstream overlap-add normalization, and carries a new processor fingerprint. At 8 s chunk / 1 s hop, a 2-second input unfolds 51 windows but only indices 7–15 (9) contribute to the 96,000 retained samples. On 72.0065 s, 122 full windows/channel reduce to 80 at hop1, 40 at hop2, 20 at hop4. A sample-exact regression proves omitted windows cannot change the cropped overlap-add output.

Real-media batch2/hop1/FP32 measured 44.063 s inference and 49.605 s end-to-end adapter wall (RTF 0.612 / 0.689) with 2.45 GiB peak reserved VRAM. A fresh cache-bypassing repeat produced identical hashes for all four stems. Wider batches and hops improve speed but remain listening candidates; b4 reservations reached 4.71 GiB on the 6 GB GPU. FP16 was not run without clean reference material and an agreed quality threshold. At the time of the RENDER-01B-Q handoff, no clean dialogue/background references existed and owner listening was still pending. Bandit was not enabled as a production model.

In RENDER-01B-R, the Product Owner listened to the Project result and rejected the separation quality because Mandarin remained in the background and masked Vietnamese narration. ADR-008 replaces the production separation path with fixed adaptive original-audio ducking. All runtime, model, checkpoint, benchmark and listening evidence in this file remains historical and unchanged; it is not a production prerequisite and its separation-quality status is not promoted to PASS.

## Isolated Windows environment

The runtime is separate from AutoDub backend Python 3.14 and the VieNeu environment:

```powershell
cd D:\AI\Bandit-v2-manual
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --index-url https://download.pytorch.org/whl/cu118 torch==2.0.0+cu118 torchaudio==2.0.1+cu118
.\.venv\Scripts\python.exe -m pip install pytorch-lightning==2.3.0 torchmetrics==0.11.4 librosa==0.10.2.post1 numpy==1.26.4 soundfile==0.12.1 tqdm==4.66.4
```

The upstream `requirements.in` includes research/training/distributed packages and a private package index. It was audited but not installed wholesale. The frozen installed environment is retained outside Git at `D:\AI\Bandit-v2-qualification\runtime-pip-freeze.txt`.

Qualification was run on NVIDIA GeForce RTX 3060 Laptop GPU, driver 552.44, CUDA runtime 11.8, compute capability 8.6, Python 3.11.9, PyTorch 2.0.0+cu118 and torchaudio 2.0.1+cu118. CUDA availability was checked by Torch. Backend Python remained `backend/.venv/Scripts/python.exe` 3.14.2 with pinned FastAPI 0.165.0 and httpx 0.28.1. No VieNeu or backend package/environment was changed.

## Local worker use

The AutoDub adapter is opt-in and never loads Bandit into the backend process. Set explicit executable/repository/checkpoint paths in `BanditRuntimeConfig`, including the audited commit and checkpoint SHA-256, then use `BanditSubprocessAdapter.run()` with a source audio identity. The worker is `backend/app/bandit_worker.py`; it runs offline, returns typed manifest/stem metadata, and is supervised with timeout, cancellation and Windows process-tree cleanup. The adapter acquires its supplied GPU lock non-blockingly, verifies source/checkpoint hashes, and validates each PCM16 48 kHz mono/stereo WAV hash, channel count and exact sample count before allowing cache reuse.

Do not point this worker at user Projects until quality is accepted and the production orchestration/Job lifecycle is separately implemented. A production no-audio source shortcut to verified silence has not been implemented in this slice.

## Actual qualification evidence

Standalone run report and listening bundle are outside the repository:

- `D:\AI\Bandit-v2-qualification\outputs\qualification.json`
- `D:\AI\Bandit-v2-qualification\outputs\01_source.wav` through `07_final_mix.wav`
- Synthetic source contains tonal/formant proxy dialogue, not intelligible speech. The Vietnamese narration is also a synthetic nonlinguistic voiced marker. These fixtures are suitable for signal-path/listening checks, not linguistic quality acceptance.
- Strict checkpoint load: 2,946/2,946 keys.
- Standalone CUDA inference: all six synthetic cases completed; no OOM. Peak model CUDA allocated/reserved memory was measured in-process as 936,893,440 / 1,413,480,448 bytes. Peak process RAM was not captured.
- Adapter integration: real worker inference, exact stem metadata/hash validation and deterministic cache replay pass. Real worker process-tree cancel/partial-output cleanup passes.
- Output dialogue estimates were near silence on the proxy mixtures (about -116 to -132 dBFS); this indicates that the fixture does not qualify Mandarin speech extraction. Do not describe separation quality as accepted or ready.
- Seven listening WAVs are PCM16, 48 kHz. The final mix is stereo, 120,000 samples, -16.0 LUFS integrated, -5.69 dBFS true peak, zero clipped samples; the existing file's SHA-256 matches a fresh deterministic mix render. These are synthetic-fixture measurements, not production claims.

## Runtime boundary

`SEPARATION_RUNTIME_READY` means only that the strictly loaded model and isolated worker executed real CUDA inference with bounded chunks and verifiable artifacts. `SEPARATION_QUALITY_PENDING_OWNER` remains open. There is no intelligible Mandarin dialogue listening fixture, no Production model selection, no owner acceptance, and no G5/G6/G7 closure. 01C OCR/subtitles and any production render Job/API/UI remain outside this slice.
