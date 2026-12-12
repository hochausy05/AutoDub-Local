"""Opt-in Windows CUDA integration smoke. Run from backend with VieNeu paths set."""
from contextlib import closing
import json
import threading
import time
from unittest.mock import patch

from app.artifacts import ArtifactPublicationService
from app.database import Database
from app.jobs import JobService
from app.recovery import StartupRecovery
from app.tts import TTSService, TTSWorker
from app.translation_revisions import TranslationRevisionService
from app.vieneu_runtime import VieNeuRuntime
from tests.test_translation import FakeASR, TranslationTests


EXAMPLES = (
    "Chú ý.",
    "Nhiệt độ tăng từ 19,5 lên 24,8 độ C sau 12 phút.",
    "Thí nghiệm này đo vận tốc ánh sáng và sự tán sắc trong môi trường thủy tinh.",
    "Trạm quan sát nhận được 3,2 triệu mẫu và loại bỏ 0,05 phần trăm do nhiễu.",
    "Áp suất khí quyển là 101,3 ki lô pascal vào lúc 7 giờ 30.",
    "Phản ứng quang hợp chuyển năng lượng ánh sáng thành năng lượng hóa học.",
    "Nhóm khảo sát kiểm tra đồng vị các bon mười bốn, đồng thời đối chiếu với phép đo khối phổ.",
    "Đầu tiên, chúng ta đo khoảng cách giữa hai đầu cảm biến. Sau đó, nhóm lấy mẫu ở độ cao hai nghìn mét. "
    "Khi nhiệt độ giảm, độ dẫn điện thay đổi đáng kể. Để kiểm tra tính lặp lại, nhóm thực hiện thêm bốn lần "
    "trong buồng đo có áp suất ổn định và ghi lại toàn bộ sai số của thiết bị.",
    "Phân tử ADN gồm hai mạch xoắn với các cặp bazơ bổ sung.",
    "Kết quả sơ bộ có độ lệch chuẩn là 1,25 và cần được kiểm tra lại.",
)


