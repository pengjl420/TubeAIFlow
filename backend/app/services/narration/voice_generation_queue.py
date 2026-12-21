import re
import logging
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import case, func
from sqlalchemy.orm import defer
from sqlmodel import Session, select

from app.database import engine
from app.infrastructure.platform_support import canonical_system_prefix
from app.config import get_settings, use_settings_snapshot
from app.infrastructure import process_runner as task_control
from app.infrastructure.atomic_files import write_text_atomic
from app.infrastructure.file_storage import ensure_inside_workspace
from app.infrastructure.logging_config import task_log_context
from app.infrastructure.output_names import INVALID_FILENAME, WINDOWS_RESERVED_NAMES, new_record_id, without_video_extension
from app.infrastructure.recycle_bin import move_existing_to_recycle_bin
from app.models.narration import VoiceProfile
from app.models.channel import Channel
from app.models.cloud_voice_batch import CloudVoiceBatch
from app.models.video_plan import VideoPlan, VideoTranscriptSegment, VoiceSegmentCount
from app.models.video_production import VideoProduction, VideoProductionEvent
from app.models.voice_generation import VoiceGenerationTask
from app.services import cloud_gpu
from app.services.narration import cloud_voice, forced_subtitles, tts_service, voice_profile_service
from app.services.narration.transcript_segments import plan_transcript, split_transcript_lines
from app.services.narration.output_paths import resolve_task_workspace, voice_output_directory
from app.services.narration.tts_checkpoint import checkpoint_durations
from app.shared.time import elapsed_seconds, utc_now_iso


logger = logging.getLogger(__name__)
_queue_state_lock = threading.Lock()
_wake_event = threading.Event()


def normalize_output_filename(value: str) -> str:
    filename = str(value or "").strip()
    if not filename:
        raise ValueError("请输入输出音频文件名称")
    if INVALID_FILENAME.search(filename):
        raise ValueError("输出文件名包含不支持的字符")
    filename = without_video_extension(filename)
    stem = filename[:-4] if filename.lower().endswith(".wav") else filename
    if not stem.strip(" .") or stem.endswith((" ", ".")):
        raise ValueError("输出文件名不能为空或以空格、句点结尾")
    if not filename.lower().endswith(".wav"):
        filename += ".wav"
    if len(filename.encode("utf-16-le")) // 2 > 200:
        raise ValueError("输出文件名不能超过 200 个字符")
    if stem.split(".", 1)[0].rstrip().upper() in WINDOWS_RESERVED_NAMES:
        raise ValueError("输出文件名是系统保留名称")
    return filename


def task_workspace(task: VoiceGenerationTask) -> Path:
    return resolve_task_workspace(task, get_settings().workspace_dir)


