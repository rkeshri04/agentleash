"""Produce a sample report by running the real rules over a made-up AI diff."""

from __future__ import annotations

from collections.abc import Iterable

from agentleash.diff_parser import DiffLine, FileDiff
from agentleash.rules import Report, run_rules

_PACKAGE_JSON = """\
{
  "name": "storefront",
  "dependencies": {
    "dayjs": "^1.11.13",
    "express": "^4.19.2"
  }
}
"""


class _SampleSnapshot:
    """Stand in for a repository in which nothing imports the new package."""

    def read(self, path: str) -> str:
        return _PACKAGE_JSON

    def grep(
        self, needles: Iterable[str], pathspecs: Iterable[str]
    ) -> list[tuple[str, str]]:
        return []


def demo_diff() -> list[FileDiff]:
    """Return a diff in which a small request turned into a rewrite."""
    return [
        FileDiff(
            "src/api/client.py",
            added=_filler(1, 491),
            removed=[
                DiffLine(42, "    except TimeoutError:"),
                DiffLine(43, "        return retry(request)"),
                DiffLine(58, "def close_session(session):"),
                *_filler(59, 40),
            ],
        ),
        FileDiff(
            "tests/test_client.py",
            added=_filler(1, 12),
            removed=[
                DiffLine(18, "    assert response.status == 200"),
                DiffLine(31, "    with pytest.raises(TimeoutError):"),
            ],
        ),
        FileDiff("package.json", added=[DiffLine(4, '    "dayjs": "^1.11.13",')]),
    ]


def demo_report() -> Report:
    """Check the sample diff with the default configuration."""
    return run_rules(demo_diff(), _SampleSnapshot())


def _filler(start: int, count: int) -> list[DiffLine]:
    return [DiffLine(number, "    pass") for number in range(start, start + count)]
