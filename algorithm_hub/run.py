import uvicorn

HOST = "127.0.0.1"
PORT = 33456

if __name__ == "__main__":
    print(f"Algorithm Hub 正在启动")
    print(f"首页：http://{HOST}:{PORT}/")
    print(f"健康检查：http://{HOST}:{PORT}/api/health")
    print(f"服务状态：http://{HOST}:{PORT}/api/services")
    uvicorn.run("main:app", host=HOST, port=PORT, reload=False)
