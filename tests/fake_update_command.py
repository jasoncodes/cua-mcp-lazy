from __future__ import annotations

import json
import os
import sys


def main() -> int:
    marker = os.environ.get("FAKE_UPDATE_MARKER")
    if marker:
        with open(marker, "a", encoding="utf-8"):
            pass
    if "--apply" in sys.argv and os.environ.get("FAKE_UPDATE_FAIL"):
        print(os.environ.get("FAKE_UPDATE_ERROR", "fake update failed"), file=sys.stderr)
        return 7
    print(
        json.dumps(
            {
                "current_version": os.environ.get("FAKE_UPDATE_CURRENT", "1.0"),
                "latest_version": os.environ.get("FAKE_UPDATE_LATEST", "1.1"),
                "update_available": "--apply" not in sys.argv,
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
