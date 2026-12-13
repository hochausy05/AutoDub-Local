# RENDER-01C — PaddleOCR runtime and qualification

**Status:** Isolated CPU inference, synthetic integration, and read-only OCR qualification of explicitly authorized `tts-VieNeu` frames completed. OCR events remain review-required; subtitle detection is not production-ready for unattended masking. Product Owner quality acceptance and rendered A/V remain pending.

## Pinned runtime

| Component | Pinned identity |
|---|---|
| OS / Python | Windows x64, CPython 3.11.9, isolated at `D:\AI\PaddleOCR-manual\.venv` |
| PaddlePaddle | `paddlepaddle==3.2.0` CPU wheel |
| PaddleOCR | `paddleocr==3.8.0` |
| PaddleX | `paddlex==3.8.0` |
| Detector | `PP-OCRv5_mobile_det`, local `PP-OCRv5_mobile_det_infer` |
| Recognition | `PP-OCRv5_mobile_rec`, local `PP-OCRv5_mobile_rec_infer` |
| Backend | Separate `backend\.venv`, Python 3.14.2; Paddle packages are not installed there |
| VieNeu | Separate environment unchanged |

The complete resolved Windows environment is recorded in [`tools/paddleocr/requirements-win-py311.txt`](../tools/paddleocr/requirements-win-py311.txt). PaddleX document orientation classification, document unwarping and textline orientation are disabled. Inference selects both model names and local model directories explicitly, selects CPU, and sets `PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True`. The export/render path never installs packages or downloads models.

### Recreating the isolated runtime

Run from an elevated or ordinary PowerShell account with local write access to `D:\AI` and a network connection for this one-time setup only:

```powershell
py -3.11 -m venv D:\AI\PaddleOCR-manual\.venv
D:\AI\PaddleOCR-manual\.venv\Scripts\python.exe -m pip install --upgrade pip
D:\AI\PaddleOCR-manual\.venv\Scripts\python.exe -m pip install -r <repo>\tools\paddleocr\requirements-win-py311.txt
```

Download only the two official PaddlePaddle model archives below, verify their SHA-256 values before extraction, and place the extracted folders under `D:\AI\PaddleOCR-manual\models`. The qualification runner accepts `--models` and does not discover/download defaults. Re-running offline inference with the existing local directories succeeded.

## Model files, source and licenses

