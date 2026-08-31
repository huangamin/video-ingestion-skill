import shutil
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import video_ingestion as vi


class ValidationTests(unittest.TestCase):
    def test_destination_can_be_overridden(self):
        parser = vi.build_parser()
        args = parser.parse_args(["https://example.com/video", "--destination", "D:/media"])
        self.assertEqual(args.destination, "D:/media")

    def test_console_output_uses_replacement_instead_of_crashing(self):
        stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        with patch.object(vi.sys, "stdout", stream):
            vi.configure_console_output()
            self.assertEqual(stream.encoding, "utf-8")
            print("中文")
            stream.flush()

    def test_valid_course_filename_and_hierarchy(self):
        fields = vi.validate_course_fields("基础", "导数的概念", "数学", 2, "中档")
        self.assertEqual(fields.filename(), "基础-【02】【中档】导数的概念-数学.mp4")
        self.assertEqual(fields.output_path().parent.name, "基础")
        self.assertEqual(fields.output_path().parent.parent.name, "数学")

    def test_level_is_not_guessed(self):
        with self.assertRaises(vi.PipelineError):
            vi.validate_course_fields("初级", "导数", "数学", 1)

    def test_invalid_windows_character_rejected(self):
        with self.assertRaises(vi.PipelineError):
            vi.validate_course_fields("进阶", "函数/导数", "数学", 1)

    def test_tracking_url_is_normalized(self):
        actual = vi.normalize_url(
            "HTTPS://Bilibili.com/video/BV1?spm_id_from=x&vd_source=secret&p=2#chapter"
        )
        self.assertEqual(actual, "https://bilibili.com/video/BV1?p=2")

    def test_default_format_caps_height(self):
        self.assertIn("height<=1080", vi.DEFAULT_FORMAT)

    def test_sequence_detected_from_title(self):
        sequence, source = vi.detect_sequence(
            {"title": "课程 p02 空间向量", "id": "BV1_p2"},
            "https://www.bilibili.com/video/BV1?p=2",
        )
        self.assertEqual((sequence, source), (2, "source_title"))

    def test_sequence_detected_from_bilibili_page(self):
        sequence, source = vi.detect_sequence(
            {"title": "空间向量", "id": "BV1_p7"},
            "https://www.bilibili.com/video/BV1?p=7",
        )
        self.assertEqual((sequence, source), (7, "url_p"))

    def test_difficulty_detected_from_title(self):
        difficulty, source = vi.detect_difficulty(
            {"title": "p06 立体几何不好建系的处理策略（中档-稍难）"}
        )
        self.assertEqual((difficulty, source), ("中档-稍难", "source_title"))

    def test_no_difficulty_does_not_add_empty_brackets(self):
        fields = vi.validate_course_fields("基础", "集合", "数学", 1)
        self.assertEqual(fields.filename(), "基础-【01】集合-数学.mp4")

    def test_next_sequence_uses_subject_and_level_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(vi, "DESTINATION", Path(directory)):
                target = Path(directory) / "数学" / "基础"
                target.mkdir(parents=True)
                (target / "基础-【01】集合-数学.mp4").touch()
                (target / "基础-【03】函数-数学.mp4").touch()
                self.assertEqual(vi.next_available_sequence("数学", "基础"), 4)


class ClassificationTests(unittest.TestCase):
    def test_drm(self):
        self.assertEqual(vi.classify_failure("This video is DRM protected"), "drm_protected")

    def test_login(self):
        self.assertEqual(
            vi.classify_failure("Please sign in to continue"),
            "login_or_authorization_required",
        )


class StateTests(unittest.TestCase):
    def test_index_and_native_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            state = vi.StateStore(Path(directory))
            state.prepare()
            index = {
                "schema_version": 3, "items": {"youtube:abc": {}},
                "url_map": {}, "url_hash_map": {},
            }
            state.save_index(index)
            self.assertEqual(state.load_index(), index)
            state.append_native_archive("youtube abc")
            state.append_native_archive("youtube abc")
            self.assertEqual(
                state.native_archive_path.read_text(encoding="utf-8").splitlines(),
                ["youtube abc"],
            )

    def test_merge_session_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            state = vi.StateStore(Path(directory))
            state.prepare()
            session = Path(directory) / "session.txt"
            session.write_text("youtube abc\n", encoding="utf-8")
            state.merge_native_archive(session, "youtube abc")
            self.assertTrue(state.native_archive_contains("youtube abc"))

    def test_record_multiple_course_usages(self):
        index = {"schema_version": 3, "items": {}, "url_map": {}, "url_hash_map": {}}
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(vi, "DESTINATION", Path(directory)):
                first = vi.CourseFields("基础", "函数", "数学", 1)
                second = vi.CourseFields("进阶", "函数综合", "数学", 2)
                vi.record_usage(index, "youtube:abc", "youtube", "title", "https://x/a", "hash1",
                                first, first.output_path(), "download")
                vi.record_usage(index, "youtube:abc", "youtube", "title", "https://x/a", "hash1",
                                second, second.output_path(), "reuse")
        self.assertEqual(len(index["items"]["youtube:abc"]["usages"]), 2)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg not installed")
class MediaTests(unittest.TestCase):
    def test_non_mp4_is_remuxed_without_reencoding(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.mkv"
            made = subprocess.run(
                [
                    shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=size=160x90:rate=1:color=black",
                    "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-t", "0.25", "-c:v", "libx264", "-c:a", "aac", str(source),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(made.returncode, 0, made.stderr.decode(errors="replace"))
            output, action, probe = vi.normalize_media(
                shutil.which("ffmpeg"), shutil.which("ffprobe"), source, root,
            )
            self.assertEqual(output.suffix, ".mp4")
            self.assertEqual(action, "ffmpeg_remux_without_reencode")
            self.assertIn("video", {item["codec_type"] for item in probe["streams"]})


if __name__ == "__main__":
    unittest.main()
