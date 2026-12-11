import requests

h = {"Cache-Control": "no-cache", "Pragma": "no-cache"}
r = requests.get("http://127.0.0.1:18255/", headers=h, timeout=5)
print("status", r.status_code)
print("cache-control", r.headers.get("Cache-Control"))
print("etag", r.headers.get("ETag"))
print("last-modified", r.headers.get("Last-Modified"))
print("len", len(r.text))
print("has_progressMsg", 'id="progressMsg"' in r.text)
print("has_progressDebug", 'id="progressDebug"' in r.text)

