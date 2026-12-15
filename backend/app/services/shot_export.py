"""Conservative AVC stream-copy admission and recoverable local export storage."""
import json
import logging
import re
import shutil
import time
from functools import lru_cache
from threading import Lock
from tempfile import TemporaryDirectory
from itertools import chain
from contextlib import closing, contextmanager
from fractions import Fraction
from hashlib import sha256
from pathlib import Path

from app.infrastructure.ffmpeg import media_rows
from app.infrastructure import process_runner

# The list section includes display matrices on both FFprobe 4.4 and newer builds.
ENTRIES = ("packet=pts,dts,duration,pos,size,flags:stream=codec_name,codec_tag_string,profile,level,"
           "width,height,pix_fmt,sample_aspect_ratio,has_b_frames,field_order,time_base,start_pts,"
           "duration_ts,nb_frames,extradata_hash,nal_length_size,color_space,color_range,color_transfer,"
           "color_primaries:stream_side_data_list")
progress: dict[str, str] = {}
warnings: dict[str, str] = {}
decisions: dict[str, tuple[str, str]] = {}


_cleanup_lock = Lock()
_cleaning: set[str] = set()


def cleaning(batch_id: str) -> bool:
    with _cleanup_lock:
        return batch_id in _cleaning


@contextmanager
def claim_cleanup(batch_id: str):
    with _cleanup_lock:
        acquired = batch_id not in _cleaning
        if acquired:
            _cleaning.add(batch_id)
    try:
        yield acquired
    finally:
        if acquired:
            with _cleanup_lock:
                _cleaning.remove(batch_id)


class ExportLimitError(ValueError):
    """The selected export path exceeds a storage limit."""


def _valid_sample(source, packet, first):
    # AVCC length-prefixed NAL units. Reject in-band parameter changes and non-IDR starts.
    offset, remaining = int(packet["pos"]), int(packet["size"])
    if offset < 0 or (first and "K" not in packet["flags"]) or set("CD") & set(packet["flags"]):
        return False
    picture = False
    while remaining >= 5:
        source.seek(offset)
        header = source.read(5)
        if len(header) != 5:
            return False
        size = int.from_bytes(header[:4], "big")
        kind = header[4] & 31
        if not size or size + 4 > remaining or kind not in (1, 5, 6, 9, 12) or (first and kind == 1):
            return False
        picture |= kind in (1, 5)
        offset += size + 4
        remaining -= size + 4
    return picture and remaining == 0


def signature(path, count, width, height, project, *, reasons=None):
    expected = dict(codec_name="h264", codec_tag_string="avc1", width=str(width), height=str(height),
                    sample_aspect_ratio="1:1", pix_fmt="yuv420p", has_b_frames="0", field_order="progressive",
                    start_pts="0", nal_length_size="4", nb_frames=str(count))

    def reject(reason, message="视频编码参数或时间戳不符合直拼要求"):
        if reasons is not None:
            reasons.append(message)
        logging.getLogger(__name__).info("Stream copy rejected for %s: %s", path.name, reason)
        return None

    seen = 0
    stream = None
    step = None
    try:
        with path.open("rb") as source, closing(media_rows(path, ENTRIES, project)) as rows:
            for kind, row in rows:
                if kind == "stream" and any(key.rsplit(":", 1)[-1] in (
                    "side_data_type", "rotation", "displaymatrix"
                ) for key in row):
                    return reject("display metadata", "视频包含旋转或显示变换")
                if kind == "stream" and stream is None:
                    stream = row
                elif kind == "packet" and seen < count:
                    step = step or int(row["duration"])
                    if row["pts"] != row["dts"]:
                        return reject("presentation/decode timestamps differ", "显示时间与解码时间不同，可能含 B 帧")
                    if int(row["pts"]) != seen * step or int(row["duration"]) != step:
                        return reject(f"packet {seen}: expected pts=dts={seen * step}, duration={step}, "
                                      f"actual pts={row['pts']}, dts={row['dts']}, duration={row['duration']}",
                                      "视频时间戳不连续或帧时长不一致")
                    if not _valid_sample(source, row, seen == 0):
                        return reject(f"invalid AVC sample {seen}", "视频关键帧或编码数据不符合直拼要求")
                    seen += 1
                else:
                    return reject("unexpected stream or packet", "视频包含额外的流或帧数超出目标")
        if (seen != count or not stream or not expected.items() <= stream.items()
                or not stream["extradata_hash"].startswith("SHA256:")
                or Fraction(stream["time_base"]) * step != Fraction(1, 30)
                or int(stream["duration_ts"]) != count * step):
            mismatch = {k: stream.get(k) for k, v in expected.items() if stream and stream.get(k) != v}
            if stream and stream.get("has_b_frames") not in ("0", None):
                return reject("B frames", "视频含 B 帧，直拼要求无 B 帧")
            if stream and stream.get("field_order") in ("unknown", None):
                return reject("unknown field order", "FFprobe 无法确认逐行扫描")
            if stream and (stream.get("width"), stream.get("height")) != (str(width), str(height)):
                return reject("resolution", "视频分辨率与目标分辨率不同")
            if seen != count or (stream and step and Fraction(stream["time_base"]) * step != Fraction(1, 30)):
                return reject("timing", "帧数或帧率与目标 30 fps 时间轴不符")
            return reject(f"frames={seen}/{count}, step={step}, time_base={(stream or {}).get('time_base')}, "
                          f"mismatched parameters={mismatch}")
        return {k: v for k, v in stream.items() if k not in ("nb_frames", "duration_ts")}
    except (ValueError, KeyError, ZeroDivisionError):
        return reject("unreadable metadata", "无法完整读取视频编码信息")


