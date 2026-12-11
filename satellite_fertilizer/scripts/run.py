import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> None:
    host = os.environ.get('SMART_HOST', '127.0.0.1')
    port = int(os.environ.get('SMART_PORT', '24255'))
    uvicorn.run('web_app:app', host=host, port=port, reload=False)


if __name__ == '__main__':
    main()

