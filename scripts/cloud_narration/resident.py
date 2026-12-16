"""Isolated G1 worker. Only the parent node owns the private socket."""

import gc
import json
import socket
import sys
from pathlib import Path

RESIDENT_RUNNER_PROTOCOL = 2


def serve(channel, root, models):
    import torch

    def reply(state):
        channel.write((state + "\n").encode())
        channel.flush()

    try:
        if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
            reply("cuda_required")
            return
        import align
        import qwen3_tts_runner as tts

        voice = tts.load_model(root / "engines/qwen", models / "Qwen3-TTS-12Hz-1.7B-Base", "cuda:0", "bfloat16")
        aligner = align.load_model(str(models / "Qwen3-ForcedAligner-0.6B"))
        torch.cuda.synchronize()
    except Exception as exc:  # noqa: BLE001 - shield private inputs at the process boundary
        reply("oom" if isinstance(exc, torch.cuda.OutOfMemoryError) else "load_failed")
        return
    reply("ready")
    for line in channel:
        try:
            name, *args = json.loads(line)
            if name == "qwen3_tts_runner.py":
                code = tts.main(args, model=voice)
                if code:
                    results = Path(args[args.index("--result-file") + 1])
                    if any(item.get("failure") == "oom" for item in json.loads(results.read_text())):
                        reply("oom")
                        return
            elif name == "align.py":
                code = align.main(args, aligner=aligner)
                failures = Path(args[-1] + ".failures")
                if failures.exists() and any(item.get("failure") == "oom"
                                             for item in json.loads(failures.read_text()).values()):
                    reply("oom")
                    return
            else:
                raise ValueError
            torch.cuda.synchronize()
            del args, line
            gc.collect()
            torch.cuda.empty_cache()
            reply("partial" if code else "ok")
        except Exception as exc:  # noqa: BLE001 - shield private inputs at the process boundary
            reply("oom" if isinstance(exc, torch.cuda.OutOfMemoryError) else "inference_failed")
            return


if __name__ == "__main__":
    with socket.socket(fileno=int(sys.argv[1])) as sock, sock.makefile("rwb") as stream:
        serve(stream, Path(sys.argv[2]), Path(sys.argv[3]))
