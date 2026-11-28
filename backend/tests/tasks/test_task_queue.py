import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine as create_sqlalchemy_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

from app import database
from app.api import tasks
from app.database import get_session
from app.models.batch import BatchItem, BatchJob
from app.models.narration import Segment
from app.models.project import Project
from app.models.task import TaskRun
from app.services.tasks import task_service, task_worker


class TaskQueueTests(unittest.TestCase):
    def test_retryable_failure_is_automatically_requeued_with_stable_error_history(self) -> None:
        with Session(self.engine) as session:
            project = Project(id="project", name="Project")
            session.add(project)
            session.add(
                TaskRun(
                    id="task",
                    project_id=project.id,
                    queue_sequence=1,
                    max_retries=2,
                )
            )
            session.commit()

        with patch.object(
            task_worker.narration_generation,
            "run_project_generation",
            side_effect=RuntimeError("FFmpeg temporary failure"),
        ):
            self.assertTrue(task_worker.process_next_task())

        with Session(self.engine) as session:
            task = session.get(TaskRun, "task")
            self.assertEqual(task.status, "queued")
            self.assertEqual(task.attempt_count, 1)
            event = json.loads(task.checkpoint_json)["stage_history"][-1]
            self.assertEqual(event["event"], "automatic_retry")
            self.assertEqual(event["stage"], "segmenting")

    def test_non_retryable_failure_stops_without_consuming_retry_budget(self) -> None:
        self.assertEqual(
            task_worker._classify_error(ValueError("invalid project configuration")),
            ("JOB_EXECUTION_FAILED", False),
        )

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'tasks.db'}",
            connect_args={"check_same_thread": False},
        )
        SQLModel.metadata.create_all(self.engine)
        self.engine_patch = patch.object(task_worker, "engine", self.engine)
        self.engine_patch.start()

    def tearDown(self) -> None:
        self.engine_patch.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_single_and_batch_projects_share_one_fifo_queue(self) -> None:
        with Session(self.engine) as session:
            session.add(BatchJob(id="batch", name="Batch", status="queued", total=1))
            session.add(Project(id="batch-project", name="Batch project"))
            session.add(Project(id="single-project", name="Single project"))
            session.add(
                BatchItem(
                    id="item",
                    batch_id="batch",
                    project_id="batch-project",
                    order_index=1,
                    original_filename="batch.txt",
                )
            )
            session.add(
                TaskRun(
                    id="single-task",
                    project_id="single-project",
                    queue_sequence=1,
                )
            )
            session.add(
                TaskRun(
                    id="batch-task",
                    project_id="batch-project",
                    batch_id="batch",
                    batch_item_id="item",
                    queue_sequence=2,
                )
            )
            session.commit()

        calls: list[str] = []
        running_counts: list[int] = []

        def fake_generation(session, project, _stage, _include_video, update_stage):
            calls.append(project.id)
            running_counts.append(
                len(
                    session.exec(
                        TaskRun.__table__.select().where(TaskRun.status == "running")
                    ).all()
                )
            )
            update_stage("completed")

        with patch.object(
            task_worker.narration_generation,
            "run_project_generation",
            side_effect=fake_generation,
        ):
            self.assertTrue(task_worker.process_next_task())
            self.assertTrue(task_worker.process_next_task())
            self.assertFalse(task_worker.process_next_task())

        self.assertEqual(calls, ["single-project", "batch-project"])
        self.assertEqual(running_counts, [1, 1])
        with Session(self.engine) as session:
            single_task = session.get(TaskRun, "single-task")
            self.assertEqual(single_task.status, "completed")
            first_event = json.loads(single_task.checkpoint_json)["stage_history"][0]
            self.assertEqual(first_event["event"], "stage_completed")
            self.assertEqual(first_event["stage"], "segmenting")
            self.assertEqual(first_event["next_stage"], "completed")
            self.assertEqual(session.get(TaskRun, "batch-task").status, "completed")
            self.assertEqual(session.get(BatchJob, "batch").status, "completed")

    def test_enqueue_reuses_active_task_but_allows_a_new_run_after_completion(self) -> None:
        with Session(self.engine) as session:
            project = Project(id="project", name="Project", config_json="{}")
            session.add(project)
            session.commit()
            first = task_service.enqueue_project_task(session, project, include_video=False)
            duplicate = task_service.enqueue_project_task(session, project, include_video=False)
            self.assertEqual(duplicate.id, first.id)
            first.status = "completed"
            session.add(first)
            session.commit()
            second = task_service.enqueue_project_task(session, project, include_video=False)
            self.assertNotEqual(second.id, first.id)
            self.assertGreater(second.queue_sequence, first.queue_sequence)

    def test_project_status_ignores_completed_auxiliary_jobs(self) -> None:
        with Session(self.engine) as session:
            session.add(Project(id="project", name="Project"))
            session.add_all(
                [
                    TaskRun(
                        id="workflow",
                        project_id="project",
                        status="completed",
                        job_type="project_workflow",
                        queue_sequence=1,
                    ),
                    TaskRun(
                        id="scene-job",
                        project_id="project",
                        status="completed",
                        job_type="scene_preview_render",
                        queue_sequence=2,
                    ),
                ]
            )
            session.commit()

            self.assertEqual(
                task_service.get_project_status_task(session, "project").id,
                "workflow",
            )

    def test_resource_scheduler_skips_a_saturated_class_without_blocking_fifo(self) -> None:
        with Session(self.engine) as session:
            session.add_all(
                [
                    TaskRun(
                        id="gpu-running",
                        project_id="p1",
                        queue_sequence=1,
                        status="running",
                        resource_class="gpu",
                    ),
                    TaskRun(
                        id="gpu-queued",
                        project_id="p2",
                        queue_sequence=2,
                        resource_class="gpu",
                    ),
                    TaskRun(
                        id="cpu-queued",
                        project_id="p3",
                        queue_sequence=3,
                        resource_class="cpu",
                    ),
                ]
            )
            session.commit()

            selected = task_service.get_next_runnable_task(session)
            resources = task_service.resource_snapshot(session)

        self.assertEqual(selected.id, "cpu-queued")
        self.assertEqual(resources["gpu"], {"limit": 1, "running": 1, "queued": 1})
        self.assertEqual(resources["cpu"]["queued"], 1)

    def test_stage_boundary_requeues_before_entering_next_resource_class(self) -> None:
        with Session(self.engine) as session:
            session.add_all(
                [
                    Project(id="video", name="Video", config_json='{"video_mode":"ai_images"}'),
                    Project(id="blocker", name="GPU blocker"),
                    TaskRun(
                        id="video-task",
                        project_id="video",
                        workflow="video_synthesis",
                        current_stage="storyboard",
                        resource_class="api",
                        queue_sequence=1,
                        include_video=True,
                    ),
                    TaskRun(
                        id="gpu-blocker",
                        project_id="blocker",
                        status="running",
                        current_stage="tts",
                        resource_class="gpu",
                        queue_sequence=2,
                    ),
                ]
            )
            session.commit()

        def finish_storyboard(_session, _project, stage, update_stage):
            self.assertEqual(stage, "storyboard")
            update_stage("image_generation")

        with patch.object(
            task_worker.video_synthesis,
            "run_video_synthesis",
            side_effect=finish_storyboard,
        ):
            self.assertTrue(task_worker.process_next_task())
            self.assertFalse(task_worker.process_next_task())

        with Session(self.engine) as session:
            task = session.get(TaskRun, "video-task")
            self.assertEqual(task.status, "queued")
            self.assertEqual(task.current_stage, "image_generation")
            self.assertEqual(task.resource_class, "gpu")
            self.assertEqual(task.attempt_count, 0)

    def test_workers_atomically_claim_distinct_tasks(self) -> None:
        with Session(self.engine) as session:
            session.add_all(
                [
                    Project(id="p1", name="Project 1"),
                    Project(id="p2", name="Project 2"),
                    TaskRun(id="t1", project_id="p1", queue_sequence=1),
                    TaskRun(id="t2", project_id="p2", queue_sequence=2),
                ]
            )
            session.commit()

        barrier = threading.Barrier(2, timeout=5)
        claimed: list[str] = []
        results: list[bool] = []

        def fake_generation(_session, project, _stage, _include_video, update_stage):
            claimed.append(project.id)
            barrier.wait()
            update_stage("completed")

        def process_one() -> None:
            results.append(task_worker.process_next_task())

        with patch.object(
            task_worker.narration_generation,
            "run_project_generation",
            side_effect=fake_generation,
        ):
            workers = [threading.Thread(target=process_one) for _ in range(2)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=10)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(sorted(claimed), ["p1", "p2"])
        self.assertEqual(results, [True, True])

    def test_enqueue_at_ai_video_stage_sets_video_project_status(self) -> None:
        with Session(self.engine) as session:
            project = Project(id="project", name="Project", config_json="{}")
            session.add(project)
            session.commit()

            task_service.enqueue_project_task(
                session,
                project,
                include_video=True,
                current_stage="project_export",
            )

            self.assertEqual(project.status, "video_in_progress")

    def test_worker_uses_persisted_project_config_snapshot(self) -> None:
        with Session(self.engine) as session:
            project = Project(
                id="project",
                name="Project",
                config_json='{"tts_engine":"qwen3_tts","output_filename":"original"}',
            )
            session.add(project)
            session.commit()
            task = task_service.enqueue_project_task(session, project, include_video=False)
            snapshot = json.loads(task.config_snapshot_json)
            self.assertEqual(snapshot["format_version"], 1)
            self.assertNotIn("deepseek_api_key", snapshot["settings"])

            project.config_json = '{"tts_engine":"moss_tts","output_filename":"changed"}'
            session.add(project)
            session.commit()

        observed: list[str] = []

        def fake_generation(_session, queued_project, _stage, _include_video, update_stage):
            from app.infrastructure.project_layout import load_project_config

            observed.append(load_project_config(queued_project)["tts_engine"])
            update_stage("completed")

        with patch.object(
            task_worker.narration_generation,
            "run_project_generation",
            side_effect=fake_generation,
        ):
            self.assertTrue(task_worker.process_next_task())

        self.assertEqual(observed, ["qwen3_tts"])

    def test_restart_compensation_keeps_current_stage_and_checkpoint(self) -> None:
        with Session(self.engine) as session:
            session.add(Project(id="project", name="Project"))
            session.add(
                TaskRun(
                    id="task",
                    project_id="project",
                    status="running",
                    current_stage="audio_merge",
                    queue_sequence=1,
                    checkpoint_json='{"current_stage":"audio_merge","stage_history":[]}',
                )
            )
            session.commit()
            self.assertEqual(task_worker.recover_interrupted_tasks(session), 1)

        with Session(self.engine) as session:
            task = session.get(TaskRun, "task")
            self.assertEqual(task.status, "queued")
            self.assertEqual(task.current_stage, "audio_merge")
            self.assertEqual(task.compensation_count, 1)
            self.assertIn('"event": "recovered"', task.checkpoint_json)

    def test_restart_compensation_preserves_requested_pause(self) -> None:
        with Session(self.engine) as session:
            session.add(Project(id="project", name="Project", status="video_in_progress"))
            session.add(
                TaskRun(
                    id="task",
                    project_id="project",
                    status="running",
                    current_stage="scene_render",
                    queue_sequence=1,
                    cancel_requested=True,
                    pause_requested=True,
                )
            )
            session.commit()

            self.assertEqual(task_worker.recover_interrupted_tasks(session), 0)

        with Session(self.engine) as session:
            task = session.get(TaskRun, "task")
            self.assertEqual(task.status, "paused")
            self.assertFalse(task.cancel_requested)
            self.assertFalse(task.pause_requested)
            self.assertEqual(session.get(Project, "project").status, "created")

    def test_restart_reconciles_batch_if_shutdown_happened_after_task_commit(self) -> None:
        with Session(self.engine) as session:
            session.add(BatchJob(id="batch", name="Batch", status="running", total=1))
            session.add(Project(id="project", name="Project", status="completed"))
            session.add(
                BatchItem(
                    id="item",
                    batch_id="batch",
                    project_id="project",
                    order_index=1,
                    original_filename="script.txt",
                    status="completed",
                    current_stage="completed",
                )
            )
            session.add(
                TaskRun(
                    id="task",
                    project_id="project",
                    batch_id="batch",
                    batch_item_id="item",
                    status="completed",
                    current_stage="completed",
                    queue_sequence=1,
                )
            )
            session.commit()
            self.assertEqual(task_worker.recover_interrupted_tasks(session), 0)

        with Session(self.engine) as session:
            batch = session.get(BatchJob, "batch")
            self.assertEqual(batch.status, "completed")
            self.assertEqual(batch.completed, 1)

    def test_failed_task_can_resume_from_verified_checkpoint(self) -> None:
        with Session(self.engine) as session:
            project = Project(id="project", name="Project", status="failed")
            task = TaskRun(
                id="task",
                project_id=project.id,
                status="failed",
                current_stage="tts",
                queue_sequence=1,
                error_message="TTS 有 1 段生成失败",
                finished_at="2026-07-20T00:00:00+00:00",
                checkpoint_json=(
                    '{"current_stage":"tts","stage_history":'
                    '[{"event":"failed","stage":"tts","at":"earlier"}]}'
                ),
            )
            session.add(project)
            session.add(task)
            session.commit()

            task_service.resume_failed_task(session, task, current_stage="audio_merge")

            self.assertEqual(task.status, "queued")
            self.assertEqual(task.current_stage, "audio_merge")
            self.assertIsNone(task.error_message)
            self.assertIsNone(task.finished_at)
            self.assertGreater(task.queue_sequence, 1)
            self.assertEqual(project.status, "narration_in_progress")
            checkpoint = json.loads(task.checkpoint_json)
            self.assertEqual(checkpoint["current_stage"], "audio_merge")
            self.assertEqual(checkpoint["stage_history"][-1]["event"], "resumed")

    def test_failed_task_restart_uses_current_project_config_and_preserves_history(self) -> None:
        with Session(self.engine) as session:
            project = Project(
                id="project-restart",
                name="Project",
                status="failed",
                config_json='{"segmentation_mode":"newline","include_video":false}',
            )
            failed = TaskRun(
                id="failed-task",
                project_id=project.id,
                status="failed",
                current_stage="segmenting",
                queue_sequence=1,
                config_snapshot_json=(
                    '{"format_version":1,"project":{"segmentation_mode":"ai"},"settings":{}}'
                ),
            )
            session.add(project)
            session.add(failed)
            session.commit()

            restarted = task_service.restart_failed_task_with_current_config(
                session, failed, project
            )

            self.assertNotEqual(restarted.id, failed.id)
            self.assertEqual(restarted.status, "queued")
            snapshot = json.loads(restarted.config_snapshot_json)
            self.assertEqual(snapshot["project"]["segmentation_mode"], "newline")
            session.refresh(failed)
            self.assertEqual(failed.status, "failed")
            history = json.loads(failed.checkpoint_json)["stage_history"]
            self.assertEqual(history[-1]["event"], "restarted_with_current_config")
            self.assertEqual(history[-1]["new_task_id"], restarted.id)

    def test_start_workflow_replaces_failed_non_batch_run_with_current_snapshot(self) -> None:
        with Session(self.engine) as session:
            project = Project(
                id="project-api-restart",
                name="Project",
                status="failed",
                script_clean_path="saved.txt",
                config_json=(
                    '{"output_filename":"project","segmentation_mode":"newline",'
                    '"include_video":false}'
                ),
            )
            failed = TaskRun(
                id="failed-api-task",
                project_id=project.id,
                status="failed",
                current_stage="segmenting",
                queue_sequence=1,
                config_snapshot_json=(
                    '{"format_version":1,"project":{"segmentation_mode":"ai"},"settings":{}}'
                ),
            )
            session.add(project)
            session.add(failed)
            session.commit()

            with patch.object(tasks.task_worker, "wake_worker") as wake_worker:
                response = tasks.start_project_workflow(project.id, session)

            restarted = session.get(TaskRun, response["data"]["id"])
            self.assertIsNotNone(restarted)
            self.assertNotEqual(restarted.id, failed.id)
            snapshot = json.loads(restarted.config_snapshot_json)
            self.assertEqual(snapshot["project"]["segmentation_mode"], "newline")
            wake_worker.assert_called_once_with()


