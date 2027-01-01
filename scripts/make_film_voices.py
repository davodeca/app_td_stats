"""Turn the narrator's recordings of the built-in films into the files the app ships.

    venv/Scripts/python.exe scripts/make_film_voices.py FOLDER [--ask]

FOLDER keeps one WAV per film (main.wav, market-vote.wav, ...), so nothing is asked for twice.
--ask records the ones that are missing: one request each to the speech model, through
GEMINI_API_KEY. Writes static/films/voice-*.mp3 and static/films/voices.json.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import film_scripts, films, narrator  # noqa: E402
from app.config import get_settings  # noqa: E402


def main() -> None:
    folder, ask = Path(sys.argv[1]), "--ask" in sys.argv
    settings, made = get_settings(), {}
    for film in film_scripts.BUILT_IN:
        said, wav = films.lines(film["scenes"]), folder / f"{film['key']}.wav"
        if not wav.exists():
            if not ask:
                raise SystemExit(f"{wav} is missing. Run again with --ask to record it.")
            wav.write_bytes(narrator.speak(said, settings.gemini_api_key))
        read = wav.read_bytes()
        if (speed := film.get("speed", 1)) != 1:  # the same voice a little quicker, at the same pitch
            with tempfile.TemporaryDirectory() as there:
                quick = Path(there) / "quick.wav"
                subprocess.run([settings.ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-y", "-i", str(wav), "-af", f"atempo={speed}", str(quick)], check=True)
                read = quick.read_bytes()
        sound, about = narrator.record(said, "", settings.ffmpeg_bin, speaker=lambda *_: read)
        name = film.get("file") or f"voice-{film['key']}.mp3"
        (films.STATIC / name).write_bytes(sound)
        made[film["key"]] = {"file": name, **about}
        print(f"{name}: {about['length']} seconds, {len(sound) // 1024} KB")
    (films.STATIC / "voices.json").write_text(json.dumps(made, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
