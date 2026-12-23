from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from app.config import (
    DEFAULT_DEEPSEEK_FLASH_MODEL,
    DEFAULT_DEEPSEEK_PRO_MODEL,
    DEFAULT_STORYBOARD_TEMPLATE_PATH,
    get_settings,
)
from app.infrastructure.atomic_files import write_text_atomic
from app.services.storyboard_generator.deepseek_client import (
    DeepSeekCancelledError,
    DeepSeekOutputError,
    DeepSeekClient,
    TokenUsage,
)
from app.services.storyboard_generator.excel_assembler import assemble_storyboard_workbook
from app.services.storyboard_generator.models import (
    AuthoredShot,
    BatchPlan,
    RoutingMode,
    Stage1Master,
    load_stage1_master,
    plan_batches,
)
from app.services.storyboard_generator.prompts import (
    build_batch_user_prompt,
    build_repair_user_prompt,
    build_system_prompt,
)
from app.services.storyboard_generator.qa import QAIssue, validate_episode, validate_shot
from app.services.storyboard_generator.schedule import is_deepseek_off_peak, next_off_peak_start


logger = logging.getLogger(__name__)


class GenerationCancelledError(RuntimeError):
    """Raised when a running Stage1->Stage3 generation job is cancelled by the user."""


class OffPeakPausedError(RuntimeError):
    """Raised when an off-peak-only task enters DeepSeek peak hours between API calls."""


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise GenerationCancelledError("用户已取消生成任务")


def _check_off_peak(enforce_off_peak: bool) -> None:
    if not enforce_off_peak:
        return
    if not is_deepseek_off_peak():
        resume_at = next_off_peak_start()
        resume_hint = f"（预计北京时间 {resume_at.strftime('%H:%M')} 自动继续）" if resume_at else ""
        raise OffPeakPausedError(f"已进入 DeepSeek 高峰时段，已保存断点并暂停{resume_hint}")


@dataclass(slots=True)
class GenerationOptions:
    routing_mode: RoutingMode = "hybrid"
    batch_size: int = 15
    concurrency: int = 1
    max_repair_rounds: int = 2
    resume: bool = True
    max_batches: int | None = None
    project_title: str | None = None
    srt_path: Path | None = None
    template_path: Path | None = None
    aspect_ratio: str | None = None
    style_prompt: str | None = None
    style_negative_prompt: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    pro_model: str | None = None
    flash_model: str | None = None
    timeout_seconds: float | None = None
    max_tokens: int | None = None
    retry_count: int | None = None
    enforce_off_peak: bool = False


@dataclass(slots=True)
class BatchExecutionSummary:
    batch_id: str
    tier: str
    model: str
    shot_count: int
    first_shot_id: str
    last_shot_id: str
    resumed: bool
    repaired_shots: int = 0
    errors: int = 0
    warnings: int = 0
    usage: TokenUsage = field(default_factory=TokenUsage)

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "tier": self.tier,
            "model": self.model,
            "shot_count": self.shot_count,
            "first_shot_id": self.first_shot_id,
            "last_shot_id": self.last_shot_id,
            "resumed": self.resumed,
            "repaired_shots": self.repaired_shots,
            "errors": self.errors,
            "warnings": self.warnings,
            "usage": self.usage.to_dict(),
        }


@dataclass(slots=True)
class GenerationResult:
    ready_for_import: bool
    output_xlsx: Path | None
    work_dir: Path
    total_shots: int
    authored_shots: int
    total_batches: int
    completed_batches: int
    pro_batches: int
    flash_batches: int
    error_count: int
    warning_count: int
    pro_usage: TokenUsage
    flash_usage: TokenUsage
    batch_summaries: list[BatchExecutionSummary]
    issues: list[QAIssue]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ready_for_import": self.ready_for_import,
            "output_xlsx": str(self.output_xlsx) if self.output_xlsx else None,
            "work_dir": str(self.work_dir),
            "total_shots": self.total_shots,
            "authored_shots": self.authored_shots,
            "total_batches": self.total_batches,
            "completed_batches": self.completed_batches,
            "pro_batches": self.pro_batches,
            "flash_batches": self.flash_batches,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "pro_usage": self.pro_usage.to_dict(),
            "flash_usage": self.flash_usage.to_dict(),
            "batches": [item.to_dict() for item in self.batch_summaries],
            "issues": [
                {
                    "severity": item.severity,
                    "object_id": item.object_id,
                    "code": item.code,
                    "detail": item.detail,
                }
                for item in self.issues
            ],
        }


