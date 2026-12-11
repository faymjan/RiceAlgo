from pathlib import Path

p = Path(r"E:\A-PL\Remote rgb\3.6\smart-rice-rgb\web_app.py")
text = p.read_text(encoding="utf-8")

payload = "def _parse_prescription_payload(payload: dict[str, Any]) -> dict[str, Any]:"
first = text.find(payload)
second = text.find(payload, first + 1)
if second != -1:
    marker = "\n\n# 保持原有 import 不动（index.html 前端与路由实现会用到多数符号）"
    end = text.find(marker, second)
    if end == -1:
        raise SystemExit("Could not find end marker for duplicate payload parser")
    text = text[:second] + text[end:]

route = "@app.post('/api/start-prescription-multifiles')"
first = text.find(route)
second = text.find(route, first + 1)
if second != -1:
    marker = "\n\n@app.post('/api/start-prescription-by-path')"
    end = text.find(marker, second)
    if end == -1:
        raise SystemExit("Could not find end marker for duplicate route")
    text = text[:second] + text[end:]

p.write_text(text, encoding="utf-8")
print("OK")