def main():
    texts = [f"Câu {i + 1}. {EXAMPLES[i % len(EXAMPLES)]}" for i in range(50)]
    fixture = TranslationTests()
    original_asr = FakeASR.run

    def many_segments(adapter, *args, **kwargs):
        data = original_asr(adapter, *args, **kwargs)
        sample = data["segments"][0]
        data["segments"] = [dict(sample, start_us=i * 38_000, end_us=i * 38_000 + 35_000,
                                 source_text=f"Synthetic source {i + 1}.") for i in range(50)]
        return data

    with patch.object(FakeASR, "run", many_segments):
        fixture.setUp()
    try:
        translation_run_id, _ = fixture._ready_single_pass_translation(texts)
        project_id = fixture.project["id"]
        revisions = TranslationRevisionService(fixture.db)
        accepted = revisions.accept_original(project_id, translation_run_id, None, "vieneu-smoke-accept-original")
        assert len(accepted["units"]) == 50
        tts = TTSService(fixture.db, fixture.jobs, fixture.artifacts, revisions)
        worker = TTSWorker(tts)
        begin = time.monotonic()
        status = tts.engine_status()
        assert status["ready"], status
        assert {"Hải Đăng", "Minh Đức"} <= {item["id"] for item in status["voices"]}
        print("probe", len(status["voices"]), round(time.monotonic() - begin, 2), status["identity"], flush=True)

        def run_batch(label, voice, speed, runtime_factory=VieNeuRuntime, expected="READY", inference_calls=None):
            start = time.monotonic()
            tts.runtime_factory = runtime_factory
            created = tts.create_batch(project_id, accepted["id"],
                {"voice": voice, "speed": speed, "batch_size": 16}, f"smoke-vieneu-{label}")
            assert worker.run_once()
            run = tts.get_run(project_id, created["run_id"])
            ready = [unit for unit in run["units"] if unit["status"] == "READY"]
            progress = run["job_progress"] or {}
            print(json.dumps({"run": label, "status": run["status"], "error": run["job_error_code"],
                "seconds": round(time.monotonic() - start, 2), "ready": len(ready),
                "failed": run["progress"]["failed_units"], "cancelled": run["progress"]["cancelled_units"],
                "audio_seconds": sum(unit["artifact"]["duration_us"] for unit in ready) / 1_000_000,
                "inference_calls": progress.get("inference_calls"), "peak_torch_bytes": progress.get("peak_torch_bytes")},
                ensure_ascii=False), flush=True)
            assert run["status"] == expected, run["job_error_code"]
            assert len({unit["artifact_id"] for unit in ready}) == len(ready)
            if inference_calls is not None:
                assert progress.get("inference_calls") == inference_calls
            return run

        natural = run_batch("hai-dang-natural", "Hải Đăng", 1.0, inference_calls=4)
        faster = run_batch("hai-dang-faster", "Hải Đăng", 1.2, inference_calls=0)
        assert all(a["artifact"]["duration_us"] > b["artifact"]["duration_us"]
                   for a, b in zip(natural["units"], faster["units"], strict=True))
        preview = tts.create_preview(project_id, "Đây là mẫu nghe thử tốc độ một phẩy hai.",
                                     {"voice": "Minh Đức", "speed": 1.2}, "smoke-vieneu-preview")
        assert worker.run_once()
        preview_result = tts.preview_result(project_id, preview["job"]["id"])
        assert preview_result["job"]["status"] == "READY", preview_result["job"]["error_code"]
        handle, _, _, mime = tts.open_audio(project_id, preview_result["artifact_id"])
        with handle:
            assert mime == "audio/wav" and handle.read(4) == b"RIFF"
        print("preview stream WAV PASS", flush=True)

        class CancelSecondBatch(VieNeuRuntime):
            def synthesize(self, texts, voice, batch_size):
                if self.inference_calls == 1:
                    job_id = worker.active_job_id
                    timer = threading.Timer(0.1, worker.jobs.request_cancel,
                                            args=(job_id, "smoke-vieneu-cancel-in-flight"))
                    timer.start()
                    try:
                        return super().synthesize(texts, voice, batch_size)
                    finally:
                        timer.join()
                return super().synthesize(texts, voice, batch_size)

        cancelled = run_batch("minh-duc-cancel", "Minh Đức", 1.2, CancelSecondBatch, "CANCELLED")
        assert 0 < cancelled["progress"]["ready_units"] < 50
        db = Database(fixture.db.data_root)
        db.initialize()
        artifacts = ArtifactPublicationService(db, fixture.artifacts.validators.copy())
        jobs = JobService(db, artifacts)
        revisions = TranslationRevisionService(db)
        tts = TTSService(db, jobs, artifacts, revisions)
        worker = TTSWorker(tts)
        report = StartupRecovery(db, jobs, artifacts).reconcile()
        assert not report["startup_blocked"], report
        with closing(db.connect()) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not connection.execute("PRAGMA foreign_key_check").fetchall()
        print("restart and SQLite integrity PASS", flush=True)
        resumed = run_batch("minh-duc-resumed", "Minh Đức", 1.2)
        assert resumed["progress"]["reused_units"] == cancelled["progress"]["ready_units"]
        draft = revisions.create_draft(project_id, translation_run_id, accepted["id"])
        edited = revisions.save_draft(project_id, translation_run_id, draft["id"], draft["lock_version"],
            [{"unit_id": draft["units"][9]["unit_id"], "text": "Câu mười mô tả một photon truyền trong chân không."}],
            "smoke-vieneu-edit-canonical-unit")
        accepted = revisions.accept_draft(project_id, translation_run_id, draft["id"], edited["lock_version"],
                                           accepted["id"], "smoke-vieneu-accept-edit")
        assert tts.latest_run(project_id) is None
        changed = run_batch("minh-duc-edited", "Minh Đức", 1.2, inference_calls=1)
        assert changed["progress"]["reused_units"] == 49
    finally:
        fixture.tearDown()


if __name__ == "__main__":
    main()