def run_stage2_and_stage3(
    stage1_path: Path,
    *,
    work_dir: Path,
    output_xlsx: Path,
    options: GenerationOptions | None = None,
    client: DeepSeekClient | None = None,
    on_progress: Callable[[str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> GenerationResult:
    opts = options or GenerationOptions()
    settings = get_settings()

    pro_model = (opts.pro_model or settings.deepseek_pro_model or DEFAULT_DEEPSEEK_PRO_MODEL).strip()
    flash_model = (opts.flash_model or settings.deepseek_flash_model or DEFAULT_DEEPSEEK_FLASH_MODEL).strip()

    master = load_stage1_master(stage1_path)
    all_batches = plan_batches(
        master,
        batch_size=opts.batch_size,
        routing_mode=opts.routing_mode,
    )
    target_batches = all_batches[: opts.max_batches] if opts.max_batches else all_batches

    work_dir = Path(work_dir).expanduser().resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    system_prompt = build_system_prompt(master, style_prompt_override=opts.style_prompt)
    effective_timeout = float(
        opts.timeout_seconds if opts.timeout_seconds is not None else settings.deepseek_timeout_seconds
    )
    base_max_tokens = int(opts.max_tokens if opts.max_tokens is not None else settings.deepseek_max_tokens)
    pro_max_tokens = max(base_max_tokens, 32768)
    flash_max_tokens = base_max_tokens
    owns_client = client is None
    api_client = client or DeepSeekClient(
        api_key=opts.api_key or settings.deepseek_api_key,
        base_url=opts.base_url or settings.deepseek_base_url,
        timeout_seconds=effective_timeout,
        max_tokens=base_max_tokens,
        retry_count=opts.retry_count if opts.retry_count is not None else settings.deepseek_retry_count,
    )
    batch_stop = threading.Event()

    class _StopSignal:
        def is_set(self) -> bool:
            return batch_stop.is_set() or (cancel_event is not None and cancel_event.is_set())

        def wait(self, timeout: float) -> bool:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self.is_set():
                    return True
                step = min(0.2, max(0.0, deadline - time.monotonic()))
                if batch_stop.wait(step):
                    return True
            return self.is_set()

    stop_signal = _StopSignal()

    authored_by_id: dict[str, AuthoredShot] = {}
    authored_lock = threading.Lock()
    summaries_by_index: dict[int, BatchExecutionSummary] = {}
    pro_usage = TokenUsage()
    flash_usage = TokenUsage()

    # Load any existing valid checkpoints first (for resume & cross-batch continuity)
    pending_batches: list[BatchPlan] = []
    for batch in target_batches:
        _check_cancelled(cancel_event)
        checkpoint_path = work_dir / f"{batch.batch_id}.json"
        if opts.resume and checkpoint_path.is_file():
            loaded = _load_batch_checkpoint(checkpoint_path, batch)
            if loaded is not None:
                with authored_lock:
                    authored_by_id.update(loaded)
                model_name = pro_model if batch.tier == "pro" else flash_model
                summaries_by_index[batch.batch_index] = BatchExecutionSummary(
                    batch_id=batch.batch_id,
                    tier=batch.tier,
                    model=model_name,
                    shot_count=len(batch.shots),
                    first_shot_id=batch.first_shot_id,
                    last_shot_id=batch.last_shot_id,
                    resumed=True,
                )
                if on_progress:
                    on_progress(f"[RESUME] {batch.batch_id} ({batch.first_shot_id}–{batch.last_shot_id}) 已从断点恢复")
                continue
        pending_batches.append(batch)

    def _run_one_batch(batch: BatchPlan) -> tuple[BatchPlan, dict[str, AuthoredShot], BatchExecutionSummary, TokenUsage, TokenUsage]:
        _check_cancelled(stop_signal)
        _check_off_peak(opts.enforce_off_peak)
        model_name = pro_model if batch.tier == "pro" else flash_model
        if on_progress:
            on_progress(
                f"[START] {batch.batch_id} ({batch.first_shot_id}–{batch.last_shot_id}, "
                f"{len(batch.shots)} 镜) -> {batch.tier.upper()} ({model_name})"
            )

        batch_pro_usage = TokenUsage()
        batch_flash_usage = TokenUsage()
        completed: dict[str, AuthoredShot] = {}

        def generate(part: BatchPlan, model: str, usage: TokenUsage, limit: int,
                     repairs=None) -> dict[str, AuthoredShot]:
            _check_cancelled(stop_signal)
            _check_off_peak(opts.enforce_off_peak)
            if repairs is None:
                with authored_lock:
                    tail = _previous_tail_for_batch(master, part, authored_by_id)
                prompt = build_batch_user_prompt(
                    master, part, prev_tail=[(shot, completed.get(shot.shot_id, prior)) for shot, prior in tail],
                    next_shot=_next_shot_for_batch(master, part),
                )
            else:
                prompt = build_repair_user_prompt(master, repairs)

            result: dict[str, AuthoredShot] = {}

            def validate(data: dict[str, Any]) -> None:
                result.update(_extract_authored_shots(data, part))

            kwargs: dict[str, Any] = dict(model=model, system_prompt=system_prompt, user_prompt=prompt, max_tokens=limit)
            if repairs is not None:
                kwargs["temperature"] = 0.4
            try:
                if isinstance(api_client, DeepSeekClient):
                    response = api_client.chat_json(cancel_event=stop_signal, validate=validate, **kwargs)
                else:
                    response = api_client.chat_json(**kwargs)
                    validate(response.data)
                usage.add(response.usage)
                return result
            except DeepSeekCancelledError as exc:
                raise GenerationCancelledError("用户已取消生成任务") from exc
            except DeepSeekOutputError as exc:
                usage.add(exc.usage)
                if len(part.shots) == 1:
                    raise
            mid = (len(part.shots) + 1) // 2
            if on_progress:
                on_progress(f"[SPLIT] {part.batch_id} 输出无效，拆为 {mid} + {len(part.shots) - mid} 镜重试")
            for section in (slice(None, mid), slice(mid, None)):
                subset = replace(part, shots=part.shots[section])
                items = repairs[section] if repairs is not None else None
                shots = generate(subset, model, usage, limit, items)
                result.update(shots)
                if repairs is None:
                    completed.update(shots)
            return result

        batch_authored = generate(
            batch, model_name, batch_pro_usage if batch.tier == "pro" else batch_flash_usage,
            pro_max_tokens if batch.tier == "pro" else flash_max_tokens,
        )

        repaired_total = 0
        for repair_round in range(1, opts.max_repair_rounds + 1):
            failed_items: list[tuple[Any, AuthoredShot | None, list[str]]] = []
            for skeleton in batch.shots:
                shot_issues = validate_shot(skeleton, batch_authored.get(skeleton.shot_id), master)
                error_texts = [item.detail for item in shot_issues if item.severity == "error"]
                if error_texts:
                    failed_items.append((skeleton, batch_authored.get(skeleton.shot_id), error_texts))
            if not failed_items:
                break
            _check_cancelled(stop_signal)
            _check_off_peak(opts.enforce_off_peak)

            repair_model = pro_model if opts.routing_mode != "all_flash" else flash_model
            if on_progress:
                on_progress(
                    f"[REPAIR {repair_round}/{opts.max_repair_rounds}] {batch.batch_id}: "
                    f"修复 {len(failed_items)} 个未通过 QA 的镜头 -> {repair_model}"
                )
            repaired_map = generate(
                replace(batch, shots=[item[0] for item in failed_items]), repair_model,
                batch_pro_usage if repair_model == pro_model else batch_flash_usage,
                pro_max_tokens if repair_model == pro_model else flash_max_tokens, failed_items,
            )
            batch_authored.update(repaired_map)
            repaired_total += len(repaired_map)

        # Final per-batch QA count
        err_cnt = 0
        warn_cnt = 0
        for skeleton in batch.shots:
            for issue in validate_shot(skeleton, batch_authored.get(skeleton.shot_id), master):
                if issue.severity == "error":
                    err_cnt += 1
                else:
                    warn_cnt += 1

        checkpoint_path = work_dir / f"{batch.batch_id}.json"
        _save_batch_checkpoint(checkpoint_path, batch, model_name, batch_authored)

        total_batch_usage = TokenUsage()
        total_batch_usage.add(batch_pro_usage)
        total_batch_usage.add(batch_flash_usage)
        summary = BatchExecutionSummary(
            batch_id=batch.batch_id,
            tier=batch.tier,
            model=model_name,
            shot_count=len(batch.shots),
            first_shot_id=batch.first_shot_id,
            last_shot_id=batch.last_shot_id,
            resumed=False,
            repaired_shots=repaired_total,
            errors=err_cnt,
            warnings=warn_cnt,
            usage=total_batch_usage,
        )
        if on_progress:
            on_progress(
                f"[DONE] {batch.batch_id}: {len(batch.shots)} 镜完成 "
                f"(errors={err_cnt}, warnings={warn_cnt}, cache_hit={total_batch_usage.prompt_cache_hit_tokens})"
            )
        return batch, batch_authored, summary, batch_pro_usage, batch_flash_usage

    # Run first pending batch sequentially to warm DeepSeek prompt cache, then run remaining concurrently
    try:
        if pending_batches:
            first_batch, rest_batches = pending_batches[0], pending_batches[1:]
            b, authored_map, summary, p_use, f_use = _run_one_batch(first_batch)
            with authored_lock:
                authored_by_id.update(authored_map)
            summaries_by_index[b.batch_index] = summary
            pro_usage.add(p_use)
            flash_usage.add(f_use)

            if rest_batches:
                _check_cancelled(cancel_event)
                max_workers = max(1, min(opts.concurrency, len(rest_batches)))
                if max_workers == 1:
                    for batch in rest_batches:
                        _check_cancelled(cancel_event)
                        b, authored_map, summary, p_use, f_use = _run_one_batch(batch)
                        with authored_lock:
                            authored_by_id.update(authored_map)
                        summaries_by_index[b.batch_index] = summary
                        pro_usage.add(p_use)
                        flash_usage.add(f_use)
                else:
                    executor = ThreadPoolExecutor(max_workers=max_workers)
                    futures = {executor.submit(_run_one_batch, batch): batch for batch in rest_batches}
                    try:
                        for future in as_completed(futures):
                            if cancel_event is not None and cancel_event.is_set():
                                batch_stop.set()
                                for pending in futures:
                                    pending.cancel()
                                raise GenerationCancelledError("用户已取消生成任务")
                            b, authored_map, summary, p_use, f_use = future.result()
                            with authored_lock:
                                authored_by_id.update(authored_map)
                            summaries_by_index[b.batch_index] = summary
                            pro_usage.add(p_use)
                            flash_usage.add(f_use)
                    except Exception:
                        batch_stop.set()
                        for pending in futures:
                            pending.cancel()
                        raise
                    finally:
                        batch_stop.set()
                        executor.shutdown(wait=True, cancel_futures=True)
    finally:
        if owns_client and isinstance(api_client, DeepSeekClient):
            api_client.close()

    _check_cancelled(cancel_event)

    ordered_summaries = [summaries_by_index[b.batch_index] for b in target_batches if b.batch_index in summaries_by_index]

    # Save consolidated checkpoint
    checkpoint_all = {
        "source": str(master.source_path),
        "total_shots": len(master.shots),
        "authored_shots": len(authored_by_id),
        "shots": [
            authored_by_id[s.shot_id].to_dict()
            for s in master.shots
            if s.shot_id in authored_by_id
        ],
    }
    write_text_atomic(work_dir / "checkpoint_all.json", json.dumps(checkpoint_all, ensure_ascii=False, indent=2))

    # Stage 3: Episode QA & Excel assembly (only when all shots are authored)
    all_completed = len(authored_by_id) == len(master.shots)
    if all_completed:
        issues = validate_episode(master, authored_by_id, srt_path=opts.srt_path)
        final_xlsx = assemble_storyboard_workbook(
            master=master,
            authored_by_id=authored_by_id,
            issues=issues,
            output_path=output_xlsx,
            template_path=opts.template_path or DEFAULT_STORYBOARD_TEMPLATE_PATH,
            project_title=opts.project_title,
            srt_path=opts.srt_path,
            aspect_ratio=opts.aspect_ratio,
            style_prompt=opts.style_prompt,
            style_negative_prompt=opts.style_negative_prompt,
        )
    else:
        issues = []
        for batch in target_batches:
            for skeleton in batch.shots:
                issues.extend(validate_shot(skeleton, authored_by_id.get(skeleton.shot_id), master))
        final_xlsx = None

    error_count = sum(1 for i in issues if i.severity == "error")
    warning_count = sum(1 for i in issues if i.severity == "warning")
    result = GenerationResult(
        ready_for_import=bool(all_completed and final_xlsx and error_count == 0),
        output_xlsx=final_xlsx,
        work_dir=work_dir,
        total_shots=len(master.shots),
        authored_shots=len(authored_by_id),
        total_batches=len(all_batches),
        completed_batches=len(ordered_summaries),
        pro_batches=sum(1 for b in target_batches if b.tier == "pro"),
        flash_batches=sum(1 for b in target_batches if b.tier == "flash"),
        error_count=error_count,
        warning_count=warning_count,
        pro_usage=pro_usage,
        flash_usage=flash_usage,
        batch_summaries=ordered_summaries,
        issues=issues,
    )
    write_text_atomic(work_dir / "qc_report.json", json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return result


def _extract_authored_shots(data: dict[str, Any], batch: BatchPlan) -> dict[str, AuthoredShot]:
    raw_list = data.get("shots")
    if not isinstance(raw_list, list):
        raise ValueError(f"{batch.batch_id}: 模型返回 JSON 缺少 shots 数组")
    expected = {s.shot_id: s for s in batch.shots}
    if len(raw_list) != len(expected):
        raise ValueError(f"{batch.batch_id}: 镜头数量与请求不符")
    result: dict[str, AuthoredShot] = {}
    for item in raw_list:
        key = item.get("shot_id") if isinstance(item, dict) else None
        if not isinstance(key, str) or key not in expected or key in result:
            raise ValueError(f"{batch.batch_id}: 镜头 ID 缺失、重复或越界")
        required = ["visual_description", "motion_prompt"]
        if expected[key].visual_source == "generate_image":
            required.append("image_prompt")
        for name in required:
            if not isinstance(item.get(name), str) or not item[name].strip():
                raise ValueError(f"{batch.batch_id}: {key} 缺少有效的 {name}")
        result[key] = AuthoredShot.from_dict(item)
    return {key: result[key] for key in expected}

def _previous_tail_for_batch(
    master: Stage1Master,
    batch: BatchPlan,
    authored_by_id: dict[str, AuthoredShot],
) -> list[tuple[Any, AuthoredShot | None]]:
    first_order = batch.shots[0].shot_order
    prev_shots = [s for s in master.shots if s.shot_order < first_order][-2:]
    return [(skeleton, authored_by_id.get(skeleton.shot_id)) for skeleton in prev_shots]


def _next_shot_for_batch(
    master: Stage1Master,
    batch: BatchPlan,
) -> Any | None:
    last_order = batch.shots[-1].shot_order
    for skeleton in master.shots:
        if skeleton.shot_order > last_order:
            return skeleton
    return None


def _save_batch_checkpoint(
    path: Path,
    batch: BatchPlan,
    model: str,
    authored_map: dict[str, AuthoredShot],
) -> None:
    payload = {
        "batch_id": batch.batch_id,
        "tier": batch.tier,
        "model": model,
        "shots": [
            authored_map[s.shot_id].to_dict()
            for s in batch.shots
            if s.shot_id in authored_map
        ],
    }
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _load_batch_checkpoint(path: Path, batch: BatchPlan) -> dict[str, AuthoredShot] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        saved_tier = raw.get("tier")
        if saved_tier is not None and saved_tier != batch.tier:
            return None
        shots = raw.get("shots")
        if not isinstance(shots, list):
            return None
        loaded = {
            shot.shot_id: shot
            for item in shots
            if isinstance(item, dict)
            for shot in (AuthoredShot.from_dict(item),)
        }
        if all(s.shot_id in loaded for s in batch.shots):
            return {s.shot_id: loaded[s.shot_id] for s in batch.shots}
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    return None
