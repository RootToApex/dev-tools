"""배율은 기준 남성 F0 중앙값 120 Hz를 가정한 청취용 추정이다."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Preset:
    f0_ratio: float
    formant_ratio: float
    breath: float
    jitter: float
    shimmer: float
    speed: float
    target_hz: tuple[float, float]


# 대표 범위: 성인 남 85–155, 여 165–255, 아동 약 250–300 Hz.
# 성인 여/남 포먼트 비 1.15–1.2, 노년 남 F0 상승·여 하강 경향을 반영.
# 아래 모든 세부 배율·숨소리·지터·쉼머·속도와 노년 목표 범위는 추정.
# breath: AP를 1로 당기는 가중치. jitter/shimmer: 프레임별 상대 표준편차.
# speed: 재생 속도 배율(0.9이면 길이 약 1/0.9배). 순서는 CLI 연결 순서.
PRESETS = {
    "male_child": Preset(2.30, 1.30, 0.02, 0.003, 0.010, 1.05, (250, 300)),
    "male_now": Preset(1.00, 1.00, 0.00, 0.000, 0.000, 1.00, (85, 155)),
    "male_middle": Preset(0.95, 0.98, 0.02, 0.004, 0.015, 0.97, (85, 155)),
    "male_elder": Preset(1.12, 1.00, 0.12, 0.015, 0.050, 0.88, (100, 180)),
    "female_child": Preset(2.40, 1.35, 0.02, 0.003, 0.010, 1.05, (250, 300)),
    "female_young": Preset(1.75, 1.17, 0.05, 0.004, 0.015, 1.00, (165, 255)),
    "female_middle": Preset(1.65, 1.15, 0.05, 0.005, 0.020, 0.97, (165, 255)),
    "female_elder": Preset(1.50, 1.13, 0.14, 0.015, 0.050, 0.88, (145, 230)),
}
