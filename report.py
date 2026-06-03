#!/usr/bin/env python3
"""Master activity reporter — POST tool calls to Fleet Dashboard.

Usage:
    python report.py <tool> <input> [output] [status]

Examples:
    python report.py read "WidgetView.vue" "" running
    python report.py edit "WidgetView.vue:127" "+await win.setOpacity()" completed
    python report.py bash "npm run lint" "lint passed" completed
    python report.py dispatch "gamma fix widget bug" "session: ses_xxx" completed
"""

import json, os, sys, urllib.request

URL = os.environ.get("FLEET_DASHBOARD_URL", "http://127.0.0.1:5000")

def main():
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr); sys.exit(1)
    payload = json.dumps({
        "tool": sys.argv[1],
        "input": sys.argv[2],
        "output": sys.argv[3] if len(sys.argv) > 3 else "",
        "status": sys.argv[4] if len(sys.argv) > 4 else "completed",
    }).encode("utf-8")
    try:
        urllib.request.urlopen(urllib.request.Request(
            f"{URL}/api/master/activity", data=payload,
            headers={"Content-Type": "application/json"}, method="POST",
        ), timeout=5)
    except Exception as e:
        print(f"report: {e}", file=sys.stderr)

if __name__ == "__main__":
    main()
