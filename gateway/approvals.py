# SPDX-License-Identifier: GPL-3.0-or-later
"""In-memory approval queue for the Studiohand gateway.

Approvals live only for the lifetime of the process; nothing is written to disk.
"""

from __future__ import annotations

import secrets
import threading
import time


class Approvals:
    def __init__(self, timeout: float = 110) -> None:
        self.timeout = timeout
        self._cond = threading.Condition()
        self._items: list[dict] = []
        self._remembered: set[tuple[str, str]] = set()

    def request(self, kind, tier, project, summary, detail="") -> str:
        with self._cond:
            if (kind, project) in self._remembered:
                return "allowed"
            item = {
                "id": secrets.token_hex(4),
                "kind": kind,
                "tier": tier,
                "project": project,
                "summary": summary,
                "detail": detail,
                "start": time.monotonic(),
                "_result": None,
            }
            self._items.append(item)
            deadline = item["start"] + self.timeout
            while item["_result"] is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            result = item["_result"]
            try:
                self._items.remove(item)
            except ValueError:
                pass
            self._cond.notify_all()
        if result is None:
            return "timeout"
        return result

    def pending(self) -> list[dict]:
        with self._cond:
            now = time.monotonic()
            return [
                {
                    "id": it["id"],
                    "kind": it["kind"],
                    "tier": it["tier"],
                    "project": it["project"],
                    "summary": it["summary"],
                    "detail": it["detail"],
                    "waiting_s": now - it["start"],
                }
                for it in self._items
                if it["_result"] is None
            ]

    def decide(self, id, allow, remember=False) -> bool:
        with self._cond:
            item = next((it for it in self._items if it["id"] == id), None)
            if item is None or item["_result"] is not None:
                return False
            result = "allowed" if allow else "denied"
            item["_result"] = result
            if allow and remember:
                pair = (item["kind"], item["project"])
                self._remembered.add(pair)
                for other in self._items:
                    if other is item or other["_result"] is not None:
                        continue
                    if (other["kind"], other["project"]) == pair:
                        other["_result"] = "allowed"
            self._cond.notify_all()
            return True

    def remembered(self) -> list[dict]:
        with self._cond:
            return [{"kind": k, "project": p} for k, p in sorted(self._remembered)]

    def forget(self, kind=None, project=None) -> None:
        with self._cond:
            self._remembered = {
                (k, p)
                for (k, p) in self._remembered
                if not (
                    (kind is None or k == kind)
                    and (project is None or p == project)
                )
            }

    def deny_all(self) -> None:
        with self._cond:
            for it in self._items:
                if it["_result"] is None:
                    it["_result"] = "denied"
            self._cond.notify_all()
