"""Offline Cantonese speech verification for the CosyVoice runner."""

import base64
import json
import os
import re
import subprocess
import sys
import unicodedata
from contextlib import contextmanager, redirect_stdout
from difflib import SequenceMatcher
from pathlib import Path


_YEAR_DIGITS = str.maketrans("零〇一二三四五六七八九", "00123456789")
_YEAR = re.compile(r"[零〇一二三四五六七八九]{4}(?=年)")


def normalize_text(text, simplify):
    text = simplify(unicodedata.normalize("NFKC", text)).casefold()
    text = _YEAR.sub(lambda match: match[0].translate(_YEAR_DIGITS), text)
    return "".join(char for char in text if char.isalnum())


def compare_text(expected, transcript, simplify):
    expected = normalize_text(expected, simplify)
    heard = normalize_text(transcript, simplify)
    matcher = SequenceMatcher(None, expected, heard, autojunk=False)
    differences = [
        {"type": tag, "expected": expected[a:b], "heard": heard[c:d]}
        for tag, a, b, c, d in matcher.get_opcodes()
        if tag != "equal"
    ]
    if not differences:
        return "passed", differences
    # A long contiguous discrepancy or several changes across a short block
    # justify trying a new synthesis. Small ambiguities need a listening check.
    edit_lengths = [max(len(row["expected"]), len(row["heard"])) for row in differences]
    severe = max(edit_lengths) >= 4 or (
        sum(edit_lengths) >= 3 and sum(edit_lengths) / max(len(expected), 1) >= 0.2
    )
    return ("retry" if severe else "review"), differences


@contextmanager
def start_verifier(python: str, model_dir: str):
    # Use the backend's ASR dependencies and keep TTS GPU memory available.
    env = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH"):
        env.pop(name, None)
    env.update(HF_HUB_OFFLINE="1", PYTHONUTF8="1", CUDA_VISIBLE_DEVICES="-1")
    command = [python, "-u", str(Path(__file__).resolve()), model_dir]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8", env=env,
    ) as worker:
        def receive():
            line = worker.stdout.readline()
            if not line:
                raise RuntimeError("粤语 ASR 校验进程已退出，请检查任务日志")
            data = json.loads(line)
            if "error" in data:
                raise RuntimeError(data["error"])
            return data

        def verify(wav, sample_rate, expected):
            pcm = wav.detach().squeeze(0).float().contiguous().numpy().astype("<f4", copy=False)
            request = {
                "audio": base64.b64encode(pcm).decode("ascii"),
                "sample_rate": sample_rate,
                "expected": expected,
            }
            worker.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            worker.stdin.flush()
            return receive()

        try:
            receive()
            yield verify
        finally:
            worker.stdin.close()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()


def serve(model_dir: str):
    output = sys.stdout

    def send(data):
        print(json.dumps(data, ensure_ascii=False), file=output, flush=True)

    try:
        with redirect_stdout(sys.stderr):
            import numpy as np
            import torch
            from opencc import OpenCC
            from qwen_asr import Qwen3ASRModel

            torch.set_num_threads(min(4, torch.get_num_threads()))
            simplify = OpenCC("hk2s").convert
            model = Qwen3ASRModel.from_pretrained(
                model_dir, device_map="cpu", dtype=torch.float32,
                local_files_only=True, max_new_tokens=512,
            )
    except ImportError as exc:
        send({"error": f"缺少粤语 ASR 校验依赖，请安装 backend/requirements-alignment.txt：{exc}"})
        return
    except Exception as exc:
        send({"error": f"无法加载本地粤语 ASR 模型：{exc}"})
        return

    send({"ready": True})
    for line in sys.stdin:
        try:
            request = json.loads(line)
            audio = np.frombuffer(base64.b64decode(request["audio"]), dtype="<f4").copy()
            rate = request["sample_rate"]
            with redirect_stdout(sys.stderr):
                transcript = model.transcribe(audio=(audio, rate), language="Cantonese")[0].text
            status, differences = compare_text(request["expected"], transcript, simplify)
            if status == "retry":
                # Recheck large differences with different window boundaries.
                padded = np.pad(audio, (rate // 4, rate // 4))
                with redirect_stdout(sys.stderr):
                    second = model.transcribe(audio=(padded, rate), language="Cantonese")[0].text
                _, repeated = compare_text(request["expected"], second, simplify)
                if differences != repeated:
                    status = "review"
                send({
                    "status": status, "transcript": transcript, "differences": differences,
                    "confirmation_transcript": second,
                })
                continue
            send({"status": status, "transcript": transcript, "differences": differences})
        except Exception as exc:
            send({"error": f"粤语 ASR 转写失败：{exc}"})


if __name__ == "__main__":
    serve(sys.argv[1])
