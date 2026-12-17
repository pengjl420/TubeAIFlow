"""ComfyUI nodes for the isolated TubeAiFolw narration instance."""

import ast
import asyncio
import json
import os
import re
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import folder_paths
import soundfile
import torch
from aiohttp import web
from server import PromptServer

ROOT = Path(__file__).resolve().parents[3]
MODELS = Path("/root/ComfyUI/models/TTS")
QWEN_MODEL = "Qwen3-TTS-12Hz-1.7B-Base"
ENV_ROOT = Path(os.environ.get("NARRATION_ENV_ROOT", ROOT / "env"))
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")


_publication_lock = threading.Lock()


def publish_ready(work, indices):
    """Serialize tempo adjustment and publication with final alignment preparation."""
    with _publication_lock:
        metadata = work / "publish.json"
        state = json.loads(metadata.read_text(encoding="utf-8"))
        for idx in indices:
            key = str(idx)
            if key not in state["speeds"] or key in state["audio"]:
                continue
            wav = work / f"{idx}.wav"
            if not wav.is_file():
                continue
            speed = state["speeds"][key]
            if speed != 1:
                # Keep the original intact if publication fails and has to be retried.
                wav = work / f"{idx}.adjusted.wav"
                shutil.copyfile(work / f"{idx}.wav", wav)
                adjust_tempo(wav, speed)
            state["audio"][key] = NarrationBatch._publish(wav)
            staged = metadata.with_suffix(".tmp")
            staged.write_text(json.dumps(state), encoding="utf-8")
            staged.replace(metadata)
        return state["audio"]


def batch_progress(key):
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        return {}
    try:
        path = next((ROOT / "tmp").glob(f"{key}-*/progress.json"))
        data = json.loads(path.read_text(encoding="utf-8"))
        result = {"completed": data["completed"], "size": data.get("batch_size", 0)}
        if "segment_results" in data:
            result["finished_ids"] = [int(item["segment_id"]) for item in data["segment_results"] if item["success"]]
            result["active_ids"] = data.get("active_ids", [])
            work = path.parent
            if result["finished_ids"] and (work / "publish.json").exists():
                device = json.loads((work / "device.json").read_text(encoding="utf-8"))
                if isinstance(device, str) and device.startswith("cuda:"):
                    result["audio"] = publish_ready(work, result["finished_ids"])
    except (StopIteration, OSError, ValueError, KeyError, TypeError):
        return {}
    try:
        usage = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            text=True, timeout=1,
        )
        result["gpu"] = int(usage.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return result


@PromptServer.instance.routes.get("/tubeaifolw/narration/progress/{key}")
async def progress(request):
    return web.json_response(await asyncio.to_thread(batch_progress, request.match_info["key"]))


def managed_gpu_status():
    uuid = os.environ.get("NARRATION_MANAGED_GPU_UUID")
    if not uuid:
        return {}
    try:
        output = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=uuid,memory.used", "--format=csv,noheader,nounits"],
            text=True, timeout=3,
        )
        actual_uuid, used = map(str.strip, output.strip().split(","))
        if actual_uuid == uuid:
            return {"gpu_uuid": uuid, "vram_used_mib": int(used)}
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return {}


@PromptServer.instance.routes.get("/tubeaifolw/narration/gpu")
async def gpu(_request):
    return web.json_response(await asyncio.to_thread(managed_gpu_status))


