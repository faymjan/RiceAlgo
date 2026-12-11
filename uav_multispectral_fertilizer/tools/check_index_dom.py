import time

import requests

for _ in range(20):
    try:
        r = requests.get('http://127.0.0.1:18255/health', timeout=1)
        print('health', r.status_code)
        break
    except Exception:
        time.sleep(0.5)

html = requests.get('http://127.0.0.1:18255/', timeout=5).text
print('has_progressMsg', 'id="progressMsg"' in html)
print('has_progressDebug', 'id="progressDebug"' in html)
print('has_progressArea', 'id="progressArea"' in html)

