import requests
import time
import os

# 🚨 强行把掩膜阈值设为负数，彻底关闭过滤，让全图显示！
os.environ['CROP_OSAVI_THRESH'] = '-999'

BASE_URL = "http://127.0.0.1:18255"

# 获取当前工作目录 (也就是 tests 文件夹)
current_dir = os.path.abspath(os.path.dirname(__file__))

# 🚨 关键修改：往上退一层，回到项目的根目录 (smart-rice-src-v1)
project_root = os.path.abspath(os.path.join(current_dir, ".."))

# 拼接绝对路径：直接指向根目录下的 resources
TEST_FILE_PATH = os.path.join(project_root, "resources", "input", "real_multi_band.tif")
OUTPUT_FOLDER = os.path.join(project_root, "resources", "outputs")

def run_test():
    print(f"🚀 发起多光谱路径计算请求: {TEST_FILE_PATH}")

    # 2. 提交任务 (多光谱的接口叫 /api/start-prescription-path)
    payload = {
        "input_file_path": TEST_FILE_PATH,
        "output_folder": OUTPUT_FOLDER
    }

    try:
        res = requests.post(f"{BASE_URL}/api/start-prescription-path", json=payload)
    except requests.exceptions.ConnectionError:
        print(f"❌ 连接失败：请确认多光谱的 FastAPI 服务已经在 {BASE_URL} 跑起来了！")
        return

    if res.status_code != 200:
        print(f"❌ 请求失败 (HTTP {res.status_code}):\n{res.text}")
        return

    # 多光谱的成功返回被包在 "data" 里
    task_id = res.json().get("data", {}).get("task_id")
    if not task_id:
        print("❌ 未能获取到 task_id，接口返回:", res.text)
        return

    print(f"✅ 任务提交成功，获得 Task ID: {task_id}")

    # 3. 轮询查询进度 (接口叫 /api/progress/{task_id})
    while True:
        prog_res = requests.get(f"{BASE_URL}/api/progress/{task_id}").json()
        data = prog_res.get("data", {})

        status = data.get("status")
        progress = data.get("pct", 0)  # 多光谱的进度字段名是 pct
        msg = data.get("msg", "")

        print(f"⏳ 进度: {progress}% - {msg}")

        # 多光谱完成时的状态标识是 'finished'
        if status == "finished":
            print("\n🎉 多光谱计算完成！")
            result = data.get("result", {})
            print(f"📁 结果目录: {result.get('output_dir_abs')}")
            print(f"🗺️ 施肥处方图: {result.get('rice_fertilizer_prescription_tif_abs')}")
            print(f"🗺️ 需氮量图:   {result.get('rice_n_requirement_tif_abs')}")
            # 多光谱会预生成 PDF 报告
            print(f"📄 分析报告:   {result.get('stats', {}).get('analysis_report_pdf_abs', '未生成')}")
            break
        elif status == "error":
            print(f"\n❌ 计算报错: {data.get('error')}")
            break

        time.sleep(2)  # 每 2 秒查一次


if __name__ == "__main__":
    run_test()