"""Every way saving state.db has failed (or could fail), rehearsed against real git.

A local bare repo plays GitHub. Its pre-receive hook rejects oversized state.db files the way
GitHub's GH001 check does, and can reject one push to simulate a race. Two clones play the
Actions runner and the user. Each scenario runs the real scripts/commit_state.sh, copied to a
temp dir the way the workflow does.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

from internfinder import db as dbm
from internfinder.models import JobPosting, utcnow

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "commit_state.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "run.yml"
GITHUB_LIMIT = 100 * 1024 * 1024


# ---------------------------------------------------------------- helpers
def _bash() -> str | None:
    """Git's own bash on Windows (System32\\bash.exe is WSL and can't see these paths)."""
    git = shutil.which("git")
    if git and os.name == "nt":
        for cand in (Path(git).parent.parent / "bin" / "bash.exe",
                     Path(git).parent.parent / "usr" / "bin" / "bash.exe"):
            if cand.exists():
                return str(cand)
    return shutil.which("bash")


BASH = _bash()
needs_git = pytest.mark.skipif(not (shutil.which("git") and BASH), reason="git + bash required")


def job(i: str, desc_len: int = 0, days_ago: float = 0, reject: str | None = None
        ) -> JobPosting:
    j = JobPosting(id=i, source="test", source_id=i, title=f"Product Intern {i}",
                   company="Acme", url=f"https://x/{i}", apply_url=f"https://x/{i}",
                   location="Bengaluru", description="d" * desc_len or None)
    j.first_seen_at = utcnow() - timedelta(days=days_ago)
    j.reject_reason = reject
    return j


def add_jobs(path: Path, jobs: list[JobPosting], raw: bool = False) -> None:
    """raw=True writes rows directly, the way older code did (no truncation)."""
    conn = dbm.connect(path)
    dbm.init_db(conn)
    if raw:
        cols = ",".join(dbm.JOB_COLUMNS)
        ph = ",".join(f":{c}" for c in dbm.JOB_COLUMNS)
        conn.executemany(f"INSERT OR IGNORE INTO jobs ({cols}) VALUES ({ph})",
                         [dbm.job_to_row(j) for j in jobs])
        conn.commit()
    else:
        dbm.insert_jobs(conn, jobs)
    conn.close()


def ids_in(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT id FROM jobs")}
    finally:
        conn.close()


GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "GIT_TERMINAL_PROMPT": "0"}


def git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-c", "core.autocrlf=false", *args], check=False, cwd=cwd,
                       capture_output=True, text=True, env={**os.environ, **GIT_ENV})
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


HOOK = """#!/bin/sh
# Simulates GitHub: GH001 for big files, plus an optional one-shot rejection (a lost race).
limit=$(cat hook_limit)
while read old new ref; do
  size=$(git cat-file -s "$new:data/state.db" 2>/dev/null || echo 0)
  if [ "$size" -gt "$limit" ]; then
    echo "error: File data/state.db is $size bytes; exceeds limit. GH001" >&2; exit 1
  fi
