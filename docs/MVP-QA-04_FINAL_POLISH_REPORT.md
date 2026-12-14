# MVP-QA-04 — Final UI Polish & NVENC Verification

**Status:** Requested source corrections implemented; Technical Review pending. Product Owner Acceptance and G5/G6/G7 are not recorded.

## Baseline and scope

- Repository: `D:\AutoDub_Local\AutoDub_Local_vNext_ProjectRoot\AutoDub-Local`; branch `main`; baseline HEAD `5d42654a6a562dc5cb9e8ed826a14398198a793f`.
- The working tree already contained MVP-QA-03 and MVP-QA-04 implementation changes. They were preserved; no reset, checkout, commit or push was performed.
- Read `AGENTS.md`, `RULES.md`, `TASK.md`, MVP-QA-03/04 reports, current Hub 01/03/04 code, scope baseline and the render implementation. No project database, user media, translation, TTS or historical artifact was opened or modified.
- Changes stay within Hub 01 scroll CSS, Hub 03 presentation/status UI, Hub 04 display formatting, the NVENC smoke fixture and regression contracts. No DB/API/schema, AI, driver, FFmpeg installation, encoder policy, render resolution, TimeMap or audio/subtitle algorithm change.

## Hub 01 — wheel and touchpad scroll

- The unified table's scroll owner was `.unified-content-scroll`, but its `overscroll-behavior: contain` prevented chaining at its scroll boundary. The scroll element was also a flex descendant through `display: contents`; it had no explicit zero flex basis/height to guarantee the table viewport stayed constrained to its workspace height.
- Kept native browser scrolling. The table viewport now has an explicit `flex: 1 1 0%`, `height: 0`, `min-height: 0`, `overflow-y: auto`, `touch-action: pan-y` and `overscroll-behavior-y: auto`. The table header remains sticky. No global wheel listener or scripted `scrollTop` movement was added.
- Existing scroll-position storage by Project/media and table actions remain in place. Real wheel/touchpad, 50+ Unit, edge chaining, seek/highlight and Hub return checks are **BLOCKED / NOT RUN** because the Windows Computer Use native pipe is unavailable.

## Hub 03 — output workspace

- Removed the repeated large “Xuất video” title and redundant explanatory sentence; kept the small `HUB 03 · OUTPUT` label and compact production-job chip. The setup card retains its readiness status and meaningful headings.
- Grouped the three existing checkboxes in one compact, wrapping fieldset. Their controlled state, defaults and render snapshot semantics are unchanged.
- Output-history videos now use intrinsic aspect ratio, `object-fit: contain`, and a 240 px / 32 vh maximum height. Native video controls and artifact URLs are unchanged.
- The settings/history cards have bounded internal scrolling, and the single export action stays sticky inside the settings card. Existing disabled reasons and active-job duplicate guards remain. Job phases distinguish rendering, output verification and named-file export. “Đã lưu thành phẩm” appears only after history reports `EXPORTED`; pending named export is polled, and failure/retry status remains visible.
- Encoder policy and stored history are unchanged. The upcoming-run policy is labeled separately from the actual encoder shown for each history artifact.

## Hub 04 — local timestamps and execution time

- Attempt/stage timestamps now consistently render from local `Date` fields as `HH:mm:ss · DD/MM/YYYY`; absent or invalid values remain `—`. No stored timestamp is modified or synthesized.
- Elapsed time remains the union of saved Attempt execution intervals; overlapping Attempts are counted once and queue/wait time is excluded. Positive elapsed times below 1,000 ms display `<1 giây`; zero/no interval remains `—`. Existing backend Project summary calculation and historical values are unchanged.
- Renamed the total to `Tổng thời gian xử lý thực tế` and added the requested explanation that wait/user gaps are excluded and overlaps count once.

## NVENC verification

