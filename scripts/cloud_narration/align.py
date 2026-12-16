"""Run the uploaded Qwen3-ForcedAligner checkpoint in its own Python environment."""

import json
import os
import sys
import time
from pathlib import Path

import soundfile
import torch
from qwen_asr import Qwen3ForcedAligner
from runner_io import inference_batches, write_json

BATCH_RUNNER_PROTOCOL = 2
RESIDENT_RUNNER_PROTOCOL = 2


def duration(wav, text):
    info = soundfile.info(wav)
    if not 0 < info.duration <= 300 or not text:
        raise ValueError("Alignment needs non-empty text and audio of at most five minutes")
    return info.duration


def timestamps(items):
    result = [{"text": item.text, "start_time": item.start_time, "end_time": item.end_time} for item in items]
    if not result:
        raise RuntimeError("Forced alignment returned no timestamps")
    return result


def load_model(model_dir):
    cuda = torch.cuda.is_available()
    if not cuda and os.getenv("NARRATION_RESIDENT") == "1":
        raise RuntimeError("Resident narration requires CUDA")
    dtype = torch.float32
    if cuda:
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    started = time.monotonic()
    aligner = Qwen3ForcedAligner.from_pretrained(
        model_dir, dtype=dtype, device_map="cuda:0" if cuda else "cpu", local_files_only=True,
    )
    print(f"narration stage=ALIGN_SETUP seconds={time.monotonic()-started:.3f}", flush=True)
    return aligner


def main(argv=None, *, aligner=None):
    model_dir, *args = sys.argv[1:] if argv is None else argv
    cuda = torch.cuda.is_available()
    if aligner is None:
        aligner = load_model(model_dir)
    if args[0] == "--batch":
        _, manifest, language, destination = args
        result = {}
        failures = {}
        valid = []
        for item in json.loads(Path(manifest).read_text(encoding="utf-8")):
            try:
                item["seconds"] = duration(item["wav"], item["text"])
                valid.append(item)
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"Alignment failed for segment {item['id']}: {type(exc).__name__}", file=sys.stderr)

        def infer(group):
            if len(group) == 1:
                return aligner.align(audio=group[0]["wav"], text=group[0]["text"], language=language)
            return aligner.align(audio=[row["wav"] for row in group], text=[row["text"] for row in group],
                                 language=[language] * len(group))

        for item, output, error in inference_batches(valid, infer, stage="ALIGN", gpu=cuda,
                                                     length=lambda row: row["seconds"], budget=600):
            if error is not None:
                failures[item["id"]] = {"failure": item["failure"]}
                continue
            try:
                result[item["id"]] = timestamps(output.items)
            except (RuntimeError, TypeError, AttributeError, ValueError) as exc:
                print(f"Alignment failed for segment {item['id']}: {type(exc).__name__}", file=sys.stderr)
                continue
            write_json(Path(destination), result)
        if failures:
            write_json(Path(destination + ".failures"), failures)
        if result:
            return
    else:
        wav, transcript, language, destination = args
        text = Path(transcript).read_text(encoding="utf-8").strip()
        duration(wav, text)
        result = timestamps(aligner.align(audio=wav, text=text, language=language)[0].items)
    write_json(Path(destination), result)


if __name__ == "__main__":
    main()
