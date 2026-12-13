from __future__ import annotations

import unittest
from pathlib import Path

from finintel_poc01.commands import audio_command, source_command, video_command
from finintel_poc01.models import CHANNELS


class CommandBuilderTests(unittest.TestCase):
    def test_video_output_uses_stream_copy_and_keyframe_segments(self) -> None:
        command = video_command(
            "http://127.0.0.1:1234/source/ch01/index.m3u8",
            Path("/tmp/out"),
            Path("/tmp/out/video.progress"),
        )
        self.assertIn("-c", command)
        self.assertEqual(command[command.index("-c") + 1], "copy")
        self.assertEqual(command[command.index("-segment_time") + 1], "60")
        self.assertEqual(command[command.index("-break_non_keyframes") + 1], "0")
        self.assertIn("matroska", command)

    def test_audio_output_is_16khz_mono_pcm16_and_30_seconds(self) -> None:
        command = audio_command(
            "http://127.0.0.1:1234/source/ch01/index.m3u8",
            Path("/tmp/out"),
            Path("/tmp/out/audio.progress"),
        )
        self.assertEqual(command[command.index("-ar") + 1], "16000")
        self.assertEqual(command[command.index("-ac") + 1], "1")
        self.assertEqual(command[command.index("-c:a") + 1], "pcm_s16le")
        self.assertEqual(command[command.index("-segment_time") + 1], "30")

    def test_source_channels_are_distinguishable(self) -> None:
        colors = {spec.border_hex for spec in CHANNELS}
        frequencies = {spec.frequency_hz for spec in CHANNELS}
        self.assertEqual(len(colors), 5)
        self.assertEqual(len(frequencies), 5)
        command = source_command(CHANNELS[0], Path("/tmp/source"))
        self.assertIn("testsrc2", " ".join(command))
        self.assertIn("sine=frequency=440", " ".join(command))

    def test_all_subprocess_arguments_are_arrays(self) -> None:
        command = video_command(
            "http://127.0.0.1:1234/source/ch01/index.m3u8",
            Path("/tmp/out"),
            Path("/tmp/out/video.progress"),
        )
        self.assertIsInstance(command, list)
        self.assertTrue(all(isinstance(item, str) for item in command))


if __name__ == "__main__":
    unittest.main()
