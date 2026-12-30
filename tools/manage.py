"""Local installer for the standalone Codex Board TUI skill, Windows only."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

NAME = "codex-board-tui"
SOURCE = Path(__file__).resolve().parents[1]
SCRIPTS = (
    "board.py",
    "live.py",
    "viewer.py",
    "link_pipe.py",
    "native.py",
    "signals.py",
    "reading.py",
)
MARKER = ".codex-board-tui-install.json"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def location(home):
    home = home.expanduser().resolve()
    skills = home / "skills"
    if skills.is_symlink() or skills.is_junction():
        raise ValueError("Refusing a linked skills directory. Use --home with the physical parent.")
    target = skills / NAME
    if target.resolve() != target or target.is_symlink() or target.is_junction():
        raise ValueError("Refusing a linked target.")
    return target


def inventory(target):
    result = {}
    for root, dirs, files in os.walk(target):
        for name in dirs + files:
            p = Path(root) / name
            if p.is_symlink() or p.is_junction():
                raise ValueError(f"Unexpected linked entry: {p.name}")
            rel = p.relative_to(target).as_posix()
            if rel == MARKER or "__pycache__" in p.parts and p.suffix == ".pyc":
                continue
            if p.is_file():
                result[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return result


def verify(target):
    marker = target / MARKER
    if not marker.is_file() or marker.is_symlink():
        raise ValueError("No managed installation at this location.")
    record = json.loads(marker.read_text(encoding="utf8"))
    expected = record.get("files", {})
    if (
        record.get("skill") != NAME
        or "SKILL.md" not in expected
        or "scripts/board.py" not in expected
    ):
        raise ValueError("Unrecognized installation manifest.")
    actual = inventory(target)
    changed = [k for k in actual.keys() | expected.keys() if actual.get(k) != expected.get(k)]
    if changed:
        raise ValueError(
            "Modified installation. Preserve edits and inspect before uninstall: "
            + ", ".join(sorted(changed)[:5])
        )


def doctor(target):
    verify(target)
    py = target / ".venv/Scripts/python.exe"
    run(py, "-I", "-B", "-c", "import textual, win32pipe, win32security, rich, wcwidth")
    run(
        py,
        "-E",
        "-s",
        "-B",
        "-X",
        "utf8",
        target / "scripts/board.py",
        "--check",
        env={**os.environ, "CODEX_HOME": str(target.parent.parent)},
    )
    print("Viewer dependencies OK. No board or model started.")


def install(target):
    if target.exists():
        verify(target)
        print("Already installed. To upgrade, uninstall and install again.")
        return
    if not shutil.which("wt.exe"):
        raise ValueError("Windows Terminal (wt.exe) not found.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir()  # fail if another installer won the race
    try:
        env = target / ".venv"
        py = env / "Scripts/python.exe"
        uv = shutil.which("uv.exe")
        venv.EnvBuilder(with_pip=not uv, symlinks=False).create(env)
        if uv:
            run(
                uv,
                "pip",
                "install",
                "--python",
                py,
                "--only-binary",
                ":all:",
                "--link-mode",
                "copy",
                "-r",
                SOURCE / "requirements.txt",
            )
        else:
            run(
                py,
                "-I",
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "-r",
                SOURCE / "requirements.txt",
            )
        source = SOURCE / "skill" / NAME
        for item in ("agents/openai.yaml", *("scripts/" + name for name in SCRIPTS)):
            dst = target / item
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(source / item, dst)
        shutil.copyfile(SOURCE / "LICENSE", target / "LICENSE")
        shutil.copyfile(source / "SKILL.md", target / "SKILL.md")
        record = {"skill": NAME, "files": inventory(target)}
        (target / MARKER).write_text(json.dumps(record, sort_keys=True), encoding="utf8")
        doctor(target)
    except BaseException:
        # This invocation created this exact directory. Never remove its parent.
        if target == location(target.parent.parent):
            shutil.rmtree(target)
        raise
    print(f"Installed {NAME}. Select $" + NAME + " in a new Codex conversation.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "doctor", "uninstall"))
    parser.add_argument(
        "--home",
        type=Path,
        default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
        help="Codex home (defaults to CODEX_HOME or ~/.codex)",
    )
    args = parser.parse_args()
    if os.name != "nt" or sys.version_info[:2] != (3, 13):
        raise ValueError("Use Windows and Python 3.13.")
    target = location(args.home)
    if args.action == "install":
        install(target)
    elif args.action == "doctor":
        if not shutil.which("wt.exe"):
            raise ValueError("Windows Terminal (wt.exe) not found.")
        doctor(target)
    elif not target.exists():
        print("Already absent.")
    else:
        verify(target)
        if location(args.home) != target:
            raise ValueError("Installation path changed.")
        shutil.rmtree(target)
        print("Removed only the managed codex-board-tui directory.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Codex Board TUI: {exc}")
