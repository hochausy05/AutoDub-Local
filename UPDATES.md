# MVP-QA-03 reliability improvements

Local Translation keeps batch 80 as its new-Run default and reports approved adaptive fallback through batch 60/40/20 with request-specific diagnostics. The launcher's validated VieNeu Python/cache paths are now reusable on later starts. Synthetic worker/migration tests, the VieNeu readiness probe and launcher API smoke are recorded in `docs/MVP-QA-03_IMPLEMENTATION_REPORT.md`; actual LocalAI inference remains NOT RUN due limited current VRAM headroom. Technical Review and Product Owner acceptance are pending.

# RENDER-01F adds Hub 03 workflow controls for Fixed and Dynamic subtitle preparation/review, a production-engine short preview, named-export retry and restart reconciliation. Synthetic approved-plan Fixed/Dynamic H.264/AAC outputs and the full backend suite pass. Browser and native folder-dialog interaction have not been visually checked; user Project rendered A/V and Product Owner acceptance remain open.

LOCAL-01B verified real Windows inference through the Local Translation API with 160 synthetic Chinese Units and two sequential 80-Unit requests. The installed llama.cpp runtime started and stopped under backend control; outputs and artifact passed integrity checks, and Editor, Save All, Approval and restart readback worked. The installed runtime version probe was corrected to accept its version text on stderr. Owner acceptance is pending.

# AutoDub Local vNext — Product Updates

UI-02 adds a local Project Home and four-hub Workspace. Project creation validates a selected video before atomically creating the Project and import Job; Activity reads stored Job/Attempt data. The transcript and translation editor now share one mapped review table, with VieNeu retained in its own hub. SYNC/RENDER remain disabled orientation screens. Automated build and backend checks are recorded in `CHANGELOG.md`; desktop screenshot review is BLOCKED until browser control is available. No AI settings or G5 status changed.

AutoDub dùng VieNeu v3 Turbo cho tác vụ tạo giọng mới. Trong tab **Bản đã duyệt**, chọn preset, tốc độ và Batch Size. Mặc định là Hải Đăng, 1.20× và 16. Preview và từng Unit phát WAV có tốc độ đã xử lý. Đổi tốc độ dùng lại audio gốc khi còn hợp lệ. Có thể hủy và tiếp tục các Unit còn thiếu. Chọn **Lần tạo giọng** để phát MP3 lịch sử kể cả khi engine VieNeu chưa sẵn sàng.

## Lịch sử cập nhật


MEDIA-01C adds logical Project and video removal, while keeping source files and historical rows on disk. A Project can contain at most one undeleted video; existing multi-video Projects remain visible until users remove extras. TTS-01D keeps retrying speech Units inside one visible Job/Run lifecycle and exposes wait/progress state. Automated checks use temporary test data and synthetic speech; no live Edge-TTS request or browser acceptance was run. G5 and MEDIA-01C owner acceptance remain pending.

TTS-01C adds safer Edge-TTS operation: paced, bounded retries; visible round and retry state; active Preview recovery after reload; and controls locked while synthesis is active. Verified Unit audio remains playable during a batch. Only synthetic adapters were used for automated checks; live provider and browser acceptance were not run. G5 remains unaccepted.

TRANS-02C retires Cloudflare and restores Gemini as the sole provider for new translation Runs. Prior Runs retain provenance; retired active Jobs are reconciled and cannot retry. Focused backend tests and frontend build pass with mocks; live providers and Windows browser are NOT RUN. G4 remains previously accepted; G5 remains unaccepted.

TTS-01A adds a working Edge-TTS voice panel for an active accepted translation: live Vietnamese voice catalog, explicit Edge-specific consent, actual voice preview, one-action per-Unit batch, measured MP3 duration, selective retry, cancellation, reuse of unchanged verified Unit artifacts and project-scoped audio playback. Automated synthetic integration tests passed, and one real synthetic-text provider smoke produced a verified non-silent MP3. Windows browser visual acceptance and the 50-Unit mixed-outcome G5 gate remain NOT RUN; G5 is not accepted.

The local application supports persistent Projects through the session- and CSRF-protected API. Projects are stored in SQLite under the Windows local application data folder by default; the UI reads real API data and does not seed sample Projects. Prior backend tests, frontend build and Windows launcher integration smoke passed for their respective slices.

ARCH-00D verification: the Windows development launcher starts the local FastAPI and React/Vite skeleton. Session bootstrap, backend liveness and the same-origin development proxy passed local smoke tests. The UI includes a backend connection status panel; visual browser acceptance is **BLOCKED** because the desktop automation native pipe was unavailable. G0 is not accepted.
