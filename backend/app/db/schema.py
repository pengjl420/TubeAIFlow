"""Database schema baseline, triggers, seeders, and idempotent post-v43 upgrades.

Historical v1–v42 tables (retired projects/styles/avatars/media pipelines) were
removed once the current product baseline had no legacy user databases to migrate.
"""

from __future__ import annotations

from sqlalchemy import inspect
from sqlmodel import SQLModel

from app.infrastructure.video_production_triggers import install_video_production_triggers
from app.shared.time import utc_now_iso

LATEST_SCHEMA_VERSION = 80
BASELINE_SCHEMA_VERSION = 43

_COMPUTE_POWER_CONFLICT_TRIGGER = """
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
"""

_LIST_SOURCES = {
    "voice_generation_tasks": ("voice", "books", "productions"),
    "video_productions": ("voice", "books", "productions"),
    "shot_books": ("books", "productions"),
    "shot_media_batches": ("books", "productions"),
    "storyboard_generation_tasks": ("books", "productions"),
    "channels": ("voice",),
    "video_plans": ("voice",),
    "video_transcript_segments": ("voice",),
    "voice_profiles": ("voice",),
    "cloud_voice_batches": ("voice",),
}


def _columns(connection, table: str) -> set[str]:
    return {column["name"] for column in inspect(connection).get_columns(table)}


def seed_standard_prompts(connection) -> None:
    from app.models.video_plan import DEFAULT_TRANSCRIPT_PROMPT, TRANSCRIPT_PROMPT_KEY

    connection.exec_driver_sql(
        "INSERT INTO standard_prompts (key, title, content, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(key) DO NOTHING",
        (TRANSCRIPT_PROMPT_KEY, "逐字稿分段", DEFAULT_TRANSCRIPT_PROMPT, utc_now_iso()),
    )


def seed_standard_prompt_categories(connection) -> None:
    connection.exec_driver_sql(
        "INSERT OR IGNORE INTO standard_prompt_categories (id, name, position) VALUES (?, ?, ?)",
        [("voice", "配音", 0), ("storyboard", "分镜", 1), ("visual", "视觉生成", 2)],
    )
    connection.exec_driver_sql("UPDATE standard_prompts SET category_id = 'voice' WHERE category_id IS NULL")