done
if [ -f reject_once ]; then rm -f reject_once; echo "simulated race: ref moved" >&2; exit 1; fi
exit 0
"""


class World:
    """remote (fake GitHub) + runner clone + user clone."""

    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.remote = tmp / "remote.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_bytes(HOOK.encode())
        hook.chmod(0o755)
        self.set_limit(GITHUB_LIMIT)

        seed = tmp / "seed"
        git(tmp, "init", "-q", "-b", "main", str(seed))
        shutil.copytree(ROOT / "internfinder", seed / "internfinder",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (seed / "scripts").mkdir()
        shutil.copy(SCRIPT, seed / "scripts" / "commit_state.sh")
        (seed / "data").mkdir()
        add_jobs(seed / "data" / "state.db", [job("base:1")])
        conn = dbm.connect(seed / "data" / "state.db")
        dbm.compact(conn)
        conn.close()
        (seed / "README.md").write_bytes(b"v1\n")
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "seed")
        git(seed, "remote", "add", "origin", str(self.remote))
        git(seed, "push", "-q", "origin", "main")

        self.runner = self.clone("runner")
        self.user = self.clone("user")

    def clone(self, name: str) -> Path:
        dest = self.tmp / name
        git(self.tmp, "clone", "-q", str(self.remote), str(dest))
        return dest

    def set_limit(self, n: int) -> None:
        (self.remote / "hook_limit").write_text(str(n))

    def head(self) -> str:
        return git(self.remote, "rev-parse", "main")

    def remote_file(self, path: str) -> bytes:
        return subprocess.run(["git", "show", f"main:{path}"], cwd=self.remote,
                              capture_output=True, check=True).stdout

    def remote_db(self) -> Path:
        out = self.tmp / "remote_view.db"
        out.write_bytes(self.remote_file("data/state.db"))
        return out

    def commit_state(self, **env) -> subprocess.CompletedProcess:
        """What the workflow's 'Commit state' step does: copy the script out, then run it."""
        copy = self.tmp / "commit_state_copy.sh"
        shutil.copy(self.runner / "scripts" / "commit_state.sh", copy)
        stt = self.tmp / "runner_temp"
        stt.mkdir(exist_ok=True)
        full = {**os.environ, **GIT_ENV, "STATE_TMP": str(stt).replace("\\", "/"),
                "PYTHON": sys_python(), "PYTHONPATH": "",
                **{k: str(v) for k, v in env.items()}}
        return subprocess.run([BASH, str(copy).replace("\\", "/")], check=False, cwd=self.runner,
                              capture_output=True, text=True, env=full)

    def user_push(self, edit) -> None:
        git(self.user, "pull", "-q", "--ff-only")
        edit(self.user)
        git(self.user, "add", "-A")
        git(self.user, "commit", "-qm", "user change")
        git(self.user, "push", "-q", "origin", "main")


def sys_python() -> str:
    import sys
    return sys.executable.replace("\\", "/")


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def out(r: subprocess.CompletedProcess) -> str:
    return r.stdout + r.stderr


# ------------------------------------------------------------ git scenarios
@needs_git
def test_normal_run_pushes_state(world):
    add_jobs(world.runner / "data" / "state.db", [job("run:1")])
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    assert "state pushed" in out(r)
    assert ids_in(world.remote_db()) == {"base:1", "run:1"}


@needs_git
def test_code_pushed_while_run_was_going_is_kept(world):
    """Failure seen live: user pushed code mid-run; the old step then broke on the rebase."""
    world.user_push(lambda d: (d / "README.md").write_bytes(b"v2 from user\n"))
    add_jobs(world.runner / "data" / "state.db", [job("run:1")])
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    assert world.remote_file("README.md").decode() == "v2 from user\n"
    assert "run:1" in ids_in(world.remote_db())


@needs_git
def test_user_pushed_a_conflicting_state_db(world):
    """Failure seen live: 'CONFLICT (content): Merge conflict in data/state.db'."""
    world.user_push(lambda d: add_jobs(d / "data" / "state.db", [job("user:1")]))
    add_jobs(world.runner / "data" / "state.db", [job("run:1")])
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    ids = ids_in(world.remote_db())
    assert "run:1" in ids and "user:1" not in ids  # the run's database wins, no merge


@needs_git
def test_script_rewritten_on_remote_mid_run(world):
    """git reset inside the step rewrites scripts/commit_state.sh on disk; must not matter."""
    world.user_push(lambda d: (d / "scripts" / "commit_state.sh").write_bytes(b"exit 7\n"))
    add_jobs(world.runner / "data" / "state.db", [job("run:1")])
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    assert "run:1" in ids_in(world.remote_db())


@needs_git
def test_bloated_db_from_old_code_is_compacted_before_push(world):
    """Failure seen live: a run on older code produced a 103 MB file -> GH001."""
    world.set_limit(2_000_000)
    rows = [job(f"old:{i}", desc_len=5000, reject="no intern signal") for i in range(1500)]
    rows += [job(f"keep:{i}", desc_len=5000) for i in range(50)]
    add_jobs(world.runner / "data" / "state.db", rows, raw=True)  # old code: no truncation
    assert (world.runner / "data" / "state.db").stat().st_size > 7_000_000
    r = world.commit_state(STATE_MAX_BYTES=1_900_000)
    assert r.returncode == 0, out(r)
    remote = world.remote_db()
    assert remote.stat().st_size < 1_900_000
    ids = ids_in(remote)
    assert "keep:0" in ids and "old:0" not in ids


@needs_git
def test_too_big_even_after_compaction_fails_loudly_and_pushes_nothing(world):
    before = world.head()
    add_jobs(world.runner / "data" / "state.db", [job(f"k:{i}", 300) for i in range(200)])
    r = world.commit_state(STATE_MAX_BYTES=1000)
    assert r.returncode != 0
    assert "not pushing" in out(r)
    assert world.head() == before


