"""Deliverables that are documents: they must exist and say what the spec requires."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def text_of(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def test_roadmap_holds_spec_section_11_verbatim():
    spec = text_of("PROMPT.md")
    start = spec.index("## 11. FUTURE DIRECTIONS")
    end = spec.index("\n---\n", start)
    section = spec[start:end].strip()
    assert "Forward-compatibility rules for v1" in section
    assert section in text_of("ROADMAP.md")


def test_every_setting_the_app_reads_is_documented():
    used = set(re.findall(r'(?:getenv|_int)\("([A-Z0-9_]+)"', text_of("app/config.py")))
    used |= set(re.findall(r'"(SEED_[A-Z0-9_]+)"', text_of("app/seed.py")))
    assert {"DATABASE_URL", "GEMINI_API_KEY", "GEMINI_MODEL", "STORAGE_BACKEND", "SEED_PLAYER_2"} <= used
    deploy, example = text_of("DEPLOY.md"), text_of(".env.example")
    for name in sorted(used - {"STORAGE_LOCAL_DIR"}):  # local-only setting
        assert f"`{name}`" in deploy, f"{name} is missing from DEPLOY.md"
    for name in sorted(used):
        assert re.search(rf"^{name}=", example, re.M), f"{name} is missing from .env.example"


def test_env_example_holds_no_secret_values():
    for line in text_of(".env.example").splitlines():
        if re.match(r"^(GEMINI_API_KEY|S3_ACCESS_KEY_ID|S3_SECRET_ACCESS_KEY)=", line):
            assert line.endswith("="), line


def test_gitignore_covers_what_the_spec_lists():
    ignored = text_of(".gitignore")
    for pattern in (".env", "venv/", "__pycache__/", "*.db", "storage/", "ffmpeg_tmp/"):
        assert re.search(rf"^{re.escape(pattern)}$", ignored, re.M), pattern


def test_readme_tells_players_how_to_install_on_iphone():
    readme = text_of("README.md")
    section = readme.split("## Install on an iPhone", 1)[1].split("\n## ", 1)[0]
    steps = [line for line in section.splitlines() if re.match(r"^\d\. ", line)]
    assert len(steps) == 2
    assert "Safari" in steps[0] and "Add to Home Screen" in steps[1]


def test_deploy_config_installs_ffmpeg_and_runs_migrations():
    assert "ffmpeg" in text_of("Dockerfile")
    start = text_of("scripts/start.sh")
    assert "alembic upgrade head" in start and "uvicorn app.main:app" in start
    blueprint = text_of("render.yaml")
    assert "runtime: docker" in blueprint and "plan: free" in blueprint
    # no secret has a value in the blueprint
    for key in ("DATABASE_URL", "GEMINI_API_KEY", "S3_SECRET_ACCESS_KEY", "S3_ACCESS_KEY_ID"):
        assert re.search(rf"- key: {key}\n\s+sync: false", blueprint), key