def install_referential_integrity_triggers(connection) -> None:
    """Protect active foreign-key relationships that SQLite ALTER TABLE could not add natively."""
    tables = {
        row[0]
        for row in connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    child, child_column, parent, parent_column = (
        "voice_generation_tasks",
        "voice_profile_id",
        "voice_profiles",
        "id",
    )
    if child not in tables or parent not in tables:
        return
    key = f"{child}_{child_column}_{parent}"
    for operation in ("INSERT", f"UPDATE OF {child_column}"):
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


def _install_segment_counts(connection) -> None:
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


def install_list_state(connection) -> None:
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


def ready_schema(connection) -> bool:
    objects = set(connection.exec_driver_sql("SELECT name FROM sqlite_schema").scalars())
    required = {
        "schema_migrations",
        "list_state",
        "ix_shot_jobs_batch_started",
        "compute_power_schedule_time_conflict",
        "video_production_link_excel",
        "video_production_voice_status",
        "video_production_batch_status",
    }
    required.update(f"segment_counts_{op}" for op in ("INSERT", "UPDATE", "DELETE"))
    required.update(f"revision_jobs_{op}" for op in ("INSERT", "UPDATE", "DELETE"))
    required.update(f"fk_voice_generation_tasks_voice_profile_id_voice_profiles_{op}" for op in ("insert", "update"))
    required.update(f"revision_{table}_{op}" for table in _LIST_SOURCES for op in ("INSERT", "UPDATE", "DELETE"))
    if not required.union(SQLModel.metadata.tables).issubset(objects):
        return False
    if connection.exec_driver_sql("SELECT MAX(version) FROM schema_migrations").scalar() != LATEST_SCHEMA_VERSION:
        return False
    return connection.exec_driver_sql("SELECT clean FROM list_state WHERE id=1").scalar() == 1


def _migrate_output_archives(connection) -> None:
    for table in ("shot_image_jobs", "shot_media_batches", "book_asset_images"):
        if "archive_name" not in _columns(connection, table):
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN archive_name VARCHAR NOT NULL DEFAULT ''")
    for table, field in (("shot_books", "workbook_sha256"), ("shot_media_batches", "request_id")):
        if field not in _columns(connection, table):
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {field} VARCHAR")
        connection.exec_driver_sql(f"CREATE UNIQUE INDEX IF NOT EXISTS ix_{table}_{field} ON {table} ({field})")


def _apply_version_step(connection, version: int) -> None:
    if version == 44:
        _migrate_output_archives(connection)
    elif version == 45:
        cols = _columns(connection, "voice_generation_tasks")
        if "subtitle_status" not in cols:
            connection.exec_driver_sql("ALTER TABLE voice_generation_tasks ADD COLUMN subtitle_status VARCHAR")
        if "subtitle_error" not in cols:
            connection.exec_driver_sql("ALTER TABLE voice_generation_tasks ADD COLUMN subtitle_error VARCHAR")
    elif version == 46:
        if "enforce_segment_limits" not in _columns(connection, "video_plans"):
            connection.exec_driver_sql(
                "ALTER TABLE video_plans ADD COLUMN enforce_segment_limits BOOLEAN NOT NULL DEFAULT 0"
            )
    elif version == 47:
        if "dispatch_retries" not in _columns(connection, "shot_image_jobs"):
            connection.exec_driver_sql(
                "ALTER TABLE shot_image_jobs ADD COLUMN dispatch_retries INTEGER NOT NULL DEFAULT 0"
            )
    elif version == 48:
        SQLModel.metadata.tables["standard_prompt_categories"].create(connection, checkfirst=True)
        if "category_id" not in _columns(connection, "standard_prompts"):
            connection.exec_driver_sql(
                "ALTER TABLE standard_prompts ADD COLUMN category_id VARCHAR REFERENCES standard_prompt_categories (id)"
            )
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_standard_prompts_category_id ON standard_prompts (category_id)"
        )
        seed_standard_prompt_categories(connection)
    elif version == 49:
        cols = _columns(connection, "shot_image_jobs")
        for name, definition in (
            ("remote_missing_since", "FLOAT NOT NULL DEFAULT 0"),
            ("generation_retries", "INTEGER NOT NULL DEFAULT 0"),
            ("archive_retries", "INTEGER NOT NULL DEFAULT 0"),
            ("archive_attempt", "INTEGER NOT NULL DEFAULT 0"),
            ("remote_cancel_requested", "BOOLEAN NOT NULL DEFAULT 0"),
        ):
            if name not in cols:
                connection.exec_driver_sql(f"ALTER TABLE shot_image_jobs ADD COLUMN {name} {definition}")
        connection.exec_driver_sql(
            "UPDATE shot_image_jobs SET next_check = 1 WHERE status = 'waiting_download'"
        )
    elif version == 50:
        if "remote_cancel_requested" not in _columns(connection, "shot_image_jobs"):
            connection.exec_driver_sql(
                "ALTER TABLE shot_image_jobs ADD COLUMN remote_cancel_requested BOOLEAN NOT NULL DEFAULT 0"
            )
    else:
        _upgrade_52_to_59(connection, version)


