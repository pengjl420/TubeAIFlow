"""Run the uploaded Qwen3-ForcedAligner checkpoint in its own Python environment."""

import json
import sys
from pathlib import Path

import soundfile
import torch
from qwen_asr import Qwen3ForcedAligner


def align_one(aligner, wav, text, language):
    info = soundfile.info(wav)
    if not 0 < info.duration <= 300 or not text:
        raise ValueError("Alignment needs non-empty text and audio of at most five minutes")
    items = aligner.align(audio=wav, text=text, language=language)[0].items
    result = [{"text": item.text, "start_time": item.start_time, "end_time": item.end_time} for item in items]
    if not result:
        raise RuntimeError("Forced alignment returned no timestamps")
    return result


def main():
    model_dir, *args = sys.argv[1:]
    cuda = torch.cuda.is_available()
    dtype = torch.float32
    if cuda:
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    aligner = Qwen3ForcedAligner.from_pretrained(
        model_dir, dtype=dtype, device_map="cuda:0" if cuda else "cpu", local_files_only=True,
    )
    if args[0] == "--batch":
        _, manifest, language, destination = args
        result = {}
        for item in json.loads(Path(manifest).read_text(encoding="utf-8")):
            try:
                result[item["id"]] = align_one(aligner, item["wav"], item["text"], language)
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"Alignment failed for segment {item['id']}: {type(exc).__name__}", file=sys.stderr)
    else:
        wav, transcript, language, destination = args
        result = align_one(aligner, wav, Path(transcript).read_text(encoding="utf-8").strip(), language)
    Path(destination).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