def enqueue(
    session: Session, *, voice_profile_id: str, text: str, output_filename: str,
    plan: VideoPlan | None = None,
    cloud_port: int | None = None,
    track_production: bool = True,
    release_date: str | None = None,
) -> VoiceGenerationTask:
    content = text.strip()
    if not content:
        raise ValueError("请输入需要生成配音的文本")
    with _queue_state_lock:
        if plan:
            if plan in session.new:
                # Insert the new plan before autoflush writes its segments, under the queue lock.
                session.flush([plan])
            existing = session.exec(select(VoiceGenerationTask).where(VoiceGenerationTask.plan_id == plan.id)).first()
            if existing:
                return existing
        profile = voice_profile_service.get_profile(session, voice_profile_id.strip())
        if not profile:
            raise ValueError("参考音色不存在，请选择有效音色")
        if plan:
            # Plans predate Qwen tempo. Freeze the current voice setting at enqueue time.
            config = voice_profile_service.load_profile_config(profile)
            profile = _plan_voice(plan, qwen_speed=voice_profile_service.profile_qwen_speed(config))
        if not Path(profile.reference_audio_path).is_file():
            raise ValueError("所选参考音色的音频文件不存在")
        last_sequence = session.exec(select(func.max(VoiceGenerationTask.queue_sequence))).one()
        task = VoiceGenerationTask(
            id=new_record_id(session, VoiceGenerationTask),
            plan_id=plan.id if plan else None,
            channel_id=plan.channel_id if plan else None,
            voice_profile_id=profile.id,
            voice_profile_name=profile.name,
            text=content,
            output_filename=normalize_output_filename(output_filename),
            workspace=str(get_settings().workspace_dir.resolve()),
            queue_sequence=int(last_sequence or 0) + 1,
            release_date=None if track_production else release_date,
        )
        if cloud_port is not None:
            if plan is None:
                raise ValueError("云端配音需要逐字稿分段计划")
            task.cloud_config_json = cloud_voice.snapshot(session, task, plan, profile, cloud_port)
        session.add(task)
        if track_production:
            session.flush([task])
            record = VideoProduction(
                id=new_record_id(session, VideoProduction),
                title=plan.title if plan else Path(task.output_filename).stem,
                voice_task_id=task.id,
                release_date=release_date,
                created_at=task.created_at,
                updated_at=task.created_at,
            )
            session.add(record)
            session.flush([record])
            session.add(VideoProductionEvent(
                production_id=record.id, stage="voice", action="queued", source="auto", note=task.id,
            ))
        session.commit()
        session.refresh(task)
    with task_log_context(task.id):
        count = len(plan_segments(session, plan.id)) if plan else len(split_transcript_lines(content))
        logger.info("Voice generation queued: segments=%s", count)
    return task


def _plan_voice(plan: VideoPlan, *, qwen_speed: float = 1.0) -> VoiceProfile:
    return VoiceProfile(
        id=plan.voice_profile_id,
        name=plan.voice_profile_name,
        reference_audio_path=plan.reference_audio_path,
        config_json=json.dumps({
            "tts_engine": plan.tts_engine,
            "language": plan.language,
            "reference_audio_text": plan.reference_audio_text,
            "cosyvoice_speed": plan.cosyvoice_speed,
            "qwen_speed": qwen_speed,
        }, ensure_ascii=False),
    )


def plan_segments(session: Session, plan_id: str) -> list[VideoTranscriptSegment]:
    return list(session.exec(
        select(VideoTranscriptSegment)
        .where(VideoTranscriptSegment.plan_id == plan_id)
        .order_by(VideoTranscriptSegment.position)
    ).all())


def _segments_for_generation(session: Session, plan: VideoPlan) -> list[VideoTranscriptSegment]:
    segments = plan_segments(session, plan.id)
    if segments or not plan.enforce_segment_limits:
        return segments

    texts, _ = plan_transcript(plan.original_transcript)
    for row in segments:
        session.delete(row)
    session.flush()
    segments = [
        VideoTranscriptSegment(plan_id=plan.id, position=index, text=text)
        for index, text in enumerate(texts, start=1)
    ]
    session.add_all(segments)
    session.commit()
    return segments


def clear_segment_outputs(session: Session, task: VoiceGenerationTask) -> None:
    if task.plan_id:
        for segment in plan_segments(session, task.plan_id):
            segment.audio_path = None
            segment.audio_duration = None


