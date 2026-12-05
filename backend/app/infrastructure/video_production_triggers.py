def install_video_production_triggers(connection) -> None:
    timestamp = "strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')"
    for table, field, stage in (
        ("voice_generation_tasks", "voice_task_id", "voice"),
        ("shot_media_batches", "batch_id", "batch"),
    ):
        status = "NEW.status"
        changed = "OLD.status <> NEW.status"
        if stage == "batch":
            status = "CASE WHEN NEW.paused THEN 'paused' ELSE NEW.status END"
            changed += " OR OLD.paused <> NEW.paused"
        connection.exec_driver_sql(f"""
            CREATE TRIGGER IF NOT EXISTS video_production_{stage}_status
            AFTER UPDATE ON {table} WHEN {changed}
            BEGIN
                INSERT INTO video_production_events (production_id, stage, action, source, note, created_at)
                SELECT id, '{stage}', {status}, 'auto', NEW.id, {timestamp}
                FROM video_productions WHERE {field} = NEW.id;
                UPDATE video_productions SET updated_at = {timestamp} WHERE {field} = NEW.id;
            END
        """)
    connection.exec_driver_sql(f"""
        CREATE TRIGGER IF NOT EXISTS video_production_link_excel
        AFTER INSERT ON shot_books
        BEGIN
            INSERT INTO video_production_events (production_id, stage, action, source, note, created_at)
            SELECT id, 'excel', 'linked', 'auto', NEW.id, {timestamp}
            FROM video_productions WHERE voice_task_id = NEW.voice_task_id
                AND book_id IS NULL AND published_at IS NULL;
            UPDATE video_productions SET book_id = NEW.id, updated_at = {timestamp}
            WHERE voice_task_id = NEW.voice_task_id AND book_id IS NULL AND published_at IS NULL;
        END
    """)

