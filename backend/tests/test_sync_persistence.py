from contextlib import closing
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import patch

from app.database import Database, SCHEMA_VERSION, utc_now


class SyncMigrationTests(unittest.TestCase):
    def test_v28_to_v29_is_additive_and_repeatable(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "data")
            database.initialize(target_version=28)
            project_id = str(uuid.uuid4())
            with closing(database.connect()) as connection:
                connection.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,?,?)",
                                   (project_id, "preserved", utc_now(), utc_now()))
            database.initialize(target_version=29)
            database.initialize()
            with closing(database.connect()) as connection:
                self.assertEqual(connection.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()[0], "preserved")
                self.assertEqual(connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], SCHEMA_VERSION)
                names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue({"sync_plans", "project_active_sync_plans"}.issubset(names))
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v29_to_v30_adds_render_history_without_rewriting_existing_project(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "data")
            database.initialize(target_version=29)
            project_id = str(uuid.uuid4())
            with closing(database.connect()) as connection:
                connection.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,?,?)",
                                   (project_id, "preserved v29 project", utc_now(), utc_now()))
                before = connection.execute("SELECT id,name,status,lock_version,schema_version FROM projects WHERE id=?", (project_id,)).fetchone()
            database.initialize(target_version=30)
            database.initialize(target_version=30)
            with closing(database.connect()) as connection:
                after = connection.execute("SELECT id,name,status,lock_version,schema_version FROM projects WHERE id=?", (project_id,)).fetchone()
                self.assertEqual(tuple(after), tuple(before))
                self.assertEqual(connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 30)
                self.assertIsNotNone(connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='render_runs'").fetchone())
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v30_to_v31_adds_export_state_without_rewriting_project_or_render_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "data")
            database.initialize(target_version=30)
            project_id = str(uuid.uuid4())
            with closing(database.connect()) as connection:
                connection.execute("INSERT INTO projects(id,name,created_at,updated_at) VALUES(?,?,?,?)",
                                   (project_id, "preserved v30 project", utc_now(), utc_now()))
                before = tuple(connection.execute("SELECT id,name,status,lock_version,schema_version FROM projects WHERE id=?", (project_id,)).fetchone())
            database.initialize(target_version=31)
            database.initialize(target_version=31)
            with closing(database.connect()) as connection:
                after = tuple(connection.execute("SELECT id,name,status,lock_version,schema_version FROM projects WHERE id=?", (project_id,)).fetchone())
                self.assertEqual(after, before)
                self.assertEqual(connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0], 31)
                names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertTrue({"render_runs", "render_output_selections", "render_export_records"}.issubset(names))
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_v28_migration_preserves_project_revisions_tts_run_and_real_artifacts(self):
        from importlib import import_module

        tts_fixture = getattr(import_module("tests.test_tts"), "TTSIntegrationTests")
        original_initialize = Database.initialize

        def initialize_at_v28(instance, target_version=SCHEMA_VERSION):
            return original_initialize(instance, 28 if target_version == SCHEMA_VERSION else target_version)

        with patch.object(Database, "initialize", new=initialize_at_v28):
            tts_fixture.setUp(self)
            created = tts_fixture._create(self, "sync-v28-fixture-tts-job-001")
            self.assertTrue(self.tts_worker.run_once())
            tts_run = self.tts.get_run(self.project["id"], created["run_id"])
            self.assertEqual(tts_run["status"], "READY")
            with closing(self.db.connect()) as connection:
                before = {table: connection.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (self.project["id"],)).fetchone()[0]
                    for table in ("transcript_revisions", "translation_runs", "translation_revisions", "tts_runs", "artifacts")}
                artifact_ids = [row[0] for row in connection.execute("SELECT id FROM artifacts WHERE project_id=? ORDER BY id", (self.project["id"],))]
            self.assertGreater(before["transcript_revisions"], 0)
            self.assertGreater(before["translation_revisions"], 0)
            self.assertEqual(before["tts_runs"], 1)
            self.assertGreater(before["artifacts"], 0)

        self.db.initialize(target_version=29)
        self.db.initialize()
        with closing(self.db.connect()) as connection:
            after = {table: connection.execute(f"SELECT COUNT(*) FROM {table} WHERE project_id=?", (self.project["id"],)).fetchone()[0]
                for table in before}
            self.assertEqual(after, before)
            self.assertEqual([row[0] for row in connection.execute("SELECT id FROM artifacts WHERE project_id=? ORDER BY id", (self.project["id"],))], artifact_ids)
            self.assertEqual(connection.execute("SELECT status FROM tts_runs WHERE id=?", (created["run_id"],)).fetchone()[0], "READY")
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        tts_fixture.tearDown(self)