def serialize_task(session: Session, task: VoiceGenerationTask) -> dict:
    with task_log_context(task.id):
        queue_position = None
        if task.status == "queued":
            ahead = session.exec(
                select(func.count(VoiceGenerationTask.id)).where(
                    VoiceGenerationTask.status == "queued",
                    VoiceGenerationTask.queue_sequence < task.queue_sequence,
                )
            ).one()
            running = session.exec(
                select(func.count(VoiceGenerationTask.id)).where(
                    VoiceGenerationTask.status == "running"
                )
            ).one()
            queue_position = int(ahead or 0) + int(running or 0) + 1
        data = task.model_dump(exclude={"workspace", "cloud_config_json"})
        production = session.execute(select(VideoProduction.release_date).where(
            VideoProduction.voice_task_id == task.id,
        )).one_or_none()
        if production is not None:
            data["release_date"] = production.release_date
        data["execution"] = "cloud" if task.cloud_config_json else "local"
        if task.cloud_config_json:
            batch = session.exec(select(CloudVoiceBatch).where(
                CloudVoiceBatch.task_id == task.id, CloudVoiceBatch.status.in_(cloud_voice.ACTIVE),
            ).limit(1)).first()
            data["cloud_state"] = batch.status if batch else None
            data["cloud_message"] = batch.error if batch else None
        plan = session.get(VideoPlan, task.plan_id) if task.plan_id else None
        channel = session.get(Channel, task.channel_id) if task.channel_id else None
        data["channel_id"] = task.channel_id
        data["channel_name"] = channel.name if channel else None
        data["video_title"] = plan.title if plan else None
        data["display_name"] = task.display_name or data["video_title"] or task.output_filename
        profile = _plan_voice(plan) if plan else voice_profile_service.get_profile(session, task.voice_profile_id)
        profile_config = voice_profile_service.load_profile_config(profile) if profile else {}
        data["tts_engine"] = str(profile_config.get("tts_engine") or "qwen3_tts")
        data["language"] = voice_profile_service.profile_language(profile_config)
        data["queue_position"] = queue_position
        data["duration_seconds"] = elapsed_seconds(task.started_at, task.finished_at)
        data["audio_url"] = (
            f"/api/tools/voice-generation/tasks/{task.id}/audio" if task.output_path else None
        )
        subtitle_path = spoken_subtitle_path(task)
        data["subtitle_url"] = (
            f"/api/tools/voice-generation/tasks/{task.id}/subtitles"
            if subtitle_path and subtitle_path.is_file() else None
        )
        saved_segments = plan_segments(session, plan.id) if plan else []
        lines = [segment.text for segment in saved_segments] if plan else split_transcript_lines(task.text)
        output_dir = voice_output_directory(task_workspace(task), task.id, task.output_filename)
        manifest_path = output_dir / "segments.json"
        segment_results = []
        if not plan and manifest_path.is_file():
            try:
                loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    segment_results = loaded
            except (OSError, json.JSONDecodeError):
                logger.warning("Cannot read voice generation segment manifest: %s", manifest_path)
        result_by_index = {
            int(item.get("index", 0)): item for item in segment_results if isinstance(item, dict)
        }
        if plan:
            result_by_index = {
                segment.position: {"duration": segment.audio_duration}
                for segment in saved_segments
                if segment.audio_path
            }
        progress = checkpoint_durations(output_dir, len(lines)) if not task.cloud_config_json and task.status != "completed" else None
        stem = Path(task.output_filename).stem
        data["segments"] = [
            {
                "index": index,
                "text": line,
                "filename": f"{stem}_{index:04d}.wav",
                "duration": result_by_index.get(index, {}).get("duration") or (progress or {}).get(index),
                "audio_url": (
                    f"/api/tools/voice-generation/tasks/{task.id}/segments/{index}/audio"
                    if index in result_by_index or index in (progress or {})
                    else None
                ),
            }
            for index, line in enumerate(lines, start=1)
        ]
        data["segment_count"] = len(lines)
        data["completed_segments"] = None
        if task.status != "completed":
            data["completed_segments"] = len(result_by_index) if task.cloud_config_json else (len(progress) if progress is not None else None)
            if data["completed_segments"] is None and task.status == "running" and task.started_at:
                data["completed_segments"] = _completed_segments(output_dir, task.started_at, len(lines))
        return data


def _completed_segments(output_dir: Path, started_at: str, total: int) -> int | None:
    try:
        started = datetime.fromisoformat(started_at)
        if started.tzinfo is None:
            started = started.replace(tzinfo=UTC)
        with (output_dir / "logs" / "tts_progress.json").open(encoding="utf-8") as progress_file:
            # Read the timestamp and JSON from the same snapshot across atomic replacements.
            if os.fstat(progress_file.fileno()).st_mtime < started.timestamp():
                return None
            progress = json.load(progress_file)
    except (OSError, ValueError):
        return None
    if not isinstance(progress, dict) or progress.get("total") != total:
        return None
    completed = progress.get("completed")
    return completed if type(completed) is int and 0 <= completed <= total else None


