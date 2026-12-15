import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine as create_sqlalchemy_engine, event, inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from app import database
from app.models.cloud_gpu import CloudGPUInstance
from app.models.compute import ComputeConnection
from app.models.voice_generation import VoiceGenerationTask
from app.models.narration import VoiceProfile
from app.models.shot_book import ShotBook
from app.models.shot_image import ShotImageConnection


class DatabaseSchemaTests(unittest.TestCase):
    def test_fresh_database_creates_current_baseline_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'app.db'}")
            event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
            try:
                with patch.object(database, "engine", engine):
                    database.create_db_and_tables()
                    database.create_db_and_tables()
                self.assertEqual(
                    set(inspect(engine).get_table_names()),
                    set(database.SQLModel.metadata.tables) | {"schema_migrations", "list_state"},
                )
                with engine.connect() as connection:
                    version = connection.exec_driver_sql(
                        "SELECT MAX(version) FROM schema_migrations"
                    ).scalar()
                    self.assertEqual(version, database.LATEST_SCHEMA_VERSION)
                    prompts = connection.exec_driver_sql(
                        "SELECT COUNT(*) FROM standard_prompts"
                    ).scalar()
                    self.assertGreaterEqual(prompts, 1)
                    categories = connection.exec_driver_sql(
                        "SELECT COUNT(*) FROM standard_prompt_categories"
                    ).scalar()
                    self.assertEqual(categories, 3)

                with self.assertRaises(IntegrityError):
                    with engine.begin() as connection:
                        connection.exec_driver_sql(
                            "INSERT INTO voice_generation_tasks "
                            "(id, voice_profile_id, voice_profile_name, text, output_filename) "
                            "VALUES ('t1', 'missing-voice', 'missing', 'hello', 'out.wav')"
                        )
            finally:
                engine.dispose()

    def test_v63_preserves_the_previous_fifo_order_for_queued_batches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'queue.db'}")
            try:
                with patch.object(database, "engine", engine):
                    database._apply_migrations(target_version=62)
                    with engine.begin() as connection:
                        connection.exec_driver_sql("DROP INDEX ix_shot_media_batch_queue")
                        connection.exec_driver_sql(
                            "ALTER TABLE shot_media_batches DROP COLUMN queue_sequence"
                        )
                        book = ShotBook(
                            id="book",
                            workbook_name="shots.xlsx",
                            project_title="Example",
                            schema_version="1",
                            source_kind="srt",
                            source_name="Example",
                            source_sha256="sha",
                            aspect_ratio="16:9",
                            style_prompt="",
                            style_negative_prompt="",
                        )
                        connection.execute(ShotBook.__table__.insert(), book.model_dump())
                        tunnel = ShotImageConnection(port=8189, credential_id="test")
                        connection.execute(ShotImageConnection.__table__.insert(), tunnel.model_dump())
                        connection.exec_driver_sql("""
                            INSERT INTO shot_media_batches
                                (id, book_id, port, workspace, created_at, status, paused, items_json, error,
                                 finished_at, merge_started_at)
                            VALUES ('b', 'book', 8189, '', 1, 'queued', 1, '[]', '', 0, 0),
                                   ('c', 'book', 8189, '', 2, 'queued', 0, '[]', '', 0, 0),
                                   ('a', 'book', 8189, '', 1, 'queued', 0, '[]', '', 0, 0),
                                   ('done', 'book', 8189, '', 0, 'succeeded', 0, '[]', '', 0, 0)
                        """)
                    database._apply_migrations()
                    with engine.connect() as connection:
                        rows = connection.exec_driver_sql("""
                            SELECT id, queue_sequence, paused
                            FROM shot_media_batches
                            ORDER BY queue_sequence
                        """).all()
                self.assertEqual(rows, [("done", 0, 0), ("a", 1, 0), ("b", 2, 1), ("c", 3, 0)])
            finally:
                engine.dispose()

    def test_upgrade_failure_rolls_back_schema_and_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'rollback.db'}")
            try:
                with patch.object(database, "engine", engine):
                    database._apply_migrations(target_version=62)
                    with patch.object(
                        database, "_validate_database", side_effect=RuntimeError("validation failed")
                    ):
                        with self.assertRaisesRegex(RuntimeError, "validation failed"):
                            database.create_db_and_tables()
                with engine.connect() as connection:
                    version = connection.exec_driver_sql(
                        "SELECT MAX(version) FROM schema_migrations"
                    ).scalar()
                    self.assertEqual(version, 62)
            finally:
                engine.dispose()

    def test_legacy_targets_below_baseline_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'legacy.db'}")
            try:
                with patch.object(database, "engine", engine):
                    with self.assertRaisesRegex(ValueError, "no longer supported"):
                        database._apply_migrations(target_version=42)
            finally:
                engine.dispose()

    def test_existing_legacy_database_below_baseline_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'legacy_existing.db'}")
            try:
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at VARCHAR NOT NULL)"
                    )
                    connection.exec_driver_sql(
                        "INSERT INTO schema_migrations (version, applied_at) VALUES (42, '2026-01-01T00:00:00Z')"
                    )
                with patch.object(database, "engine", engine):
                    with self.assertRaisesRegex(RuntimeError, "below the supported baseline"):
                        database.create_db_and_tables()
            finally:
                engine.dispose()

    def test_immediate_transaction_commits_and_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'tx.db'}")
            try:
                with patch.object(database, "engine", engine):
                    database.create_db_and_tables()
                with Session(engine) as session:
                    with database.immediate_transaction(session):
                        session.add(
                            VoiceProfile(id="v1", name="Voice 1", reference_audio_path="ref.wav")
                        )
                with Session(engine) as session:
                    with self.assertRaisesRegex(RuntimeError, "boom"):
                        with database.immediate_transaction(session):
                            session.add(
                                VoiceProfile(id="v2", name="Voice 2", reference_audio_path="ref2.wav")
                            )
                            raise RuntimeError("boom")
                with Session(engine) as session:
                    self.assertIsNotNone(session.get(VoiceProfile, "v1"))
                    self.assertIsNone(session.get(VoiceProfile, "v2"))
            finally:
                engine.dispose()

    def test_batch_cpu_migration_rollback(self):
        engine = create_sqlalchemy_engine("sqlite://")
        with patch.object(database, "engine", engine):
            database._apply_migrations(target_version=69)
            with engine.begin() as conn:
                for column in ("low_cpu", "merge_method", "merge_reason"):
                    conn.exec_driver_sql(f"ALTER TABLE shot_media_batches DROP COLUMN {column}")
                conn.exec_driver_sql("DROP TABLE pending_export_cleanup")

            def columns():
                return {c["name"] for c in inspect(engine).get_columns("shot_media_batches")}

            with patch.object(database, "_validate_database", side_effect=RuntimeError("rollback")):
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    database._apply_migrations()
            added = {"low_cpu", "merge_method", "merge_reason"}
            self.assertFalse(columns() & added)
            self.assertFalse(inspect(engine).has_table("pending_export_cleanup"))
            database._apply_migrations()
            self.assertTrue(added <= columns())
            self.assertTrue(inspect(engine).has_table("pending_export_cleanup"))

    def test_voice_batch_migration_preserves_remote_prompt_and_rolls_back(self):
        engine = create_sqlalchemy_engine("sqlite://")
        event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
        with patch.object(database, "engine", engine):
            database._apply_migrations(target_version=68)
            with Session(engine) as session:
                session.add(ShotImageConnection(port=8189, credential_id="fixture"))
                session.add(ComputeConnection(id="c", name="test", credential_id="fixture"))
                session.add(VoiceGenerationTask(id="t", voice_profile_id="v", voice_profile_name="Voice",
                                                text="test", output_filename="test.wav", queue_sequence=1))
                session.commit()
                session.add(CloudGPUInstance(visual_port=8189, compute_connection_id="c", instance_id="i",
                                             gpu_uuid="gpu", narration_local_port=18191))
                session.commit()
            with engine.begin() as conn:
                sql = conn.exec_driver_sql
                sql("DROP TABLE cloud_voice_batches")
                sql("""CREATE TABLE cloud_voice_batches(
                    id TEXT PRIMARY KEY, task_id TEXT, port INTEGER, kind TEXT, items_json TEXT,
                    status TEXT, prompt_id TEXT, results_json TEXT, next_check REAL, missing_since REAL, error TEXT,
                    FOREIGN KEY(task_id) REFERENCES voice_generation_tasks(id) ON DELETE CASCADE,
                    FOREIGN KEY(port) REFERENCES cloud_gpu_instances(visual_port))""")
                sql("INSERT INTO cloud_voice_batches VALUES('b','t',8189,'tts','[]','remote','prompt','',0,0,'')")
            with patch.object(database, "_validate_database", side_effect=RuntimeError("rollback")):
                with self.assertRaisesRegex(RuntimeError, "rollback"):
                    database._apply_migrations()
            with engine.connect() as conn:
                self.assertEqual(conn.exec_driver_sql("SELECT max(version) FROM schema_migrations").scalar(), 68)
                self.assertIn("cloud_gpu_instances", {fk["referred_table"] for fk in inspect(conn).get_foreign_keys("cloud_voice_batches")})
            database._apply_migrations()
            with engine.connect() as conn:
                self.assertEqual(conn.exec_driver_sql("SELECT status,prompt_id FROM cloud_voice_batches").one(),
                                 ("remote", "prompt"))
                self.assertFalse(conn.exec_driver_sql("PRAGMA foreign_key_check").all())
                self.assertIn("shot_image_connections", {fk["referred_table"] for fk in inspect(conn).get_foreign_keys("cloud_voice_batches")})


if __name__ == "__main__":
    unittest.main()
