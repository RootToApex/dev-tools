"""실제 녹음 없이 생성한 사인파·주기적 펄스열만 사용한다."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from voicevariants.analysis import SAMPLE_RATE, analyze, synthesize, write_audio
from voicevariants.cli import main, render
from voicevariants.measure import measure
from voicevariants.presets import PRESETS
from voicevariants.transforms import stretch, transform


def pulse_train(duration=0.8, frequency=120):
    """유한 조화음 펄스열에 두 공명봉을 부여한 결정적 합성 신호."""
    time = np.arange(round(duration * SAMPLE_RATE)) / SAMPLE_RATE
    audio = np.zeros_like(time)
    for harmonic in range(1, 61):
        hz = harmonic * frequency
        amplitude = (0.15 + np.exp(-0.5 * ((hz - 700) / 170) ** 2)
                     + 0.5 * np.exp(-0.5 * ((hz - 1400) / 220) ** 2)) / harmonic
        audio += amplitude * np.sin(2 * np.pi * hz * time)
    return audio * (0.7 / np.max(np.abs(audio)))


class SignalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.audio = pulse_train()
        cls.parts = analyze(cls.audio)
        cls.base = PRESETS["male_now"]

    def test_sine_measurement(self):
        time = np.arange(SAMPLE_RATE // 2) / SAMPLE_RATE
        result = measure(0.5 * np.sin(2 * np.pi * 120 * time), SAMPLE_RATE, (110, 130))
        self.assertAlmostEqual(result["f0_median_hz"], 120, delta=3)
        self.assertTrue(result["within_target"])
        self.assertLessEqual(result["f0_p05_hz"], result["f0_p95_hz"])

    def test_pitch_ratio_in_measured_resynthesis(self):
        self.assertTrue(np.any(self.parts.f0 > 0), "WORLD가 펄스열의 유성을 검출해야 함")
        baseline = measure(synthesize(self.parts), SAMPLE_RATE, (60, 600))
        shifted = synthesize(transform(self.parts, replace(self.base, f0_ratio=1.5)))
        result = measure(shifted, SAMPLE_RATE, (60, 600))
        self.assertIsNotNone(baseline["f0_median_hz"])
        self.assertIsNotNone(result["f0_median_hz"])
        self.assertAlmostEqual(result["f0_median_hz"] / baseline["f0_median_hz"],
                               1.5, delta=0.12)

    def test_formant_warp_moves_rendered_centroid(self):
        centers = []
        for ratio in (0.8, 1.0, 1.2):
            parts = transform(self.parts, replace(self.base, formant_ratio=ratio))
            np.testing.assert_array_equal(parts.f0, self.parts.f0)
            centers.append(measure(synthesize(parts), SAMPLE_RATE, (60, 600))[
                "spectral_centroid_hz"])
        self.assertLess(centers[0], centers[1] * 0.95)
        self.assertGreater(centers[2], centers[1] * 1.05)

    def test_speed_changes_sample_length(self):
        for speed in (0.8, 1.25):
            with self.subTest(speed=speed):
                changed = transform(self.parts, replace(self.base, speed=speed))
                self.assertEqual(len(synthesize(changed)), round(len(self.audio) / speed))
                self.assertEqual(len(changed.f0), len(changed.envelope))
                self.assertEqual(len(changed.f0), len(changed.aperiodicity))

    def test_shared_time_axis_and_unvoiced_mask(self):
        f0 = np.array([120., 120., 0., 0., 120., 120.])
        markers = np.arange(6, dtype=float)[:, None]
        parts = replace(self.parts, f0=f0, envelope=markers,
                        aperiodicity=markers / 10, sample_count=1200)
        result = stretch(parts, 0.5)
        np.testing.assert_allclose(result.envelope[:, 0], np.arange(11) / 2)
        np.testing.assert_allclose(result.aperiodicity, result.envelope / 10)
        self.assertTrue(np.all(result.f0[3:7] == 0))
        self.assertTrue(np.all(result.f0[:3] == 120))
        shifted = transform(parts, PRESETS["female_young"])
        np.testing.assert_array_equal(shifted.f0[f0 == 0], 0)

    def test_baseline_preserves_world_components(self):
        baseline = transform(self.parts, self.base)
        for name in ("f0", "envelope", "aperiodicity"):
            np.testing.assert_array_equal(getattr(baseline, name), getattr(self.parts, name))

    def test_seed_and_peak(self):
        preset = PRESETS["male_elder"]
        first = transform(self.parts, preset, seed=0)
        second = transform(self.parts, preset, seed=0)
        different = transform(self.parts, preset, seed=1)
        np.testing.assert_array_equal(first.f0, second.f0)
        np.testing.assert_array_equal(first.envelope, second.envelope)
        self.assertFalse(np.array_equal(first.f0, different.f0))
        audio = synthesize(first)
        np.testing.assert_array_equal(audio, synthesize(second))
        self.assertTrue(np.isfinite(audio).all())
        self.assertLessEqual(np.max(np.abs(audio)), 0.95000001)

    def test_breath_increases_aperiodicity(self):
        changed = transform(self.parts, replace(self.base, breath=0.2))
        self.assertTrue(np.all(changed.aperiodicity >= self.parts.aperiodicity))
        self.assertTrue(np.any(changed.aperiodicity > self.parts.aperiodicity))
        self.assertTrue(np.all(changed.aperiodicity <= 1))

    def test_silence_has_no_f0(self):
        result = measure(np.zeros(SAMPLE_RATE // 2), SAMPLE_RATE, (85, 155))
        self.assertIsNone(result["f0_median_hz"])
        self.assertFalse(result["within_target"])
        self.assertEqual(result["spectral_centroid_hz"], 0)


class RenderTests(unittest.TestCase):
    def test_all_presets_cli_pcm_concat_and_repeatability(self):
        expected = ["male_child", "male_now", "male_middle", "male_elder",
                    "female_child", "female_young", "female_middle", "female_elder"]
        self.assertEqual(list(PRESETS), expected)
        # 저장소 안 임시 영역에만 합성 시험 자료를 만든다.
        scratch = Path(__file__).resolve().parents[1] / ".harness-tmp"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=scratch) as temporary:
            root = Path(temporary)
            source = root / "synthetic.wav"
            write_audio(source, pulse_train(duration=0.6))
            original_bytes = source.read_bytes()
            first, second = root / "first", root / "second"
            with patch("sys.argv", ["voicevariants", "render", "--input", str(source),
                                    "--out-dir", str(first), "--concat"]):
                main()
            render(source, second)
            report = json.loads((first / "measure.json").read_text(encoding="utf-8"))
            self.assertEqual(report["order"], expected)
            self.assertEqual(list(report["versions"]), expected)
            self.assertEqual((first / "measure.json").read_bytes(),
                             (second / "measure.json").read_bytes())
            self.assertFalse((second / "all_versions.wav").exists())
            combined, rate = sf.read(first / "all_versions.wav")
            self.assertEqual(rate, SAMPLE_RATE)
            offset = 0
            for index, name in enumerate(expected):
                path = first / f"{name}.wav"
                info = sf.info(path)
                self.assertEqual((info.samplerate, info.channels, info.subtype),
                                 (48000, 1, "PCM_16"))
                self.assertEqual(path.read_bytes(), (second / path.name).read_bytes())
                audio, _ = sf.read(path)
                self.assertEqual(len(audio), round(28800 / PRESETS[name].speed))
                self.assertLess(np.max(np.abs(audio)), 1)
                np.testing.assert_array_equal(combined[offset:offset + len(audio)], audio)
                offset += len(audio)
                if index < 7:
                    np.testing.assert_array_equal(combined[offset:offset + SAMPLE_RATE], 0)
                    offset += SAMPLE_RATE
            self.assertEqual(len(combined), offset)
            for item in [report["original"], *report["versions"].values()]:
                for key in ("f0_median_hz", "f0_p05_hz", "f0_p95_hz",
                            "spectral_centroid_hz", "target_f0_hz", "within_target",
                            "f0_range_within_target"):
                    self.assertIn(key, item)
                self.assertIsInstance(item["within_target"], bool)
            self.assertEqual(source.read_bytes(), original_bytes)


if __name__ == "__main__":
    unittest.main()