def task_summaries(session: Session) -> list[dict]:
    task = VoiceGenerationTask
    counts = VoiceSegmentCount
    # Never materialize a plan transcript or a cloud workflow in a list response.
    rows = session.exec(
        select(task, VideoPlan.title, VideoPlan.tts_engine, VideoPlan.language, VoiceProfile,
               VideoProduction.id, VideoProduction.release_date, CloudVoiceBatch.status, CloudVoiceBatch.error,
               counts.total, counts.done, task.cloud_config_json != "",
               case((task.plan_id.is_(None), task.text), else_=""),
               Channel.name)
        .options(defer(task.text, raiseload=True), defer(task.cloud_config_json, raiseload=True))
        .select_from(task)
        .outerjoin(VideoPlan, VideoPlan.id == task.plan_id)
        .outerjoin(Channel, Channel.id == task.channel_id)
        .outerjoin(VoiceProfile, (task.plan_id.is_(None)) & (VoiceProfile.id == task.voice_profile_id))
        .outerjoin(VideoProduction, VideoProduction.voice_task_id == task.id)
        .outerjoin(CloudVoiceBatch, (CloudVoiceBatch.task_id == task.id) & CloudVoiceBatch.status.in_(cloud_voice.ACTIVE))
        .outerjoin(counts, counts.plan_id == task.plan_id)
        .order_by(task.queue_sequence.desc(), task.id)
    ).all()
    running = sum(row[0].status == "running" for row in rows)
    queued = 0
    positions = {}
    for row in reversed(rows):
        item = row[0]
        if item.status == "queued":
            positions.setdefault(item.queue_sequence, running + queued + 1)
            queued += 1
    results = []
    for item, title, tts, language, profile, linked, date, state, error, total, done, cloud, legacy, channel_name in rows:
        config = voice_profile_service.load_profile_config(profile) if profile else {}
        base = f"/api/tools/voice-generation/tasks/{item.id}"
        data = item.model_dump(exclude={"workspace", "cloud_config_json", "text", "output_path"})
        data.update(
            channel_id=item.channel_id,
            channel_name=channel_name,
            video_title=title, display_name=item.display_name or title or item.output_filename,
            release_date=date if linked else item.release_date, execution="cloud" if cloud else "local",
            cloud_state=state, cloud_message=error,
            tts_engine=tts or config.get("tts_engine") or "qwen3_tts",
            language=language or voice_profile_service.profile_language(config),
            queue_position=positions.get(item.queue_sequence) if item.status == "queued" else None,
            duration_seconds=elapsed_seconds(item.started_at, item.finished_at),
            audio_url=f"{base}/audio" if item.output_path else None,
            subtitle_url=f"{base}/subtitles" if item.status == "completed" and item.output_path
            and item.subtitle_status == "ready" else None,
            segment_count=total or len(split_transcript_lines(legacy)),
            completed_segments=None if item.status == "completed" else (done if cloud or done else None),
        )
        results.append(data)
    return results


def list_tasks(session: Session, limit: int = 100) -> list[dict]:
    tasks = session.exec(
        select(VoiceGenerationTask).order_by(VoiceGenerationTask.queue_sequence.desc()).limit(limit)
    ).all()
    return [serialize_task(session, task) for task in tasks]


def spoken_subtitle_path(task: VoiceGenerationTask) -> Path | None:
    if task.status != "completed" or not task.output_path:
        return None
    return Path(task.output_path).with_name(f"{Path(task.output_filename).stem}.spoken.srt")


