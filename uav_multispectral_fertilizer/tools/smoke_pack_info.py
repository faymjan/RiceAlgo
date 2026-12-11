import json
import os
import time
import urllib.request

import web_app


def http_get_json(url: str):
    with urllib.request.urlopen(url, timeout=30) as resp:
        data = resp.read().decode("utf-8")
        return resp.status, json.loads(data)


def main():
    # pick latest output directory under OUTPUT_BASE
    base = web_app.OUTPUT_BASE_STR
    if not os.path.isdir(base):
        raise SystemExit(f"OUTPUT_BASE not found: {base}")

    # choose most recent folder by name
    dirs = [d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d))]
    if not dirs:
        raise SystemExit("No output dirs under OUTPUT_BASE")
    dirs.sort(reverse=True)
    task = dirs[0]

    url = f"http://127.0.0.1:18255/api/pack-info/{task}"
    status, payload = http_get_json(url)
    print("status:", status)
    print("task:", task)
    print("keys:", sorted(payload.get("bundles", {}).keys()))
    # show abs paths only for programmer verification
    for k, v in payload.get("bundles", {}).items():
        print(k, "zip_abs:", v.get("zip_abs"), "zip_url:", v.get("zip_url"))


if __name__ == "__main__":
    main()

