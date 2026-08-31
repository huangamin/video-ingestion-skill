#!/usr/bin/env python3
"""Interactive, reusable video-ingestion pipeline for authorized media."""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


DEFAULT_DESTINATION = Path.home() / "Videos" / "Video Ingestion"
DESTINATION = Path(
    os.environ.get("VIDEO_INGESTION_DESTINATION", DEFAULT_DESTINATION)
).expanduser()
SYSTEM_DIR_NAME = "_system"
DEFAULT_FORMAT = (
    "bv[height<=1080][ext=mp4]+ba[ext=m4a]/"
    "b[height<=1080][ext=mp4]/"
    "bv[height<=1080]+ba/b[height<=1080]"
)
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
TRACKING_QUERY_KEYS = {
    "feature", "si", "spm_id_from", "share_source", "share_medium",
    "vd_source", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
}
SEQUENCE_PATTERNS = (
    re.compile(r"(?i)(?:^|\s)p\s*0*(\d{1,4})(?=\s|$)"),
    re.compile(r"第\s*0*(\d{1,4})\s*(?:课|讲|节|集|章)"),
    re.compile(r"课时\s*0*(\d{1,4})"),
    re.compile(r"^\s*[\[【(]?0*(\d{1,4})[\]】).、_\-\s]"),
)


class PipelineError(RuntimeError):
    """Expected, user-facing pipeline failure."""


@dataclass(frozen=True)
class CourseFields:
    level: str
    course_name: str
    subject: str
    sequence: int
    difficulty: str | None = None

    def filename(self) -> str:
        difficulty = f"【{self.difficulty}】" if self.difficulty else ""
        return (
            f"{self.level}-【{self.sequence:02d}】{difficulty}"
            f"{self.course_name}-{self.subject}.mp4"
        )

    def output_path(self) -> Path:
        return DESTINATION / self.subject / self.level / self.filename()