def compatible_runner(name, marker="BATCH_RUNNER_PROTOCOL"):
    # Inspect isolated scripts without importing their model dependencies.
    try:
        tree = ast.parse((ROOT / "runners" / name).read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return False
    return any(isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
               and node.targets[0].id == marker
               and isinstance(node.value, ast.Constant) and node.value.value == 2 for node in tree.body)


def check_interrupt():
    from comfy.model_management import throw_exception_if_processing_interrupted
    throw_exception_if_processing_interrupted()


def resident_enabled():
    return os.getenv("NARRATION_RESIDENT") == "1" and all(
        compatible_runner(name, "RESIDENT_RUNNER_PROTOCOL")
        for name in ("resident.py", "qwen3_tts_runner.py", "align.py")
    )


class Resident:
    """Serialize engine calls and refuse release while inference owns the lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.sock = self.stream = None
        self.initialized = False
        self.error = ""

    def status(self):
        process = self.process
        alive = process is not None and process.poll() is None
        busy = self.lock.locked()
        enabled = resident_enabled()
        error = self.error
        if not enabled and os.getenv("NARRATION_RESIDENT") == "1":
            error = error or "incompatible_runner"
        loaded = alive and self.initialized and not error
        return {"protocol": 1, "enabled": enabled, "busy": busy,
                "loaded": alive, "ready": loaded and not busy,
                "models": [QWEN_MODEL, "Qwen3-ForcedAligner-0.6B"] if loaded else [],
                "device": "cuda:0" if alive else None, "error": error}

    def close(self):
        self.initialized = False
        if self.stream:
            self.stream.close()
            self.stream = None
        if self.sock:
            self.sock.close()
            self.sock = None
        if self.process:
            # EOF requests an orderly exit. Never acknowledge a live worker.
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                # Only this private worker is owned here. Never replay its request.
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    try:
                        self.process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        self.error = "exit_pending"
                        raise
            self.process = None

    def load(self):
        if self.initialized and self.process and self.process.poll() is None and not self.error:
            return True
        self.close()
        if self.error:
            return False
        if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
            self.error = "cuda_required"
            return False
        self.sock, child = socket.socketpair()
        try:
            with child:
                self.process = subprocess.Popen(
                    [str(ENV_ROOT / "align/bin/python"), str(ROOT / "runners/resident.py"),
                     str(child.fileno()), str(ROOT), str(MODELS)],
                    pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            self.sock.settimeout(600)
            self.stream = self.sock.makefile("rb")
            state = self.stream.readline(64)
            if state == b"ready\n":
                self.initialized = True
                return True
            self.error = {b"oom\n": "oom", b"cuda_required\n": "cuda_required"}.get(state, "load_failed")
        except OSError:
            self.error = "load_failed"
        self.close()
        return False

    def infer(self, args, timeout):
        try:
            self.sock.settimeout(timeout)
            self.sock.sendall(json.dumps(list(map(str, args))).encode() + b"\n")
            deadline = time.monotonic() + timeout
            while not select.select([self.sock], [], [], 0.5)[0]:
                if time.monotonic() >= deadline:
                    raise TimeoutError
                try:
                    check_interrupt()
                except Exception:
                    self.process.terminate()
                    self.close()
                    raise
            result = self.stream.readline(64)
        except OSError:
            result = b""
        if result == b"ok\n":
            return
        if result != b"partial\n":
            self.error = "oom" if result == b"oom\n" else "inference_failed"
            self.close()
        # Never replay an accepted request. Existing callers read partial checkpoints.
        raise subprocess.CalledProcessError(1, args[0])


resident = Resident()


@PromptServer.instance.routes.get("/tubeaifolw/narration/resident")
async def resident_status(_request):
    return web.json_response(resident.status())


@PromptServer.instance.routes.post("/tubeaifolw/narration/resident/{operation}")
async def resident_control(request):
    operation = request.match_info["operation"]
    if operation not in ("load", "release"):
        raise web.HTTPNotFound()

    def control():
        if not resident.lock.acquire(blocking=False):
            return
        try:
            if operation == "release":
                resident.close()
                resident.error = ""
            elif resident_enabled():
                resident.load()
        except subprocess.TimeoutExpired:
            resident.error = "exit_pending"
        finally:
            resident.lock.release()

    await asyncio.to_thread(control)
    return web.json_response(resident.status())


@PromptServer.instance.routes.get("/tubeaifolw/narration/readiness")
async def readiness(_request):
    def files_present(engine, model_dir, weights, *required):
        return ((ENV_ROOT / engine / "bin" / "python").is_file()
                and all(path.is_file() for path in required)
                and all((MODELS / model_dir / name).is_file() for name in weights))

    shared = compatible_runner("runner_io.py")
    align = shared and compatible_runner("align.py")
    qwen = shared and compatible_runner("qwen3_tts_runner.py")
    return web.json_response({
        "protocol": 1,
        "batch_protocol": 1,
        "resident": resident.status(),
        "long_batch": align and qwen,
        "mixed_qwen": align and qwen and compatible_runner("qwen3_tts_runner.py", "MIXED_QWEN_PROTOCOL"),
        "dedicated_gpu": os.getenv("NARRATION_DEDICATED_GPU") == "1",
        "qwen_speed": supports_tempo(),
        "engines": {
            "Qwen3-TTS": qwen and files_present("align", QWEN_MODEL,
                                       ("config.json", "model.safetensors", "speech_tokenizer/model.safetensors",
                                        "speech_tokenizer/config.json", "vocab.json", "merges.txt"),
                                       ROOT / "runners/qwen3_tts_runner.py", ROOT / "runners/runner_io.py",
                                       ROOT / "engines/qwen/qwen_tts/__init__.py"),
            "IndexTTS": files_present("index", "IndexTTS",
                                      ("config.yaml", "bigvgan_generator.pth", "gpt.pth", "bpe.model", "dvae.pth"),
                                      ROOT / "runners/index_tts_runner.py", ROOT / "runners/runner_io.py",
                                      ROOT / "engines/index/indextts/infer.py"),
            "CosyVoice2": files_present("cosyvoice", "Cosyvoice2-Yue-ZoengJyutGaai",
                                        ("cosyvoice2.yaml", "llm.pt", "flow.pt", "hift.pt",
                                         "campplus.onnx", "speech_tokenizer_v2.onnx"),
                                        ROOT / "runners/cosyvoice_runner.py",
                                        ROOT / "runners/cantonese_qc.py", ROOT / "runners/runner_io.py",
                                        ROOT / "engines/cosyvoice/cosyvoice/cli/cosyvoice.py"),
        },
        "alignment": align and files_present("align", "Qwen3-ForcedAligner-0.6B",
                                   ("config.json", "model.safetensors"), ROOT / "runners/align.py"),
    })


def run_interruptible(command, timeout):
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command) as process:
        try:
            while process.poll() is None:
                check_interrupt()
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command[1], timeout)
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command[1])


def run_engine(engine, args, *, segments=1):
    executable = ENV_ROOT / engine / "bin" / "python"
    script = ROOT / "runners" / args[0]
    if not executable.is_file():
        raise RuntimeError(f"Missing isolated Python environment: {engine}")
    # Qwen can fall back to serial inference on long inputs or after OOM.
    groups = segments if script.name == "qwen3_tts_runner.py" else (segments + 3) // 4
    with resident.lock:
        english = script.name == "qwen3_tts_runner.py" or (script.name == "align.py" and len(args) > 1 and args[-2] == "English")
        if engine == "align" and english and resident_enabled():
            if resident.load():
                return resident.infer(args, 600 * groups)
            if resident.error == "cuda_required":
                raise RuntimeError("G1 requires a single CUDA device")
            print(f"narration mode=sequential reason={resident.error}", flush=True)
        elif resident.process:
            resident.close()
        try:
            run_interruptible([str(executable), str(script), *map(str, args[1:])], timeout=600 * groups)
        except subprocess.CalledProcessError as exc:
            raise subprocess.CalledProcessError(exc.returncode, script.name) from None
        except subprocess.TimeoutExpired as exc:
            raise subprocess.TimeoutExpired(script.name, exc.timeout) from None


def supports_tempo():
    try:
        import av
        return "atempo" in av.filter.filters_available
    except ImportError:
        return False


def adjust_tempo(path, speed):
    """Change Qwen WAV duration before publishing and forced alignment."""
    if speed == 1.0:
        return
    if not 0.7 <= speed <= 1.3:
        raise ValueError("Qwen speed must be between 0.70 and 1.30")
    import av

    output = path.with_suffix(".tempo.wav")
    with av.open(str(path)) as source:
        stream = source.streams.audio[0]
        graph = av.filter.Graph()
        src = graph.add_abuffer(sample_rate=stream.rate, format=stream.format.name,
                                layout=stream.layout.name, time_base=stream.time_base)
        tempo = graph.add("atempo", str(speed))
        fmt = graph.add("aformat", "sample_fmts=fltp")
        sink = graph.add("abuffersink")
        graph.link_nodes(src, tempo, fmt, sink)
        graph.configure()
        with soundfile.SoundFile(output, "w", stream.rate, stream.channels, subtype="PCM_16") as dest:
            def drain():
                while True:
                    try:
                        frame = sink.pull()
                    except (av.error.BlockingIOError, av.error.EOFError):
                        break
                    dest.write(frame.to_ndarray().T)
            for frame in source.decode(stream):
                src.push(frame)
                drain()
            src.push(None)
            drain()
            if not dest.tell():
                raise ValueError("Tempo filter produced empty audio")
    output.replace(path)


def run_qwen(common, reference_text, segments=1):
    # Use the compatible CUDA stack without installing into the alignment environment.
    run_engine("align", ["qwen3_tts_runner.py", "--qwen-root", ROOT / "engines/qwen",
                         "--model-dir", MODELS / QWEN_MODEL, "--language", "English",
                         "--reference-text", reference_text, *common], segments=segments)


def save_audio(audio, path):
    waveform = audio["waveform"]
    if waveform.ndim != 3 or waveform.shape[0] != 1:
        raise ValueError("Provide one audio clip")
    soundfile.write(path, waveform[0].detach().cpu().T.numpy(), audio["sample_rate"])


class NarrationTTS:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "engine": (["Qwen3-TTS", "IndexTTS", "CosyVoice2"],),
            "reference_audio": ("AUDIO",),
            "text": ("STRING", {"multiline": True}),
        }, "optional": {
            "reference_text": ("STRING", {"multiline": True}),
            "speed": ("FLOAT", {"default": 1.0, "min": 0.5, "max": 2.0}),
            "require_gpu": ("BOOLEAN", {"default": False}),
        }}

    RETURN_TYPES = ("AUDIO", "STRING")
    RETURN_NAMES = ("audio", "device")
    FUNCTION = "generate"
    CATEGORY = "TubeAiFolw/Narration"

    def generate(self, engine, reference_audio, text, reference_text="", speed=1.0, require_gpu=False):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as directory:
            work = Path(directory)
            voice, target, batch = (work / name for name in ("voice.wav", "segment.wav", "batch.json"))
            save_audio(reference_audio, voice)
            batch.write_text(json.dumps([{
                "segment_id": "segment", "text": text, "output_path": str(target),
            }]), encoding="utf-8")
            device_file = work / "device.json"
            common = ["--batch-file", batch, "--voice", voice, "--device-report", device_file,
                      "--result-file", work / "result.json", "--progress-file", work / "progress.json"]
            if require_gpu:
                common.append("--require-gpu")
            if engine == "Qwen3-TTS":
                run_qwen(common, reference_text)
                adjust_tempo(target, speed)
            elif engine == "IndexTTS":
                run_engine("index", ["index_tts_runner.py", "--index-root", ROOT / "engines/index",
                                     "--model-dir", MODELS / "IndexTTS", *common])
            else:
                if not reference_text.strip():
                    raise ValueError("CosyVoice2 requires the reference transcript")
                run_engine("cosyvoice", ["cosyvoice_runner.py", "--cosyvoice-root", ROOT / "engines/cosyvoice",
                                        "--model-dir", MODELS / "Cosyvoice2-Yue-ZoengJyutGaai",
                                        "--reference-text", reference_text, "--speed", speed, *common])
            samples, rate = soundfile.read(target, dtype="float32", always_2d=True)
            device = json.loads(device_file.read_text(encoding="utf-8"))
            return ({"waveform": torch.from_numpy(samples.T.copy()).unsqueeze(0), "sample_rate": rate}, device)


class NarrationAlign:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "audio": ("AUDIO",),
            "text": ("STRING", {"multiline": True}),
            "language": (["Chinese", "English", "Cantonese"],),
        }}

    RETURN_TYPES = ("STRING",)
    FUNCTION = "align"
    OUTPUT_NODE = True
    CATEGORY = "TubeAiFolw/Narration"

    def align(self, audio, text, language):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as directory:
            work = Path(directory)
            wav, transcript, result = (work / name for name in ("audio.wav", "text.txt", "alignment.json"))
            save_audio(audio, wav)
            transcript.write_text(text, encoding="utf-8")
            try:
                run_engine("align", ["align.py", MODELS / "Qwen3-ForcedAligner-0.6B",
                                     wav, transcript, language, result])
            except (subprocess.SubprocessError, OSError, RuntimeError):
                return {"ui": {"alignment_error": ["Forced alignment failed"]}, "result": ("",)}
            timestamps = result.read_text(encoding="utf-8")
            return {"ui": {"timestamps": [timestamps]}, "result": (timestamps,)}


class NarrationSaveWav:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"audio": ("AUDIO",)}, "optional": {"device": ("STRING", {"default": ""})}}

    RETURN_TYPES = ()
    FUNCTION = "save"
    OUTPUT_NODE = True
    CATEGORY = "TubeAiFolw/Narration"

    def save(self, audio, device=""):
        subfolder = "TubeAiFolwNarration"
        directory = Path(folder_paths.get_output_directory()) / subfolder
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}.wav"
        target = directory / filename
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            staged = Path(temporary) / filename
            save_audio(audio, staged)
            staged.replace(target)
        return {"ui": {"audio": [{"filename": filename, "subfolder": subfolder, "type": "output"}],
                       "device": [device]}}


class NarrationBatch:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "manifest": ("STRING",), "job_key": ("STRING",),
            "engine": (["Qwen3-TTS", "IndexTTS", "CosyVoice2", "alignment"],),
            "language": (["English", "Chinese", "Cantonese"],),
        }, "optional": {
            "reference_audio": ("AUDIO",), "reference_text": ("STRING",),
            "second_audio": ("AUDIO",), "second_text": ("STRING",),
            "second_speed": ("FLOAT", {"default": 1.0, "min": 0.5, "max": 2.0}),
            "speed": ("FLOAT", {"default": 1.0, "min": 0.5, "max": 2.0}),
        }}

    RETURN_TYPES = ()
    FUNCTION = "generate"
    OUTPUT_NODE = True
    CATEGORY = "TubeAiFolw/Narration"

    def generate(self, manifest, job_key, engine, language, reference_audio=None, reference_text="", speed=1.0,
                 second_audio=None, second_text="", second_speed=1.0):
        rows = json.loads(manifest)
        limit = 20 if engine in ("Qwen3-TTS", "alignment") else 4
        if not re.fullmatch(r"[0-9a-f]{32}", job_key) or not isinstance(rows, list) or not 1 <= len(rows) <= limit:
            raise ValueError("Invalid narration batch")
        ids = set()
        for row in rows:
            idx, text, spoken = row["index"], row["text"], row["spoken"]
            if type(idx) is not int or not 1 <= idx <= 50000 or idx in ids or not 0 < len(text) <= 5000 or len(spoken) > 5000:
                raise ValueError("Invalid narration segment")
            ids.add(idx)
        with tempfile.TemporaryDirectory(prefix=f"{job_key}-", dir=ROOT / "tmp") as directory:
            work = Path(directory)
            if any(row.get("second") for row in rows):
                if engine != "Qwen3-TTS" or second_audio is None or not compatible_runner(
                        "qwen3_tts_runner.py", "MIXED_QWEN_PROTOCOL"):
                    raise ValueError("Missing second Qwen reference")
                save_audio(second_audio, work / "second.wav")
                (work / "second.txt").write_text(second_text, encoding="utf-8")
            device, failures = "", {}
            if engine != "alignment":
                speeds = {str(row["index"]): (second_speed if row.get("second") else speed)
                          if engine == "Qwen3-TTS" else 1 for row in rows}
                (work / "publish.json").write_text(json.dumps({"speeds": speeds, "audio": {}}), encoding="utf-8")
                try:
                    device, failures = self._synthesize(work, rows, engine, reference_audio, reference_text, speed)
                finally:
                    report = work / "memory.log"
                    if report.is_file():
                        for line in report.read_text(encoding="utf-8").splitlines():
                            print(f"narration job={job_key} {line}", flush=True)
            align_inputs, results = [], []
            for row in rows:
                idx = row["index"]
                result = {"index": idx}
                if engine == "alignment":
                    if row["filename"] != f"tubeaifolw-batch-{job_key}-{idx}.wav":
                        raise ValueError("Invalid alignment audio name")
                    wav = Path(folder_paths.get_input_directory()) / row["filename"]
                else:
                    wav = work / f"{idx}.wav"
                    if wav.is_file() and device.startswith("cuda:"):
                        result["audio"] = publish_ready(work, [idx])[str(idx)]
                        if speeds[str(idx)] != 1:
                            wav = work / f"{idx}.adjusted.wav"
                    else:
                        result["failure"] = failures.get(str(idx), "inference")
                if wav.is_file() and row["spoken"]:
                    align_inputs.append({"id": str(idx), "wav": str(wav), "text": row["spoken"]})
                results.append(result)
            aligned = self._align(work, align_inputs, language)
            for row in results:
                value = aligned.get(str(row["index"]), [])
                row["alignment"] = value if isinstance(value, list) else []
                if engine == "alignment" and not row["alignment"]:
                    row["failure"] = value.get("failure", "inference") if isinstance(value, dict) else "inference"
            return {"ui": {"segments": [json.dumps(results, ensure_ascii=False)], "device": [device]}}

    @staticmethod
    def _synthesize(work, rows, engine, reference_audio, reference_text, speed):
        voice, batch, device = (work / name for name in ("voice.wav", "batch.json", "device.json"))
        save_audio(reference_audio, voice)
        batch.write_text(json.dumps([
            {"segment_id": str(row["index"]), "text": row["text"], "second": bool(row.get("second")),
             "output_path": str(work / f"{row['index']}.wav")}
            for row in rows
        ]), encoding="utf-8")
        common = ["--batch-file", batch, "--voice", voice, "--device-report", device, "--require-gpu",
                  "--result-file", work / "results.json", "--progress-file", work / "progress.json"]
        failures = {}
        try:
            if engine == "Qwen3-TTS":
                run_qwen(common, reference_text, len(rows))
            elif engine == "IndexTTS":
                run_engine("index", ["index_tts_runner.py", "--index-root", ROOT / "engines/index",
                                     "--model-dir", MODELS / "IndexTTS", *common])
            else:
                run_engine("cosyvoice", ["cosyvoice_runner.py", "--cosyvoice-root", ROOT / "engines/cosyvoice",
                                         "--model-dir", MODELS / "Cosyvoice2-Yue-ZoengJyutGaai",
                                         "--reference-text", reference_text, "--speed", speed, *common])
        except subprocess.SubprocessError as exc:
            reason = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "process"
            if not device.is_file():
                raise RuntimeError(f"Narration TTS {reason}") from None
            failures = {str(row["index"]): reason for row in rows}
            try:
                for item in json.loads((work / "results.json").read_text(encoding="utf-8")):
                    if isinstance(item, dict) and item.get("failure") in ("oom", "inference"):
                        failures[str(item["segment_id"])] = item["failure"]
            except (OSError, ValueError, TypeError, KeyError):
                pass
        return json.loads(device.read_text(encoding="utf-8")), failures

    @staticmethod
    def _align(work, rows, language):
        if not rows:
            return {}
        manifest, result = work / "align-input.json", work / "align-result.json"
        manifest.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
        reason = "inference"
        try:
            run_engine("align", ["align.py", MODELS / "Qwen3-ForcedAligner-0.6B", "--batch", manifest, language, result],
                       segments=len(rows))
        except (subprocess.SubprocessError, OSError, ValueError, RuntimeError) as exc:
            reason = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "process"

        def read_checkpoint(path):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                return {}

        aligned = read_checkpoint(result)
        failures = read_checkpoint(work / "align-result.json.failures")
        return {row["id"]: aligned.get(row["id"]) or failures.get(row["id"], {"failure": reason})
                for row in rows}

    @staticmethod
    def _publish(wav):
        subfolder = "TubeAiFolwNarration"
        directory = Path(folder_paths.get_output_directory()) / subfolder
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}.wav"
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            staged = Path(temporary) / filename
            shutil.copyfile(wav, staged)
            staged.replace(directory / filename)
        return {"filename": filename, "subfolder": subfolder, "type": "output"}


NODE_CLASS_MAPPINGS = {
    "TubeAiFolwNarrationTTS": NarrationTTS,
    "TubeAiFolwNarrationAlign": NarrationAlign,
    "TubeAiFolwNarrationSaveWav": NarrationSaveWav,
    "TubeAiFolwNarrationBatch": NarrationBatch,
}