| Archive / extracted model | Archive SHA-256 | Download source | License |
|---|---|---|---|
| `PP-OCRv5_mobile_det_infer.tar` | `50446e5d01ac2a73d5319c89513281f6578414c888c602f9af13f93feefffc58` | [Official Paddle archive](https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0/PP-OCRv5_mobile_det_infer.tar); [model card](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_det) | Apache-2.0 |
| `PP-OCRv5_mobile_rec_infer.tar` | `566b9512b34e34a9f0db54d87b51fa5a0b9ed2cf1ab7e49728cc0b8b5a64f414` | [Official Paddle archive](https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0/PP-OCRv5_mobile_rec_infer.tar); [model card](https://huggingface.co/PaddlePaddle/PP-OCRv5_mobile_rec) | Apache-2.0 |

Runtime packages PaddlePaddle, PaddleOCR and PaddleX use the Apache-2.0 licensed upstream projects. Archive sizes were 4,935,680 bytes and 16,834,560 bytes. Extracted model parameter sizes were 4,692,937 bytes and 16,458,665 bytes. Runtime/model upstream licensing references: [PaddleOCR repository](https://github.com/PaddlePaddle/PaddleOCR), [PaddleOCR install guide](https://www.paddleocr.ai/main/en/version3.x/installation.html), [PaddlePaddle Windows installation](https://www.paddleocr.ai/latest/en/version3.x/paddlepaddle_installation.html), and [OCR pipeline with explicit model selection](https://www.paddleocr.ai/latest/en/version3.x/pipeline_usage/OCR.html).

Caption font is bundled at `backend/app/assets/fonts/NotoSans-Regular.ttf`, family `Noto Sans`, SHA-256 `B85C38ECEA8A7CFB39C24E395A4007474FA5A4FC864F6EE33309EB4948D232D5`. Its accompanying [SIL Open Font License 1.1](../backend/app/assets/fonts/OFL.txt) is preserved. Real FFmpeg/libass output was decoded and visually inspected with Vietnamese text containing diacritics. Font identity and hash are part of the render profile fingerprint whenever replacement is enabled.

## Reproduce qualification

The standalone runner creates its own synthetic Chinese image/video fixtures. It never opens Project media. Its adaptive sampler decodes actual PyAV presentation timestamps, samples a 2 fps base and triggers extra OCR when a top, center or bottom frame band changes; decoded frames are streamed and discarded.

```powershell
D:\AI\PaddleOCR-manual\.venv\Scripts\python.exe tools\paddleocr_qualification.py `
  --output D:\AI\AutoDub-qualification\RENDER-01C `
  --models D:\AI\PaddleOCR-manual\models
```

Results, OCR crops/overlays, per-frame predictions, plan JSON, observation cache and temporal report are under `D:\AI\AutoDub-qualification\RENDER-01C`. Rebuild the synthetic real-FFmpeg output preview with backend Python 3.14.2:

```powershell
backend\.venv\Scripts\python.exe tools\build_render_01c_fixture_preview.py
```

Preview output is under `D:\AI\AutoDub-qualification\RENDER-01C\integration-preview`. It is a manually annotated synthetic ground-truth fixture, not OCR output and not an approved Project render.

## Measurements (2026-12-13, synthetic fixtures)

| Measure | Result |
|---|---:|
| Initialization | 0.862 s |
| 13 static image OCR inference | 5.639 s total; 0.434 s/image average |
| Static box quality | 16 TP, 10 FP, 0 FN; precision 0.615, recall 1.000 |
| Recognition | CER 5.71% (6 edit operations / 105 reference characters) |
| Sampled peak process RSS | 814.0 MiB, sampled every 25 ms |
| Temporal fixture | 3 s, 90 frames, 6 base + 4 refinement OCR samples |
| Temporal OCR | 3.393 s total, 0.339 s/sample; tracking/planning 0.00053 s |
| Synthetic subtitle boundary | Both events measured within 0 ms of generated frame boundaries; both remain `REVIEW_REQUIRED` |
| Observation-cache replay | 5 observations loaded, 0 OCR inference calls, 0.01001 s; identical plan fingerprint |

The static benchmark intentionally includes diagrams, formulas, small text and credits. The 10 false positive boxes mean OCR must not drive unattended masks. Temporal boundaries were measured on one clean CFR synthetic clip whose text intervals are known; the exact result does not qualify real-video recall, VFR, rotation, compression or subtitle/logo overlap. Do not generalize the short fixture's timing or throughput to long videos.

The synthetic FFmpeg replacement render was 1280×720, 24/24 decoded frames, planned/output duration 2.2 s (source 2.0 s), 105,600 audio samples, −15.9 LUFS, −5.8 dBTP. Its source-mask interval mapped to 0.20–1.42 s through the retimed interval, while the shorter narration caption remained separately timed at 0.25–1.42 s. ASS generation took 0.00015 s and FFmpeg render/verification took 0.260 s in this local fixture. AAC sample/timing verification is exercised by the existing renderer integration tests.

## Runtime boundary and readiness

`backend/app/subtitle_analysis.py` accepts typed OCR observations, matches Chinese text conservatively to accepted source transcript IDs, tracks same-text spatially stable events, fingerprints OCR and transcript caches separately, and never marks OCR candidates verified. `SubtitleRegionPlan` is versioned. Rendering blocks `REVIEW_REQUIRED`/`UNSUPPORTED` plans; only an explicitly reviewed `VERIFIED` plan can create masks. The backend does not import PaddleOCR. FFprobe records embedded subtitle stream identity and timing; replacement renders omit the original subtitle stream. No model is loaded when subtitle replacement is disabled. The later RENDER-01D slice adds the general render Job/API/Hub path, but the OCR preparation worker/API, manual review/editor and reviewed-plan persistence remain unimplemented.

### Authorized Project qualification (2026-12-13)

The Product Owner authorized read-only frame extraction and OCR qualification on Project `tts-VieNeu`. The source artifact SHA-256 was verified before and after; the SQLite database was opened read-only with `query_only`. Derived qualification artifacts are outside the repo and Project at `D:\AI\AutoDub-qualification\RENDER-01C-QD`. Existing accepted transcript/translation data were read; no ASR, Translation, VieNeu or SYNC inference ran. SyncPlan is still DRAFT.

The 1080×1920 source yielded 171 actual decoded PTS frames. Full Dynamic-style OCR produced 289 recognized observations, 13 additional unrecognized detections retained for review, and 95 candidate events; all events remain `REVIEW_REQUIRED`. 52 candidates had weak/no accepted transcript match. Visual contact sheets show science labels and other on-screen text that are not subtitles, so unattended masking remains NOT READY.

Fixed calibration used 24 OCR frames from the first 10 seconds. It selected normalized anchor `(0.4986,0.7896)`, Search ROI `[0.07861,0.68573,0.91861,0.85958]`, and an approximately 698×94 px subtitle mask. The resulting fixed plan has no timed events and remains review-required. The before/after image `before-after-evidence\frame-0000000000us-before-after.jpg` is only a single-frame geometry overlay.

| Work | Result | Wall time |
|---|---|---:|
| Fixed initial calibration OCR | 24 frames | 16.534 s |
| Fixed refined ROI detection | 147 frames / 146 boxes, plus 8 sparse full-frame safety scans | 69.723 s (includes safety scans) |
| OCR + detector initialization | — | 3.041 s combined |
| Fixed total | — | **89.298 s** |
| Full Dynamic-style OCR | 171 frames | **124.327 s** |
| Auxiliary full-frame detection-score pass | 171 frames; excluded from prior totals | 101.412 s |

The fixed runtime summary was corrected to avoid counting its 4.727 s sparse safety scans twice. These are single-source qualification measurements, not general performance claims. No Project preview MP4 or rendered video was produced because review and approved-SyncPlan conditions were not met.

### Audit of the earlier 10 synthetic static false-positive boxes

The previous static fixture report's 10 FP count is box-level and needs interpretation. In the outlined-background case, 7 detections were blank boxes on diagonal color gradients (detector false positives), one recognized as `__` garbage, and one box containing `白字黑边` was actually half of the annotated target phrase `白字黑边，清晰可读` (split-box/one-to-one annotation matcher error). The remaining recognized phrase `清晰可读` was in the adjacent box. In the diagram-label case, one extra small blank box landed on a connector line. This separates detector artifacts from recognition and annotation/matching errors; it does not change the historical benchmark count or establish production readiness. No OCR model was changed.

Readiness: `OCR_RUNTIME_READY` **PASS for isolated CPU inference**; `SUBTITLE_DETECTION_READY` **NOT READY for unattended production masking**; synthetic verified-plan subtitle rendering **PASS**; actual Project OCR **QUALIFIED FOR REVIEW ONLY**; `REAL_MEDIA_QUALITY_PENDING_OWNER` **PENDING**. No OCR quality is Product Owner accepted.