- Existing FFmpeg: `C:\Users\hocha\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-8.1.2-full_build\bin\ffmpeg.exe` (FFmpeg 8.1.2); FFprobe from the same build. GPU reported by `nvidia-smi`: NVIDIA GeForce RTX 3060 Laptop, driver/KMD 621.47.
- Root cause: RenderEngine's actual NVENC smoke used a `96×64` frame. The updated driver and encoder reject that frame size (`Frame Dimension less than the minimum supported value`) although real video encoding works. The smoke fixture is now `320×240`, still synthetic and short, with production encoder flags. A regression asserts this fixture size.
- Direct synthetic H.264/AAC encode: **PASS**, exit 0; MP4 exists; FFprobe reports H.264 320×240, 60 frames, 2.000 s, AAC 48 kHz; full FFmpeg decode exit 0. Encoder log identifies `h264_nvenc`.
- Production `RenderEngine` qualification after the correction: **PASS**, selected `h264_nvenc`, reason `nvenc_smoke_pass`; output `D:\AI\AutoDub-qualification\MVP-QA-04-FINAL-POLISH\render-core-catwxi6q\render.mp4`, SHA-256 `021e7c741a0944281e9d20905822b4e249cdded0639499d44bd4cba6d3544b20`; 60 frames at 320×240; planned/actual duration 2,000,000 µs; AAC 48 kHz; render wall time 0.3092 s; FFprobe/decode pass. The direct synthetic source is `D:\AI\AutoDub-qualification\MVP-QA-04-FINAL-POLISH\synthetic_nvenc.mp4`.
- One earlier qualification before the smoke correction selected `libx264` with `fallback_libx264:nvenc_smoke_failed`; diagnostic confirmed only the undersized 96×64 test input was rejected. After correcting the smoke fixture, the production selection path chose NVENC and produced the verified output above. No CPU fallback was used in the final qualification.
- The first focused regression run exposed a test assumption: the process-cancel test expected one FFmpeg process, but its 108×192 input now exercised NVENC initialization and the valid single CPU fallback. The test now pins CPU encoding specifically for process-tree cancellation; all assertions remain. The corrected focused suite rerun passed 60 tests.
- This verifies the installed encoder and production engine on synthetic media only. It does not assert final real-Project output or viewport acceptance.

## Verification matrix

| Check | Result |
|---|---|
| Frontend `npm run build` | **PASS** (TypeScript and Vite production build) |
| Frontend `npm run test:workspace-contracts` | **7 PASS** |
| Focused backend (`tests.test_render_core`, `tests.test_render_jobs`, `tests.test_jobs`, `tests.test_transcripts`) | **60 PASS**; 177.291 s |
| Backend Python compileall (`app tests`) | **PASS** (Python 3.14.2 backend `.venv`) |
| Full backend `unittest discover -s tests -v` | **253 run; 251 PASS; 0 FAIL; 2 historical Bandit checks SKIPPED**; 337.789 s (Python 3.14.2) |
| Runtime wheel/touchpad + 1366×768 and 1920×1080 visual screenshots | **BLOCKED / NOT RUN** — `sky.list_apps()` reported `Computer Use native pipe is unavailable: The system cannot find the file specified.` |
| Real Project render/encoder qualification | **NOT RUN** — synthetic-only authorization and fixture used |
| `git diff --check` | **PASS** (only Git's LF→CRLF working-copy notices) |

The browser/native UI could not be started or manipulated through the installed Computer Use host. Do not treat CSS/source tests or compilation as mouse/touchpad, viewport or visual acceptance.

## Preservation and handoff

- No Project database, history, source file or generated Project artifact was changed. No ASR, translation or TTS inference ran. No driver, model, prompt, accepted runtime setting, render resolution, encoder fallback policy, SyncPlan or audio/subtitle algorithm changed.
- Keep all prior dirty MVP-QA-03/04 changes. No Product Owner Acceptance, gate closure, commit or push is claimed.
- Exact requested terminal status: **MVP-QA-04 FINAL POLISH — TECHNICAL REVIEW PENDING**.

## Manual review when the UI host is available

- Start from repository root: `.\scripts\windows\dev.ps1`.
- In Hub 01, scroll from rows using mouse wheel and touchpad, check both boundaries and parent chaining, click a timestamp, load at least 50 Units, switch Hub and return, and confirm scroll position/content.
- At both 1366×768 and 1920×1080, inspect Hub 03 heading, checkbox hit areas, landscape/portrait history preview, sticky export action, active/verification/save/failure states and retry. Inspect Hub 04 local full timestamps and `<1 giây` runtime.
- Save actual runtime screenshots for Hub 01, Hub 03 and Hub 04 at both sizes. The current session cannot perform these steps because the native Computer Use pipe is unavailable.
