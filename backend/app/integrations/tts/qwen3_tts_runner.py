"""Run a Qwen3-TTS voice-clone batch inside its own Python environment."""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

try:
    from .runner_io import (
        atomic_wav,
        inference_batches,
        release_cuda_fragmentation,
        report_device,
        sample_memory,
        sha256_file,
        write_json,
    )
except ImportError:
    from runner_io import (
        atomic_wav,
        inference_batches,
        release_cuda_fragmentation,
        report_device,
        sample_memory,
        sha256_file,
        write_json,
    )


BATCH_RUNNER_PROTOCOL = 2
MIXED_QWEN_PROTOCOL = 2
RESIDENT_RUNNER_PROTOCOL = 2


QWEN_CODEC_HZ = 12.5


def estimated_seconds(text):
    # Scheduling estimate only, using 150 words/minute or 4 CJK characters/s.
    cjk = len(re.findall(r"[一-鿿぀-ヿ가-힣]", text))
    return cjk / 4 + max((len(text) - cjk) / 15, len(re.findall(r"[a-zA-Z0-9]+", text)) / 2.5)


def chunk_max_new_tokens(texts, limit: int) -> int:
    """Bound per-chunk autoregressive steps so a missed EOS cannot burn 4096 tokens."""
    longest = max((estimated_seconds(text) for text in texts), default=0.0)
    return min(limit, max(384, int(longest * QWEN_CODEC_HZ * 2.2) + 128))


def _validate_chunk_audio(wav, rate: int, text: str, token_limit: int) -> None:
    if not hasattr(wav, "shape") or not rate or rate <= 0:
        return
    samples = wav.shape[-1] if wav.ndim else 0
    duration = samples / rate
    est = estimated_seconds(text)
    ceiling = token_limit / QWEN_CODEC_HZ
    max_expected = max(est * 2.5, est + 35.0)
    if duration >= ceiling * 0.96 or duration > max_expected:
        raise RuntimeError(
            f"Qwen3-TTS chunk exceeded expected duration ({duration:.1f}s vs ~{est:.1f}s, cap={token_limit} tokens)"
        )


def qwen_width(rows):
    # Batched decoding pads shorter rows until the longest finishes.
    # English segments are further chunked to <=800 chars per round, and
    # runner_io guards VRAM/OOM dynamically, so keep width generous for 4-way batching.
    longest = 0
    for count, row in enumerate(rows, 1):
        longest = max(longest, estimated_seconds(row["text"]))
        if count > 1 and count * longest > 1200:
            return count - 1
    return len(rows)


def english_chunks(text, limit=800):
    """Keep the original segment identity while bounding each decoder sequence."""
    chunks = []
    while len(text) > limit:
        cuts = list(re.finditer(r"\s+", text[:limit + 1]))
        if not cuts:
            break
        sentences = [m for m in cuts if m.start() >= limit // 2
                     and text[m.start() - 1] in ".!?"]
        cut = (sentences or cuts)[-1]
        chunks.append(text[:cut.start()])
        text = text[cut.end():].lstrip()
    return chunks + [text]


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

    def diagnostic(line):
        try:
            with (progress_file.parent / "memory.log").open("a", encoding="utf-8") as stream:
                print(line, file=stream)
        except OSError:
            pass

    def generate(group):
        task = group[0]
        size = len(group)
        payload = progress_payload(total, segment_ids, results, task["segment_id"], len(results) + 1, "running")
        payload["batch_size"] = size
        payload["active_ids"] = [int(row["segment_id"]) for row in group if str(row["segment_id"]).isdigit()]
        write_json(progress_file, payload)
        if args.require_gpu:
            print(f"narration stage=TTS_START size={size} budget={budget}", flush=True)
        chunks = [english_chunks(row["text"].strip()) if args.require_gpu and args.language == "English"
                  else [row["text"]] for row in group]
        parts = [[] for _ in group]
        rate = None
        for step in range(max(map(len, chunks))):
            active = [i for i, texts in enumerate(chunks) if step < len(texts)]
            texts = [chunks[i][step] for i in active]
            if step:
                payload["batch_size"] = len(active)
                payload["active_ids"] = [int(group[i]["segment_id"]) for i in active
                                         if str(group[i]["segment_id"]).isdigit()]
                write_json(progress_file, payload)
            trace = diagnostic if args.require_gpu and args.device.startswith("cuda") else None
            token_limit = chunk_max_new_tokens(texts, args.max_new_tokens) if args.require_gpu else args.max_new_tokens
            if trace:
                trace(f"round={step+1} size={len(texts)} chars={sum(map(len, texts))} "
                      f"estimated_seconds={max(map(estimated_seconds, texts)):.1f} max_new_tokens={token_limit}")
            with sample_memory(torch.cuda if trace else None, trace):
                wavs, hz = model.generate_voice_clone(
                    text=texts if len(active) > 1 else texts[0],
                    language=[args.language] * len(active) if len(active) > 1 else args.language,
                    voice_clone_prompt=[prompts[bool(group[i].get("second"))][0] for i in active],
                    max_new_tokens=token_limit,
                )
            if len(wavs) != len(active) or (rate is not None and rate != hz):
                raise ValueError("Inconsistent Qwen chunk output")
            rate = hz
            for i, text_part, wav in zip(active, texts, wavs):
                if args.require_gpu:
                    _validate_chunk_audio(wav, rate, text_part, token_limit)
                parts[i].append(wav)
            if args.device.startswith("cuda"):
                release_cuda_fragmentation(torch)
        if step:
            import numpy as np
            return [(np.concatenate(audio), rate) for audio in parts]
        return [(audio[0], rate) for audio in parts]

    budget = 20000
    batches = inference_batches(tasks, generate, stage="TTS", gpu=args.device.startswith("cuda"),
                                length=lambda row: len(row["text"]), budget=budget, maximum=4, enabled=args.require_gpu,
                                diagnostic=diagnostic if args.require_gpu else None, width_limit=qwen_width)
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
