"""입출력과 WORLD의 F0·스펙트럼 포락선·비주기성 분석/합성."""
from dataclasses import dataclass
from math import gcd

import numpy as np
import pyworld
import soundfile as sf
from scipy.signal import resample_poly

SAMPLE_RATE = 48000
FRAME_PERIOD = 5.0


@dataclass(frozen=True)
class Analysis:
    f0: np.ndarray
    envelope: np.ndarray
    aperiodicity: np.ndarray
    sample_count: int
    sample_rate: int = SAMPLE_RATE
    frame_period: float = FRAME_PERIOD


def read_audio(path):
    audio, rate = sf.read(path, dtype="float64", always_2d=True)
    audio = audio.mean(axis=1)
    if not audio.size or not np.isfinite(audio).all():
        raise ValueError("입력은 비어 있지 않은 유한한 오디오여야 합니다")
    if rate != SAMPLE_RATE:
        divisor = gcd(rate, SAMPLE_RATE)
        audio = resample_poly(audio, SAMPLE_RATE // divisor, rate // divisor)
    return np.ascontiguousarray(audio)


def analyze(audio):
    audio = np.ascontiguousarray(audio, dtype=np.float64)
    f0, times = pyworld.harvest(audio, SAMPLE_RATE, f0_floor=60.0,
                               f0_ceil=600.0, frame_period=FRAME_PERIOD)
    f0 = pyworld.stonemask(audio, f0, times, SAMPLE_RATE)
    envelope = pyworld.cheaptrick(audio, f0, times, SAMPLE_RATE)
    aperiodicity = pyworld.d4c(audio, f0, times, SAMPLE_RATE)
    return Analysis(f0, envelope, aperiodicity, len(audio))


def synthesize(parts):
    audio = pyworld.synthesize(
        np.ascontiguousarray(parts.f0), np.ascontiguousarray(parts.envelope),
        np.ascontiguousarray(parts.aperiodicity), parts.sample_rate,
        parts.frame_period,
    )
    audio = audio[:parts.sample_count]
    if len(audio) < parts.sample_count:
        audio = np.pad(audio, (0, parts.sample_count - len(audio)))
    if not np.isfinite(audio).all():
        raise ValueError("WORLD 합성 결과에 유한하지 않은 값이 있습니다")
    peak = np.max(np.abs(audio), initial=0.0)
    return audio * (0.95 / max(peak, 0.95))


def write_audio(path, audio):
    sf.write(path, audio, SAMPLE_RATE, subtype="PCM_16", format="WAV")