def _upgrade_52_to_59(connection, version: int) -> None:
    if version == 52:
        for table, column, definition in (
            ("shot_books", "archive_name", "VARCHAR NOT NULL DEFAULT ''"),
            ("shot_image_jobs", "remote_elapsed_ms", "INTEGER"),
        ):
            if column not in _columns(connection, table):
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    elif version == 53:
        if "voice_task_id" not in _columns(connection, "shot_books"):
            connection.exec_driver_sql(
                "ALTER TABLE shot_books ADD COLUMN voice_task_id VARCHAR "
                "REFERENCES voice_generation_tasks (id) ON DELETE SET NULL"
            )
    elif version == 54:
        if "display_name" not in _columns(connection, "voice_generation_tasks"):
            connection.exec_driver_sql("ALTER TABLE voice_generation_tasks ADD COLUMN display_name VARCHAR")
    elif version == 55:
        SQLModel.metadata.tables["cloud_gpu_instances"].create(connection, checkfirst=True)
    elif version == 56:
        if "cloud_config_json" not in _columns(connection, "voice_generation_tasks"):
            connection.exec_driver_sql(
                "ALTER TABLE voice_generation_tasks ADD COLUMN cloud_config_json VARCHAR NOT NULL DEFAULT ''"
            )
        SQLModel.metadata.tables["cloud_voice_batches"].create(connection, checkfirst=True)
        if "voice_audio_sha256" not in _columns(connection, "shot_media_batches"):
            connection.exec_driver_sql(
                "ALTER TABLE shot_media_batches ADD COLUMN voice_audio_sha256 VARCHAR NOT NULL DEFAULT ''"
            )
    elif version == 57:
        SQLModel.metadata.tables["youtube_download_tasks"].create(connection, checkfirst=True)
    elif version == 58:
        cols = _columns(connection, "youtube_download_tasks")
        for name in ("started_at", "finished_at", "output_filename"):
            if name not in cols:
                connection.exec_driver_sql(f"ALTER TABLE youtube_download_tasks ADD COLUMN {name} VARCHAR")
    elif version == 59:
        if "published_filename" not in _columns(connection, "youtube_download_tasks"):
            connection.exec_driver_sql("ALTER TABLE youtube_download_tasks ADD COLUMN published_filename VARCHAR")
    else:
        _upgrade_60_onward(connection, version)


