import os
import sys
import time

from fastapi.testclient import TestClient

from pathlib import Path

# Optional: allow `python tools/smoke_async_flow.py --fast` to force FAST_MODE
if '--fast' in sys.argv:
    os.environ['FAST_MODE'] = '1'

# Ensure repo root is on sys.path when running as a script
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import web_app


def main():
    client = TestClient(web_app.app)

    img = 'data/input/real_multi_band.tif'
    if not os.path.exists(img):
        print('SKIP: sample image not present:', img)
        return

    with open(img, 'rb') as f:
        r = client.post(
            '/api/start-prescription',
            files={'image': ('real_multi_band.tif', f, 'image/tiff')},
            data={'fertilizer_type': 'urea', 'Ns': '100', 'DAT': '30', 'skip_classification': '1'},
        )

    assert r.status_code == 200, r.text
    task_id = r.json()['task_id']
    print('task_id:', task_id)

    j = None
    for i in range(240):
        s = client.get('/api/progress/' + task_id)
        j = s.json()
        print('poll', i, j.get('status'), j.get('pct'), j.get('msg'))
        if j.get('status') in ('finished', 'error'):
            break
        time.sleep(1)

    if not isinstance(j, dict):
        raise SystemExit('task did not return valid progress payload')

    if j.get('status') == 'error':
        raise SystemExit('task failed: ' + str(j.get('error') or j.get('msg')))
    if j.get('status') != 'finished':
        raise SystemExit('task did not finish in time; last=' + str(j))

    result = j.get('result') or {}
    assert isinstance(result, dict)
    assert 'download_groups' in result
    assert 'zip_bundles' in result
    print('output_dir_rel:', result.get('output_dir_rel'))

    print('SMOKE OK')


if __name__ == '__main__':
    main()

