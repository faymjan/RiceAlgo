import io


def test_start_prescription_missing_image_returns_400(client):
    # 不带 multipart 文件，应该返回 400（而不是 FastAPI 的 422 校验错误）
    resp = client.post("/api/start-prescription", data={"levels": "3"})
    assert resp.status_code == 400
    payload = resp.json()
    assert payload.get("code") == "PARAM_INVALID"
    assert "message" in payload
    assert "image" in payload["message"].lower()


def test_start_prescription_with_dummy_file_returns_task_id(client):
    # 用一个极小的假文件模拟上传；接口应立即返回 task_id（后台线程成功与否不影响此断言）
    files = {"image": ("dummy.tif", io.BytesIO(b"FAKE"), "image/tiff")}
    data = {
        "fertilizer_type": "urea",
        "levels": "3",
        "level_rates": "30,45,60",
        "level_ranges": "0,1",
        "classification_mode": "kmeans",
        "Ns": "100",
        "DAT": "30",
        "band_order": "AUTO",
        "generate_level_raster": "0",
        "skip_classification": "1",
    }
    resp = client.post("/api/start-prescription", files=files, data=data)
    assert resp.status_code == 200
    payload = resp.json()
    assert payload.get("code") == 200
    assert payload.get("msg")
    data_out = payload.get("data") or {}
    assert data_out.get("task_id")
