"""Run a Qwen3-TTS voice-clone batch inside its own Python environment."""

import argparse
import json
import sys
import time
from pathlib import Path

try:
    from .runner_io import atomic_wav, inference_batches, report_device, sha256_file, write_json
except ImportError:
    from runner_io import atomic_wav, inference_batches, report_device, sha256_file, write_json


BATCH_RUNNER_PROTOCOL = 2
MIXED_QWEN_PROTOCOL = 2
RESIDENT_RUNNER_PROTOCOL = 2


def progress_payload(
    total: int,
    segment_ids: list[str],
    results: list[dict],
    current_segment_id: str | None,
    current_index: int | None,
    status: str,
) -> dict:
    payload = {
        "total": total,
        "completed": sum(1 for item in results if item["success"]),
        "failed": sum(1 for item in results if not item["success"]),
        "current_segment_id": current_segment_id,
        "status": status,
        "segment_ids": segment_ids,
        "segment_results": results,
    }
    if current_index is not None:
        payload["current_index"] = current_index
    return payload


def load_model(root, model_dir, device, precision):
    root = str(Path(root).resolve())
    if root not in sys.path:
        sys.path.insert(0, root)
    import torch
    from qwen_tts import Qwen3TTSModel

    dtype = {
        "bfloat16": torch.bfloat16,
        "float16": torch.float16,
        "float32": torch.float32,
    }[precision]
    return Qwen3TTSModel.from_pretrained(
        str(Path(model_dir).resolve()),
        device_map=device,
        dtype=dtype,
        # flash-attn is optional and is not installed in the standard local setup.
        attn_implementation="sdpa",
    )


def main(argv=None, *, model=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qwen-root", required=True)
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--batch-file", required=True)
    parser.add_argument("--voice", required=True)
    parser.add_argument("--reference-text", default="")
    parser.add_argument("--result-file", required=True)
    parser.add_argument("--progress-file", required=True)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--device-report")
    parser.add_argument("--require-gpu", action="store_true")
    parser.add_argument("--dtype", choices=("bfloat16", "float16", "float32"), default="bfloat16")
    parser.add_argument("--language", default="Chinese")
    parser.add_argument("--max-new-tokens", type=int, default=4096)
    args = parser.parse_args(argv)

    import soundfile as sf
    import torch

    started = time.monotonic()
    if model is None:
        model = load_model(args.qwen_root, args.model_dir, args.device, args.dtype)
    if args.device_report:
        report_device(args.device_report, next(model.model.parameters()).device, args.require_gpu)
    reference_text = args.reference_text.strip() or None
    prompt = model.create_voice_clone_prompt(
        ref_audio=str(Path(args.voice).resolve()),
        ref_text=reference_text,
        x_vector_only_mode=reference_text is None,
    )

    tasks = json.loads(Path(args.batch_file).resolve().read_text(encoding="utf-8"))
    prompts = {False: prompt}
    if any(row.get("second") for row in tasks):
        work = Path(args.batch_file).resolve().parent
        second_text = (work / "second.txt").read_text(encoding="utf-8").strip() or None
        second_voice = work / "second.wav"
        if second_text == reference_text and sha256_file(second_voice) == sha256_file(Path(args.voice)):
            prompts[True] = prompt
        else:
            prompts[True] = model.create_voice_clone_prompt(
                ref_audio=str(second_voice), ref_text=second_text, x_vector_only_mode=second_text is None,
            )
        if len(prompt) != 1 or len(prompts[True]) != 1:
            raise ValueError("Expected one prompt per reference")
    if args.require_gpu:
        print(f"narration stage=TTS_SETUP seconds={time.monotonic()-started:.3f}", flush=True)
    result_file = Path(args.result_file).resolve()
    progress_file = Path(args.progress_file).resolve()
    results = []
    total = len(tasks)
    segment_ids = [task["segment_id"] for task in tasks]
    write_json(result_file, results)
    write_json(progress_file, progress_payload(total, segment_ids, results, None, None, "running"))

    def generate(group):
        task = group[0]
        size = len(group)
        payload = progress_payload(total, segment_ids, results, task["segment_id"], len(results) + 1, "running")
        payload["batch_size"] = size
        payload["active_ids"] = [int(row["segment_id"]) for row in group if str(row["segment_id"]).isdigit()]
        write_json(progress_file, payload)
        if args.require_gpu:
            print(f"narration stage=TTS_START size={size} budget={budget}", flush=True)
        wavs, rate = model.generate_voice_clone(
            text=[row["text"] for row in group] if size > 1 else task["text"],
            language=[args.language] * size if size > 1 else args.language,
            voice_clone_prompt=[prompts[bool(row.get("second"))][0] for row in group],
            max_new_tokens=args.max_new_tokens,
        )
        return [(wav, rate) for wav in wavs]

    budget = 4400
    if args.require_gpu and args.device.startswith("cuda"):
        # Check headroom after loading the model and the voice prompt.
        try:
            free, total_bytes = torch.cuda.mem_get_info()
            if total_bytes >= 30 << 30 and free >= 10 << 30:
                budget = 12000
        except (RuntimeError, AttributeError):
            pass
    batches = inference_batches(tasks, generate, stage="TTS", gpu=args.device.startswith("cuda"),
                                length=lambda row: len(row["text"]), budget=budget, maximum=4, enabled=args.require_gpu)
    for index, (task, output, error) in enumerate(batches, start=1):
        output_path = Path(task["output_path"]).resolve()
        try:
            if error is not None:
                raise RuntimeError(error)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            wav, sample_rate = output
            with atomic_wav(output_path) as temporary:
                sf.write(str(temporary), wav, sample_rate)
            results.append({"segment_id": task["segment_id"], "success": True, "sha256": sha256_file(output_path)})
        except Exception as exc:
            output_path.unlink(missing_ok=True)
            failure = {"segment_id": task["segment_id"], "success": False, "error": str(exc)}
            if args.require_gpu:
                failure["failure"] = task.get("failure", "inference")
            results.append(failure)
        write_json(result_file, results)
        write_json(
            progress_file,
            progress_payload(total, segment_ids, results, task["segment_id"], index, "running"),
        )

    write_json(
        progress_file,
        progress_payload(
            total,
            segment_ids,
            results,
            None,
            None,
            "completed" if all(item["success"] for item in results) else "failed",
        ),
    )
    return 0 if all(item["success"] for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
