#!/usr/bin/env python3
"""Make the README images.

    python3 tools/screenshots.py terminal       draw a real blocked commit as SVG
    python3 tools/screenshots.py capture NAME   drag a box to screenshot (macOS)

Both write to assets/. The terminal image comes from running this source tree in
a throwaway repository, so rerun it whenever the report format changes.
"""

from __future__ import annotations

import argparse
import html
import os
import pty
import re
import shlex
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"

BEFORE = {
    "client.py": (
        "def fetch(url):\n    try:\n        return get(url)\n"
        "    except TimeoutError:\n        return None\n"
    ),
    "tests/test_client.py": (
        "from client import fetch\n\n\ndef test_fetch():\n"
        '    assert fetch("x") is None\n'
    ),
}
AFTER = {
    "client.py": "def fetch(url):\n    return get(url)\n",
    "tests/test_client.py": (
        'from client import fetch\n\n\ndef test_fetch():\n    fetch("x")\n'
    ),
    "requirements.txt": "requests\n",
}

COLUMNS = 96
CHAR_WIDTH, LINE_HEIGHT, PADDING, TITLE_BAR = 8.8, 21, 18, 34
FOREGROUND = "#d4d4d4"
# The SGR codes that agentleash's formatter emits.
STYLES = {
    "1": 'font-weight="bold"',
    "2": 'fill="#8b949e"',
    "1;31": 'fill="#ff7b72" font-weight="bold"',
    "1;32": 'fill="#7ee787" font-weight="bold"',
    "1;33": 'fill="#e3b341" font-weight="bold"',
}
SGR = re.compile(r"\x1b\[([\d;]*)m")


def blocked_commit() -> str:
    """Return what a terminal shows when the installed hook rejects a commit."""
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory, "repo")
        shim = Path(directory, "bin", "agentleash")
        repo.mkdir()
        shim.parent.mkdir()
        shim.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -m agentleash "$@"\n'
        )
        shim.chmod(0o755)

        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("GIT_") and k not in ("AGENTLEASH_ALLOW", "NO_COLOR")
        }
        env |= {
            "PATH": f"{shim.parent}{os.pathsep}{env['PATH']}",
            "PYTHONPATH": str(ROOT / "src"),
            "TERM": "xterm-256color",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "demo",
            "GIT_AUTHOR_EMAIL": "demo@example.com",
            "GIT_COMMITTER_NAME": "demo",
            "GIT_COMMITTER_EMAIL": "demo@example.com",
        }

        def run(*args: str) -> None:
            subprocess.run(args, cwd=repo, env=env, check=True, capture_output=True)

        def write(files: dict[str, str]) -> None:
            for name, text in files.items():
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(text)
            run("git", "add", "-A")

        run("git", "init", "--quiet")
        run("agentleash", "init")
        write(BEFORE)
        run("git", "commit", "--quiet", "-m", "base")
        write(AFTER)
        return _run_in_terminal(["git", "commit", "-m", "fix timeout"], repo, env)


def _run_in_terminal(args: list[str], cwd: Path, env: dict[str, str]) -> str:
    # A pseudo-terminal, because agentleash only colors real terminals.
    reader, writer = pty.openpty()
    with subprocess.Popen(args, cwd=cwd, env=env, stdout=writer, stderr=writer) as run:
        os.close(writer)
        chunks = []
        while True:
            try:
                chunk = os.read(reader, 4096)
            except OSError:  # Linux reports the closed terminal as an error.
                break
            if not chunk:
                break
            chunks.append(chunk)
    os.close(reader)
    if run.returncode == 0:
        raise SystemExit("the commit was not blocked, so there is nothing to show")
    return b"".join(chunks).decode().replace("\r\n", "\n").rstrip("\n")


def to_svg(command: str, output: str) -> str:
    """Draw a terminal window holding a command and its colored output."""
    rows = [[("$ ", 'fill="#7ee787"'), (command, "")]]
    style = ""
    for line in output.split("\n"):
        spans, style = _spans(line, style)
        rows += _wrap(spans)

    width = round(COLUMNS * CHAR_WIDTH + 2 * PADDING)
    height = TITLE_BAR + len(rows) * LINE_HEIGHT + 2 * PADDING
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        f'<rect width="{width}" height="{height}" rx="10" fill="#161b22"/>',
    ]
    for index, color in enumerate(("#ff5f56", "#ffbd2e", "#27c93f")):
        parts.append(f'<circle cx="{20 + index * 20}" cy="18" r="6" fill="{color}"/>')
    font = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
    parts.append(f'<g font-family="{font}" font-size="14" fill="{FOREGROUND}">')
    for number, row in enumerate(rows, 1):
        y = TITLE_BAR + PADDING + number * LINE_HEIGHT - 6
        text = "".join(
            f"<tspan {style}>{html.escape(part, quote=False)}</tspan>"
            for part, style in row
        )
        parts.append(f'<text x="{PADDING}" y="{y}" xml:space="preserve">{text}</text>')
    parts.append("</g></svg>")
    return "\n".join(parts) + "\n"


def _spans(line: str, style: str) -> tuple[list[tuple[str, str]], str]:
    """Split a line into styled text. A style stays on until reset, across lines."""
    pieces = SGR.split(line)  # Text and SGR codes alternate.
    spans = []
    for index, piece in enumerate(pieces):
        if index % 2:
            style = STYLES.get(piece, "")
        elif piece:
            spans.append((piece, style))
    return spans, style


def _wrap(spans: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """Break a styled line at word boundaries, keeping each character's style."""
    plain = "".join(text for text, _ in spans)
    styles = [style for text, style in spans for _ in text]
    rows, start = [], 0
    for chunk in textwrap.wrap(plain, COLUMNS, drop_whitespace=False) or [""]:
        row: list[tuple[str, str]] = []
        for offset, character in enumerate(chunk, start):
            if row and row[-1][1] == styles[offset]:
                row[-1] = (row[-1][0] + character, row[-1][1])
            else:
                row.append((character, styles[offset]))
        rows.append(row)
        start += len(chunk)
    return rows


def terminal() -> Path:
    path = ASSETS / "blocked-commit.svg"
    path.write_text(to_svg('git commit -m "fix timeout"', blocked_commit()))
    return path


def capture(name: str) -> Path:
    if sys.platform != "darwin":
        raise SystemExit("capture uses the macOS screencapture command")
    path = ASSETS / f"{name}.png"
    if path.exists():
        raise SystemExit(f"{path} already exists; delete it or pick another name")
    print("Drag a box around what you want. Press Esc to cancel.")
    subprocess.run(["screencapture", "-i", str(path)], check=True)
    if not path.exists():
        raise SystemExit("nothing captured")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description="Make the README images.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("terminal", help="draw a blocked commit as SVG")
    commands.add_parser("capture", help="screenshot a region").add_argument("name")
    args = parser.parse_args()

    ASSETS.mkdir(exist_ok=True)
    path = terminal() if args.command == "terminal" else capture(args.name)
    print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
