import requests
import time

# 1. 你的服务地址和要测试的文件路径
BASE_URL = "http://127.0.0.1:18256"
# 确保这个文件存在于 resources/input 目录下！
TEST_FILE_PATH = "resources/input/20230802 RGB_transparent_mosaic_group1.tif"


def run_test():
    print(f"🚀 发起路径计算请求: {TEST_FILE_PATH}")

    # 2. 提交任务
    payload = {
        "path": TEST_FILE_PATH,
        "fertilizer_type": "compound",
        "nitrogen_percent": 30.0,
        "Ns": 90.0,
        "DAT": 50
    }
    res = requests.post(f"{BASE_URL}/api/start-prescription-by-path", json=payload)
    if res.status_code != 200:
        print("❌ 请求失败:", res.text)
        return

    task_id = res.json().get("task_id")
    print(f"✅ 任务提交成功，获得 Task ID: {task_id}")

    # ... 假设 task_id 已经获取到了 ...
    while True:
        res = requests.get(f"http://127.0.0.1:18256/api/progress/{task_id}").json()

        # 兼容带 data 包装和不带 data 包装的数据结构
        data = res.get('data') or res

        status = data.get('status')
        progress = data.get('progress', 0)
        msg = data.get('message', '')

        print(f"⏳ 进度: {progress}% - {msg}")

        if status == 'success':
            print("✅ 任务完成！")
            break
        elif status == 'error':
            print(f"❌ 后端任务崩溃了！报错信息: {data.get('error') or msg}")
            break

        time.sleep(1)


if __name__ == "__main__":
    run_test()