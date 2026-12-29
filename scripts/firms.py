"""Check the prop firms' rules against their official pages again.

    python scripts/firms.py list                 what is on file, and how old it is
    python scripts/firms.py check [firm ...]     read every source page again and look for its figures
    python scripts/firms.py check --stamp ...    ... and write today's date on the pages that still agree

Each source in app/firms/<firm>.json carries `seen`: the figures that stood on the page when its
rules were written down. A page that no longer shows one of them has probably changed: read it,
correct the rule, and add a line to the firm's `changes` with the date, the old rule and the new
one, so an old challenge can still be understood. A page that refuses an automatic reader is
reported and left alone. One request at a time per site, with a pause.
"""
from __future__ import annotations

import json
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import rulebook  # noqa: E402

AGENT = "Mozilla/5.0 (compatible; rules-reader/1.0)"


def page_text(body: str) -> str:
    """The page as text. Framework pages keep their words inside script blocks, so those stay in."""
    body = re.sub(r"<style\b.*?</style>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<[^>]+>", " ", body)
    return re.sub(r"[\s\xa0]+", " ", unescape(unescape(body)))


def missing(text: str, seen: tuple[str, ...]) -> list[str]:
    plain = text.lower()
    return [s for s in seen if not re.search(rf"(?<![\d.,]){re.escape(s.lower())}(?!\d)", plain)]


def look(jobs: list[tuple[str, rulebook.Source]]) -> list[tuple[str, rulebook.Source, str, list[str]]]:
    out = []
    with httpx.Client(headers={"User-Agent": AGENT}, follow_redirects=True, timeout=20) as client:
        for firm_id, source in jobs:
            try:
                answer = client.get(source.url)
                if answer.status_code == 429:  # asked to slow down: once more, later
                    time.sleep(6)
                    answer = client.get(source.url)
                if answer.status_code != 200:
                    out.append((firm_id, source, f"answered {answer.status_code}", []))
                else:
                    gone = missing(page_text(answer.text), source.seen)
                    out.append((firm_id, source, "changed" if gone else "agrees", gone))
            except httpx.HTTPError as exc:
                out.append((firm_id, source, f"no answer ({type(exc).__name__})", []))
            time.sleep(0.35)
    return out


def stamp(firm_id: str, keys: list[str], today: str) -> None:
    path = rulebook.FOLDER / f"{firm_id}.json"
    lines = path.read_text(encoding="utf-8").split("\n")
    for index, line in enumerate(lines):
        if any(line.startswith(f"  {json.dumps(key)}: ") for key in keys):
            lines[index] = re.sub(r'"read": "\d{4}-\d\d-\d\d"', f'"read": "{today}"', line)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def check(wanted: list[str], write: bool) -> int:
    hosts = defaultdict(list)
    for firm in rulebook.firms().values():
        if wanted and firm.id not in wanted:
            continue
        for source in firm.sources.values():
            hosts[urlsplit(source.url).netloc].append((firm.id, source))
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = [row for rows in pool.map(look, hosts.values()) for row in rows]
    good = defaultdict(list)
    for firm_id, source, state, gone in sorted(results, key=lambda r: (r[0], r[1].key)):
        if state == "agrees":
            good[firm_id].append(source.key)
        else:
            print(f"{firm_id:20} {state:24} {source.url}" + (f"\n{'':21}no longer shows: {', '.join(gone)}" if gone else ""))
    if write:
        for firm_id, keys in good.items():
            stamp(firm_id, keys, date.today().isoformat())
    agree = sum(len(keys) for keys in good.values())
    print(f"{agree} of {len(results)} pages still show every figure on file.")
    return 0 if agree == len(results) else 1


def show() -> int:
    for firm in rulebook.firms().values():
        rules = sum(len(s.rules) for p in firm.programs for s in p.stages)
        print(f"{firm.id:20} {firm.name:26} {len(firm.programs):2} plans {rules:3} rules "
              f"{firm.unclear_count:3} unclear  read {firm.read}  {', '.join(firm.markets)}")
    print(f"{len(rulebook.firms())} firms with rules, {len(rulebook.listed())} by name only.")
    return 0


if __name__ == "__main__":
    words = [a for a in sys.argv[2:] if not a.startswith("--")]
    command = sys.argv[1] if len(sys.argv) > 1 else "list"
    sys.exit(check(words, "--stamp" in sys.argv) if command == "check" else show())
