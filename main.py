"""报销凭据 A4 智能布局打印智能体 - CLI 入口。

提供命令行启动方式：
  python main.py serve   启动 API 服务
  python main.py test    运行全模块测试
"""
from __future__ import annotations

import sys


def serve(host: str = "0.0.0.0", port: int = 8000) -> None:
    """启动 FastAPI 服务。"""
    import uvicorn
    uvicorn.run("src.api.server:app", host=host, port=port, reload=False)


def test() -> int:
    """运行全模块测试。"""
    import subprocess
    return subprocess.call([sys.executable, "run_all_tests.py"])


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print("用法: python main.py <command>")
        print()
        print("命令:")
        print("  serve [host] [port]  启动 API 服务（默认 0.0.0.0:8000）")
        print("  test                 运行全模块综合测试")
        print()
        print("示例:")
        print("  python main.py serve")
        print("  python main.py serve 127.0.0.1 9000")
        print("  python main.py test")
        return 0

    cmd = args[0]
    if cmd == "serve":
        host = args[1] if len(args) > 1 else "0.0.0.0"
        port = int(args[2]) if len(args) > 2 else 8000
        serve(host, port)
        return 0
    if cmd == "test":
        return test()
    print(f"未知命令: {cmd}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
