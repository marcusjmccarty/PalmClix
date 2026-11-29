#!/usr/bin/env python3
"""Run the unit tests, like `python -m unittest discover -s tests`.

    python tools/run_tests.py [-v]

On GitHub Actions every failing test is also reported as an error annotation.
Annotations appear on the run's page and in the API for everyone, while the
log itself needs a signed-in GitHub account.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_ANNOTATIONS = 8         # the runner keeps 10 error annotations per step: 8 tests, the
                            # summary line and, on Windows, the build step's own reason
MAX_TRACE = 3500            # the runner keeps the first 4096 characters of an annotation;
                            # the end of a traceback is where the error is


def ascii_only(text: str) -> str:
    """On Windows, CI pipes stdout in the ANSI code page (cp1252), which cannot encode
    characters such as U+2192: one of them would stop every later annotation."""
    return text.encode('ascii', 'backslashreplace').decode('ascii')


def escape(text: str, *, in_property: bool = False) -> str:
    """Workflow-command escaping; property values also escape ':' and ','."""
    text = text.replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
    if in_property:
        text = text.replace(':', '%3A').replace(',', '%2C')
    return text


def annotations(result: unittest.TestResult) -> list[str]:
    problems = [*result.errors, *result.failures]
    problems += [(test, 'Unexpected success') for test in result.unexpectedSuccesses]
    lines = [f'::error title={escape(ascii_only(test.id()), in_property=True)}::'
             f'{escape(ascii_only(trace)[-MAX_TRACE:])}'
             for test, trace in problems[:MAX_ANNOTATIONS]]
    if len(problems) > MAX_ANNOTATIONS:
        lines.append(f'::error::{len(problems) - MAX_ANNOTATIONS} more failing tests; see the log')
    return lines


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    tests = str(ROOT / 'tests')
    suite = unittest.defaultTestLoader.discover(tests, top_level_dir=tests)
    result = unittest.TextTestRunner(verbosity=2 if '-v' in argv else 1).run(suite)
    if not result.wasSuccessful() and os.environ.get('GITHUB_ACTIONS') == 'true':
        sys.stderr.flush()
        for line in annotations(result):
            print(line, flush=True)
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    sys.exit(main())
