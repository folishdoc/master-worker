#!/usr/bin/env python3
"""Append a line to logs/session.log — real-time master session mirror."""
import sys, os, pathlib, datetime

BASE = pathlib.Path(__file__).resolve().parent
LOG = BASE / "logs" / "session.log"
LOG.parent.mkdir(parents=True, exist_ok=True)

kind = sys.argv[1] if len(sys.argv) > 1 else "text"
text = " ".join(sys.argv[2:]).strip() if len(sys.argv) > 2 else ""
ts = datetime.datetime.now().strftime("%H:%M:%S")

with open(LOG, "a", encoding="utf-8") as f:
    if text:
        f.write(f"[{ts}] [{kind}] {text}\n")
    else:
        # pure raw line — no prefix, no formatting
        f.write(f"{kind}\n")
