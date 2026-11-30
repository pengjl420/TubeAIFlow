import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine as create_sqlalchemy_engine, inspect
from sqlalchemy.exc import IntegrityError

from app import database


class HistoricalDatabaseMigrationTests(unittest.TestCase):
    def test_existing_database_adds_task_table_once(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'legacy.db'}")
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "CREATE TABLE projects (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)"
                )
            with patch.object(database, "engine", engine):
                database._apply_migrations()
                database._apply_migrations()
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
            [(version,) for version in range(1, database.LATEST_SCHEMA_VERSION + 1)],
        )

    def test_scene_revision_migration_installs_referential_integrity_triggers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_sqlalchemy_engine(f"sqlite:///{Path(directory) / 'revisions.db'}")
            try:
                with engine.begin() as connection:
                    connection.exec_driver_sql(
                        "CREATE TABLE projects (id VARCHAR PRIMARY KEY, name VARCHAR NOT NULL)"
                    )
                with patch.object(database, "engine", engine):
                    database._apply_migrations()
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
                    database._apply_migrations()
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
                database._apply_migrations()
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
