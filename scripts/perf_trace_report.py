#!/usr/bin/env python3
"""Compatibility entry point; implementation lives in performance/trace_report.py."""
from performance.trace_report import *  # noqa: F401,F403

if __name__ == "__main__":
    raise SystemExit(main())
