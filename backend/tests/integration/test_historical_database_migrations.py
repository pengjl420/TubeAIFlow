import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine as create_sqlalchemy_engine, event, inspect
from sqlalchemy.exc import IntegrityError

from app import database
from app.models.shot_book import ShotBook
from app.models.shot_image import ShotImageConnection


class HistoricalDatabaseMigrationTests(unittest.TestCase):
    def test_existing_database_adds_task_table_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'legacy.db'}")
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE projects (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)"
                )
            with patch.object(database, "engine", engine):
                database._apply_migrations(target_version=42)
                database._apply_migrations(target_version=42)
                table_names = set(inspect(engine).get_table_names())
                columns = {column["name"] for column in inspect(engine).get_columns("task_runs")}
                indexes = {index["name"] for index in inspect(engine).get_indexes("task_runs")}
                media_indexes = {
                    index["name"] for index in inspect(engine).get_indexes("media_files")
                }
                assignment_columns = {
                    column["name"] for column in inspect(engine).get_columns("scene_assignments")
                }
                variant_columns = {
                    column["name"]
                    for column in inspect(engine).get_columns("generated_image_variants")
                }
                style_test_columns = {
                    column["name"] for column in inspect(engine).get_columns("style_test_runs")
                }
                style_test_indexes = {
                    index["name"] for index in inspect(engine).get_indexes("style_test_runs")
                }
                shot_job_columns = {column["name"] for column in inspect(engine).get_columns("shot_image_jobs")}
                with engine.connect() as connection:
                    versions = connection.exec_driver_sql(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    ).fetchall()
            engine.dispose()

        self.assertIn("task_runs", table_names)
        self.assertIn("checkpoint_json", columns)
        self.assertIn("compensation_count", columns)
        self.assertIn("job_type", columns)
        self.assertIn("scene_id", columns)
        self.assertIn("resource_class", columns)
        self.assertIn("result_json", columns)
        self.assertIn("request_json", columns)
        self.assertIn("uq_task_runs_active_project", indexes)
        self.assertNotIn("uq_task_runs_single_running", indexes)
        self.assertNotIn("uq_media_files_hash", media_indexes)
        self.assertIn("ix_media_files_hash", media_indexes)
        self.assertIn("visual_beat_id", assignment_columns)
        self.assertIn("visual_beat_id", variant_columns)
        self.assertIn("subtitle_cues", table_names)
        self.assertIn("visual_scenes", table_names)
        self.assertIn("scene_revisions", table_names)
        self.assertIn("media_files", table_names)
        self.assertIn("media_shots", table_names)
        self.assertIn("media_keyframes", table_names)
        self.assertIn("scene_candidates", table_names)
        self.assertIn("scene_assignments", table_names)
        self.assertIn("media_provider_states", table_names)
        self.assertIn("media_query_cache", table_names)
        self.assertIn("local_video_merge_tasks", table_names)
        self.assertIn("avatar_profiles", table_names)
        self.assertIn("avatar_generation_tasks", table_names)
        self.assertIn("avatar_clips", table_names)
        self.assertIn("visual_style_profiles", table_names)
        self.assertIn("visual_style_revisions", table_names)
        self.assertIn("style_test_runs", table_names)
        self.assertIn("compute_power_schedules", table_names)
        self.assertIn("shot_image_connections", table_names)
        self.assertIn("shot_image_jobs", table_names)
        self.assertIn("shot_media_batches", table_names)
        self.assertTrue({"batch_id", "started_at", "finished_at"} <= shot_job_columns)
        self.assertIn("book_asset_images", table_names)
        self.assertIn("client_request_id", style_test_columns)
        self.assertIn("candidate_count", style_test_columns)
        self.assertIn("started_at", style_test_columns)
        self.assertIn("updated_at", style_test_columns)
        self.assertIn("uq_style_test_runs_client_request_id", style_test_indexes)
        self.assertEqual(
            versions,
            [(version,) for version in range(1, 43)],
        )

    def test_v63_preserves_the_previous_fifo_order_for_queued_batches(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'queue.db'}")
            try:
                with patch.object(database, "engine", engine):
                    database._apply_migrations(target_version=62)
                    with engine.begin() as connection:
                        connection.exec_driver_sql("DROP INDEX ix_shot_media_batch_queue")
                        connection.exec_driver_sql("ALTER TABLE shot_media_batches DROP COLUMN queue_sequence")
                        book = ShotBook(id="book", workbook_name="shots.xlsx", project_title="Example", schema_version="1",
                                        source_kind="srt", source_name="Example", source_sha256="sha", aspect_ratio="16:9",
                                        style_prompt="", style_negative_prompt="")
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
                            SELECT id, queue_sequence, paused FROM shot_media_batches ORDER BY queue_sequence
                        """).all()
                self.assertEqual(rows, [("done", 0, 0), ("a", 1, 0), ("b", 2, 1), ("c", 3, 0)])
            finally:
                engine.dispose()

    def test_scene_revision_migration_installs_referential_integrity_triggers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'revisions.db'}")
            try:
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE projects (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)"
                    )
                with patch.object(database, "engine", engine):
                    database._apply_migrations(target_version=42)
                with self.assertRaises(IntegrityError):
                    with engine.begin() as connection:
                        connection.exec_driver_sql(
                            "INSERT INTO scene_revisions "
                            "(id, project_id, scene_id, version, change_type, snapshot_json, created_at) "
                            "VALUES ('revision', 'missing', 'scene', 1, 'test', '{}', 'now')"
                        )
            finally:
                engine.dispose()

    def test_migration_rejects_new_orphaned_project_records(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'integrity.db'}")
            try:
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE projects (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)"
                    )
                with patch.object(database, "engine", engine):
                    database._apply_migrations(target_version=42)
                with self.assertRaises(IntegrityError):
                    with engine.begin() as connection:
                        connection.exec_driver_sql(
                            "INSERT INTO subtitle_cues "
                            "(id, project_id, source_segment_id, cue_index, start_ms, end_ms, text, created_at, updated_at) "
                            "VALUES ('cue', 'missing', 'segment', 0, 0, 1000, 'text', 'now', 'now')"
                        )
            finally:
                engine.dispose()

    def test_source_subtitle_migration_removes_bilingual_schema_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(
                f"sqlite:///{Path(directory) / 'legacy-subtitles.db'}"
            )
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE projects (id VARCHAR PRIMARY KEY, status VARCHAR, config_json VARCHAR)"
                )
                connection.exec_driver_sql(
                    "INSERT INTO projects (id, status, config_json) VALUES "
                    "('p1', 'zh_subtitle_created', "
                    '\'{"include_translation": false, "include_video": true}\')'
                )
                connection.exec_driver_sql(
                    """
                    CREATE TABLE segments (
                        id VARCHAR PRIMARY KEY,
                        segment_id VARCHAR NOT NULL,
                        project_id VARCHAR NOT NULL,
                        segment_index INTEGER NOT NULL,
                        text_zh VARCHAR NOT NULL,
                        text_en VARCHAR,
                        audio_path VARCHAR,
                        duration FLOAT,
                        start_time FLOAT,
                        end_time FLOAT,
                        status VARCHAR NOT NULL,
                        error_message VARCHAR,
                        created_at VARCHAR NOT NULL,
                        updated_at VARCHAR NOT NULL
                    )
                    """
                )
                connection.exec_driver_sql(
                    """
                    INSERT INTO segments (
                        id, segment_id, project_id, segment_index, text_zh, text_en,
                        status, created_at, updated_at
                    ) VALUES ('s1', '0001', 'p1', 1, '原文', 'translation', 'pending', 'now', 'now')
                    """
                )
                connection.exec_driver_sql(
                    "CREATE TABLE subtitle_templates "
                    "(id VARCHAR PRIMARY KEY, name VARCHAR, language VARCHAR, config_json VARCHAR)"
                )

            with patch.object(database, "engine", engine):
                database._apply_migrations(target_version=42)
                columns = {column["name"] for column in inspect(engine).get_columns("segments")}
                tables = set(inspect(engine).get_table_names())
                with engine.connect() as connection:
                    segment_text = connection.exec_driver_sql(
                        "SELECT text FROM segments WHERE id = 's1'"
                    ).scalar_one()
                    config_json = connection.exec_driver_sql(
                        "SELECT config_json FROM projects WHERE id = 'p1'"
                    ).scalar_one()
                    project_status = connection.exec_driver_sql(
                        "SELECT status FROM projects WHERE id = 'p1'"
                    ).scalar_one()
            engine.dispose()

        self.assertEqual(segment_text, "原文")
        self.assertEqual(
            columns,
            {
                "id",
                "segment_id",
                "project_id",
                "segment_index",
                "text",
                "audio_path",
                "duration",
                "start_time",
                "end_time",
                "status",
                "error_message",
                "created_at",
                "updated_at",
            },
        )
        self.assertNotIn("subtitle_templates", tables)
        self.assertNotIn("include_translation", config_json)
        self.assertEqual(project_status, "narration_ready")


def test_v43_removes_retired_schema_and_preserves_existing_records(tmp_path):
    path = tmp_path / "app.db"
    engine = create_sqlalchemy_engine(f"sqlite:///{path}")
    event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
    with patch.object(database, "engine", engine):
        database._apply_migrations(target_version=42)
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE projects (id VARCHAR PRIMARY KEY)")
            connection.exec_driver_sql("INSERT INTO projects VALUES ('old-project')")
            connection.exec_driver_sql(
                "UPDATE standard_prompts SET content = 'custom prompt'"
            )
            connection.exec_driver_sql(
                "INSERT INTO compute_connections (id, name, provider, credential_id, created_at) "
                "VALUES ('compute', 'name', 'compute.compshare', 'credential', 'now')"
            )
        database.create_db_and_tables()
        database.create_db_and_tables()

    assert set(inspect(engine).get_table_names()) == (
        set(database.SQLModel.metadata.tables) | {"schema_migrations", "list_state"}
    )
    assert "management_mode" not in {
        column["name"] for column in inspect(engine).get_columns("compute_connections")
    }
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT content FROM standard_prompts").scalar() == "custom prompt"
        assert connection.exec_driver_sql("SELECT credential_id FROM compute_connections").scalar() == "credential"
    engine.dispose()

    backup, = (tmp_path / ".backup").glob("app-schema-42-*.db")
    with sqlite3.connect(backup) as archived:
        assert archived.execute("SELECT id FROM projects").fetchone() == ("old-project",)


def test_v43_failure_rolls_back_schema_and_version(tmp_path):
    engine = create_sqlalchemy_engine(f"sqlite:///{tmp_path / 'app.db'}")
    with patch.object(database, "engine", engine):
        database._apply_migrations(target_version=42)
        with patch.object(database, "_validate_database", side_effect=RuntimeError("validation failed")):
            with unittest.TestCase().assertRaisesRegex(RuntimeError, "validation failed"):
                database.create_db_and_tables()

    assert "video_shots" in inspect(engine).get_table_names()
    assert "management_mode" in {
        column["name"] for column in inspect(engine).get_columns("compute_connections")
    }
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT MAX(version) FROM schema_migrations").scalar() == 42
    engine.dispose()