def check_timeline(path, count, time_base, project):
    step = Fraction(1, 30) / Fraction(time_base)
    seen = 0
    with closing(media_rows(path, "packet=pts,dts,duration", project, video_only=True)) as rows:
        for kind, row in rows:
            if (kind != "packet" or int(row.get("pts", -1)) != seen * step
                    or row.get("pts") != row.get("dts") or int(row.get("duration", -1)) != step):
                raise ValueError("成片视频时间戳不连续。")
            seen += 1
    if seen != count:
        raise ValueError("成片视频包数量不符。")


def check_space(directory, needed):
    required = needed + max(2 << 30, needed // 5)
    free = shutil.disk_usage(directory).free
    if free < required:
        raise ExportLimitError(f"导出磁盘空间不足，预计需 {required / 2**30:.2f} GiB，剩余 {free / 2**30:.2f} GiB。")


def update_forecast(cache, project, required, remaining, encoded_bytes, encoded_frames):
    """Estimate the remaining MOVs and their copy in the final MP4."""
    warnings.pop(project, None)
    if not remaining:
        return
    projected = (remaining * encoded_bytes + encoded_frames - 1) // encoded_frames
    try:
        check_space(cache, required + 2 * projected)
    except ExportLimitError as exc:
        warnings[project] = f"动态预测（仍在继续导出）：{exc}"


def digest(values):
    return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def file_hash(path: Path, project: str) -> str:
    digest = sha256()
    with path.open("rb") as source:
        while True:
            process_runner.check_cancelled(project)
            chunk = source.read(1024 * 1024)
            if not chunk:
                return digest.hexdigest()
            digest.update(chunk)


class InputChanged(ValueError):
    """Retry with fresh inputs, never fall back using the old cache keys."""


class ExportInputs:
    def __init__(self, project: str):
        self.project = project
        self.stamps = {}
        self.hashes = {}

    @staticmethod
    def stamp(path: Path):
        # Creating/removing staging hard links changes ctime, even for unchanged data.
        info = path.stat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def capture(self, path: Path) -> str:
        if path not in self.hashes:
            self.stamps[path] = self.stamp(path)
            value = file_hash(path, self.project)
            self.check(path)
            self.hashes[path] = value
        return self.hashes[path]

    def check(self, path: Path):
        process_runner.check_cancelled(self.project)
        if path.is_symlink() or self.stamp(path) != self.stamps[path]:
            raise InputChanged(f"导出期间素材已变化，请确认后重新合并：{path.name}")

    def verify(self, path: Path):
        self.check(path)
        if file_hash(path, self.project) != self.hashes[path]:
            raise InputChanged(f"导出期间素材内容已变化，请确认后重新合并：{path.name}")
        self.check(path)

    def track_clip(self, clip: Path, checksum: str, stamp: tuple):
        # Pin the identity observed before hashing, including across atomic rename.
        self.stamps[clip] = stamp
        self.hashes[clip] = checksum
        self.check(clip)

    def verify_clips(self, directory: Path, count: int):
        for index in range(count):
            clip = directory / f"{index:06d}.mov"
            self.verify(clip)

    def check_all(self):
        for path in self.stamps:
            self.check(path)


@contextmanager
def staging_directory(cache: Path):
    temporary = TemporaryDirectory(dir=cache)
    try:
        yield Path(temporary.name)
    finally:
        try:
            temporary.cleanup()
        except OSError:
            # The MP4 may already be published. Retry cleanup with the batch cache.
            logging.getLogger(__name__).warning("Unable to remove export staging files", exc_info=True)


_last_build = None


def build_digest(path: Path, project: str) -> str:
    global _last_build
    if not path.is_file():
        return str(path)
    stat = path.stat()
    identity = (path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    cached = _last_build
    if cached and cached[0] == identity:
        return cached[1]
    value = file_hash(path, project)
    _last_build = (identity, value)
    return value


def redirected(directory: Path) -> bool:
    if directory.is_symlink() or (hasattr(directory, "is_junction") and directory.is_junction()):
        return True
    return directory.resolve() != directory.parent.resolve() / directory.name


class PartialIndex:
    """Scan each archive once during bulk deletion. Only unlink claimed batches."""

    def __init__(self):
        self.scanned: set[Path] = set()
        self.files: dict[Path, list[Path]] = {}

    def remove(self, output: Path):
        directory = output.parent
        if directory not in self.scanned and directory.is_dir():
            pattern = re.compile(r"\.(.+)\.[0-9a-f]{8}\.partial\.mp4", re.DOTALL)
            for path in directory.iterdir():
                if match := pattern.fullmatch(path.name):
                    target = directory / (match[1] + ".mp4")
                    self.files.setdefault(target, []).append(path)
            self.scanned.add(directory)
        for path in self.files.pop(output, []):
            if not path.is_symlink() and path.is_file():
                path.unlink(missing_ok=True)


def _partials(cache: Path, output: Path | None, project: str | None = None):
    if output and output.parent.is_dir():
        pattern = re.compile(r"\." + re.escape(output.stem) + r"\.[0-9a-f]{8}\.partial\.mp4")
        for path in output.parent.iterdir():
            if project:
                process_runner.check_cancelled(project)
            if pattern.fullmatch(path.name) and not path.is_symlink() and path.is_file():
                yield path
    if not cache.is_dir() or redirected(cache):
        return
    manifest = r"\.(?:[0-9]{6}\.json|published\.json|clips\.ffconcat)\.[0-9a-f]{8}\.tmp"
    for path in cache.iterdir():
        if project:
            process_runner.check_cancelled(project)
        if path.is_symlink():
            continue
        if (re.fullmatch(r"\.[0-9]{6}\.[0-9a-f]{8}\.partial\.mov", path.name)
                or re.fullmatch(manifest, path.name)) and path.is_file():
            yield path
        elif re.fullmatch(r"tmp[a-z0-9_]{8}", path.name) and path.is_dir() and not redirected(path):
            for child in path.iterdir():
                if project:
                    process_runner.check_cancelled(project)
                if (re.fullmatch(r"[0-9]{6}\.mp4|clips\.ffconcat|\.clips\.ffconcat\.[0-9a-f]{8}\.tmp", child.name)
                        and not child.is_symlink() and child.is_file()):
                    yield child
            yield path


def clear_interrupted(cache: Path, output: Path | None, project: str | None):
    for path in _partials(cache, output, project):
        if path.is_dir():
            if not any(path.iterdir()):
                path.rmdir()
        else:
            path.unlink(missing_ok=True)


def discard_obsolete(clip: Path, key: str):
    """Only retire managed clips with a known different encoding key."""
    receipt = clip.with_suffix(".json")
    if clip.is_symlink() or receipt.is_symlink() or not clip.is_file():
        return
    try:
        record = json.loads(receipt.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return
    previous = record.get("key") if isinstance(record, dict) else None
    if isinstance(previous, str) and re.fullmatch("[0-9a-f]{64}", previous) and previous != key:
        clip.unlink()
        receipt.unlink(missing_ok=True)


def verified(path: Path, key: str, project: str, receipt: Path | None = None,
             *, inputs: ExportInputs | None = None) -> bool:
    try:
        receipt = receipt or path.with_suffix(".json")
        if receipt.is_symlink() or path.is_symlink() or not path.is_file():
            return False
        record = json.loads(receipt.read_text(encoding="utf8"))
        stamp = ExportInputs.stamp(path)
        if (not isinstance(record, dict) or record.get("key") != key
                or record.get("sha256") != file_hash(path, project)):
            return False
        if inputs is not None:
            inputs.track_clip(path, record["sha256"], stamp)
        return True
    except InputChanged:
        raise
    except (OSError, ValueError):
        return False


def check_file_limit(directory: Path, estimated_size: int):
    """Best effort for removable FAT volumes. Actual write errors are still authoritative."""
    if estimated_size < 1 << 32:
        return
    import sys
    if sys.platform == "win32":
        import ctypes
        volume = ctypes.create_unicode_buffer(32768)
        name = ctypes.create_unicode_buffer(256)
        kernel = ctypes.windll.kernel32
        if not kernel.GetVolumePathNameW(str(directory.resolve()), volume, len(volume)):
            return
        if not kernel.GetVolumeInformationW(volume.value, None, 0, None, None, None, name, len(name)):
            return
        fs = name.value.lower()
    elif sys.platform == "darwin":
        import plistlib
        import subprocess
        try:
            mount = directory.resolve()
            while mount.parent != mount and not mount.is_mount():
                mount = mount.parent
            result = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", str(mount)],
                                    capture_output=True, timeout=3)
            if result.returncode:
                return
            fs = plistlib.loads(result.stdout).get("FilesystemType", "").lower()
        except (OSError, subprocess.TimeoutExpired, plistlib.InvalidFileException):
            return
    else:
        return
    if fs in {"msdos", "fat", "fat32"}:
        raise ExportLimitError("预计成片达到 4 GiB，当前磁盘不支持，请使用 exFAT、NTFS 或 APFS。")


def cache_files(cache: Path):
    """Only names reserved by the exporter, never links or nested user files."""
    if redirected(cache) or not cache.is_dir():
        return
    for path in cache.iterdir():
        if (re.fullmatch(r"[0-9]{6}\.(mov|json)|clips\.ffconcat|published\.json", path.name)
                and not path.is_symlink() and path.is_file()):
            yield path


@lru_cache(maxsize=128)
def _measure_cache(cache: Path, output: Path | None, modified_ns: tuple, interval: int) -> tuple[int, bool]:
    total = 0
    present = False
    for path in chain(cache_files(cache), _partials(cache, output)):
        info = path.stat()
        if path.is_file():
            present = True
            if info.st_nlink == 1:
                total += info.st_size
    return total, present


def cache_info(cache: Path, output: Path | None = None) -> tuple[int | None, bool]:
    try:
        if redirected(cache) or not cache.parent.is_dir():
            return 0, False
        # Directory changes invalidate immediately. Bound staleness for in-place edits.
        stamp = (cache.stat().st_mtime_ns if cache.is_dir() else None, cache.parent.stat().st_mtime_ns)
        return _measure_cache(cache, output, stamp, int(time.monotonic() // 30))
    except (OSError, RuntimeError):
        return None, False


def remove_cache(cache: Path, output: Path | None):
    if redirected(cache):
        raise ValueError("无法清理重定向的导出缓存目录。")
    _measure_cache.cache_clear()
    clear_interrupted(cache, output, None)
    for path in cache_files(cache):
        path.unlink(missing_ok=True)
    if cache.is_dir() and not any(cache.iterdir()):
        cache.rmdir()