def generate_task_subtitles(
    session: Session, task: VoiceGenerationTask, mode: forced_subtitles.SubtitleMode
) -> dict:
    with forced_subtitles.alignment_slot():
        with _queue_state_lock:
            current = session.get(VoiceGenerationTask, task.id, populate_existing=True)
            if not current or current.status != "completed" or not current.output_path:
                raise ValueError("请先完成配音生成")
            task = current
            audio_path = Path(task.output_path)
            if not audio_path.is_file():
                raise ValueError("完整配音文件已被移动或删除")
            plan = session.get(VideoPlan, task.plan_id) if task.plan_id else None
            segments = plan_segments(session, plan.id) if plan else []
            profile = voice_profile_service.get_profile(session, task.voice_profile_id) if not plan else None
            language = plan.language if plan else voice_profile_service.profile_language(
                voice_profile_service.load_profile_config(profile) if profile else {}
            )
            stem = Path(task.output_filename).stem
            sources = [
                (audio_path.parent / "segments" / f"{stem}_{index:04d}.wav", text)
                for index, text in (
                    [(segment.position, segment.text) for segment in segments]
                    if segments else enumerate(split_transcript_lines(task.text), start=1)
                )
            ]
            for i, segment in enumerate(segments):
                if segment.audio_path and Path(segment.audio_path).parent.name == "aligned-segments":
                    sources[i] = (Path(segment.audio_path), segment.text)
            pauses = tts_service.load_segment_pauses(audio_path.parent, len(sources))
            if not sources or any(not path.is_file() for path, _ in sources):
                # Older jobs can have only a merged WAV. The same per-input limit applies.
                if forced_subtitles.audio_duration(audio_path) > forced_subtitles.MAX_AUDIO_SECONDS:
                    raise ValueError("分段音频缺失，且完整音频超过 5 分钟，请重新生成配音")
                sources = [(audio_path, task.text)]
                pauses = None
            task_id = task.id
            session.rollback()
        kwargs = {"pauses": pauses} if pauses and any(pauses) else {}
        content = forced_subtitles.generate_srt(
            sources, mode, forced_subtitles.LANGUAGES.get(language, "Chinese"), **kwargs
        )
        filename = f"{stem}.{mode}.srt"
        with _queue_state_lock:
            if not session.get(VoiceGenerationTask, task_id) or not audio_path.is_file():
                raise ValueError("对齐期间配音文件已被移动或删除")
            write_text_atomic(audio_path.with_name(filename), content)
            if mode == "spoken":
                task.updated_at = utc_now_iso()
                task.subtitle_status = "ready"
                task.subtitle_error = None
                session.commit()
        if mode == "spoken":
            from app.services import storyboard_task_service

            storyboard_task_service.maybe_enqueue_stage1_for_voice(task_id)
        return {"filename": filename, "content": content}


def pause_task(session: Session, task: VoiceGenerationTask) -> VoiceGenerationTask:
    with task_log_context(task.id):
        with _queue_state_lock:
            session.refresh(task)
            if task.status not in {"queued", "running"}:
                raise ValueError("只有排队中或生成中的任务可以暂停")
            was_running = task.status == "running"
            task.status = "paused"
            task.updated_at = utc_now_iso()
            session.add(task)
            session.commit()
            session.refresh(task)
        if was_running:
            task_control.cancel(_runtime_id(task.id))
        logger.info("Voice generation paused")
        return task


def resume_task(session: Session, task: VoiceGenerationTask) -> VoiceGenerationTask:
    with task_log_context(task.id):
        with _queue_state_lock:
            session.refresh(task)
            if task.status not in {"paused", "failed"}:
                raise ValueError("只有已暂停或失败的任务可以继续")
            last_sequence = session.exec(select(func.max(VoiceGenerationTask.queue_sequence))).one()
            task.status = "queued"
            task.queue_sequence = int(last_sequence or 0) + 1
            task.started_at = None
            task.finished_at = None
            task.error_message = None
            task.updated_at = utc_now_iso()
            session.add(task)
            session.commit()
            session.refresh(task)
        logger.info("Voice generation resumed and requeued")
        return task


