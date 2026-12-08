"""PyCharm 一键启动入口。

用法：在 PyCharm 里右键本文件 -> Run 'run'（零配置，不需要建 Run Configuration）。
等价于在项目根执行：
    .venv/Scripts/python.exe -m uvicorn app.api:app --host 127.0.0.1 --port 8123

相比直接敲命令，这里额外做了三件事，保证「所有产物都留在 D:\\rag 内」：
1. TMP / TEMP / TMPDIR / PIP_CACHE_DIR 全部指向项目内，不写 C 盘系统临时目录；
2. 固定 8123 起服务（8000 常被本机其他应用占用），端口冲突时自动顺延；
3. 服务就绪后自动打开浏览器，并在控制台打印解释器 / 工作目录 / 访问地址便于核对。

可用环境变量覆盖：
    BI_HOST=127.0.0.1  BI_PORT=8123  BI_NO_BROWSER=1  BI_RELOAD=1
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HOST = os.getenv("BI_HOST", "127.0.0.1")


def _lock_runtime_paths() -> None:
    """把运行时产物锁在项目目录内，不碰系统 temp 与 pip 全局缓存。"""
    tmp = ROOT / ".tmp"
    cache = ROOT / ".cache" / "pip"
    tmp.mkdir(exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    for name in ("TMP", "TEMP", "TMPDIR"):
        os.environ[name] = str(tmp)
    os.environ["PIP_CACHE_DIR"] = str(cache)
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


def _free_port(start: int, host: str, tries: int = 10) -> int:
    """从 start 起找第一个空闲端口，连不上即视为空闲。"""
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            if sock.connect_ex((host, port)) != 0:
                return port
    raise RuntimeError(
        f"{start}~{start + tries - 1} 端口全被占用，请设置环境变量 BI_PORT 另选一个"
    )


def main() -> None:
    _lock_runtime_paths()
    # config.py、web/、data/ 全部是相对项目根的路径，cwd 必须是项目根
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    import uvicorn

    port = _free_port(int(os.getenv("BI_PORT", "8123")), HOST)
    url = f"http://{HOST}:{port}/"
    print("=" * 64)
    print("  Retail Insight BI  ·  ChatBI 控制台")
    print("=" * 64)
    print(f"  访问地址   : {url}")
    print(f"  API 文档   : {url}docs")
    print(f"  解释器     : {sys.executable}")
    print(f"  工作目录   : {os.getcwd()}")
    print(f"  临时目录   : {os.environ['TMP']}")
    print("  停止服务   : 点 PyCharm Run 窗口的红色方块，或 Ctrl+C")
    print("=" * 64)

    if os.getenv("BI_NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()

    uvicorn.run(
        "app.api:app",
        host=HOST,
        port=port,
        reload=os.getenv("BI_RELOAD") == "1",
        log_level="info",
    )


if __name__ == "__main__":
    main()