def _upgrade_60_onward(connection, version: int) -> None:
    if version == 60:
        if "position" not in _columns(connection, "standard_prompts"):
            connection.exec_driver_sql(
                "ALTER TABLE standard_prompts ADD COLUMN position INTEGER NOT NULL DEFAULT 0"
            )
        connection.exec_driver_sql("""
            WITH ordered AS (
                SELECT key, ROW_NUMBER() OVER (ORDER BY key) - 1 AS position FROM standard_prompts
            )
            UPDATE standard_prompts
            SET position = (SELECT position FROM ordered WHERE ordered.key = standard_prompts.key)
        """)
    elif version == 61:
        SQLModel.metadata.tables["video_productions"].create(connection, checkfirst=True)
        SQLModel.metadata.tables["video_production_events"].create(connection, checkfirst=True)
    elif version == 62:
        for table in ("video_productions", "voice_generation_tasks"):
            if "release_date" not in _columns(connection, table):
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN release_date VARCHAR")
    elif version == 63:
        if "queue_sequence" not in _columns(connection, "shot_media_batches"):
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
    elif version == 64:
        if "release_date" not in _columns(connection, "shot_books"):
            connection.exec_driver_sql("ALTER TABLE shot_books ADD COLUMN release_date VARCHAR")
    elif version == 65:
        connection.exec_driver_sql("DROP INDEX IF EXISTS ix_shot_media_batch_active_port")
        connection.exec_driver_sql("""
            CREATE UNIQUE INDEX ix_shot_media_batch_active_port ON shot_media_batches (port)
            WHERE status IN ('images','videos') AND paused = 0
        """)
    elif version == 67 and "workspace" not in _columns(connection, "voice_generation_tasks"):
        connection.exec_driver_sql("ALTER TABLE voice_generation_tasks ADD COLUMN workspace VARCHAR")
    elif version == 68 and "video_resolution" not in _columns(connection, "shot_books"):
        connection.exec_driver_sql("ALTER TABLE shot_books ADD COLUMN video_resolution VARCHAR NOT NULL DEFAULT ''")

    elif version == 69:
        keys = connection.exec_driver_sql("PRAGMA foreign_key_list(cloud_voice_batches)").all()
        if any(row[2:4] == ("cloud_gpu_instances", "port") for row in keys):
            # SQLite requires rebuilding the table to change an FK. The outer
            # migration transaction also reinstalls the list revision triggers.
            table = SQLModel.metadata.tables["cloud_voice_batches"]
            # Later columns such as v76 preparing use their server defaults on rebuild.
            existing = _columns(connection, "cloud_voice_batches")
            columns = ", ".join(column.name for column in table.columns if column.name in existing)
            connection.exec_driver_sql(
                f"CREATE TEMP TABLE voice_batches_v68 AS SELECT {columns} FROM cloud_voice_batches"
            )
            table.drop(connection)
            table.create(connection)
            connection.exec_driver_sql(
                f"INSERT INTO cloud_voice_batches ({columns}) SELECT {columns} FROM temp.voice_batches_v68"
            )
            connection.exec_driver_sql("DROP TABLE temp.voice_batches_v68")
    elif version == 70 and "low_cpu" not in _columns(connection, "shot_media_batches"):
        connection.exec_driver_sql("ALTER TABLE shot_media_batches ADD COLUMN low_cpu BOOLEAN")
    elif version == 71:
        columns = _columns(connection, "shot_media_batches")
        for name in ("merge_method", "merge_reason"):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE shot_media_batches ADD COLUMN {name} VARCHAR")
        # pending_export_cleanup is created by metadata.create_all in this transaction.
    elif version == 72 and inspect(connection).has_table("shot_media_batches"):
        # Video batches wait behind all runnable images without reserving the port.
        connection.exec_driver_sql("DROP INDEX IF EXISTS ix_shot_media_batch_active_port")
        connection.exec_driver_sql("""
            CREATE UNIQUE INDEX ix_shot_media_batch_active_port ON shot_media_batches (port)
            WHERE status = 'images' AND paused = 0
        """)

    elif version == 73 and inspect(connection).has_table("shot_image_jobs"):
        columns = _columns(connection, "shot_image_jobs")
        for name in ("remote_client_id", "remote_output_node"):
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE shot_image_jobs ADD COLUMN {name} VARCHAR NOT NULL DEFAULT ''")

    elif version == 74:
        if inspect(connection).has_table("cloud_tts_tests") and "missing_since" not in _columns(connection, "cloud_tts_tests"):
            connection.exec_driver_sql("ALTER TABLE cloud_tts_tests ADD COLUMN missing_since FLOAT NOT NULL DEFAULT 0")

    elif version == 76:
        for table in ("cloud_voice_batches", "cloud_tts_tests"):
            if inspect(connection).has_table(table) and "preparing" not in _columns(connection, table):
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN preparing BOOLEAN NOT NULL DEFAULT 0")

    elif version == 77 and inspect(connection).has_table("voice_generation_tasks"):
        # Cloud Qwen tail-sharing marks both the primary and peer tasks running together.
        # Scope the legacy single-running constraint to local tasks only.
        connection.exec_driver_sql("DROP INDEX IF EXISTS uq_voice_generation_tasks_running")
        connection.exec_driver_sql("""
            CREATE UNIQUE INDEX uq_voice_generation_tasks_running ON voice_generation_tasks (status)
            WHERE status = 'running' AND cloud_config_json = ''
        """)

    elif version == 78 and inspect(connection).has_table("standard_prompts"):
        if "usage_notes" not in _columns(connection, "standard_prompts"):
            connection.exec_driver_sql(
                "ALTER TABLE standard_prompts ADD COLUMN usage_notes VARCHAR NOT NULL DEFAULT ''"
            )

    elif version == 79:
        SQLModel.metadata.tables["storyboard_generation_tasks"].create(connection, checkfirst=True)

    elif version == 80:
        for table_name in ("channels", "channel_prompts", "channel_topics"):
            SQLModel.metadata.tables[table_name].create(connection, checkfirst=True)
        for table_name in ("voice_generation_tasks", "video_plans"):
            if inspect(connection).has_table(table_name):
                if "channel_id" not in _columns(connection, table_name):
                    connection.exec_driver_sql(
                        f"ALTER TABLE {table_name} ADD COLUMN channel_id VARCHAR REFERENCES channels (id) ON DELETE SET NULL"
                    )
                connection.exec_driver_sql(
                    f"CREATE INDEX IF NOT EXISTS ix_{table_name}_channel_id ON {table_name} (channel_id)"
                )
        if inspect(connection).has_table("storyboard_generation_tasks"):
            cols = _columns(connection, "storyboard_generation_tasks")
            for name, definition in (
                ("channel_id", "VARCHAR REFERENCES channels (id) ON DELETE SET NULL"),
                ("stage1_provider", "VARCHAR NOT NULL DEFAULT 'upload'"),
                ("auto_continue_deepseek", "BOOLEAN NOT NULL DEFAULT 1"),
                ("stage1_attempts", "INTEGER NOT NULL DEFAULT 0"),
                ("stage1_session_id", "VARCHAR"),
                ("stage1_summary_json", "VARCHAR"),
            ):
                if name not in cols:
                    connection.exec_driver_sql(
                        f"ALTER TABLE storyboard_generation_tasks ADD COLUMN {name} {definition}"
                    )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_storyboard_tasks_channel_id "
                "ON storyboard_generation_tasks (channel_id)"
            )


