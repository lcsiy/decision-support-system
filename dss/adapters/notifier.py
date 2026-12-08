"""通知适配器：测试用收集器、文件投递、飞书 webhook。

默认不主动发外部消息；只有显式构造 FeishuWebhookNotifier 并 send 时才触网。
"""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Callable, List, Optional


class CollectingNotifier:
    def __init__(self):
        self.messages: List[str] = []

    def send(self, text: str) -> bool:
        self.messages.append(text)
        return True


class FileNotifier:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, text: str) -> bool:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n")
        return True


class FeishuWebhookNotifier:
    def __init__(
        self,
        webhook_url: Optional[str] = None,
        sender: Optional[Callable[[str, dict], bool]] = None,
        timeout: float = 10.0,
    ):
        self.webhook_url = webhook_url or os.getenv("FEISHU_WEBHOOK_URL", "")
        self.sender = sender
        self.timeout = timeout

    def send(self, text: str) -> bool:
        payload = {"msg_type": "text", "content": {"text": text}}
        if self.sender is not None:
            return bool(self.sender(self.webhook_url, payload))
        if not self.webhook_url:
            raise ValueError("FEISHU_WEBHOOK_URL 未配置")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            self.webhook_url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return 200 <= int(response.status) < 300
