"""python -m voicevariants.cli render --input WAV --out-dir DIR [--concat]."""
import argparse
import json
from pathlib import Path

import numpy as np
import soundfile as sf

from .analysis import SAMPLE_RATE, analyze, read_audio, synthesize, write_audio
from .measure import measure
from .presets import PRESETS
from .transforms import transform


def render(input_path, out_dir, concat=False):
    out_dir = Path(out_dir)
    names = [f"{name}.wav" for name in PRESETS] + ["measure.json", "all_versions.wav"]
    if any(Path(input_path).resolve() == (out_dir / name).resolve() for name in names):
        raise ValueError("출력 경로가 입력과 같습니다: 입력을 덮어쓸 수 없습니다")
    audio = read_audio(input_path)
    parts = analyze(audio)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"sample_rate": SAMPLE_RATE, "seed": 0, "order": list(PRESETS),
              "original": measure(audio, SAMPLE_RATE, PRESETS["male_now"].target_hz),
              "versions": {}}
    clips = []
    for name, preset in PRESETS.items():
        path = out_dir / f"{name}.wav"
        write_audio(path, synthesize(transform(parts, preset, seed=0)))
        # 사용자가 듣는 PCM16 파일을 다시 읽어 양자화 이후 값을 측정한다.
        rendered, _ = sf.read(path, dtype="float64")
        report["versions"][name] = measure(rendered, SAMPLE_RATE, preset.target_hz)
        if concat:
            if clips:
                clips.append(np.zeros(SAMPLE_RATE))
            clips.append(rendered)
    if concat:
        write_audio(out_dir / "all_versions.wav", np.concatenate(clips))
    (out_dir / "measure.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return report


def main():
    parser = argparse.ArgumentParser(description="WORLD 청취용 음성 8종 생성")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("render")
    command.add_argument("--input", required=True, type=Path)
    command.add_argument("--out-dir", required=True, type=Path)
    command.add_argument("--concat", action="store_true")
    args = parser.parse_args()
    render(args.input, args.out_dir, args.concat)


if __name__ == "__main__":
    main()
