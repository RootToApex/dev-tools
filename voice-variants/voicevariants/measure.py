"""pYIN F0와 스펙트럼 중심: 포먼트 위치 자체를 추정하지는 않는다."""
import librosa
import numpy as np
from scipy.signal import resample_poly


def measure(audio, sample_rate, target_hz):
    # 48 kHz 출력은 16 kHz로 분석하여 pYIN의 비용을 줄인다.
    signal = resample_poly(audio, 1, 3) if sample_rate == 48000 else audio
    rate = 16000 if sample_rate == 48000 else sample_rate
    f0, voiced, _ = librosa.pyin(signal, sr=rate, fmin=60, fmax=600,
                                frame_length=1024, hop_length=256)
    values = f0[voiced & np.isfinite(f0)]
    low, median, high = (map(float, np.percentile(values, [5, 50, 95]))
                         if values.size else (None, None, None))
    centroid = librosa.feature.spectral_centroid(y=audio, sr=sample_rate)[0]
    rms = librosa.feature.rms(y=audio)[0]
    active = rms > max(float(rms.max()) * 0.01, 1e-8)
    return {
        "f0_median_hz": median, "f0_p05_hz": low, "f0_p95_hz": high,
        "spectral_centroid_hz": float(centroid[active].mean()) if active.any() else 0.0,
        "target_f0_hz": list(target_hz),
        "within_target": median is not None and target_hz[0] <= median <= target_hz[1],
        "f0_range_within_target": low is not None and target_hz[0] <= low <= high <= target_hz[1],
    }
