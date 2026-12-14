"""One command to check everything before pushing:  python scripts/preflight.py

Runs lint, the full offline test suite (including the git save-state scenarios), loads the
real config, checks state.db size, and warns if you are about to commit the bot's database.
Exit code 0 = safe to push.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIMIT = 95_000_000
failed: list[str] = []


def step(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}")
    if not ok:
        failed.append(name)


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)


def main() -> int:
    r = run([sys.executable, "-m", "ruff", "check", "."])
    step("lint (ruff)", r.returncode == 0, r.stdout.strip().splitlines()[-1] if r.stdout else "")

    r = run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"])
    last = (r.stdout.strip().splitlines() or ["no output"])[-1]
    step("tests (pytest)", r.returncode == 0, last)
    if r.returncode:
        print(r.stdout[-3000:])

    try:
        sys.path.insert(0, str(ROOT))
        from internfinder.config import load_config
        cfg = load_config()
        on = [n for n in cfg.sources if cfg.enabled(n)]
        step("config loads", True, f"enabled sources: {', '.join(on)}")
    except Exception as e:
        step("config loads", False, f"{type(e).__name__}: {e}")

    db = ROOT / "data" / "state.db"
    size = db.stat().st_size if db.exists() else 0
    step("state.db size", size < LIMIT, f"{size / 1048576:.1f} MB (limit {LIMIT / 1e6:.0f} MB)")

    r = run(["git", "diff", "--cached", "--name-only"])
    staged = r.stdout.split()
    step("state.db not staged by you", "data/state.db" not in staged,
         "unstage it: git restore --staged data/state.db" if "data/state.db" in staged else "")

    print("\nSAFE TO PUSH" if not failed else f"\nNOT SAFE: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
