"""Runner-compatible entrypoint for an autonomous writing bridge job."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


# Runner executes this file by path, so make the repository root importable.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from orchestration.writing_bridge import run_job  # noqa: E402


def main() -> int:
    # Runner redirects these streams to files.  Pin their encoding so Windows'
    # active code page cannot reject Unicode emitted by experiment subprocesses.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    args = parser.parse_args()
    state = run_job(Path(args.job))
    return 0 if state.get("status") in {"COMPLETED", "RESUME_COMPLETED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