def utc_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def configure_console_output() -> None:
    """Keep redirected UTF-8 downloader output printable on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure:
            reconfigure(encoding="utf-8", errors="replace")


def clean_course_value(value: str, field_name: str) -> str:
    cleaned = value.strip().rstrip(". ")
    if not cleaned:
        raise PipelineError(f"{field_name} 不能为空。")
    if INVALID_FILENAME_CHARS.search(cleaned):
        raise PipelineError(
            f"{field_name} 包含 Windows 文件名不允许的字符：<>:\"/\\|?* 或控制字符。"
        )
    if cleaned.upper() in WINDOWS_RESERVED_NAMES:
        raise PipelineError(f"{field_name} 不能使用 Windows 保留名称 {cleaned!r}。")
    if len(cleaned) > 120:
        raise PipelineError(f"{field_name} 过长（最多 120 个字符）。")
    return cleaned


def validate_sequence(sequence: int | str) -> int:
    try:
        value = int(sequence)
    except (TypeError, ValueError) as exc:
        raise PipelineError("课程序号必须是正整数。") from exc
    if not 1 <= value <= 9999:
        raise PipelineError("课程序号必须在 1 到 9999 之间。")
    return value


def validate_difficulty(difficulty: str | None) -> str | None:
    if difficulty is None or not difficulty.strip():
        return None
    value = clean_course_value(difficulty, "难度标记")
    if len(value) > 20:
        raise PipelineError("难度标记过长（最多 20 个字符）。")
    return value


def validate_course_fields(level: str, course_name: str, subject: str,
                           sequence: int | str,
                           difficulty: str | None = None) -> CourseFields:
    level = level.strip()
    if level not in {"基础", "进阶"}:
        raise PipelineError("课程等级必须严格为“基础”或“进阶”。")
    return CourseFields(
        level=level,
        course_name=clean_course_value(course_name, "课程名称"),
        subject=clean_course_value(subject, "学科"),
        sequence=validate_sequence(sequence),
        difficulty=validate_difficulty(difficulty),
    )


def detect_sequence(metadata: dict[str, Any], url: str) -> tuple[int | None, str]:
    """Find an explicit source sequence without treating arbitrary numbers as order."""
    title = str(metadata.get("title") or "")
    for pattern in SEQUENCE_PATTERNS:
        match = pattern.search(title)
        if match:
            return validate_sequence(match.group(1)), "source_title"

    for field in ("playlist_index", "episode_number", "chapter_number"):
        value = metadata.get(field)
        if value not in (None, "", 0, "0"):
            return validate_sequence(value), f"metadata_{field}"

    query = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
    if str(query.get("p", "")).isdigit():
        return validate_sequence(query["p"]), "url_p"

    media_id = str(metadata.get("id") or "")
    match = re.search(r"(?i)_p0*(\d{1,4})$", media_id)
    if match:
        return validate_sequence(match.group(1)), "media_id"
    return None, "automatic_next_available"


def detect_difficulty(metadata: dict[str, Any]) -> tuple[str | None, str]:
    title = str(metadata.get("title") or "")
    matches = re.findall(r"[（(]([^（）()]{1,20})[）)]", title)
    for value in reversed(matches):
        if any(marker in value for marker in ("易", "中档", "难")):
            return validate_difficulty(value), "source_title"
    return None, "none"


def next_available_sequence(subject: str, level: str) -> int:
    directory = DESTINATION / subject / level
    used: list[int] = []
    if directory.is_dir():
        pattern = re.compile(rf"^{re.escape(level)}-【(\d{{1,4}})】")
        for path in directory.glob("*.mp4"):
            match = pattern.match(path.name)
            if match:
                used.append(int(match.group(1)))
    return max(used, default=0) + 1


def normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise PipelineError("URL 必须是有效的 http:// 或 https:// 地址。")
    query = [
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in TRACKING_QUERY_KEYS
    ]
    return urlunsplit((
        parts.scheme.lower(), parts.netloc.lower(), parts.path,
        urlencode(query, doseq=True), "",
    ))


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def run_visible(command: list[str]) -> tuple[int, str]:
    """Show progress while retaining a small failure tail for structured logging."""
    process = subprocess.Popen(
        command,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
    )
    tail: list[str] = []
    assert process.stdout is not None
    for line in process.stdout:
        print(line, end="")
        tail.append(line.rstrip())
        if len(tail) > 80:
            tail.pop(0)
    return process.wait(), "\n".join(tail)


def require_tools() -> dict[str, str]:
    tools: dict[str, str] = {}
    for name in ("yt-dlp", "ffmpeg", "ffprobe"):
        resolved = shutil.which(name)
        if not resolved:
            raise PipelineError(
                f"缺少 {name}。请先安装并确认它已加入 PATH；脚本不会自动安装软件。"
            )
        tools[name] = resolved
    return tools


def redact_command(command: Iterable[str]) -> list[str]:
    result: list[str] = []
    redact_next = False
    for value in command:
        if redact_next:
            result.append("<redacted>")
            redact_next = False
        else:
            result.append(value)
            redact_next = value in {"--cookies", "--username", "--password", "--video-password"}
    return result


def concise_error(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [line for line in lines if "error" in line.lower() or "unsupported" in line.lower()]
    return (errors[-1] if errors else (lines[-1] if lines else "未知错误"))[-2000:]


def classify_failure(message: str) -> str:
    text = message.lower()
    categories = [
        ("drm_protected", ("drm protected", "protected by drm", "drm-protected")),
        ("private_or_members_only", ("private video", "members-only", "members only", "会员")),
        ("geo_restricted", ("not available in your country", "geo-restricted", "geographic restriction")),
        ("age_restricted", ("age-restricted", "age restricted", "confirm your age")),
        ("login_or_authorization_required", ("sign in", "login required", "log in", "cookies")),
        ("rate_limited_or_bot_check", ("too many requests", "http error 429", "not a bot", "captcha")),
        ("removed_or_unavailable", ("video unavailable", "has been removed", "not available", "不存在")),
        ("network_error", ("timed out", "temporary failure", "connection reset", "unable to download webpage")),
    ]
    for category, needles in categories:
        if any(needle in text for needle in needles):
            return category
    return "extractor_or_download_error"


def yes_no(prompt: str, *, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    answer = input(f"{prompt} {suffix} ").strip().lower()
    if not answer:
        return default
    return answer in {"y", "yes", "是", "好", "确认"}


def choose(prompt: str, choices: set[str]) -> str:
    while True:
        answer = input(prompt).strip().upper()
        if answer in choices:
            return answer
        print(f"请输入：{' / '.join(sorted(choices))}")


def format_duration(seconds: Any) -> str:
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return "未知"
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def best_resolution(metadata: dict[str, Any]) -> str:
    dimensions = [
        (int(item.get("width") or 0), int(item.get("height") or 0))
        for item in metadata.get("formats", [])
        if item.get("vcodec") != "none"
    ]
    width, height = max(dimensions, key=lambda item: (item[1], item[0]), default=(0, 0))
    return f"{width}×{height}" if width and height else (f"{height}p" if height else "未知")


class StateStore:
    def __init__(self, destination: Path) -> None:
        self.root = destination / SYSTEM_DIR_NAME
        self.temp_root = self.root / "temp"
        self.index_path = self.root / "source_index.json"
        self.native_archive_path = self.root / "download_archive.txt"
        self.events_path = self.root / "events.jsonl"
        self.csv_path = self.root / "downloads.csv"
        self.lock_path = self.root / "pipeline.lock"
        self.lock_fd: int | None = None

    def prepare(self) -> None:
        self.temp_root.mkdir(parents=True, exist_ok=True)

    def acquire(self) -> None:
        self.prepare()
        try:
            self.lock_fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(self.lock_fd, f"pid={os.getpid()} time={utc_now()}".encode("utf-8"))
        except FileExistsError as exc:
            raise PipelineError(
                f"检测到另一个任务正在运行（锁文件：{self.lock_path}）。"
                "确认没有其他任务后，可使用 --clear-stale-lock。"
            ) from exc

    def release(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None
        with contextlib.suppress(FileNotFoundError):
            self.lock_path.unlink()

    def clear_lock(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            self.lock_path.unlink()

    def load_index(self) -> dict[str, Any]:
        if not self.index_path.exists():
            return {"schema_version": 3, "items": {}, "url_map": {}, "url_hash_map": {}}
        try:
            index = json.loads(self.index_path.read_text(encoding="utf-8"))
            if not isinstance(index.get("items"), dict) or not isinstance(index.get("url_map"), dict):
                raise ValueError("items/url_map 必须是对象")
            index["schema_version"] = 3
            index.setdefault("url_hash_map", {})
            return index
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise PipelineError(f"来源索引损坏，未继续：{self.index_path} ({exc})") from exc

    def save_index(self, index: dict[str, Any]) -> None:
        temporary = self.index_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
        temporary.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self.index_path)

    def event(self, event_type: str, **fields: Any) -> None:
        self.prepare()
        record = {"timestamp": utc_now(), "event": event_type, **fields}
        with self.events_path.open("a", encoding="utf-8", newline="") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def append_native_archive(self, archive_key: str) -> None:
        existing = set()
        if self.native_archive_path.exists():
            existing = {
                line.strip() for line in self.native_archive_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            }
        if archive_key and archive_key not in existing:
            with self.native_archive_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(archive_key + "\n")

    def merge_native_archive(self, session_archive: Path | None, fallback_key: str) -> None:
        keys: list[str] = []
        if session_archive and session_archive.exists():
            keys.extend(
                line.strip() for line in session_archive.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        if fallback_key:
            keys.append(fallback_key)
        for key in dict.fromkeys(keys):
            self.append_native_archive(key)

    def native_archive_contains(self, archive_key: str) -> bool:
        if not archive_key or not self.native_archive_path.exists():
            return False
        return archive_key in {
            line.strip() for line in self.native_archive_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        }

    def success_csv(self, fields: CourseFields, url: str, source_key: str,
                    platform: str, title: str, output: Path, action: str) -> None:
        columns = [
            "timestamp", "sequence", "difficulty", "level", "course_name", "subject",
            "platform", "source_title",
            "source_key", "source_url", "output_path", "media_action",
        ]
        row = {
            "timestamp": utc_now(), "sequence": fields.sequence,
            "difficulty": fields.difficulty or "",
            "level": fields.level, "course_name": fields.course_name,
            "subject": fields.subject, "platform": platform, "source_title": title,
            "source_key": source_key, "source_url": url, "output_path": str(output),
            "media_action": action,
        }
        if self.csv_path.exists():
            with self.csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                old_columns = reader.fieldnames or []
                old_rows = list(reader)
            if old_columns != columns:
                temporary = self.csv_path.with_suffix(f".{uuid.uuid4().hex}.tmp")
                with temporary.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=columns)
                    writer.writeheader()
                    for old_row in old_rows:
                        match = re.search(r"【(\d{1,4})】", old_row.get("output_path", ""))
                        upgraded = {column: old_row.get(column, "") for column in columns}
                        upgraded["sequence"] = old_row.get("sequence") or (
                            str(int(match.group(1))) if match else ""
                        )
                        upgraded["difficulty"] = old_row.get("difficulty", "")
                        writer.writerow(upgraded)
                os.replace(temporary, self.csv_path)
        new_file = not self.csv_path.exists()
        with self.csv_path.open("a", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            if new_file:
                writer.writeheader()
            writer.writerow(row)


def auth_args(args: argparse.Namespace) -> list[str]:
    if args.cookies_file:
        cookie_path = Path(args.cookies_file).expanduser().resolve()
        if not cookie_path.is_file():
            raise PipelineError(f"cookies 文件不存在：{cookie_path}")
        return ["--cookies", str(cookie_path)]
    if args.cookies_from_browser:
        return ["--cookies-from-browser", args.cookies_from_browser]
    return []


def metadata_command(yt_dlp: str, url: str, auth: list[str]) -> list[str]:
    return [
        yt_dlp, "--dump-single-json", "--skip-download", "--no-playlist",
        "--no-warnings", *auth, "--", url,
    ]


def read_metadata(yt_dlp: str, url: str, auth: list[str]) -> tuple[dict[str, Any] | None, str]:
    result = run(metadata_command(yt_dlp, url, auth))
    if result.returncode != 0:
        return None, result.stderr + "\n" + result.stdout
    try:
        metadata = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise PipelineError(f"yt-dlp 返回的元数据不是有效 JSON：{exc}") from exc
    if metadata.get("_type") in {"playlist", "multi_video"}:
        raise PipelineError("当前工具一次只接收一个视频 URL，不自动下载播放列表。")
    return metadata, ""


def source_identity(metadata: dict[str, Any], normalized_url: str) -> tuple[str, str, str]:
    platform = str(metadata.get("extractor_key") or metadata.get("extractor") or "generic").lower()
    extractor = str(metadata.get("extractor") or platform).lower()
    media_id = str(metadata.get("id") or "").strip()
    if media_id:
        return platform, f"{platform}:{media_id}", f"{extractor} {media_id}"
    digest = hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()[:24]
    return platform, f"url:{digest}", ""


def show_metadata(metadata: dict[str, Any], platform: str,
                  sequence: int | None, sequence_source: str,
                  difficulty: str | None) -> None:
    print("\n视频信息")
    print(f"平台：{platform}")
    print(f"标题：{metadata.get('title') or '未知'}")
    print(f"作者：{metadata.get('uploader') or metadata.get('channel') or '未知'}")
    print(f"时长：{format_duration(metadata.get('duration'))}")
    print(f"最高可用分辨率：{best_resolution(metadata)}")
    print("本次默认质量：最高不超过 1080p\n")
    if sequence is not None:
        print(f"检测到课程序号：【{sequence:02d}】（来源：{sequence_source}）\n")
    if difficulty:
        print(f"检测到难度标记：【{difficulty}】\n")


def collect_course_fields(args: argparse.Namespace, *, force_prompt: bool = False) -> CourseFields:
    if not force_prompt and args.level and args.course_name and args.subject:
        sequence = args.sequence or args.detected_sequence
        if sequence is None:
            sequence = next_available_sequence(args.subject, args.level)
            args.sequence_source = "automatic_next_available"
        difficulty = args.difficulty or args.detected_difficulty
        return validate_course_fields(
            args.level, args.course_name, args.subject, sequence, difficulty,
        )
    while True:
        if force_prompt or not args.level:
            print("课程等级：\n[1] 基础\n[2] 进阶")
            level_choice = choose("请选择 [1/2]：", {"1", "2"})
            level = "基础" if level_choice == "1" else "进阶"
        else:
            level = args.level
        course_name = input("课程名称：").strip() if force_prompt or not args.course_name else args.course_name
        subject = input("学科：").strip() if force_prompt or not args.subject else args.subject
        try:
            sequence = args.sequence or args.detected_sequence
            if sequence is None:
                sequence = next_available_sequence(subject, level)
                args.sequence_source = "automatic_next_available"
            difficulty = args.difficulty or args.detected_difficulty
            return validate_course_fields(level, course_name, subject, sequence, difficulty)
        except PipelineError as exc:
            print(f"输入无效：{exc}")
            force_prompt = True


def download_command(yt_dlp: str, url: str, staging: Path, auth: list[str],
                     format_selector: str, native_archive: Path | None) -> list[str]:
    command = [
        yt_dlp, "--no-playlist", "--no-overwrites", "--newline",
        "--retries", "5", "--fragment-retries", "5",
        "--retry-sleep", "exp=1:20", "--concurrent-fragments", "4",
        "--format", format_selector,
        "--merge-output-format", "mp4", "--remux-video", "mp4",
        "--output", str(staging / "source.%(ext)s"),
    ]
    if native_archive is not None:
        command.extend(["--download-archive", str(native_archive)])
    command.extend([*auth, "--", url])
    return command


def find_downloaded_media(staging: Path) -> Path:
    ignored = {".part", ".ytdl", ".temp", ".json", ".vtt", ".srt", ".ass"}
    candidates = [
        path for path in staging.glob("source.*")
        if path.is_file() and path.suffix.lower() not in ignored
    ]
    if not candidates:
        raise PipelineError("下载结束后没有找到媒体文件。")
    mp4_files = [path for path in candidates if path.suffix.lower() == ".mp4"]
    return max(mp4_files or candidates, key=lambda path: path.stat().st_mtime_ns)


def probe_media(ffprobe: str, path: Path) -> dict[str, Any]:
    result = run([
        ffprobe, "-v", "error", "-show_entries",
        "format=format_name,duration:stream=index,codec_type,codec_name,width,height",
        "-of", "json", str(path),
    ])
    if result.returncode != 0:
        raise PipelineError(f"ffprobe 无法读取媒体：{concise_error(result.stderr)}")
    try:
        probe = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise PipelineError(f"ffprobe 输出无效：{exc}") from exc
    if "video" not in {item.get("codec_type") for item in probe.get("streams", [])}:
        raise PipelineError("下载结果不包含视频流。")
    return probe


def normalize_media(ffmpeg: str, ffprobe: str, source: Path,
                    staging: Path) -> tuple[Path, str, dict[str, Any]]:
    probe = probe_media(ffprobe, source)
    formats = set(str(probe.get("format", {}).get("format_name", "")).split(","))
    if source.suffix.lower() == ".mp4" and "mp4" in formats:
        return source, "download_or_merge_without_reencode", probe

    remuxed = staging / "normalized.mp4"
    copy = run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
        "-c", "copy", "-movflags", "+faststart", str(remuxed),
    ])
    if copy.returncode == 0 and remuxed.exists():
        return remuxed, "ffmpeg_remux_without_reencode", probe_media(ffprobe, remuxed)
    with contextlib.suppress(FileNotFoundError):
        remuxed.unlink()

    transcoded = staging / "normalized-transcoded.mp4"
    encode = run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(transcoded),
    ])
    if encode.returncode != 0 or not transcoded.exists():
        raise PipelineError(f"必要转码失败：{concise_error(encode.stderr)}")
    return transcoded, "ffmpeg_transcode_only_because_remux_failed", probe_media(ffprobe, transcoded)


def place_file(source: Path, target: Path, *, overwrite: bool) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not overwrite:
        raise PipelineError(f"目标文件已经存在：{target}")
    os.replace(source, target)


def existing_usage_paths(record: dict[str, Any]) -> list[Path]:
    paths: list[Path] = []
    for usage in record.get("usages", []):
        path = Path(str(usage.get("output_path", "")))
        if path.is_file():
            paths.append(path)
    return paths


def record_usage(index: dict[str, Any], source_key: str, platform: str, title: str,
                 url: str, raw_url_hash: str, fields: CourseFields,
                 target: Path, action: str) -> None:
    record = index["items"].setdefault(source_key, {
        "platform": platform, "source_title": title, "urls": [], "usages": [],
    })
    if url not in record["urls"]:
        record["urls"].append(url)
    record["usages"] = [
        usage for usage in record["usages"] if usage.get("output_path") != str(target)
    ]
    record["usages"].append({
        "created_at": utc_now(), "output_path": str(target),
        "course": asdict(fields), "media_action": action,
    })
    index["url_map"][url] = source_key
    index["url_hash_map"][raw_url_hash] = source_key


def resolve_collision(fields: CourseFields, args: argparse.Namespace,
                      interactive: bool) -> tuple[CourseFields, Path, bool, bool]:
    """Return fields, target, overwrite, skip."""
    while True:
        target = fields.output_path()
        if not target.exists():
            return fields, target, False, False
        print(f"\n目标文件已经存在：{target}")
        action = args.on_collision
        if action == "ask" and interactive:
            print("A. 跳过\nB. 重命名（重新输入课程字段）\nC. 确认覆盖")
            action = {"A": "skip", "B": "rename", "C": "overwrite"}[
                choose("请选择 [A/B/C]：", {"A", "B", "C"})
            ]
        if action == "skip":
            return fields, target, False, True
        if action == "rename":
            if not interactive:
                raise PipelineError("目标文件已存在；非交互模式无法重新询问命名字段。")
            fields = collect_course_fields(args, force_prompt=True)
            continue
        if action == "overwrite":
            if interactive and not yes_no(f"确认覆盖 {target}？"):
                return fields, target, False, True
            return fields, target, True, False
        raise PipelineError(
            f"目标文件已经存在：{target}\n请交互运行，或使用 --on-collision skip/overwrite。"
        )


def choose_duplicate_action(args: argparse.Namespace, record: dict[str, Any],
                            interactive: bool) -> str:
    print("\n发现重复来源。已有资源：")
    paths = existing_usage_paths(record)
    if paths:
        for path in paths:
            print(f"- {path}")
    else:
        print("- 索引中有记录，但原文件当前不存在")
    action = args.on_duplicate
    if action == "ask" and interactive:
        if paths:
            print("A. 跳过\nB. 复用已有视频生成新的课程文件\nC. 重新下载")
            action = {"A": "skip", "B": "reuse", "C": "redownload"}[
                choose("请选择 [A/B/C]：", {"A", "B", "C"})
            ]
        else:
            print("A. 跳过\nC. 重新下载（已有记录对应的文件不存在）")
            action = {"A": "skip", "C": "redownload"}[
                choose("请选择 [A/C]：", {"A", "C"})
            ]
    if action == "ask":
        raise PipelineError("发现重复来源；需要你决定跳过、复用或重新下载。")
    if action == "reuse" and not paths:
        raise PipelineError("无法复用：索引记录的已有视频文件均不存在。")
    return action


def ingest(args: argparse.Namespace) -> int:
    global DESTINATION
    if args.destination:
        DESTINATION = Path(args.destination).expanduser()
    interactive = sys.stdin.isatty() and not args.non_interactive
    if not args.url:
        if not interactive:
            raise PipelineError("非交互模式必须提供 URL。")
        args.url = input("请输入视频链接：").strip()
    submitted_url = args.url.strip()
    normalized_url = normalize_url(submitted_url)
    raw_url_hash = hashlib.sha256(submitted_url.encode("utf-8")).hexdigest()
    if not DESTINATION.is_dir():
        raise PipelineError(f"固定保存根目录不存在，未自行改写：{DESTINATION}")

    tools = require_tools()
    state = StateStore(DESTINATION)
    if args.clear_stale_lock:
        state.clear_lock()
    state.acquire()
    task_id = uuid.uuid4().hex
    staging = state.temp_root / task_id
    session_archive: Path | None = None
    try:
        staging.mkdir(parents=True, exist_ok=False)
        auth = auth_args(args)
        state.event("started", task_id=task_id, source_url=normalized_url)
        metadata, error_text = read_metadata(tools["yt-dlp"], normalized_url, auth)
        if metadata is None:
            category = classify_failure(error_text)
            state.event(
                "metadata_attempt_failed", task_id=task_id, category=category,
                reason=concise_error(error_text), used_cookies=bool(auth),
            )
            retryable_with_login = category in {
                "login_or_authorization_required", "age_restricted", "rate_limited_or_bot_check",
            }
            if interactive and not auth and retryable_with_login and yes_no(
                "是否使用你本人已登录浏览器的 cookies 重试？"
            ):
                browser = input("浏览器名称（例如 edge 或 chrome）：").strip()
                if not browser:
                    raise PipelineError("未提供浏览器名称。")
                auth = ["--cookies-from-browser", browser]
                metadata, error_text = read_metadata(tools["yt-dlp"], normalized_url, auth)
            if metadata is None:
                category = classify_failure(error_text)
                reason = concise_error(error_text)
                state.event(
                    "failed", task_id=task_id, stage="metadata", category=category,
                    reason=reason,
                    note="未绕过 DRM、付费墙、会员、地区或其他访问控制。",
                )
                raise PipelineError(f"读取视频信息失败 [{category}]：{reason}")

        platform, source_key, native_archive_key = source_identity(metadata, normalized_url)
        webpage_url = normalize_url(str(metadata.get("webpage_url") or normalized_url))
        title = str(metadata.get("title") or "")
        detected_sequence, detected_source = detect_sequence(metadata, webpage_url)
        detected_difficulty, difficulty_source = detect_difficulty(metadata)
        args.detected_sequence = detected_sequence
        args.detected_difficulty = detected_difficulty
        args.sequence_source = "manual_override" if args.sequence else detected_source
        show_metadata(
            metadata, platform, args.sequence or detected_sequence, args.sequence_source,
            args.difficulty or detected_difficulty,
        )
        fields = collect_course_fields(args)
        print(f"课程序号：【{fields.sequence:02d}】（来源：{args.sequence_source}）")
        if fields.difficulty:
            source = "manual_override" if args.difficulty else difficulty_source
            print(f"难度标记：【{fields.difficulty}】（来源：{source}）")
        index = state.load_index()
        mapped_key = (
            index["url_hash_map"].get(raw_url_hash)
            or index["url_map"].get(normalized_url)
            or index["url_map"].get(webpage_url)
        )
        duplicate_key = source_key if source_key in index["items"] else mapped_key
        duplicate_record = index["items"].get(duplicate_key, {}) if duplicate_key else {}
        if not duplicate_record and state.native_archive_contains(native_archive_key):
            duplicate_record = {
                "platform": platform, "source_title": title,
                "urls": [webpage_url], "usages": [],
            }
        canonical_source_key = duplicate_key or source_key

        # Filename collisions are always presented first, even when the source
        # is also a known duplicate.
        fields, target, overwrite, skip = resolve_collision(fields, args, interactive)
        if skip:
            state.event("skipped_collision", task_id=task_id, output_path=str(target))
            print("已按你的选择跳过。")
            return 0

        duplicate_action = "new"
        if duplicate_record:
            duplicate_action = choose_duplicate_action(args, duplicate_record, interactive)
            if duplicate_action == "skip":
                state.event("skipped_duplicate", task_id=task_id, source_key=canonical_source_key)
                print("已按你的选择跳过。")
                return 0

        print("\n最终准备生成：")
        print(target)
        if not args.yes:
            if not interactive:
                raise PipelineError("非交互模式必须添加 --yes 才会写入文件。")
            if not yes_no("确认开始？"):
                state.event("cancelled", task_id=task_id, output_path=str(target))
                print("已取消。")
                return 0

        if duplicate_action == "reuse":
            source_existing = existing_usage_paths(duplicate_record)[0]
            if source_existing.resolve() == target.resolve():
                print("已有文件就是目标文件，无需复制。")
                return 0
            target.parent.mkdir(parents=True, exist_ok=True)
            if overwrite:
                temporary_copy = staging / "reuse.mp4"
                shutil.copy2(source_existing, temporary_copy)
                os.replace(temporary_copy, target)
            else:
                shutil.copy2(source_existing, target)
            probe = probe_media(tools["ffprobe"], target)
            media_action = "reused_existing_authorized_copy"
        else:
            session_archive = staging / "yt-dlp-session-archive.txt"
            command = download_command(
                tools["yt-dlp"], webpage_url, staging, auth, args.format,
                # yt-dlp writes only to a per-task archive. It is merged into the
                # permanent archive after MP4 post-processing succeeds.
                session_archive,
            )
            state.event(
                "download_started", task_id=task_id, source_key=canonical_source_key,
                command=redact_command(command), default_quality="1080p_max",
            )
            return_code, output_tail = run_visible(command)
            if return_code != 0:
                category = classify_failure(output_tail)
                reason = concise_error(output_tail)
                state.event(
                    "failed", task_id=task_id, stage="download", category=category,
                    reason=reason,
                    note="未绕过 DRM、付费墙、会员、地区或其他访问控制。",
                )
                raise PipelineError(f"下载失败 [{category}]：{reason}")
            downloaded = find_downloaded_media(staging)
            normalized, media_action, probe = normalize_media(
                tools["ffmpeg"], tools["ffprobe"], downloaded, staging,
            )
            place_file(normalized, target, overwrite=overwrite)

        record_usage(
            index, canonical_source_key, platform, title, webpage_url,
            raw_url_hash, fields, target, media_action,
        )
        index["url_map"][normalized_url] = canonical_source_key
        state.save_index(index)
        state.merge_native_archive(session_archive, native_archive_key)
        state.success_csv(
            fields, webpage_url, canonical_source_key, platform, title, target, media_action,
        )
        state.event(
            "completed", task_id=task_id, source_key=canonical_source_key,
            output_path=str(target), media_action=media_action, probe=probe,
            sequence=fields.sequence, sequence_source=args.sequence_source,
            difficulty=fields.difficulty,
        )
        print(f"\n完成：{target}")
        print(f"处理方式：{media_action}")
        return 0
    except PipelineError as exc:
        with contextlib.suppress(Exception):
            state.event("pipeline_failed", task_id=task_id, reason=str(exc))
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        state.release()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="交互下载有权保存的视频，按学科和课程等级整理为 1080p MP4。"
    )
    parser.add_argument("url", nargs="?", help="单个视频 URL；省略时交互询问")
    parser.add_argument(
        "--destination", help="保存根目录；也可设置 VIDEO_INGESTION_DESTINATION"
    )
    parser.add_argument("--level", choices=("基础", "进阶"), help="课程等级")
    parser.add_argument("--course-name", help="课程名称；不会从标题猜测")
    parser.add_argument("--subject", help="学科；不会从标题猜测")
    parser.add_argument(
        "--sequence", type=int,
        help="人工指定课程序号；省略时先识别源视频序号，否则使用下一可用序号",
    )
    parser.add_argument(
        "--difficulty",
        help="人工指定独立难度标记；省略时从标题末尾的括号标记提取",
    )
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument(
        "--cookies-from-browser",
        metavar="BROWSER[+KEYRING][:PROFILE][::CONTAINER]",
        help="使用本人已登录浏览器的 yt-dlp cookies 参数，例如 edge 或 chrome",
    )
    auth.add_argument("--cookies-file", help="本人合法会话导出的 Netscape cookies 文件")
    parser.add_argument("--format", default=DEFAULT_FORMAT, help=argparse.SUPPRESS)
    parser.add_argument(
        "--on-duplicate", choices=("ask", "skip", "reuse", "redownload"), default="ask",
        help="重复来源策略；默认询问",
    )
    parser.add_argument(
        "--on-collision", choices=("ask", "skip", "rename", "overwrite"), default="ask",
        help="同名文件策略；默认询问",
    )
    parser.add_argument("--yes", action="store_true", help="非交互调用时确认执行")
    parser.add_argument("--non-interactive", action="store_true", help="禁止所有交互提示")
    parser.add_argument(
        "--clear-stale-lock", action="store_true",
        help="确认没有其他任务后清理异常退出遗留的锁",
    )
    return parser


def main() -> int:
    configure_console_output()
    try:
        return ingest(build_parser().parse_args())
    except PipelineError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已取消。临时媒体会被清理，错误信息保留在日志中。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
