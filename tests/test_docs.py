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


def test_deploy_guide_lists_exactly_the_values_render_will_ask_for():
    asked = re.findall(r"- key: ([A-Z0-9_]+)\n\s+sync: false", text_of("render.yaml"))
    deploy = text_of("DEPLOY.md")
    step = deploy.split("## 4. Render", 1)[1].split("\n## ", 1)[0]
    listed = re.findall(r"`([A-Z0-9_]+)`", step.split("Render asks for", 1)[1].split("Click **Apply**", 1)[0])
    assert sorted(asked) == sorted(listed)
    assert f"asks for {['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen'][len(asked)]} values" in step


def test_deploy_guide_quotes_the_preflight_lines_the_code_prints():
    deploy = text_of("DEPLOY.md")
    source = text_of("app/doctor.py") + text_of("app/gemini.py")
    for phrase in (
        "Connected, but the tables have not been created yet.",
        "Wrote, read back and deleted a test object in bucket",
        "The key is accepted and the model",
        "rows of the test image correctly.",
        "Cannot start: the database is not usable",
        "is configured (not contacted).",
        "are set (not contacted).",
    ):
        assert phrase in deploy, f"DEPLOY.md no longer quotes: {phrase}"
        assert phrase in source, f"the code no longer prints: {phrase}"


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
    assert "python -m app.doctor --startup" in start and "python -m app.seed" in start
    assert start.index("app.doctor") < start.index("alembic upgrade") < start.index("app.seed") < start.index("uvicorn")
    blueprint = text_of("render.yaml")
    assert "runtime: docker" in blueprint and "plan: free" in blueprint
    assert "region: frankfurt" in blueprint and "Frankfurt" in text_of("DEPLOY.md")  # next to the Neon database
    assert "autoDeployTrigger: commit" in blueprint and "autoDeploy:" not in blueprint  # the old key is deprecated
    # no secret has a value in the blueprint
    for key in ("DATABASE_URL", "GEMINI_API_KEY", "S3_SECRET_ACCESS_KEY", "S3_ACCESS_KEY_ID"):
        assert re.search(rf"- key: {key}\n\s+sync: false", blueprint), key
