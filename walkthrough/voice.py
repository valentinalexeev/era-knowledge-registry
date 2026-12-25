"""Speak narration.json into one WAV file per line:  python voice.py MODEL_FOLDER OUTPUT_FOLDER [LINE...]"""

import json
import sys
from pathlib import Path

import soundfile
from kokoro_onnx import Kokoro

models, output = Path(sys.argv[1]), Path(sys.argv[2])
output.mkdir(parents=True, exist_ok=True)
kokoro = Kokoro(str(models / "kokoro-v1.0.onnx"), str(models / "voices-v1.0.bin"))
for key, text in json.loads((Path(__file__).parent / "narration.json").read_text()):
    if sys.argv[3:] and key not in sys.argv[3:]:
        continue
    samples, rate = kokoro.create(text.replace("ERA", "Era"), voice="af_heart", speed=1.0, lang="en-us")
    soundfile.write(output / f"{key}.wav", samples, rate)
    print(f"{key}: {len(samples) / rate:.1f} s", flush=True)
