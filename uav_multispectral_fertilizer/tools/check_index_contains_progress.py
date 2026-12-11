import requests

html = requests.get('http://127.0.0.1:18255/', timeout=5).text
print('len', len(html))
print('has_progressArea', 'id="progressArea"' in html)
print('has_startPrescriptionTask', 'startPrescriptionTask' in html)
print('has_progressBarWrapper', 'progressBarWrapper' in html)

