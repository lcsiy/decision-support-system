"""按 API 的令牌桶限流（可注入 clock/sleeper 便于测试）。"""

from __future__ import annotations

import threading
import time
from typing import Callable


class TokenBucket:
    def __init__(
        self,
        calls_per_minute: int = 120,
        min_interval: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if calls_per_minute <= 0:
            raise ValueError("calls_per_minute 必须 >0")
        self.capacity = float(calls_per_minute)
        self.refill_rate = self.capacity / 60.0
        self.min_interval = max(0.0, float(min_interval))
        self._tokens = self.capacity
        self._last = clock()
        self._last_call = None
        self._clock = clock
        self._sleep = sleeper
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = self._clock()
        elapsed = max(0.0, now - self._last)
        self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_rate)
        self._last = now

    def acquire(self, tokens: float = 1.0) -> float:
        """获取令牌；返回实际等待秒数。"""
        if tokens <= 0 or tokens > self.capacity:
            raise ValueError("tokens 必须在 (0, capacity]")
        waited = 0.0
        with self._lock:
            while True:
                self._refill()
                if self._tokens >= tokens:
                    break
                need = (tokens - self._tokens) / self.refill_rate
                self._sleep(need)
                waited += need
            self._tokens -= tokens
            if self.min_interval > 0 and self._last_call is not None:
                gap = self._clock() - self._last_call
                if gap < self.min_interval:
                    self._sleep(self.min_interval - gap)
                    waited += self.min_interval - gap
            self._last_call = self._clock()
        return waited
