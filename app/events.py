import asyncio
import json
import threading
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple


class ContinuityEventBus:
    """Thread-safe in-process pub/sub bus bridging sync service calls and async SSE clients."""

    def __init__(self, history_size: int = 100) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._history: Deque[Dict[str, Any]] = deque(maxlen=history_size)
        self._subscribers: List[Tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []

    def publish(self, event_type: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            self._seq += 1
            evt = {
                "id": self._seq,
                "type": event_type,
                "payload": payload or {},
                "ts": datetime.now(timezone.utc).isoformat(),
            }
            self._history.append(evt)
            subs = list(self._subscribers)

        for loop, queue in subs:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(self._safe_put, queue, evt)
            except RuntimeError:
                pass
        return evt

    @staticmethod
    def _safe_put(queue: asyncio.Queue, evt: Dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(evt)
        except asyncio.QueueFull:
            pass

    def subscribe(self, since_id: int = 0) -> Tuple[asyncio.Queue, List[Dict[str, Any]]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        with self._lock:
            self._subscribers.append((loop, queue))
            replay = [e for e in self._history if e["id"] > since_id] if since_id > 0 else []
        return queue, replay

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        with self._lock:
            self._subscribers = [(lp, q) for lp, q in self._subscribers if q is not queue]

    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    @staticmethod
    def format_sse(evt: Dict[str, Any]) -> str:
        data = json.dumps(evt, default=str)
        return f"id: {evt['id']}\nevent: {evt['type']}\ndata: {data}\n\n"


event_bus = ContinuityEventBus()
