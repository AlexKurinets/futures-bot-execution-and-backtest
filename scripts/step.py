"""Step the simulated gateway N minutes, one at a time, waiting for the execution service.

    python scripts/step.py 120

Each minute: POST /admin/step on the gateway, then poll the execution service's /status
until it has processed that minute. Standard library only, so it runs anywhere.
"""
import json
import os
import sys
import time
import urllib.request

SIM = f"http://localhost:{os.environ.get('SIMBROKER_PORT', '8370')}"
EXE = f"http://localhost:{os.environ.get('EXEC_PORT', '8371')}"


def call(url: str, method: str = "GET") -> dict:
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def main(n: int) -> int:
    for _ in range(n):
        target = call(f"{SIM}/admin/step", "POST")["step"]
        deadline = time.monotonic() + 15
        while call(f"{EXE}/status")["minutes_processed"] < target:
            if time.monotonic() > deadline:
                print(f"execution service did not reach minute {target}", file=sys.stderr)
                return 1
            time.sleep(0.05)
    return 0


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1))
