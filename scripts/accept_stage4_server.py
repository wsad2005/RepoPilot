"""演示与验收用的服务：本地假模型服务（固定端口 8791）+ RepoPilot（端口 8767）。

每次启动都会生成一个全新的演示仓库和全新的数据目录（都在系统临时目录下），启动时打印仓库路径；
在页面“导入仓库”中填写该路径即可。也可以用 ``scripts\\make_demo_repo.py`` 另行生成演示仓库。

假模型按剧本回复：
- 问答（对话里没有工具结果且首条用户消息不是任务标记）：返回一段引用 [C1] 的回答；
- 任务分析（任务以“[task]”开头）：search_code → read_file → 最终回答；
- 其他任务：直接返回最终回答。

运行：``.venv\\Scripts\\python.exe scripts\\accept_stage4_server.py``
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn

from repopilot.config import Settings
from repopilot.evaluation.sample_repo import write_sample_repo
from repopilot.main import create_app

FAKE_PORT = 8791
APP_PORT = 8767


def tool_response(name: str, arguments: dict) -> dict:
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{name}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    }


def final_response(content: str) -> dict:
    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 150, "completion_tokens": 40},
    }


def respond(body: dict) -> dict:
    messages = body["messages"]
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    first_user = next(m["content"] for m in messages if m["role"] == "user")
    if body.get("tools"):
        if first_user.startswith("[task]"):
            if not tool_messages:
                return tool_response("search_code", {"query": "login"})
            if len(tool_messages) == 1:
                first = json.loads(tool_messages[0]["content"])["results"][0]
                return tool_response(
                    "read_file",
                    {
                        "path": first["path"],
                        "start_line": first["start_line"],
                        "end_line": first["end_line"],
                    },
                )
            return final_response(
                "结论：登录逻辑在 shop/auth.py 的 login 函数中。\n"
                "依据：[shop/auth.py:16-23]。\n建议：无。"
            )
        return final_response("完成。")
    # 问答：固定引用检索结果中的第一段
    answer = "登录逻辑在 [C1] 中实现，使用 HMAC 比较密码哈希。"
    return final_response(answer)


def start_fake_model() -> None:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            payload = json.dumps(respond(body), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", FAKE_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def main() -> None:
    start_fake_model()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = Path(tempfile.gettempdir())
    repo = write_sample_repo(base / f"rp_demo_repo_{stamp}", with_tests=True)
    data_dir = base / f"rp_demo_data_{stamp}"
    settings = Settings(
        repopilot_data_dir=data_dir,
        _env_file=None,
        llm_api_key="sk-acceptance",
        llm_base_url=f"http://127.0.0.1:{FAKE_PORT}/v1",
        llm_model="fake-model",
        llm_max_retries=0,
    )
    print(f"演示仓库：{repo}")
    print(f"数据目录：{data_dir}")
    print(f"页面地址：http://127.0.0.1:{APP_PORT}/")
    uvicorn.run(create_app(settings), host="127.0.0.1", port=APP_PORT, log_level="warning")


if __name__ == "__main__":
    sys.exit(main())
