"""피치와 독립적인 포락선 주파수축 및 공통 프레임 시간축 변환."""
from dataclasses import replace

import numpy as np


def warp_envelope(envelope, ratio):
    bins = np.arange(envelope.shape[1], dtype=float)
    return np.array([np.interp(bins / ratio, bins, row, right=1e-12)
                     for row in envelope])


def stretch(parts, speed):
    if speed == 1.0:
        return parts
    count = max(1, round(parts.sample_count / speed))
    hop = parts.sample_rate * parts.frame_period / 1000
    frames = max(2, int(np.ceil((count - 1) / hop)) + 1)
    positions = np.minimum(np.arange(frames) * speed, len(parts.f0) - 1)
    left = np.floor(positions).astype(int)
    right = np.minimum(left + 1, len(parts.f0) - 1)
    weight = (positions - left)[:, None]

    def interpolate(values):
        return values[left] * (1 - weight) + values[right] * weight

    # 유성 F0만 보간하고, 같은 시간축의 최근접 유/무성 마스크를 적용한다.
    voiced = np.flatnonzero(parts.f0 > 0)
    f0 = np.zeros(frames)
    if voiced.size:
        f0 = np.interp(positions, voiced, parts.f0[voiced])
        f0[parts.f0[np.rint(positions).astype(int)] == 0] = 0
    return replace(parts, f0=f0, envelope=interpolate(parts.envelope),
                   aperiodicity=interpolate(parts.aperiodicity), sample_count=count)


def transform(parts, preset, seed=0):
    parts = stretch(parts, preset.speed)
    rng = np.random.default_rng(seed)
    # 프레임별 근사이며 임상적인 주기별 jitter/shimmer 측정치와는 다르다.
    jitter = rng.uniform(-np.sqrt(3), np.sqrt(3), len(parts.f0)) * preset.jitter
    shimmer = rng.uniform(-np.sqrt(3), np.sqrt(3), len(parts.f0)) * preset.shimmer
    f0 = parts.f0 * preset.f0_ratio * (1 + jitter)
    envelope = warp_envelope(parts.envelope, preset.formant_ratio)
    envelope *= (1 + shimmer[:, None]) ** 2
    ap = parts.aperiodicity + preset.breath * (1 - parts.aperiodicity)
    return replace(parts, f0=f0, envelope=envelope, aperiodicity=np.clip(ap, 0, 1))