@needs_git
def test_github_rejection_is_reported_as_failure(world):
    """If the remote still refuses (as GitHub did), the step must go red, not silently pass."""
    before = world.head()
    world.set_limit(1000)
    add_jobs(world.runner / "data" / "state.db", [job(f"k:{i}", 300) for i in range(200)])
    r = world.commit_state()
    assert r.returncode != 0
    assert "GH001" in out(r) and "could not push" in out(r)
    assert world.head() == before


@needs_git
def test_lost_push_race_is_retried(world):
    (world.remote / "reject_once").write_text("1")
    add_jobs(world.runner / "data" / "state.db", [job("run:1")])
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    assert "attempt 1" in out(r) and "state pushed" in out(r)
    assert "run:1" in ids_in(world.remote_db())


@needs_git
def test_unchanged_state_makes_no_commit(world):
    before = world.head()
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    assert "state unchanged" in out(r)
    assert world.head() == before


@needs_git
def test_missing_db_is_not_an_error(world):
    (world.runner / "data" / "state.db").unlink()
    before = world.head()
    r = world.commit_state()
    assert r.returncode == 0, out(r)
    assert world.head() == before


# ---------------------------------------------------- database size guarantees
def test_insert_truncates_descriptions(tmp_path):
    p = tmp_path / "s.db"
    add_jobs(p, [job("a", desc_len=10_000)])
    conn = sqlite3.connect(p)
    assert conn.execute("SELECT length(description) FROM jobs").fetchone()[0] == dbm.DESC_KEEP


def test_compact_prunes_old_and_rejected_but_keeps_applied(tmp_path):
    p = tmp_path / "s.db"
    add_jobs(p, [job("fresh"), job("old", days_ago=dbm.KEEP_DAYS + 1),
                 job("old_applied", days_ago=dbm.KEEP_DAYS + 1),
                 job("rej", reject="too old")], raw=True)
    conn = dbm.connect(p)
    conn.execute("INSERT INTO applied VALUES ('old_applied', 'x', 'x')")
    conn.commit()
    dbm.compact(conn)
    assert ids_in(p) == {"fresh", "old_applied"}


def test_long_term_growth_stays_far_below_github_limit(tmp_path):
    """60 days at 3 runs/day with a pessimistic 200 survivors per run (observed: 5-41
    after the first run), full-length descriptions, compacting like the pipeline does."""
    p = tmp_path / "s.db"
    conn = dbm.connect(p)
    dbm.init_db(conn)
    runs = 60 * 3
    for r in range(runs):
        age = (runs - r) * 8 / 24
        dbm.insert_jobs(conn, [job(f"r{r}:{i}", desc_len=4000, days_ago=age)
                               for i in range(200)])
        if r % 20 == 0:
            dbm.compact(conn)
    dbm.compact(conn)
    conn.close()
    size = p.stat().st_size
    assert size < 25 * 1024 * 1024, f"{size / 1e6:.1f} MB"


def test_live_state_db_is_under_limit():
    p = ROOT / "data" / "state.db"
    if p.exists():
        assert p.stat().st_size < 95_000_000


# ------------------------------------------------------ wiring / regressions
def test_workflow_uses_tested_script_copied_out_of_the_checkout():
    wf = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = wf["jobs"]["run"]["steps"]
    step = next(s for s in steps if s.get("name") == "Commit state")
    assert "always()" in step["if"]
    body = step["run"]
    assert re.search(r"cp scripts/commit_state\.sh \"\$RUNNER_TEMP/", body)
    assert 'bash "$RUNNER_TEMP/commit_state.sh"' in body
    assert "git pull" not in body and "rebase" not in body
    assert wf["permissions"]["contents"] == "write"
    assert wf["concurrency"]["cancel-in-progress"] is False


def test_script_has_unix_line_endings():
    assert b"\r\n" not in SCRIPT.read_bytes()
    attrs = (ROOT / ".gitattributes").read_text()
    assert "*.sh text eol=lf" in attrs and "*.db binary" in attrs


def test_pipeline_compacts_and_does_not_store_rejected():
    src = (ROOT / "internfinder" / "pipeline.py").read_text(encoding="utf-8")
    assert "dbm.compact(conn)" in src
    assert "res.rejected" not in src.split("insert_jobs")[1].split(")")[0]
