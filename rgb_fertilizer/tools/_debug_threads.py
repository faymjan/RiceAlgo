import threading
import time
import os
import sys

# Ensure repo root is importable when running from tools/
ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from fastapi.testclient import TestClient

import web_app


def main() -> None:
    with TestClient(web_app.app) as c:
        r = c.get('/health')
        print('health', r.status_code)

    for i in range(10):
        alive = [t for t in threading.enumerate() if t.is_alive() and not t.daemon]
        print('non-daemon threads:', [(t.name, t.ident) for t in alive])
        time.sleep(0.2)


if __name__ == '__main__':
    main()
