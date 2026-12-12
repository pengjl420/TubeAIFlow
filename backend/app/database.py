from collections.abc import Generator
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
import os
import sqlite3
from pathlib import Path

from sqlalchemy import event, inspect
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
from app.config import DATABASE_PATH
from app.infrastructure.video_production_triggers import install_video_production_triggers


LATEST_SCHEMA_VERSION = 66


DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
engine = create_engine(
    f"sqlite:///{DATABASE_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


TASK_RUN_MIGRATION = """
CREATE TABLE IF NOT EXISTS task_runs (
    id VARCHAR NOT NULL PRIMARY KEY,
    project_id VARCHAR NOT NULL,
    batch_id VARCHAR,
    batch_item_id VARCHAR,
    workflow VARCHAR NOT NULL DEFAULT 'narration_generation',
    status VARCHAR NOT NULL DEFAULT 'queued',
    current_stage VARCHAR NOT NULL DEFAULT 'segmenting',
    include_video BOOLEAN NOT NULL DEFAULT 0,
    queue_sequence INTEGER NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    compensation_count INTEGER NOT NULL DEFAULT 0,
    cancel_requested BOOLEAN NOT NULL DEFAULT 0,
    checkpoint_json VARCHAR NOT NULL DEFAULT '{}',
    config_snapshot_json VARCHAR NOT NULL DEFAULT '{}',
    error_message VARCHAR,
    lease_owner VARCHAR,
    heartbeat_at VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    started_at VARCHAR,
    finished_at VARCHAR,
    last_recovered_at VARCHAR
)
"""


def _apply_migrations(*, target_version: int = LATEST_SCHEMA_VERSION, backup: bool = False) -> None:
    migrations = {
        1: [
            TASK_RUN_MIGRATION,
            "CREATE INDEX IF NOT EXISTS ix_task_runs_project_id ON task_runs (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_batch_id ON task_runs (batch_id)",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_batch_item_id ON task_runs (batch_item_id)",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_status ON task_runs (status)",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_queue_sequence ON task_runs (queue_sequence)",
        ],
        2: [
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_runs_active_project "
            "ON task_runs (project_id) WHERE status IN ('queued', 'running', 'paused')",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_task_runs_single_running "
            "ON task_runs (status) WHERE status = 'running'",
        ],
        3: [],
        4: [
            """
            CREATE TABLE IF NOT EXISTS subtitle_cues (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                source_segment_id VARCHAR NOT NULL,
                cue_index INTEGER NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER NOT NULL,
                text VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_subtitle_cues_project_id ON subtitle_cues (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_subtitle_cues_source_segment_id ON subtitle_cues (source_segment_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_subtitle_cues_source "
            "ON subtitle_cues (project_id, source_segment_id, cue_index)",
            """
            CREATE TABLE IF NOT EXISTS visual_scenes (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                scene_index INTEGER NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER NOT NULL,
                narration VARCHAR NOT NULL,
                subtitle_ids_json VARCHAR NOT NULL DEFAULT '[]',
                storyboard_json VARCHAR,
                confidence FLOAT,
                status VARCHAR NOT NULL DEFAULT 'draft',
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_visual_scenes_project_id ON visual_scenes (project_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_visual_scenes_project_index "
            "ON visual_scenes (project_id, scene_index)",
        ],
        5: [
            """
            CREATE TABLE IF NOT EXISTS media_files (
                id VARCHAR NOT NULL PRIMARY KEY,
                provider VARCHAR NOT NULL DEFAULT 'local',
                provider_asset_id VARCHAR,
                path VARCHAR NOT NULL,
                filename VARCHAR NOT NULL,
                media_type VARCHAR NOT NULL,
                file_hash VARCHAR NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                duration_ms INTEGER,
                width INTEGER,
                height INTEGER,
                status VARCHAR NOT NULL DEFAULT 'ready',
                metadata_json VARCHAR NOT NULL DEFAULT '{}',
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_media_files_provider ON media_files (provider)",
            "CREATE INDEX IF NOT EXISTS ix_media_files_media_type ON media_files (media_type)",
            "CREATE INDEX IF NOT EXISTS ix_media_files_status ON media_files (status)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_media_files_hash ON media_files (file_hash)",
            """
            CREATE TABLE IF NOT EXISTS media_shots (
                id VARCHAR NOT NULL PRIMARY KEY,
                media_file_id VARCHAR NOT NULL,
                shot_index INTEGER NOT NULL,
                start_ms INTEGER NOT NULL DEFAULT 0,
                end_ms INTEGER,
                description VARCHAR NOT NULL DEFAULT '',
                tags_json VARCHAR NOT NULL DEFAULT '[]',
                thumbnail_path VARCHAR,
                vector_id INTEGER,
                status VARCHAR NOT NULL DEFAULT 'ready',
                technical_json VARCHAR NOT NULL DEFAULT '{}',
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_media_shots_media_file_id ON media_shots (media_file_id)",
            "CREATE INDEX IF NOT EXISTS ix_media_shots_status ON media_shots (status)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_media_shots_file_index "
            "ON media_shots (media_file_id, shot_index)",
            """
            CREATE TABLE IF NOT EXISTS scene_candidates (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                scene_id VARCHAR NOT NULL,
                media_shot_id VARCHAR NOT NULL,
                source VARCHAR NOT NULL DEFAULT 'local',
                query VARCHAR NOT NULL DEFAULT '',
                semantic_score FLOAT NOT NULL DEFAULT 0,
                text_score FLOAT NOT NULL DEFAULT 0,
                tag_score FLOAT NOT NULL DEFAULT 0,
                technical_score FLOAT NOT NULL DEFAULT 0,
                total_score FLOAT NOT NULL DEFAULT 0,
                status VARCHAR NOT NULL DEFAULT 'LOW_RELEVANCE',
                conflicts_json VARCHAR NOT NULL DEFAULT '[]',
                created_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_scene_candidates_project_id ON scene_candidates (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_scene_candidates_scene_id ON scene_candidates (scene_id)",
            "CREATE INDEX IF NOT EXISTS ix_scene_candidates_media_shot_id ON scene_candidates (media_shot_id)",
            "CREATE INDEX IF NOT EXISTS ix_scene_candidates_status ON scene_candidates (status)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_scene_candidates_scene_shot "
            "ON scene_candidates (scene_id, media_shot_id)",
            """
            CREATE TABLE IF NOT EXISTS scene_assignments (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                scene_id VARCHAR NOT NULL,
                media_shot_id VARCHAR NOT NULL,
                candidate_id VARCHAR,
                trim_start_ms INTEGER NOT NULL DEFAULT 0,
                trim_end_ms INTEGER,
                playback_speed FLOAT NOT NULL DEFAULT 1.0,
                transition VARCHAR NOT NULL DEFAULT 'cut',
                manual_confirmed BOOLEAN NOT NULL DEFAULT 1,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_scene_assignments_project_id ON scene_assignments (project_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_scene_assignments_scene_id "
            "ON scene_assignments (scene_id)",
        ],
        6: [
            """
            CREATE TABLE IF NOT EXISTS media_keyframes (
                id VARCHAR NOT NULL PRIMARY KEY,
                media_shot_id VARCHAR NOT NULL,
                frame_index INTEGER NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                path VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_media_keyframes_media_shot_id "
            "ON media_keyframes (media_shot_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_media_keyframes_shot_index "
            "ON media_keyframes (media_shot_id, frame_index)",
        ],
        7: [
            """
            CREATE TABLE IF NOT EXISTS media_provider_states (
                provider VARCHAR NOT NULL PRIMARY KEY,
                status VARCHAR NOT NULL DEFAULT 'available',
                rate_limit INTEGER,
                remaining INTEGER,
                reset_at VARCHAR,
                last_error VARCHAR,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_media_provider_states_status "
            "ON media_provider_states (status)",
            """
            CREATE TABLE IF NOT EXISTS media_query_cache (
                id VARCHAR NOT NULL PRIMARY KEY,
                provider VARCHAR NOT NULL,
                query VARCHAR NOT NULL,
                media_type VARCHAR NOT NULL DEFAULT 'video',
                response_json VARCHAR NOT NULL DEFAULT '[]',
                expires_at VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_media_query_cache_provider "
            "ON media_query_cache (provider)",
            "CREATE INDEX IF NOT EXISTS ix_media_query_cache_expires_at "
            "ON media_query_cache (expires_at)",
        ],
        8: [
            "ALTER TABLE media_files ADD COLUMN library_role VARCHAR NOT NULL DEFAULT 'semantic'",
            "ALTER TABLE media_files ADD COLUMN fallback_category VARCHAR NOT NULL DEFAULT ''",
            "ALTER TABLE media_files ADD COLUMN mood VARCHAR NOT NULL DEFAULT ''",
            "ALTER TABLE media_files ADD COLUMN review_status VARCHAR NOT NULL DEFAULT 'approved'",
            "ALTER TABLE media_files ADD COLUMN enabled BOOLEAN NOT NULL DEFAULT 1",
            "CREATE INDEX IF NOT EXISTS ix_media_files_library_role ON media_files (library_role)",
            "CREATE INDEX IF NOT EXISTS ix_media_files_review_status ON media_files (review_status)",
            "CREATE INDEX IF NOT EXISTS ix_media_files_enabled ON media_files (enabled)",
            "ALTER TABLE media_shots ADD COLUMN library_role VARCHAR NOT NULL DEFAULT 'semantic'",
            "ALTER TABLE media_shots ADD COLUMN fallback_category VARCHAR NOT NULL DEFAULT ''",
            "ALTER TABLE media_shots ADD COLUMN mood VARCHAR NOT NULL DEFAULT ''",
            "CREATE INDEX IF NOT EXISTS ix_media_shots_library_role ON media_shots (library_role)",
            "ALTER TABLE scene_candidates ADD COLUMN selection_stage VARCHAR NOT NULL DEFAULT 'local_semantic'",
            "ALTER TABLE scene_candidates ADD COLUMN is_fallback BOOLEAN NOT NULL DEFAULT 0",
            "CREATE INDEX IF NOT EXISTS ix_scene_candidates_selection_stage ON scene_candidates (selection_stage)",
            "ALTER TABLE scene_assignments ADD COLUMN selection_stage VARCHAR NOT NULL DEFAULT 'manual'",
            "ALTER TABLE scene_assignments ADD COLUMN selection_reason VARCHAR NOT NULL DEFAULT ''",
            "ALTER TABLE scene_assignments ADD COLUMN is_fallback BOOLEAN NOT NULL DEFAULT 0",
            "CREATE INDEX IF NOT EXISTS ix_scene_assignments_selection_stage ON scene_assignments (selection_stage)",
        ],
        9: [
            "DROP INDEX IF EXISTS uq_scene_assignments_scene_id",
            "ALTER TABLE scene_assignments ADD COLUMN sequence_index INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE scene_assignments ADD COLUMN scene_offset_start_ms INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE scene_assignments ADD COLUMN scene_offset_end_ms INTEGER",
            "CREATE INDEX IF NOT EXISTS ix_scene_assignments_sequence_index ON scene_assignments (sequence_index)",
            "CREATE INDEX IF NOT EXISTS ix_scene_assignments_scene_sequence "
            "ON scene_assignments (scene_id, sequence_index)",
        ],
        10: [
            "ALTER TABLE scene_assignments ADD COLUMN display_duration_ms INTEGER",
            "ALTER TABLE scene_assignments ADD COLUMN motion_type VARCHAR NOT NULL DEFAULT 'auto'",
            "ALTER TABLE scene_assignments ADD COLUMN zoom_start FLOAT NOT NULL DEFAULT 1.0",
            "ALTER TABLE scene_assignments ADD COLUMN zoom_end FLOAT NOT NULL DEFAULT 1.06",
            "ALTER TABLE scene_assignments ADD COLUMN pan_direction VARCHAR NOT NULL DEFAULT 'center'",
            "ALTER TABLE scene_assignments ADD COLUMN crop_anchor VARCHAR NOT NULL DEFAULT 'center'",
            """
            CREATE TABLE IF NOT EXISTS generated_image_variants (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                scene_id VARCHAR NOT NULL,
                variant_index INTEGER NOT NULL,
                path VARCHAR NOT NULL,
                prompt VARCHAR NOT NULL,
                negative_prompt VARCHAR NOT NULL DEFAULT '',
                model_path VARCHAR NOT NULL,
                model_name VARCHAR NOT NULL DEFAULT '',
                workflow_version VARCHAR NOT NULL DEFAULT 'sdxl_single_file_v1',
                input_signature VARCHAR NOT NULL,
                seed INTEGER NOT NULL,
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                steps INTEGER NOT NULL,
                guidance_scale FLOAT NOT NULL,
                status VARCHAR NOT NULL DEFAULT 'pending',
                generation_seconds FLOAT,
                error_message VARCHAR,
                media_file_id VARCHAR,
                candidate_id VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_project_id ON generated_image_variants (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_scene_id ON generated_image_variants (scene_id)",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_input_signature ON generated_image_variants (input_signature)",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_status ON generated_image_variants (status)",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_media_file_id ON generated_image_variants (media_file_id)",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_candidate_id ON generated_image_variants (candidate_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_generated_image_variant_scene_index ON generated_image_variants (scene_id, variant_index)",
        ],
        11: [
            "ALTER TABLE scene_assignments ADD COLUMN render_mode VARCHAR NOT NULL DEFAULT 'auto'",
        ],
        12: [
            """
            CREATE TABLE IF NOT EXISTS local_video_merge_tasks (
                id VARCHAR NOT NULL PRIMARY KEY,
                media_dir VARCHAR NOT NULL,
                output_dir VARCHAR NOT NULL,
                output_filename VARCHAR NOT NULL,
                target_duration FLOAT NOT NULL,
                status VARCHAR NOT NULL DEFAULT 'queued',
                queue_sequence INTEGER NOT NULL,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                result_json VARCHAR NOT NULL DEFAULT '{}',
                error_message VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                started_at VARCHAR,
                finished_at VARCHAR
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_local_video_merge_tasks_status "
            "ON local_video_merge_tasks (status)",
            "CREATE INDEX IF NOT EXISTS ix_local_video_merge_tasks_queue_sequence "
            "ON local_video_merge_tasks (queue_sequence)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_local_video_merge_tasks_single_running "
            "ON local_video_merge_tasks (status) WHERE status = 'running'",
        ],
        13: [
            """
            CREATE TABLE IF NOT EXISTS avatar_profiles (
                id VARCHAR NOT NULL PRIMARY KEY,
                name VARCHAR NOT NULL,
                template_video_path VARCHAR NOT NULL,
                duration_ms INTEGER,
                width INTEGER,
                height INTEGER,
                enabled BOOLEAN NOT NULL DEFAULT 1,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_avatar_profiles_enabled ON avatar_profiles (enabled)",
            """
            CREATE TABLE IF NOT EXISTS avatar_generation_tasks (
                id VARCHAR NOT NULL PRIMARY KEY,
                avatar_profile_id VARCHAR NOT NULL,
                audio_path VARCHAR NOT NULL,
                output_filename VARCHAR NOT NULL,
                chunk_seconds INTEGER NOT NULL DEFAULT 420,
                audio_duration_ms INTEGER NOT NULL DEFAULT 0,
                status VARCHAR NOT NULL DEFAULT 'queued',
                queue_sequence INTEGER NOT NULL,
                total_chunks INTEGER NOT NULL DEFAULT 0,
                completed_chunks INTEGER NOT NULL DEFAULT 0,
                current_chunk INTEGER,
                progress FLOAT NOT NULL DEFAULT 0,
                result_path VARCHAR,
                error_message VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                started_at VARCHAR,
                finished_at VARCHAR
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_avatar_generation_tasks_profile ON avatar_generation_tasks (avatar_profile_id)",
            "CREATE INDEX IF NOT EXISTS ix_avatar_generation_tasks_status ON avatar_generation_tasks (status)",
            "CREATE INDEX IF NOT EXISTS ix_avatar_generation_tasks_queue ON avatar_generation_tasks (queue_sequence)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_avatar_generation_tasks_running ON avatar_generation_tasks (status) WHERE status = 'running'",
            """
            CREATE TABLE IF NOT EXISTS avatar_clips (
                id VARCHAR NOT NULL PRIMARY KEY,
                task_id VARCHAR NOT NULL,
                clip_index INTEGER NOT NULL,
                start_ms INTEGER NOT NULL,
                end_ms INTEGER NOT NULL,
                audio_path VARCHAR NOT NULL,
                duix_task_code VARCHAR NOT NULL,
                status VARCHAR NOT NULL DEFAULT 'pending',
                progress FLOAT NOT NULL DEFAULT 0,
                output_path VARCHAR,
                actual_duration_ms INTEGER,
                error_message VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_avatar_clips_task ON avatar_clips (task_id)",
            "CREATE INDEX IF NOT EXISTS ix_avatar_clips_status ON avatar_clips (status)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_avatar_clips_task_index ON avatar_clips (task_id, clip_index)",
        ],
        14: [
            "ALTER TABLE avatar_generation_tasks ADD COLUMN context_ms INTEGER NOT NULL DEFAULT 800",
            "ALTER TABLE avatar_generation_tasks ADD COLUMN continuity_report_path VARCHAR",
            "ALTER TABLE avatar_clips ADD COLUMN generation_start_ms INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE avatar_clips ADD COLUMN generation_end_ms INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE avatar_clips ADD COLUMN trim_start_ms INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE avatar_clips ADD COLUMN trim_end_ms INTEGER NOT NULL DEFAULT 0",
        ],
        15: [
            """
            CREATE TABLE IF NOT EXISTS voice_generation_tasks (
                id VARCHAR NOT NULL PRIMARY KEY,
                voice_profile_id VARCHAR NOT NULL,
                voice_profile_name VARCHAR NOT NULL,
                text VARCHAR NOT NULL,
                output_filename VARCHAR NOT NULL,
                output_path VARCHAR,
                duration FLOAT,
                status VARCHAR NOT NULL DEFAULT 'queued',
                queue_sequence INTEGER NOT NULL,
                attempt_count INTEGER NOT NULL DEFAULT 0,
                error_message VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL,
                started_at VARCHAR,
                finished_at VARCHAR
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_voice_generation_tasks_profile "
            "ON voice_generation_tasks (voice_profile_id)",
            "CREATE INDEX IF NOT EXISTS ix_voice_generation_tasks_status "
            "ON voice_generation_tasks (status)",
            "CREATE INDEX IF NOT EXISTS ix_voice_generation_tasks_queue "
            "ON voice_generation_tasks (queue_sequence)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_voice_generation_tasks_running "
            "ON voice_generation_tasks (status) WHERE status = 'running'",
        ],
        16: [],
        17: [
            "ALTER TABLE visual_scenes ADD COLUMN locked_text BOOLEAN NOT NULL DEFAULT 0",
            "ALTER TABLE visual_scenes ADD COLUMN locked_audio BOOLEAN NOT NULL DEFAULT 0",
            "ALTER TABLE visual_scenes ADD COLUMN locked_visual BOOLEAN NOT NULL DEFAULT 0",
            "ALTER TABLE visual_scenes ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
            """
            CREATE TABLE IF NOT EXISTS scene_revisions (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                scene_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                change_type VARCHAR NOT NULL DEFAULT 'manual_edit',
                snapshot_json VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_scene_revisions_project_id ON scene_revisions (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_scene_revisions_scene_id ON scene_revisions (scene_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_scene_revisions_scene_version ON scene_revisions (scene_id, version)",
        ],
        18: [
            "ALTER TABLE task_runs ADD COLUMN job_type VARCHAR NOT NULL DEFAULT 'project_workflow'",
            "ALTER TABLE task_runs ADD COLUMN scene_id VARCHAR",
            "ALTER TABLE task_runs ADD COLUMN resource_class VARCHAR NOT NULL DEFAULT 'cpu'",
            "ALTER TABLE task_runs ADD COLUMN pause_requested BOOLEAN NOT NULL DEFAULT 0",
            "ALTER TABLE task_runs ADD COLUMN progress FLOAT NOT NULL DEFAULT 0",
            "ALTER TABLE task_runs ADD COLUMN max_retries INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE task_runs ADD COLUMN error_code VARCHAR",
            "ALTER TABLE task_runs ADD COLUMN result_json VARCHAR NOT NULL DEFAULT '{}'",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_job_type ON task_runs (job_type)",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_scene_id ON task_runs (scene_id)",
            "CREATE INDEX IF NOT EXISTS ix_task_runs_resource_class ON task_runs (resource_class)",
        ],
        19: [
            "DROP INDEX IF EXISTS uq_task_runs_single_running",
        ],
        20: [
            "ALTER TABLE task_runs ADD COLUMN request_json VARCHAR NOT NULL DEFAULT '{}'",
        ],
        # Version 16 installed triggers before scene_revisions existed. Re-run
        # trigger installation after all revision tables are present.
        21: [],
        22: [
            "DROP INDEX IF EXISTS uq_media_files_hash",
            "CREATE INDEX IF NOT EXISTS ix_media_files_hash ON media_files (file_hash)",
        ],
        23: [
            "ALTER TABLE generated_image_variants ADD COLUMN visual_beat_id VARCHAR",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_visual_beat_id "
            "ON generated_image_variants (visual_beat_id)",
            "ALTER TABLE scene_assignments ADD COLUMN visual_beat_id VARCHAR",
            "CREATE INDEX IF NOT EXISTS ix_scene_assignments_visual_beat_id "
            "ON scene_assignments (visual_beat_id)",
        ],
        24: [
            """
            CREATE TABLE IF NOT EXISTS visual_style_profiles (
                id VARCHAR NOT NULL PRIMARY KEY,
                name VARCHAR NOT NULL,
                description VARCHAR NOT NULL DEFAULT '',
                tags_json VARCHAR NOT NULL DEFAULT '[]',
                status VARCHAR NOT NULL DEFAULT 'draft',
                current_revision_id VARCHAR,
                draft_revision_id VARCHAR,
                cover_image_path VARCHAR,
                builtin_key VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_visual_style_profiles_status ON visual_style_profiles (status)",
            "CREATE INDEX IF NOT EXISTS ix_visual_style_profiles_current_revision_id ON visual_style_profiles (current_revision_id)",
            "CREATE INDEX IF NOT EXISTS ix_visual_style_profiles_draft_revision_id ON visual_style_profiles (draft_revision_id)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_visual_style_profiles_builtin_key ON visual_style_profiles (builtin_key) WHERE builtin_key IS NOT NULL",
            """
            CREATE TABLE IF NOT EXISTS visual_style_revisions (
                id VARCHAR NOT NULL PRIMARY KEY,
                style_profile_id VARCHAR NOT NULL,
                version INTEGER NOT NULL,
                status VARCHAR NOT NULL DEFAULT 'draft',
                style_prompt VARCHAR NOT NULL,
                negative_prompt VARCHAR NOT NULL DEFAULT '',
                continuity_rules_json VARCHAR NOT NULL DEFAULT '[]',
                composition_rules_json VARCHAR NOT NULL DEFAULT '[]',
                motion_preset_json VARCHAR NOT NULL DEFAULT '{}',
                source VARCHAR NOT NULL DEFAULT 'manual',
                parent_revision_id VARCHAR,
                content_hash VARCHAR NOT NULL,
                optimization_metadata_json VARCHAR NOT NULL DEFAULT '{}',
                created_at VARCHAR NOT NULL,
                published_at VARCHAR
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_visual_style_revisions_profile ON visual_style_revisions (style_profile_id)",
            "CREATE INDEX IF NOT EXISTS ix_visual_style_revisions_status ON visual_style_revisions (status)",
            "CREATE INDEX IF NOT EXISTS ix_visual_style_revisions_hash ON visual_style_revisions (content_hash)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_visual_style_revision_version ON visual_style_revisions (style_profile_id, version)",
            """
            CREATE TABLE IF NOT EXISTS style_test_runs (
                id VARCHAR NOT NULL PRIMARY KEY,
                style_revision_id VARCHAR NOT NULL,
                status VARCHAR NOT NULL DEFAULT 'queued',
                scene_description VARCHAR NOT NULL,
                compiled_prompt VARCHAR NOT NULL DEFAULT '',
                compiled_negative_prompt VARCHAR NOT NULL DEFAULT '',
                provider_id VARCHAR NOT NULL DEFAULT 'image.seedream_5',
                model_id VARCHAR NOT NULL DEFAULT 'doubao-seedream-5-0-pro-260628',
                output_json VARCHAR NOT NULL DEFAULT '[]',
                generation_seconds FLOAT,
                error_code VARCHAR,
                error_message VARCHAR,
                created_at VARCHAR NOT NULL,
                finished_at VARCHAR
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_style_test_runs_revision ON style_test_runs (style_revision_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_test_runs_status ON style_test_runs (status)",
            "ALTER TABLE generated_image_variants ADD COLUMN style_profile_id VARCHAR",
            "ALTER TABLE generated_image_variants ADD COLUMN style_revision_id VARCHAR",
            "ALTER TABLE generated_image_variants ADD COLUMN style_content_hash VARCHAR NOT NULL DEFAULT ''",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_style_profile_id ON generated_image_variants (style_profile_id)",
            "CREATE INDEX IF NOT EXISTS ix_generated_image_variants_style_revision_id ON generated_image_variants (style_revision_id)",
        ],
        25: [
            "ALTER TABLE style_test_runs ADD COLUMN client_request_id VARCHAR",
            "ALTER TABLE style_test_runs ADD COLUMN candidate_count INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE style_test_runs ADD COLUMN updated_at VARCHAR",
            "ALTER TABLE style_test_runs ADD COLUMN started_at VARCHAR",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_style_test_runs_client_request_id "
            "ON style_test_runs (client_request_id) WHERE client_request_id IS NOT NULL",
        ],
        26: [
            """
            CREATE TABLE IF NOT EXISTS style_assets (
                id VARCHAR NOT NULL PRIMARY KEY,
                style_profile_id VARCHAR NOT NULL,
                style_revision_id VARCHAR NOT NULL,
                source_type VARCHAR NOT NULL,
                source_project_id VARCHAR,
                source_scene_id VARCHAR,
                source_test_run_id VARCHAR,
                source_variant_id VARCHAR,
                path VARCHAR NOT NULL,
                file_hash VARCHAR NOT NULL,
                perceptual_hash VARCHAR NOT NULL DEFAULT '',
                prompt VARCHAR NOT NULL DEFAULT '',
                negative_prompt VARCHAR NOT NULL DEFAULT '',
                query_text VARCHAR NOT NULL DEFAULT '',
                entities_json VARCHAR NOT NULL DEFAULT '[]',
                locations_json VARCHAR NOT NULL DEFAULT '[]',
                mood VARCHAR NOT NULL DEFAULT '',
                fact_risk VARCHAR NOT NULL DEFAULT 'low',
                width INTEGER NOT NULL DEFAULT 0,
                height INTEGER NOT NULL DEFAULT 0,
                provider_id VARCHAR NOT NULL DEFAULT '',
                model_id VARCHAR NOT NULL DEFAULT '',
                status VARCHAR NOT NULL DEFAULT 'unreviewed',
                text_fingerprint_json VARCHAR NOT NULL DEFAULT '[]',
                embedding_model_id VARCHAR NOT NULL DEFAULT 'local-text-fingerprint-v1',
                usage_count INTEGER NOT NULL DEFAULT 0,
                last_used_at VARCHAR,
                created_at VARCHAR NOT NULL,
                updated_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_style_assets_profile ON style_assets (style_profile_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_revision ON style_assets (style_revision_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_source_type ON style_assets (source_type)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_source_project ON style_assets (source_project_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_source_scene ON style_assets (source_scene_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_source_test ON style_assets (source_test_run_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_source_variant ON style_assets (source_variant_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_hash ON style_assets (file_hash)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_phash ON style_assets (perceptual_hash)",
            "CREATE INDEX IF NOT EXISTS ix_style_assets_status ON style_assets (status)",
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_style_assets_revision_hash ON style_assets (style_revision_id, file_hash)",
            """
            CREATE TABLE IF NOT EXISTS style_asset_matches (
                id VARCHAR NOT NULL PRIMARY KEY,
                project_id VARCHAR NOT NULL,
                scene_id VARCHAR NOT NULL,
                style_asset_id VARCHAR NOT NULL,
                query_text VARCHAR NOT NULL,
                semantic_score FLOAT NOT NULL,
                decision VARCHAR NOT NULL,
                materialized_path VARCHAR,
                created_at VARCHAR NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS ix_style_asset_matches_project ON style_asset_matches (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_asset_matches_scene ON style_asset_matches (scene_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_asset_matches_asset ON style_asset_matches (style_asset_id)",
            "CREATE INDEX IF NOT EXISTS ix_style_asset_matches_decision ON style_asset_matches (decision)",
        ],
    }
    migrations[27] = ["""
        CREATE TABLE IF NOT EXISTS compute_connections (
            id VARCHAR NOT NULL PRIMARY KEY,
            name VARCHAR NOT NULL,
            provider VARCHAR NOT NULL DEFAULT 'compute.compshare',
            region VARCHAR NOT NULL DEFAULT '',
            zone VARCHAR NOT NULL DEFAULT '',
            project_id VARCHAR NOT NULL DEFAULT '',
            instance_id VARCHAR NOT NULL DEFAULT '',
            credential_id VARCHAR NOT NULL,
            config_version INTEGER NOT NULL DEFAULT 1,
            management_mode VARCHAR NOT NULL DEFAULT 'manual',
            created_at VARCHAR NOT NULL
        )
    """]
    migrations[28] = [
        """
        CREATE TABLE IF NOT EXISTS video_plans (
            id VARCHAR NOT NULL PRIMARY KEY,
            title VARCHAR NOT NULL,
            original_transcript VARCHAR NOT NULL,
            voice_profile_id VARCHAR NOT NULL,
            voice_profile_name VARCHAR NOT NULL,
            reference_audio_path VARCHAR NOT NULL,
            tts_engine VARCHAR NOT NULL,
            language VARCHAR NOT NULL,
            reference_audio_text VARCHAR NOT NULL,
            cosyvoice_speed FLOAT NOT NULL,
            output_filename VARCHAR NOT NULL,
            created_at VARCHAR NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS video_transcript_segments (
            plan_id VARCHAR NOT NULL REFERENCES video_plans (id),
            position INTEGER NOT NULL,
            text VARCHAR NOT NULL,
            audio_path VARCHAR,
            audio_duration FLOAT,
            PRIMARY KEY (plan_id, position)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS video_shots (
            plan_id VARCHAR NOT NULL REFERENCES video_plans (id),
            position INTEGER NOT NULL,
            visual_style VARCHAR NOT NULL,
            original_prompt VARCHAR NOT NULL,
            visual_description VARCHAR NOT NULL,
            image_url VARCHAR,
            video_url VARCHAR,
            generation_seconds FLOAT,
            video_duration FLOAT,
            PRIMARY KEY (plan_id, position)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS video_shot_segments (
            plan_id VARCHAR NOT NULL,
            shot_position INTEGER NOT NULL,
            segment_position INTEGER NOT NULL,
            PRIMARY KEY (plan_id, shot_position, segment_position),
            FOREIGN KEY (plan_id, shot_position) REFERENCES video_shots (plan_id, position),
            FOREIGN KEY (plan_id, segment_position) REFERENCES video_transcript_segments (plan_id, position)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS standard_prompts (
            key VARCHAR NOT NULL PRIMARY KEY,
            title VARCHAR NOT NULL,
            content VARCHAR NOT NULL,
            updated_at VARCHAR NOT NULL
        )
        """,
    ]
    migrations[29] = [
        """
        CREATE TABLE IF NOT EXISTS compute_power_schedules (
            id VARCHAR NOT NULL PRIMARY KEY,
            connection_id VARCHAR NOT NULL REFERENCES compute_connections (id),
            instance_id VARCHAR NOT NULL,
            action VARCHAR NOT NULL,
            scheduled_at INTEGER NOT NULL,
            deadline_at INTEGER NOT NULL,
            status VARCHAR NOT NULL,
            started_at INTEGER,
            finished_at INTEGER,
            result VARCHAR NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS ix_compute_power_schedule_due "
        "ON compute_power_schedules (status, scheduled_at)",
        "CREATE INDEX IF NOT EXISTS ix_compute_power_schedule_instance "
        "ON compute_power_schedules (connection_id, instance_id, scheduled_at)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_compute_power_schedule_active "
        "ON compute_power_schedules (connection_id, instance_id, action) "
        "WHERE status IN ('pending', 'running')",
    ]
    migrations[30] = [
        "DROP INDEX IF EXISTS uq_compute_power_schedule_active",
        """
        CREATE TRIGGER IF NOT EXISTS compute_power_schedule_time_conflict
        BEFORE INSERT ON compute_power_schedules
        WHEN NEW.status IN ('pending', 'running') AND EXISTS (
            SELECT 1 FROM compute_power_schedules
            WHERE connection_id = NEW.connection_id AND instance_id = NEW.instance_id
              AND scheduled_at = NEW.scheduled_at AND status IN ('pending', 'running')
        )
        BEGIN
            SELECT RAISE(ABORT, 'compute_power_schedule_time_conflict');
        END
        """,
    ]
    migrations[31] = []
    migrations[32] = []
    migrations[33] = []
    migrations[34] = []
    migrations[35] = []
    migrations[36] = []
    migrations[37] = []
    migrations[38] = []
    migrations[39] = []
    migrations[40] = []
    migrations[41] = []
    migrations[42] = []
    migrations[43] = []
    migrations[44] = []
    migrations[45] = [
        "ALTER TABLE voice_generation_tasks ADD COLUMN subtitle_status VARCHAR",
        "ALTER TABLE voice_generation_tasks ADD COLUMN subtitle_error VARCHAR",
    ]
    migrations[46] = [
        "ALTER TABLE video_plans ADD COLUMN enforce_segment_limits BOOLEAN NOT NULL DEFAULT 0",
    ]
    migrations[47] = []
    migrations[48] = []
    migrations[49] = []
    migrations[50] = []
    migrations[51] = []
    migrations[52] = []
    migrations[53] = []
    migrations[54] = []
    migrations[55] = []
    migrations[56] = []
    migrations[57] = []
    migrations[58] = []
    migrations[59] = []
    migrations[60] = [
        "ALTER TABLE standard_prompts ADD COLUMN position INTEGER NOT NULL DEFAULT 0",
        """WITH ordered AS (
            SELECT key, ROW_NUMBER() OVER (ORDER BY key) - 1 AS position FROM standard_prompts
        )
        UPDATE standard_prompts SET position = (SELECT position FROM ordered WHERE ordered.key = standard_prompts.key)""",
    ]
    migrations[61] = []
    migrations[62] = []
    migrations[63] = []
    migrations[64] = []
    migrations[65] = []
    migrations[66] = []
    with engine.begin() as connection:
        # Explicit BEGIN keeps DDL and the version marker in the same transaction.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        if backup and target_version == LATEST_SCHEMA_VERSION and _ready_schema(connection):
            return
        if backup:
            _backup_database_before_migration()
        empty = target_version == LATEST_SCHEMA_VERSION and not connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
        ).first()
        connection.exec_driver_sql(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at VARCHAR NOT NULL)"
        )
        applied = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT version FROM schema_migrations"
            ).fetchall()
        }
        from app.shared.time import utc_now_iso

        if max(applied, default=0) > target_version:
            raise RuntimeError("Database schema is newer than this version of TubeAiFolw")
        if empty:
            SQLModel.metadata.create_all(connection)
            _seed_standard_prompts(connection)
            _seed_standard_prompt_categories(connection)
            for statement in migrations[30]:
                connection.exec_driver_sql(statement)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                [(version, utc_now_iso()) for version in migrations],
            )
            applied = set(migrations)

        for version, statements in migrations.items():
            if version > target_version or version in applied:
                continue
            for statement in statements:
                connection.exec_driver_sql(statement)
            if version == 3:
                _migrate_source_subtitles(connection)
            if version in {16, 21}:
                _install_referential_integrity_triggers(connection)
            if version == 28:
                _migrate_video_plans(connection)
            if 31 <= version <= 42:
                _apply_shot_migration(connection, version)
            if version == 43:
                _migrate_current_schema(connection)
            if version == 44:
                _migrate_output_archives(connection)
            if 47 <= version <= 54:
                _upgrade_47_to_54(connection, version)
            if 55 <= version <= 65:
                _upgrade_55_to_65(connection, version)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, utc_now_iso()),
            )

        if target_version == LATEST_SCHEMA_VERSION:
            SQLModel.metadata.create_all(connection)
            install_video_production_triggers(connection)
            _install_referential_integrity_triggers(connection)
            _install_list_state(connection)
            _validate_database(connection)


def _upgrade_47_to_54(connection, version: int) -> None:
    if version == 47 and "dispatch_retries" not in {
        column["name"] for column in inspect(connection).get_columns("shot_image_jobs")
    }:
        connection.exec_driver_sql(
            "ALTER TABLE shot_image_jobs ADD COLUMN dispatch_retries INTEGER NOT NULL DEFAULT 0"
        )
    if version == 48:
        SQLModel.metadata.tables["standard_prompt_categories"].create(connection, checkfirst=True)
        connection.exec_driver_sql(
            "ALTER TABLE standard_prompts ADD COLUMN category_id VARCHAR REFERENCES standard_prompt_categories (id)"
        )
        connection.exec_driver_sql(
            "CREATE INDEX ix_standard_prompts_category_id ON standard_prompts (category_id)"
        )
        _seed_standard_prompt_categories(connection)
    if version == 49:
        columns = {column["name"] for column in inspect(connection).get_columns("shot_image_jobs")}
        for name, definition in (
            ("remote_missing_since", "FLOAT NOT NULL DEFAULT 0"),
            ("generation_retries", "INTEGER NOT NULL DEFAULT 0"),
            ("archive_retries", "INTEGER NOT NULL DEFAULT 0"),
            ("archive_attempt", "INTEGER NOT NULL DEFAULT 0"),
            ("remote_cancel_requested", "BOOLEAN NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE shot_image_jobs ADD COLUMN {name} {definition}")
        connection.exec_driver_sql(
            "UPDATE shot_image_jobs SET next_check = 1 WHERE status = 'waiting_download'"
        )
    if version == 50 and "remote_cancel_requested" not in {
        column["name"] for column in inspect(connection).get_columns("shot_image_jobs")
    }:
        # Some databases were marked v49 before this column was added to that migration.
        connection.exec_driver_sql(
            "ALTER TABLE shot_image_jobs ADD COLUMN remote_cancel_requested BOOLEAN NOT NULL DEFAULT 0"
        )
    if version == 52:
        for table, column, definition in (
            ("shot_books", "archive_name", "VARCHAR NOT NULL DEFAULT ''"),
            ("shot_image_jobs", "remote_elapsed_ms", "INTEGER"),
        ):
            if column not in {item["name"] for item in inspect(connection).get_columns(table)}:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    if version == 53 and "voice_task_id" not in {
        column["name"] for column in inspect(connection).get_columns("shot_books")
    }:
        connection.exec_driver_sql(
            "ALTER TABLE shot_books ADD COLUMN voice_task_id VARCHAR "
            "REFERENCES voice_generation_tasks (id) ON DELETE SET NULL"
        )
    if version == 54 and "display_name" not in {
        column["name"] for column in inspect(connection).get_columns("voice_generation_tasks")
    }:
        connection.exec_driver_sql(
            "ALTER TABLE voice_generation_tasks ADD COLUMN display_name VARCHAR"
        )


def _upgrade_55_to_65(connection, version: int) -> None:
    if version == 55:
        SQLModel.metadata.tables["cloud_gpu_instances"].create(connection, checkfirst=True)
    if version == 56:
        if "cloud_config_json" not in {item["name"] for item in inspect(connection).get_columns("voice_generation_tasks")}:
            connection.exec_driver_sql("ALTER TABLE voice_generation_tasks ADD COLUMN cloud_config_json VARCHAR NOT NULL DEFAULT ''")
        SQLModel.metadata.tables["cloud_voice_batches"].create(connection, checkfirst=True)
        if "voice_audio_sha256" not in {item["name"] for item in inspect(connection).get_columns("shot_media_batches")}:
            connection.exec_driver_sql("ALTER TABLE shot_media_batches ADD COLUMN voice_audio_sha256 VARCHAR NOT NULL DEFAULT ''")
    if version == 57:
        SQLModel.metadata.tables["youtube_download_tasks"].create(connection, checkfirst=True)
    if version == 58:
        _migrate_youtube_download_timings(connection)
    if version == 59:
        columns = {item["name"] for item in inspect(connection).get_columns("youtube_download_tasks")}
        if "published_filename" not in columns:
            connection.exec_driver_sql("ALTER TABLE youtube_download_tasks ADD COLUMN published_filename VARCHAR")
    if version == 61:
        SQLModel.metadata.tables["video_productions"].create(connection, checkfirst=True)
        SQLModel.metadata.tables["video_production_events"].create(connection, checkfirst=True)
    if version == 62:
        for table in ("video_productions", "voice_generation_tasks"):
            if "release_date" not in {column["name"] for column in inspect(connection).get_columns(table)}:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN release_date VARCHAR")
    if version == 63:
        columns = {column["name"] for column in inspect(connection).get_columns("shot_media_batches")}
        if "queue_sequence" not in columns:
            connection.exec_driver_sql(
                "ALTER TABLE shot_media_batches ADD COLUMN queue_sequence INTEGER NOT NULL DEFAULT 0"
            )
        connection.exec_driver_sql("""
            WITH ordered AS (
                SELECT id, ROW_NUMBER() OVER (ORDER BY created_at, id) AS position
                FROM shot_media_batches WHERE status = 'queued'
            )
            UPDATE shot_media_batches
            SET queue_sequence = (SELECT position FROM ordered WHERE ordered.id = shot_media_batches.id)
            WHERE status = 'queued'
        """)
        connection.exec_driver_sql("""
            CREATE INDEX IF NOT EXISTS ix_shot_media_batch_queue
            ON shot_media_batches (status, queue_sequence, created_at, id)
        """)
    if version == 64:
        columns = {column["name"] for column in inspect(connection).get_columns("shot_books")}
        if "release_date" not in columns:
            connection.exec_driver_sql("ALTER TABLE shot_books ADD COLUMN release_date VARCHAR")
    if version == 65:
        connection.exec_driver_sql("DROP INDEX IF EXISTS ix_shot_media_batch_active_port")
        connection.exec_driver_sql("""
            CREATE UNIQUE INDEX ix_shot_media_batch_active_port ON shot_media_batches (port)
            WHERE status IN ('images','videos') AND paused = 0
        """)


def _migrate_youtube_download_timings(connection) -> None:
    columns = {item["name"] for item in inspect(connection).get_columns("youtube_download_tasks")}
    for name in ("started_at", "finished_at", "output_filename"):
        if name not in columns:
            connection.exec_driver_sql(f"ALTER TABLE youtube_download_tasks ADD COLUMN {name} VARCHAR")


def _migrate_output_archives(connection) -> None:
    for table in ("shot_image_jobs", "shot_media_batches", "book_asset_images"):
        if "archive_name" not in {column["name"] for column in inspect(connection).get_columns(table)}:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN archive_name VARCHAR NOT NULL DEFAULT ''")
    for table, field in (("shot_books", "workbook_sha256"), ("shot_media_batches", "request_id")):
        if field not in {column["name"] for column in inspect(connection).get_columns(table)}:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {field} VARCHAR")
        connection.exec_driver_sql(f"CREATE UNIQUE INDEX IF NOT EXISTS ix_{table}_{field} ON {table} ({field})")


def _migrate_current_schema(connection) -> None:
    # Child tables precede their historical parents. Unknown tables are retained.
    retired_tables = (
        "video_shot_segments", "video_shots",
        "style_asset_matches", "style_assets", "style_test_runs",
        "visual_style_revisions", "visual_style_profiles",
        "avatar_clips", "avatar_generation_tasks", "avatar_profiles",
        "local_video_merge_tasks", "media_query_cache", "media_provider_states",
        "generated_image_variants", "scene_assignments", "scene_candidates",
        "media_keyframes", "media_shots", "media_files",
        "scene_revisions", "visual_scenes", "subtitle_cues",
        "task_runs", "batch_items", "batch_jobs", "segments", "projects",
    )
    for table in retired_tables:
        connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table}")
    if any(
        column[1] == "management_mode"
        for column in connection.exec_driver_sql("PRAGMA table_info(compute_connections)")
    ):
        connection.exec_driver_sql("ALTER TABLE compute_connections DROP COLUMN management_mode")
    for table, names in (
        ("video_plans", {"ix_video_plans_voice_profile_id"}),
        ("voice_generation_tasks", {"ix_voice_generation_tasks_dispatch"}),
        ("shot_image_jobs", {"ix_shot_image_job_due", "ix_shot_image_job_archive"}),
    ):
        for index in SQLModel.metadata.tables[table].indexes:
            if index.name in names:
                index.create(connection, checkfirst=True)
    connection.exec_driver_sql("DROP INDEX IF EXISTS ix_voice_generation_tasks_status")
    connection.exec_driver_sql("DROP INDEX IF EXISTS ix_shot_image_jobs_status")


def _apply_shot_migration(connection, version: int) -> None:
    if version == 31:
        from app.models.shot_book import BOOK_TABLES

        for model in BOOK_TABLES:
            model.__table__.create(connection, checkfirst=True)
    if version == 32:
        from app.models.shot_image import ShotImageConnection, ShotImageJob

        for model in (ShotImageConnection, ShotImageJob):
            model.__table__.create(connection, checkfirst=True)
    if version == 33:
        columns = connection.exec_driver_sql("PRAGMA table_info(shot_image_connections)").fetchall()
        if not any(column[1] == "ssh_password_credential_id" for column in columns):
            connection.exec_driver_sql(
                "ALTER TABLE shot_image_connections ADD COLUMN "
                "ssh_password_credential_id VARCHAR NOT NULL DEFAULT ''"
            )
    if version == 34:
        with connection.begin_nested():
            _migrate_shot_references(connection)
    if version == 35:
        from app.models.shot_image import ShotImageJob

        with connection.begin_nested():
            connection.exec_driver_sql("DROP INDEX IF EXISTS ix_shot_image_job_active_shot")
            index = next(index for index in ShotImageJob.__table__.indexes
                         if index.name == "ix_shot_image_job_active_shot")
            index.create(connection)
    if version == 36:
        for table, additions in (
            ("shot_image_connections", {"video_workflow_json": ""}),
            ("shot_image_jobs", {"media_kind": "image", "video_json": "{}"}),
        ):
            columns = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            for name, default in additions.items():
                if not any(column[1] == name for column in columns):
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {name} VARCHAR NOT NULL DEFAULT '{default}'"
                    )
    if version == 38:
        columns = connection.exec_driver_sql("PRAGMA table_info(shot_image_connections)")
        if not any(column[1] == "image_workflow_json" for column in columns):
            connection.exec_driver_sql(
                "ALTER TABLE shot_image_connections ADD COLUMN image_workflow_json VARCHAR NOT NULL DEFAULT ''"
            )
    if version == 39:
        columns = connection.exec_driver_sql("PRAGMA table_info(shot_media_batches)")
        if not any(column[1] == "paused" for column in columns):
            connection.exec_driver_sql(
                "ALTER TABLE shot_media_batches ADD COLUMN paused BOOLEAN NOT NULL DEFAULT 0"
            )
    if version == 37:
        from app.models.shot_image import ShotMediaBatch

        ShotMediaBatch.__table__.create(connection, checkfirst=True)
        columns = {column[1] for column in connection.exec_driver_sql(
            "PRAGMA table_info(shot_image_jobs)"
        )}
        for name, definition in (
            ("batch_id", "VARCHAR"),
            ("started_at", "FLOAT NOT NULL DEFAULT 0"),
            ("finished_at", "FLOAT NOT NULL DEFAULT 0"),
        ):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE shot_image_jobs ADD COLUMN {name} {definition}")
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_shot_image_jobs_batch_id ON shot_image_jobs (batch_id)"
        )
    if version == 40:
        from app.models.shot_image import ShotImageJob

        with connection.begin_nested():
            connection.exec_driver_sql("DROP INDEX IF EXISTS ix_shot_image_job_remote_port")
            index = next(index for index in ShotImageJob.__table__.indexes
                         if index.name == "ix_shot_image_job_inflight_port")
            index.create(connection, checkfirst=True)
    if version == 41:
        from app.models.shot_image import ShotGenerationDefaults

        ShotGenerationDefaults.__table__.create(connection, checkfirst=True)
        connection.exec_driver_sql(
            "INSERT OR IGNORE INTO shot_generation_defaults (id, port) "
            "SELECT 1, MIN(port) FROM shot_image_connections HAVING COUNT(*) = 1"
        )
    if version == 42:
        columns = connection.exec_driver_sql("PRAGMA table_info(shot_media_batches)")
        if not any(column[1] == "narration_id" for column in columns):
            connection.exec_driver_sql("ALTER TABLE shot_media_batches ADD COLUMN narration_id VARCHAR")


def _migrate_shot_references(connection) -> None:
    from app.models.shot_book import BookAssetImage
    from app.models.shot_image import ShotImageJob

    BookAssetImage.__table__.create(connection, checkfirst=True)
    columns = connection.exec_driver_sql("PRAGMA table_info(book_shot_assets)").fetchall()
    if not any(column[1] == "required" for column in columns):
        connection.exec_driver_sql("ALTER TABLE book_shot_assets ADD COLUMN required BOOLEAN NOT NULL DEFAULT 1")
    columns = connection.exec_driver_sql("PRAGMA table_info(shot_image_jobs)").fetchall()
    if any(column[1] == "asset_id" for column in columns):
        return
    connection.exec_driver_sql("ALTER TABLE shot_image_jobs RENAME TO shot_image_jobs_v33")
    for index in ShotImageJob.__table__.indexes:
        connection.exec_driver_sql(f"DROP INDEX IF EXISTS {index.name}")
    ShotImageJob.__table__.create(connection)
    previous_columns = {column[1] for column in columns}
    names = ", ".join(column.name for column in ShotImageJob.__table__.columns if column.name in previous_columns)
    connection.exec_driver_sql(
        f"INSERT INTO shot_image_jobs ({names}, references_json) SELECT {names}, '[]' FROM shot_image_jobs_v33"
    )
    connection.exec_driver_sql("DROP TABLE shot_image_jobs_v33")


def _migrate_video_plans(connection) -> None:
    columns = connection.exec_driver_sql("PRAGMA table_info(voice_generation_tasks)").fetchall()
    if not any(column[1] == "plan_id" for column in columns):
        connection.exec_driver_sql(
            "ALTER TABLE voice_generation_tasks ADD COLUMN plan_id VARCHAR REFERENCES video_plans (id)"
        )
    connection.exec_driver_sql(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_voice_generation_tasks_plan ON voice_generation_tasks (plan_id)"
    )
    _seed_standard_prompts(connection)


def _seed_standard_prompts(connection) -> None:
    from app.models.video_plan import DEFAULT_TRANSCRIPT_PROMPT, TRANSCRIPT_PROMPT_KEY
    from app.shared.time import utc_now_iso

    connection.exec_driver_sql(
        "INSERT INTO standard_prompts (key, title, content, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        (TRANSCRIPT_PROMPT_KEY, "逐字稿分段", DEFAULT_TRANSCRIPT_PROMPT, utc_now_iso()),
    )


def _seed_standard_prompt_categories(connection) -> None:
    connection.exec_driver_sql(
        "INSERT INTO standard_prompt_categories (id, name, position) VALUES (?, ?, ?)",
        [("voice", "配音", 0), ("storyboard", "分镜", 1), ("visual", "视觉生成", 2)],
    )
    connection.exec_driver_sql("UPDATE standard_prompts SET category_id = 'voice' WHERE category_id IS NULL")


def _migrate_source_subtitles(connection) -> None:
    """Collapse legacy bilingual subtitle storage into one source-text field."""
    segment_table = connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'segments'"
    ).first()
    if segment_table:
        columns = {
            row[1] for row in connection.exec_driver_sql("PRAGMA table_info(segments)").fetchall()
        }
        if "text_zh" in columns or "text_en" in columns:
            source_column = "text" if "text" in columns else "text_zh"
            connection.exec_driver_sql("DROP TABLE IF EXISTS segments_source_migration")
            connection.exec_driver_sql(
                """
                CREATE TABLE segments_source_migration (
                    id VARCHAR NOT NULL PRIMARY KEY,
                    segment_id VARCHAR NOT NULL,
                    project_id VARCHAR NOT NULL,
                    segment_index INTEGER NOT NULL,
                    text VARCHAR NOT NULL,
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
                f"""
                INSERT INTO segments_source_migration (
                    id, segment_id, project_id, segment_index, text, audio_path,
                    duration, start_time, end_time, status, error_message, created_at, updated_at
                )
                SELECT
                    id, segment_id, project_id, segment_index, {source_column}, audio_path,
                    duration, start_time, end_time, status, error_message, created_at, updated_at
                FROM segments
                """
            )
            connection.exec_driver_sql("DROP TABLE segments")
            connection.exec_driver_sql("ALTER TABLE segments_source_migration RENAME TO segments")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_segments_segment_id ON segments (segment_id)"
            )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_segments_project_id ON segments (project_id)"
            )

    connection.exec_driver_sql("DROP TABLE IF EXISTS subtitle_templates")

    project_table = connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'projects'"
    ).first()
    if not project_table:
        return
    project_columns = {
        row[1] for row in connection.exec_driver_sql("PRAGMA table_info(projects)").fetchall()
    }
    if "status" in project_columns:
        connection.exec_driver_sql(
            "UPDATE projects SET status = 'narration_ready' "
            "WHERE status IN ('zh_subtitle_created', 'en_subtitle_created')"
        )
    if "config_json" not in project_columns:
        return
    rows = connection.exec_driver_sql(
        "SELECT id, config_json FROM projects WHERE config_json IS NOT NULL"
    ).fetchall()
    for project_id, raw_config in rows:
        try:
            config = json.loads(raw_config)
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(config, dict) or "include_translation" not in config:
            continue
        config.pop("include_translation", None)
        connection.exec_driver_sql(
            "UPDATE projects SET config_json = ? WHERE id = ?",
            (json.dumps(config, ensure_ascii=False), project_id),
        )


def _install_referential_integrity_triggers(connection) -> None:
    """Protect new writes while legacy tables transition to native foreign keys."""
    relationships = (
        ("segments", "project_id", "projects", "id"),
        ("task_runs", "project_id", "projects", "id"),
        ("subtitle_cues", "project_id", "projects", "id"),
        ("visual_scenes", "project_id", "projects", "id"),
        ("scene_revisions", "project_id", "projects", "id"),
        ("scene_revisions", "scene_id", "visual_scenes", "id"),
        ("media_shots", "media_file_id", "media_files", "id"),
        ("media_keyframes", "media_shot_id", "media_shots", "id"),
        ("scene_assignments", "project_id", "projects", "id"),
        ("scene_assignments", "scene_id", "visual_scenes", "id"),
        ("scene_assignments", "media_shot_id", "media_shots", "id"),
        ("generated_image_variants", "project_id", "projects", "id"),
        ("generated_image_variants", "scene_id", "visual_scenes", "id"),
        ("batch_items", "batch_id", "batch_jobs", "id"),
        ("batch_items", "project_id", "projects", "id"),
        ("avatar_generation_tasks", "avatar_profile_id", "avatar_profiles", "id"),
        ("avatar_clips", "task_id", "avatar_generation_tasks", "id"),
        ("voice_generation_tasks", "voice_profile_id", "voice_profiles", "id"),
    )
    tables = {
        row[0]
        for row in connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    for child, child_column, parent, parent_column in relationships:
        if child not in tables or parent not in tables:
            continue
        key = f"{child}_{child_column}_{parent}"
        for operation in ("INSERT", "UPDATE OF " + child_column):
            suffix = "insert" if operation == "INSERT" else "update"
            connection.exec_driver_sql(
                f"""
                CREATE TRIGGER IF NOT EXISTS fk_{key}_{suffix}
                BEFORE {operation} ON {child}
                FOR EACH ROW
                WHEN NEW.{child_column} IS NOT NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM {parent} WHERE {parent_column} = NEW.{child_column}
                  )
                BEGIN
                    SELECT RAISE(ABORT, 'referential integrity: {child}.{child_column}');
                END
                """
            )


_LIST_SOURCES = {
    "voice_generation_tasks": ("voice", "books", "productions"),
    "video_productions": ("voice", "books", "productions"),
    "shot_books": ("books", "productions"),
    "shot_media_batches": ("books", "productions"),
    "video_plans": ("voice",),
    "video_transcript_segments": ("voice",),
    "voice_profiles": ("voice",),
    "cloud_voice_batches": ("voice",),
}


def _install_segment_counts(connection) -> None:
    # Rebuild only during migration or recovery. Triggers share the writer transaction,
    # including cloud results, local re-segmentation and rollbacks.
    connection.exec_driver_sql("DELETE FROM voice_segment_counts")
    connection.exec_driver_sql("""
        INSERT INTO voice_segment_counts(plan_id, total, done)
        SELECT plan_id, COUNT(*), COUNT(audio_path) FROM video_transcript_segments GROUP BY plan_id
    """)
    remove = """
        UPDATE voice_segment_counts SET total=total-1, done=done-(OLD.audio_path IS NOT NULL)
        WHERE plan_id=OLD.plan_id;
        DELETE FROM voice_segment_counts WHERE plan_id=OLD.plan_id AND total=0;
    """
    add = """
        INSERT INTO voice_segment_counts(plan_id,total,done) VALUES(NEW.plan_id,1,NEW.audio_path IS NOT NULL)
        ON CONFLICT(plan_id) DO UPDATE SET total=total+1, done=done+excluded.done;
    """
    for operation, sql in (("INSERT", add), ("DELETE", remove), ("UPDATE OF plan_id, audio_path", remove + add)):
        connection.exec_driver_sql(f"""
            CREATE TRIGGER IF NOT EXISTS segment_counts_{operation.split()[0]}
            AFTER {operation} ON video_transcript_segments BEGIN {sql} END
        """)


def _install_list_state(connection) -> None:
    connection.exec_driver_sql("""
        CREATE INDEX IF NOT EXISTS ix_shot_jobs_batch_started
        ON shot_image_jobs(batch_id, started_at) WHERE started_at > 0
    """)
    _install_segment_counts(connection)
    connection.exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS list_state (
            id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL,
            voice INTEGER DEFAULT 0, books INTEGER DEFAULT 0, productions INTEGER DEFAULT 0,
            clean INTEGER DEFAULT 1
        )
    """)
    connection.exec_driver_sql("INSERT OR IGNORE INTO list_state(id,identity) VALUES(1,hex(randomblob(16)))")
    connection.exec_driver_sql("UPDATE list_state SET voice=voice+1, books=books+1, productions=productions+1")
    for op in ("INSERT", "DELETE", "UPDATE OF batch_id, started_at"):
        name = op.split()[0]
        connection.exec_driver_sql(f"""
            CREATE TRIGGER IF NOT EXISTS revision_jobs_{name} AFTER {op} ON shot_image_jobs
            BEGIN UPDATE list_state SET productions=productions+1 WHERE id=1; END
        """)
    for table, domains in _LIST_SOURCES.items():
        changes = ", ".join(f"{key}={key}+1" for key in domains)
        for operation in ("INSERT", "UPDATE", "DELETE"):
            connection.exec_driver_sql(f"""
                CREATE TRIGGER IF NOT EXISTS revision_{table}_{operation} AFTER {operation} ON {table}
                BEGIN UPDATE list_state SET {changes} WHERE id=1; END
            """)


def _ready_schema(connection) -> bool:
    objects = set(connection.exec_driver_sql("SELECT name FROM sqlite_schema").scalars())
    required = {"schema_migrations", "list_state", "ix_shot_jobs_batch_started",
                "video_production_link_excel", "video_production_voice_status", "video_production_batch_status"}
    required.update(f"segment_counts_{op}" for op in ("INSERT", "UPDATE", "DELETE"))
    required.update(f"revision_jobs_{op}" for op in ("INSERT", "UPDATE", "DELETE"))
    required.update(f"fk_voice_generation_tasks_voice_profile_id_voice_profiles_{op}" for op in ("insert", "update"))
    required.update(f"revision_{table}_{op}" for table in _LIST_SOURCES for op in ("INSERT", "UPDATE", "DELETE"))
    if not required.union(SQLModel.metadata.tables).issubset(objects):
        return False
    if connection.exec_driver_sql("SELECT MAX(version) FROM schema_migrations").scalar() != LATEST_SCHEMA_VERSION:
        return False
    return connection.exec_driver_sql("SELECT clean FROM list_state WHERE id=1").scalar() == 1


def mark_shutdown(clean: bool) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("UPDATE list_state SET clean=? WHERE id=1", (int(clean),))


def _enable_local_wal() -> None:
    # WAL requires shared memory on a local filesystem. Skip network and removable drives.
    if os.name != "nt" or not engine.url.database or engine.url.database == ":memory:":
        return
    import ctypes
    from sqlalchemy.exc import OperationalError

    path = _engine_database_path().resolve()
    if not path.anchor or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
        return
    try:
        with engine.connect() as connection:
            mode = connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar()
            if mode != "wal":
                logging.getLogger(__name__).warning("SQLite retained journal mode %s", mode)
    except OperationalError:
        logging.getLogger(__name__).warning("Could not switch SQLite to WAL", exc_info=True)


def create_db_and_tables() -> None:
    _apply_migrations(backup=True)
    _enable_local_wal()


def _engine_database_path() -> Path:
    database = engine.url.database
    return Path(database).resolve() if database else DATABASE_PATH.resolve()


def _backup_database_before_migration() -> Path | None:
    database_path = _engine_database_path()
    if not database_path.is_file() or database_path.stat().st_size == 0:
        return None
    with closing(sqlite3.connect(database_path)) as connection:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        current_version = (
            int(
                connection.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                ).fetchone()[0]
            )
            if table
            else 0
        )
        if current_version >= LATEST_SCHEMA_VERSION:
            return None
        backup_dir = database_path.parent / ".backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = backup_dir / f"{database_path.stem}-schema-{current_version}-{timestamp}.db"
        with closing(sqlite3.connect(backup_path)) as backup:
            connection.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError(f"Database backup failed integrity check: {backup_path}")
    return backup_path


def _validate_database(connection) -> None:
    integrity = connection.exec_driver_sql("PRAGMA integrity_check").scalars().all()
    if integrity != ["ok"]:
        raise RuntimeError(f"Database integrity check failed: {integrity}")
    violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchmany(10)
    if violations:
        raise RuntimeError(f"Database foreign key check failed: {violations}")
    version = connection.exec_driver_sql(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
    ).scalar_one()
    if int(version) != LATEST_SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version is {version}, expected {LATEST_SCHEMA_VERSION}"
        )


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
