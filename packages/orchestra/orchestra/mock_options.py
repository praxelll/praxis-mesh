"""两个 mock 入口共享的参数；其他子命令解析时不加载 FastAPI。"""
from argparse import ArgumentParser

FAIL_MODES = (
    "none",
    "500",
    "500_once",
    "401",
    "401_antigravity_token",
    "429_rpm",
    "429_quota",
    "400_resource_exhausted",
    "400_thinking_echo",
    "reject_inline_tool_definition",
    "thinking_only_small",
    "400_invalid_request",
)


def add_mock_options(ap: ArgumentParser) -> None:
    ap.add_argument("--port", type=int, default=9101)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--name", default="mock")
    ap.add_argument("--exhaust-after", type=int, default=None,
                    help="第 N 次请求之后返回 429 额度耗尽")
    ap.add_argument("--fail-mode", default="none", choices=FAIL_MODES)
    ap.add_argument("--delay", type=float, default=0.0)
    ap.add_argument("--token-limit", type=int, default=1_000_000)
