"""会话身份聚合：粘滞、用量、路由共用**同一个** id。

magpie 的判据：先看客户端自己带来的原生会话头，再退回「稳定前缀哈希」。
本模块把这条判据收在一处 —— 旧基础里它长在 `engine.Gateway.derive_session_id`，
于是任何新入口（Responses / Gemini / 管理面）都得复制一遍。

⛔ 前缀哈希必须是**稳定的**：同一会话的多轮请求要落到同一个 id，否则粘滞失效、
prompt 缓存全废。用第一条 user 消息 + system + tools 的组合，不做任何截断取样。
"""
from __future__ import annotations

import hashlib
import re

from .ir import text_of

# 客户端带来的原生会话头。顺序即优先级：越靠前越「权威」。
# - x-session-id          本网关客户端约定
# - x-conversation-id     WorkBuddy / CodeBuddy Code 的原生会话头（magpie 同样认）
# - x-opencode-session    OpenCode 的原生会话头
SESSION_HEADERS: tuple[str, ...] = (
    "x-session-id",
    "x-conversation-id",
    "x-opencode-session",
)


_CACHE_ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_CPA_USER_SUFFIX = re.compile(r"_session_([a-f0-9-]+)$")


def _cpa_parses_user_id(body: dict | None) -> bool:
    """镜像 CPA v8.1.27 extractClaudeCodeSessionIDFromPayload：能解析就不覆盖。"""
    import json

    meta = (body or {}).get("metadata")
    user = meta.get("user_id") if isinstance(meta, dict) else None
    if not isinstance(user, str) or not user.strip():
        return False
    if _CPA_USER_SUFFIX.search(user.strip()):
        return True
    if not user.lstrip().startswith("{"):
        return False
    try:
        parsed = json.loads(user)
    except ValueError:
        return False
    return isinstance(parsed, dict) and bool(str(parsed.get("session_id") or "").strip())


def claude_cache_headers(headers: dict[str, str], body: dict | None = None,
                         session_id: str | None = None) -> tuple[tuple[str, str], ...]:
    """从已小写的入站头提取缓存身份。

    CPA 只从专用头或 Claude Code 格式的 metadata.user_id 生成 prompt_cache_key；
    其他客户端（如 Pi 的 `pi-<uuid>`）两者都没有时，上游每轮全价重算输入。
    此时用网关已派生的同一会话 id 补专用头；CPA 能自行解析时保持原样。
    """
    found = tuple(
        (name, value)
        for name in ("x-claude-code-session-id", "x-claude-code-agent-id")
        if (value := headers.get(name)) and _CACHE_ID.fullmatch(value)
    )
    if session_id and not any(name == "x-claude-code-session-id" for name, _ in found) \
            and not _cpa_parses_user_id(body):
        # 路由头可能包含客户端私有标识。即使能作为合法头值，也不能原样外发。
        value = "sess-" + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:32]
        found = (("x-claude-code-session-id", value), *found)
    return found


def _digest(prefix: object) -> str:
    import json

    raw = json.dumps(prefix, sort_keys=True, ensure_ascii=False)
    return "sess-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def derive(
    body: dict,
    protocol: str,
    headers: dict[str, str] | None = None,
) -> str:
    """会话 id：显式头 > Anthropic metadata.user_id > 稳定前缀哈希。"""
    headers = {k.lower(): v for k, v in (headers or {}).items()}
    for name in SESSION_HEADERS:
        value = headers.get(name)
        if value:
            return value

    if protocol == "responses":
        items = body.get("input")
        if isinstance(items, str):
            first_user = items
        else:
            first_user = next((item for item in (items or [])
                               if isinstance(item, dict) and item.get("role") == "user"), None)
        return _digest([body.get("instructions"), body.get("tools"), first_user])

    if protocol == "anthropic":
        meta = body.get("metadata") or {}
        user = meta.get("user_id")
        if user:
            return f"uid-{hashlib.sha1(str(user).encode()).hexdigest()[:12]}"
        msgs = body.get("messages") or []
        first_user = ""
        for m in msgs:
            if isinstance(m, dict) and m.get("role") == "user":
                first_user = text_of(m.get("content"))
                break
        return _digest([body.get("system"), body.get("tools"), first_user])

    msgs = body.get("messages") or []
    first_user = ""
    for m in msgs:
        if isinstance(m, dict) and m.get("role") == "user":
            first_user = text_of(m.get("content"))
            break
    first = msgs[0].get("content") if msgs and isinstance(msgs[0], dict) else None
    return _digest([first, body.get("tools"), first_user])