def bootstrap_or_upgrade(connection, *, target_version: int, validate_fn) -> None:
    """Create the current baseline schema on empty DBs or apply incremental v44–v76 steps."""
    if target_version < BASELINE_SCHEMA_VERSION:
        raise ValueError(
            f"Legacy schema targets below v{BASELINE_SCHEMA_VERSION} are no longer supported "
            f"(requested v{target_version})"
        )
    empty = not connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' LIMIT 1"
    ).first()
    connection.exec_driver_sql(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at VARCHAR NOT NULL)"
    )
    applied = {
        row[0]
        for row in connection.exec_driver_sql("SELECT version FROM schema_migrations").fetchall()
    }
    if max(applied, default=0) > target_version:
        raise RuntimeError("Database schema is newer than this version of TubeAiFolw")

    if empty:
        SQLModel.metadata.create_all(connection)
        seed_standard_prompts(connection)
        if target_version >= 48:
            seed_standard_prompt_categories(connection)
        connection.exec_driver_sql(_COMPUTE_POWER_CONFLICT_TRIGGER)
        versions_to_mark = range(BASELINE_SCHEMA_VERSION, target_version + 1)
        connection.exec_driver_sql(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            [(version, utc_now_iso()) for version in versions_to_mark],
        )
        applied = set(versions_to_mark)
    else:
        if max(applied, default=0) < BASELINE_SCHEMA_VERSION:
            raise RuntimeError(
                f"Legacy database schema v{max(applied, default=0)} is below the supported "
                f"baseline v{BASELINE_SCHEMA_VERSION} and cannot be migrated automatically"
            )
        for version in range(BASELINE_SCHEMA_VERSION, target_version + 1):
            if version in applied:
                continue
            _apply_version_step(connection, version)
            connection.exec_driver_sql(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, utc_now_iso()),
            )

    if target_version == LATEST_SCHEMA_VERSION:
        SQLModel.metadata.create_all(connection)
        connection.exec_driver_sql(_COMPUTE_POWER_CONFLICT_TRIGGER)
        install_video_production_triggers(connection)
        install_referential_integrity_triggers(connection)
        install_list_state(connection)
        validate_fn(connection)
