"""Run the uploaded Qwen3-ForcedAligner checkpoint in its own Python environment."""

import json
import sys
from pathlib import Path

import soundfile
import torch
from qwen_asr import Qwen3ForcedAligner


def main():
    model_dir, wav, transcript, language, destination = sys.argv[1:]
    info = soundfile.info(wav)
    text = Path(transcript).read_text(encoding="utf-8").strip()
    if not 0 < info.duration <= 300 or not text:
        raise ValueError("Alignment needs non-empty text and audio of at most five minutes")
    cuda = torch.cuda.is_available()
    dtype = torch.float32
    if cuda:
        dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    aligner = Qwen3ForcedAligner.from_pretrained(
        model_dir, dtype=dtype, device_map="cuda:0" if cuda else "cpu", local_files_only=True,
    )
    items = aligner.align(audio=wav, text=text, language=language)[0].items
    result = [{"text": item.text, "start_time": item.start_time, "end_time": item.end_time} for item in items]
    if not result:
        raise RuntimeError("Forced alignment returned no timestamps")
    Path(destination).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