def delete_task(session: Session, task: VoiceGenerationTask) -> list[str]:
    with task_log_context(task.id):
        with _queue_state_lock:
            if task.cloud_config_json:
                cloud_gpu.lock_database(session)
            session.refresh(task)
            if task.status == "running" or task_control.status(_runtime_id(task.id))["running"]:
                raise ValueError("任务进程尚未停止，请先暂停并等待片刻后再删除")
            if task.cloud_config_json and session.exec(select(CloudVoiceBatch.id).where(
                CloudVoiceBatch.task_id == task.id, CloudVoiceBatch.status.in_(cloud_voice.ACTIVE[1:]),
            ).limit(1)).first() is not None:
                raise ValueError("仍有已提交或待归档的云端批次，请等待原任务结束")
            workspace = task_workspace(task)
            output_dir = voice_output_directory(workspace, task.id, task.output_filename).absolute()
            root = workspace.absolute() / "voice_generations"
            checked = ensure_inside_workspace(output_dir, root)
            ensure_inside_workspace(checked, workspace)
            if checked != canonical_system_prefix(output_dir) or checked == root.resolve():
                raise ValueError("配音目录不能通过链接指向其他位置")
            recycled = move_existing_to_recycle_bin([output_dir])
            clear_segment_outputs(session, task)
            session.delete(task)
            session.commit()
        logger.info("Voice generation deleted")
        return recycled


def recover_interrupted_tasks(session: Session) -> int:
    tasks = list(
        session.exec(
            select(VoiceGenerationTask).where(VoiceGenerationTask.status == "running", VoiceGenerationTask.cloud_config_json == "")
        ).all()
    )
    now = utc_now_iso()
    for task in tasks:
        task.status = "queued"
        task.started_at = None
        task.error_message = "后端重启，任务已自动重新排队"
        task.updated_at = now
        session.add(task)
        with task_log_context(task.id):
            logger.warning("Voice generation interrupted by restart; requeued")
    if tasks:
        session.commit()
    return len(tasks)


def process_next_task(stop: threading.Event | None = None) -> bool:
    with Session(engine) as session:
        with _queue_state_lock:
            task = session.exec(
                select(VoiceGenerationTask)
                .where(VoiceGenerationTask.status == "queued", VoiceGenerationTask.cloud_config_json == "")
                .order_by(VoiceGenerationTask.queue_sequence, VoiceGenerationTask.created_at)
            ).first()
            if not task:
                return False
            cloud_gpu.lock_database(session)
            session.refresh(task)
            if task.status != "queued" or task.cloud_config_json:
                return False
            now = utc_now_iso()
            task.status = "running"
            task.attempt_count += 1
            task.started_at = now
            task.updated_at = now
            task.error_message = None
            session.add(task)
            session.commit()
            task_id = task.id
        with task_log_context(task_id):
            session.refresh(task)
            if task.status == "paused":
                return True
            logger.info("Voice generation started: attempt=%s", task.attempt_count)
            try:
                plan = session.get(VideoPlan, task.plan_id) if task.plan_id else None
                profile = _plan_voice(plan) if plan else voice_profile_service.get_profile(session, task.voice_profile_id)
                if not profile:
                    raise ValueError("参考音色已被删除")
                segments = _segments_for_generation(session, plan) if plan else []
                texts = [segment.text for segment in segments] if plan else split_transcript_lines(task.text)
                if plan:
                    directory = voice_output_directory(task_workspace(task), task.id, task.output_filename)
                    directory = ensure_inside_workspace(directory, task_workspace(task))
                    write_text_atomic(directory / f"{Path(task.output_filename).stem}.txt", plan.original_transcript)
                with task_control.controlled(_runtime_id(task.id), "tts"):
                    session.refresh(task)
                    if task.status != "running":
                        return True
                    if stop and stop.is_set():
                        raise task_control.TaskCancelledError("正在退出")
                    options = {"enforce_segment_limits": True} if plan and plan.enforce_segment_limits else {}
                    fit_english = bool(plan and not plan.enforce_segment_limits and re.search(r"[A-Za-z]", plan.original_transcript))
                    if fit_english:
                        options["fit_english"] = True
                    with use_settings_snapshot({"workspace_dir": task_workspace(task)}):
                        result = tts_service.generate_segmented_audio(
                            task.id, profile, texts, task.output_filename, **options
                        )
                if plan:
                    outputs = {item["index"]: item for item in result["segments"]}
                    if outputs.keys() != set(range(1, len(outputs) + 1)) or (
                        len(outputs) < len(segments) or (not fit_english and len(outputs) != len(segments))
                    ):
                        raise RuntimeError("配音输出与逐字稿分段不一致")
            except Exception as exc:
                if not isinstance(exc, task_control.TaskCancelledError):
                    logger.exception("Voice generation failed: attempt=%s", task.attempt_count)
                else:
                    logger.info("Voice generation stopped")
                session.rollback()
                with _queue_state_lock:
                    current = session.get(VoiceGenerationTask, task_id, populate_existing=True)
                    if current and current.status == "running":
                        if stop and stop.is_set():
                            current.status = "queued"
                            current.started_at = None
                            current.updated_at = utc_now_iso()
                            session.commit()
                            return True
                        finished = utc_now_iso()
                        current.status = "failed"
                        current.error_message = str(exc)[-4000:]
                        current.finished_at = finished
                        current.updated_at = finished
                        session.commit()
            else:
                with _queue_state_lock:
                    current = session.get(VoiceGenerationTask, task_id, populate_existing=True)
                    if current and current.status == "running":
                        finished = utc_now_iso()
                        if plan and fit_english:
                            for position in range(len(segments) + 1, len(outputs) + 1):
                                row = VideoTranscriptSegment(plan_id=plan.id, position=position, text=outputs[position]["text"])
                                session.add(row)
                                segments.append(row)
                        for segment in segments:
                            output = outputs[segment.position]
                            if plan.enforce_segment_limits or fit_english:
                                segment.text = output["text"]
                            segment.audio_path = output["output_path"]
                            segment.audio_duration = output["duration"]
                        current.status = "completed"
                        current.subtitle_status = "pending"
                        current.subtitle_error = None
                        current.output_path = result["output_path"]
                        current.duration = result["duration"]
                        current.finished_at = finished
                        current.updated_at = finished
                        session.commit()
            logger.info(
                "Voice generation attempt finished: status=%s",
                current.status if current else "deleted",
            )
            return True


