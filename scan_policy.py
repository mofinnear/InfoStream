#!/usr/bin/env python3
"""Read the current InfoStream preference-aware collection brief."""

from __future__ import annotations

import argparse
import json
from urllib.request import urlopen


def main() -> None:
    parser = argparse.ArgumentParser(description="读取 InfoStream 当前扫描策略")
    parser.add_argument("--server", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    with urlopen(f"{args.server.rstrip('/')}/api/scan-policy", timeout=15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