class DatabaseMigrationTests(unittest.TestCase):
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
            [
                (1,),
                (2,),
                (3,),
                (4,),
                (5,),
                (6,),
                (7,),
                (8,),
                (9,),
                (10,),
                (11,),
                (12,),
                (13,),
                (14,),
                (15,),
                (16,),
                (17,),
                (18,),
                (19,),
                (20,),
                (21,),
                (22,),
                (23,),
                (24,),
                (25,),
                (26,),
                (27,),
                (28,),
                (29,),
                (30,),
                (31,),
                (32,),
                (33,),
                (34,),
                (35,),
                (36,),
                (37,),
                (38,),
                (39,),
                (40,),
            ],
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


class TaskApiTests(unittest.TestCase):
    def test_start_endpoint_only_enqueues_and_returns_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            engine = create_engine(
                f"sqlite:///{Path(directory) / 'api.db'}",
                connect_args={"check_same_thread": False},
            )
            SQLModel.metadata.create_all(engine)
            with Session(engine) as session:
                session.add(
                    Project(
                        id="project",
                        name="Project",
                        script_clean_path="saved.txt",
                        config_json='{"output_filename":"project","include_video":false}',
                    )
                )
                session.commit()

            app = FastAPI()
            app.include_router(tasks.router, prefix="/api")

            def test_session():
                with Session(engine) as session:
                    yield session

            app.dependency_overrides[get_session] = test_session
            with patch.object(tasks.task_worker, "wake_worker") as wake_worker:
                with TestClient(app) as client:
                    response = client.post("/api/projects/project/workflows/narration/start")

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["data"]["status"], "queued")
            wake_worker.assert_called_once_with()
            with Session(engine) as session:
                task = task_service.get_latest_project_task(session, "project")
                self.assertEqual(task.status, "queued")
                self.assertEqual(task.attempt_count, 0)
            engine.dispose()

    def test_continue_endpoint_starts_at_earliest_missing_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            engine = create_engine(
                f"sqlite:///{root / 'continue.db'}",
                connect_args={"check_same_thread": False},
            )
            SQLModel.metadata.create_all(engine)
            segment_audio = root / "work" / "0001.wav"
            segment_audio.parent.mkdir(parents=True)
            segment_audio.write_bytes(b"audio")
            with Session(engine) as session:
                session.add(
                    Project(
                        id="project",
                        name="Project",
                        output_dir=str(root),
                        script_clean_path=str(root / "script.txt"),
                        config_json='{"output_filename":"project","include_video":false}',
                    )
                )
                session.add(
                    Segment(
                        id="segment",
                        segment_id="0001",
                        project_id="project",
                        segment_index=1,
                        text="已生成的配音",
                        audio_path=str(segment_audio),
                        duration=1.0,
                        status="completed",
                    )
                )
                session.commit()

            app = FastAPI()
            app.include_router(tasks.router, prefix="/api")

            def test_session():
                with Session(engine) as session:
                    yield session

            app.dependency_overrides[get_session] = test_session
            with patch.object(tasks.task_worker, "wake_worker"):
                with TestClient(app) as client:
                    response = client.post("/api/projects/project/workflows/continue")

            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["data"]["stage"], "audio_merge")
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