def process_next_subtitle() -> bool:
    with Session(engine) as session:
        task = session.exec(
            select(VoiceGenerationTask)
            .where(VoiceGenerationTask.status == "completed", VoiceGenerationTask.subtitle_status == "pending")
            .order_by(VoiceGenerationTask.queue_sequence, VoiceGenerationTask.created_at)
        ).first()
        if not task:
            return False
        task_id = task.id
        error = None
        triggered_stage1 = False
        with task_log_context(task_id):
            try:
                path = spoken_subtitle_path(task)
                if not path or not path.is_file():
                    generate_task_subtitles(session, task, "spoken")
                    triggered_stage1 = True
            except forced_subtitles.AlignmentBusy:
                return False
            except Exception as exc:
                logger.exception("Automatic spoken subtitle generation failed")
                error = str(exc)[-4000:] or "字幕对齐失败，请查看后端日志"
            session.rollback()
            with _queue_state_lock:
                current = session.get(VoiceGenerationTask, task_id)
                if current and current.subtitle_status == "pending":
                    current.subtitle_status = "failed" if error else "ready"
                    current.subtitle_error = error
                    current.updated_at = utc_now_iso()
                    session.commit()
            if not error and not triggered_stage1:
                from app.services import storyboard_task_service

                storyboard_task_service.maybe_enqueue_stage1_for_voice(task_id)
        return True


def wake_worker() -> None:
    _wake_event.set()


def start_worker() -> tuple[threading.Event, threading.Thread]:
    with Session(engine) as session:
        recover_interrupted_tasks(session)
    stop = threading.Event()
    worker = threading.Thread(
        target=_worker_loop, args=(stop,), name="voice-generation-worker", daemon=True
    )
    wake_worker()
    worker.start()
    return stop, worker


def _runtime_id(task_id: str) -> str:
    return f"voice-generation-{task_id}"


def _worker_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        _wake_event.wait(timeout=2)
        _wake_event.clear()
        try:
            while not stop.is_set() and (process_next_subtitle() or process_next_task(stop)):
                pass
        except Exception:
            logger.exception("Voice generation queue failed; it will retry")
