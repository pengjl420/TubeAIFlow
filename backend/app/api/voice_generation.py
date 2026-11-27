from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import Session

from app.database import get_session
from app.infrastructure.ffmpeg import run_ffmpeg
from app.models.voice_generation import VoiceGenerationTask
from app.services.narration import forced_subtitles, voice_generation_queue


router = APIRouter(prefix="/tools/voice-generation", tags=["voice-generation"])


class VoiceGenerationRequest(BaseModel):
    voice_profile_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=50000)
    output_filename: str = Field(min_length=1, max_length=200)


class SubtitleRequest(BaseModel):
    mode: forced_subtitles.SubtitleMode


@router.post("/subtitle-test")
def test_subtitles(
    audio: UploadFile = File(...),
    text: str = Form(..., min_length=1, max_length=50000),
    mode: forced_subtitles.SubtitleMode = Form(...),
    language: str = Form(...),
) -> dict:
    if language not in forced_subtitles.LANGUAGES:
        raise HTTPException(status_code=422, detail="请选择普通话、英语或粤语")
    if audio.size is not None and audio.size > 100 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="测试音频不能超过 100 MB")
    try:
        with forced_subtitles.alignment_slot(), TemporaryDirectory(prefix="tubeaifolw-subtitles-") as folder:
            input_path = Path(folder) / "input.audio"
            wav_path = Path(folder) / "audio.wav"
            with input_path.open("wb") as target:
                while chunk := audio.file.read(1024 * 1024):
                    target.write(chunk)
            try:
                run_ffmpeg([
                    "-nostdin", "-v", "error", "-y", "-protocol_whitelist", "file",
                    "-i", str(input_path),
                    "-map", "0:a:0", "-t", str(forced_subtitles.MAX_AUDIO_SECONDS + 1),
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav_path),
                ])
            except RuntimeError as exc:
                raise ValueError("无法解码测试音频，请确认 FFmpeg 可用且音频文件可播放") from exc
            content = forced_subtitles.generate_srt(
                [(wav_path, text)], mode, forced_subtitles.LANGUAGES[language]
            )
    except forced_subtitles.AlignmentBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    filename = f"{Path(audio.filename or 'subtitles').stem}.{mode}.srt"
    return {"success": True, "data": {"filename": filename, "content": content}}


@router.post("/tasks")
def create_task(payload: VoiceGenerationRequest, session: Session = Depends(get_session)) -> dict:
    try:
        task = voice_generation_queue.enqueue(
            session,
            voice_profile_id=payload.voice_profile_id,
            text=payload.text,
            output_filename=payload.output_filename,
        )
        data = voice_generation_queue.serialize_task(session, task)
        voice_generation_queue.wake_worker()
        return {"success": True, "data": data}
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail={"success": False, "error": str(exc)}) from exc


@router.get("/tasks")
def list_tasks(
    limit: int = Query(default=100, ge=1, le=500), session: Session = Depends(get_session)
) -> dict:
    return {"success": True, "data": voice_generation_queue.list_tasks(session, limit)}


def _get_task_or_404(session: Session, task_id: str) -> VoiceGenerationTask:
    task = session.get(VoiceGenerationTask, task_id)
    if not task:
        raise HTTPException(status_code=404, detail={"success": False, "error": "配音任务不存在"})
    return task


@router.post("/tasks/{task_id}/subtitles")
def generate_task_subtitles(
    task_id: str, payload: SubtitleRequest, session: Session = Depends(get_session)
) -> dict:
    task = _get_task_or_404(session, task_id)
    try:
        result = voice_generation_queue.generate_task_subtitles(session, task, payload.mode)
        return {"success": True, "data": result}
    except forced_subtitles.AlignmentBusy as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/tasks/{task_id}/pause")
def pause_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        task = voice_generation_queue.pause_task(session, _get_task_or_404(session, task_id))
        return {"success": True, "data": voice_generation_queue.serialize_task(session, task)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"success": False, "error": str(exc)}) from exc


@router.post("/tasks/{task_id}/resume")
def resume_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        task = voice_generation_queue.resume_task(session, _get_task_or_404(session, task_id))
        data = voice_generation_queue.serialize_task(session, task)
        voice_generation_queue.wake_worker()
        return {"success": True, "data": data}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail={"success": False, "error": str(exc)}) from exc


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        recycled = voice_generation_queue.delete_task(session, _get_task_or_404(session, task_id))
        return {"success": True, "data": {"id": task_id, "recycled_paths": recycled}}
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail={"success": False, "error": str(exc)}) from exc


@router.get("/tasks/{task_id}/audio")
def get_audio(task_id: str, download: bool = False, session: Session = Depends(get_session)):
    task = session.get(VoiceGenerationTask, task_id)
    if not task or task.status != "completed" or not task.output_path:
        raise HTTPException(status_code=404, detail={"success": False, "error": "配音文件不存在"})
    path = Path(task.output_path)
    if not path.is_file():
        raise HTTPException(
            status_code=404, detail={"success": False, "error": "配音文件已被移动或删除"}
        )
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path,
        media_type="audio/wav",
        filename=task.output_filename,
        content_disposition_type=disposition,
    )


@router.get("/tasks/{task_id}/segments/{segment_index}/audio")
def get_segment_audio(
    task_id: str,
    segment_index: int,
    download: bool = False,
    session: Session = Depends(get_session),
):
    task = session.get(VoiceGenerationTask, task_id)
    if not task or task.status != "completed" or segment_index < 1:
        raise HTTPException(status_code=404, detail={"success": False, "error": "分段音频不存在"})
    filename = f"{Path(task.output_filename).stem}_{segment_index:04d}.wav"
    path = Path(task.output_path).parent / "segments" / filename if task.output_path else Path()
    if not path.is_file():
        raise HTTPException(status_code=404, detail={"success": False, "error": "分段音频不存在"})
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path, media_type="audio/wav", filename=filename, content_disposition_type=disposition
    )
