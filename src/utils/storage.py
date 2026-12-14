"""
Persistent JSON state store for Zai Service.

- Supports two service categories:
  1. World Services (category="world", uses_stock=True): live stock + soft reservations.
  2. Extra Services (category="extra", uses_stock=False): always open when enabled, no stock limits.
- Tracks permanent daily + all-time order report statistics across ALL services
  (both World Services and Extra Services), even after old closed order logs are pruned.
- Automatically syncs to a Private GitHub Gist when GITHUB_TOKEN + GIST_ID are configured,
  falling back to local data/state.json for local development.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import time
from typing import Any
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger("zai_service.storage")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
LOCAL_STATE_FILE = PROJECT_ROOT / "data" / "state.json"
GIST_FILENAME = "state.json"
MAX_CLOSED_ORDER_HISTORY = 500
TIMEZONE_NAME = os.getenv("TIMEZONE", "Asia/Manila")
STORAGE_TZ = ZoneInfo(TIMEZONE_NAME)

CATEGORY_WORLD = "world"
CATEGORY_EXTRA = "extra"
CATEGORY_QUEST = "quest"

DEFAULT_SERVICES: list[dict[str, Any]] = [
    # ------------------------------------------------------------------
    # 🌍 World Services (WITH STOCKS)
    # ------------------------------------------------------------------
    {
        "slug": "clear-world",
        "name": "Clear World",
        "emoji": "🧹",
        "category": CATEGORY_WORLD,
        "uses_stock": True,
        "description": "Cleared Growtopia world ready for building or farming.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "clear-undersea-water",
        "name": "Clear Undersea Water",
        "emoji": "🌊",
        "category": CATEGORY_WORLD,
        "uses_stock": True,
        "description": "Cleared undersea world with full water.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "clear-undersea-auto",
        "name": "Clear Undersea Auto",
        "emoji": "🌀",
        "category": CATEGORY_WORLD,
        "uses_stock": True,
        "description": "Cleared undersea world with auto portal links.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    # ------------------------------------------------------------------
    # ✨ Extra Services (NO STOCKS — INCLUDED IN REPORTS)
    # ------------------------------------------------------------------
    {
        "slug": "harvest-service",
        "name": "Harvest Service",
        "emoji": "🌾",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Fast and reliable Growtopia world harvesting service.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "gaut-harvest-service",
        "name": "GAUT Harvest Service",
        "emoji": "🤖",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Automated GAUT world harvesting service.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "gaut-service",
        "name": "GAUT Service",
        "emoji": "⚙️",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "GAUT setup and farming assistance service.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "plant-service",
        "name": "Plant Service",
        "emoji": "🌱",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Quick and clean seed planting service for your farm worlds.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "splice-service",
        "name": "Splice Service",
        "emoji": "🧬",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Fast and accurate seed splicing service for your farm worlds.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "clear-world-service",
        "name": "Clear World Service",
        "emoji": "🪓",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "World clearing service for your existing Growtopia world.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "clear-undersea-service",
        "name": "Clear Undersea Service",
        "emoji": "🐚",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Undersea world clearing service for your existing undersea world.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "clear-other-blast",
        "name": "Clear Other Blast",
        "emoji": "💥",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "World clearing service for other blast worlds.",
        "unit_label": "world(s)",
        "price_note": "",
    },
    {
        "slug": "place-and-break",
        "name": "Place and Break",
        "emoji": "⛏️",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Fast place-and-break (PNB) service.",
        "unit_label": "service(s)",
        "price_note": "",
    },
    {
        "slug": "place-collect-transfer-service",
        "name": "Place, Collect & Transfer Service",
        "emoji": "📦",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Complete place, collect, and transfer service.",
        "unit_label": "service(s)",
        "price_note": "",
    },
    {
        "slug": "level-service",
        "name": "Level Service",
        "emoji": "⬆️",
        "category": CATEGORY_EXTRA,
        "uses_stock": False,
        "description": "Fast and reliable Growtopia account leveling service.",
        "unit_label": "level(s)",
        "price_note": "",
    },
    # ------------------------------------------------------------------
    # 🎯 Quest Services (NO STOCKS — INCLUDED IN REPORTS)
    # ------------------------------------------------------------------
    {
        "slug": "fossil",
        "name": "Fossil Quest",
        "emoji": "🦴",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Fossil quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "shatter",
        "name": "Shatter Quest",
        "emoji": "💎",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Shatter quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "crime",
        "name": "Crime Quest",
        "emoji": "🚨",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Crime quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "kill",
        "name": "Kill Quest",
        "emoji": "⚔️",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Kill quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "provider",
        "name": "Provider Quest",
        "emoji": "🐔",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Provider quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "cooking",
        "name": "Cooking Quest",
        "emoji": "🍳",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Cooking quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "pet-battle",
        "name": "Pet Battle Quest",
        "emoji": "🐾",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Pet battle quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "lobster",
        "name": "Lobster Quest",
        "emoji": "🦞",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Lobster quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "synthetic",
        "name": "Synthetic Quest",
        "emoji": "🧪",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Synthetic quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "harvest",
        "name": "Harvest Quest",
        "emoji": "🌾",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Harvest quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "plant",
        "name": "Plant Quest",
        "emoji": "🌱",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Plant quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
    {
        "slug": "splice",
        "name": "Splice Quest",
        "emoji": "🧬",
        "category": CATEGORY_QUEST,
        "uses_stock": False,
        "description": "Splice quest assistance service.",
        "unit_label": "quest(s)",
        "price_note": "",
    },
]

RETIRED_SERVICE_SLUGS: set[str] = {"auto-water-world"}


def _default_state() -> dict[str, Any]:
    return {
        "guild_id": None,
        "world_services_category_id": None,
        "extra_services_category_id": None,
        "quest_services_category_id": None,
        "admin_category_id": None,
        "admin_orders_channel_id": None,
        "report_channel_id": None,
        "report_message_id": None,
        "report_period": "all",
        "report_show_all": False,
        "order_logs_channel_id": None,
        "stock_channel_id": None,
        "stock_message_id": None,
        "trusted_category_id": None,
        "reviews_channel_id": None,
        "reviews_board_message_id": None,
        "vouches_channel_id": None,
        "receipt_channel_id": None,
        "owner_role_id": None,
        "full_admin_role_id": None,
        "admin_role_id": None,
        "verified_buyer_role_id": None,
        "member_role_id": None,
        "command_sync_hash": "",
        "next_order_num": 1,
        "services": {},
        "orders": {},
        "cooldowns": {},
        "stats": {
            "all_time": {},
            "daily": {},
        },
        "review_stats": {
            "total": 0,
            "sum": 0,
            "counts": {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0},
        },
        "reviews": [],
    }


def service_uses_stock(service: dict[str, Any]) -> bool:
    """Return True if this service tracks stock counts (World Services)."""
    return bool(service.get("uses_stock", True))


def get_available_stock(service: dict[str, Any]) -> int:
    """Return available stock after subtracting soft-reserved active order quantities."""
    if not service_uses_stock(service):
        return 0
    total = max(0, int(service.get("stock", 0)))
    reserved = max(0, int(service.get("reserved", 0)))
    return max(0, total - reserved)


def _blank_stat_bucket() -> dict[str, int]:
    return {
        "done_orders": 0,
        "done_quantity": 0,
        "cancelled_orders": 0,
        "cancelled_quantity": 0,
    }


class StateStore:
    """Async-locked JSON state manager backed by Private GitHub Gist or local file."""

    def __init__(
        self,
        local_path: Path = LOCAL_STATE_FILE,
        github_token: str | None = None,
        gist_id: str | None = None,
    ) -> None:
        self.local_path = local_path
        self.github_token = (github_token or "").strip()
        self.gist_id = (gist_id or "").strip()
        self.use_gist = bool(self.github_token and self.gist_id)
        self.lock = asyncio.Lock()
        self._state: dict[str, Any] = _default_state()
        self._http: httpx.AsyncClient | None = None

    def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            headers = {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "zai-service-discord-bot/1.0",
            }
            if self.github_token:
                headers["Authorization"] = f"Bearer {self.github_token}"
            self._http = httpx.AsyncClient(headers=headers, timeout=15.0)
        return self._http

    async def close(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()

    @property
    def state(self) -> dict[str, Any]:
        return self._state

    def _normalize_state(self, raw: dict[str, Any]) -> dict[str, Any]:
        merged = _default_state()
        if isinstance(raw, dict):
            merged.update(raw)

        # Migrate legacy single services_category_id -> world_services_category_id
        if not merged.get("world_services_category_id") and raw.get("services_category_id"):
            merged["world_services_category_id"] = raw["services_category_id"]

        if not isinstance(merged.get("services"), dict):
            merged["services"] = {}
        if not isinstance(merged.get("orders"), dict):
            merged["orders"] = {}
        if not isinstance(merged.get("cooldowns"), dict):
            merged["cooldowns"] = {}
        if not isinstance(merged.get("stats"), dict):
            merged["stats"] = {"all_time": {}, "daily": {}}
        if not isinstance(merged["stats"].get("all_time"), dict):
            merged["stats"]["all_time"] = {}
        if not isinstance(merged["stats"].get("daily"), dict):
            merged["stats"]["daily"] = {}
        if not isinstance(merged.get("review_stats"), dict):
            merged["review_stats"] = {"total": 0, "sum": 0, "counts": {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}}
        if not isinstance(merged["review_stats"].get("counts"), dict):
            merged["review_stats"]["counts"] = {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}
        if not isinstance(merged.get("reviews"), list):
            merged["reviews"] = []
        if not isinstance(merged.get("next_order_num"), int) or merged["next_order_num"] < 1:
            merged["next_order_num"] = 1

        # Ensure every service dict has category + uses_stock defaults
        for svc in merged["services"].values():
            if "uses_stock" not in svc:
                svc["uses_stock"] = svc.get("category", CATEGORY_WORLD) == CATEGORY_WORLD
            if "category" not in svc:
                svc["category"] = CATEGORY_WORLD if svc["uses_stock"] else CATEGORY_EXTRA

        return merged

    def reconcile_reservations(self) -> None:
        """Recompute each stocked service's soft-reserved stock strictly from active orders."""
        reserved_by_slug: dict[str, int] = {}
        for order in self._state["orders"].values():
            if order.get("status") in {"pending", "in_progress"}:
                slug = str(order.get("service_slug", ""))
                qty = max(0, int(order.get("quantity", 0)))
                reserved_by_slug[slug] = reserved_by_slug.get(slug, 0) + qty

        for slug, svc in self._state["services"].items():
            if service_uses_stock(svc):
                svc["stock"] = max(0, int(svc.get("stock", 0)))
                svc["reserved"] = reserved_by_slug.get(slug, 0)
            else:
                svc["stock"] = 0
                svc["reserved"] = 0

    def record_order_outcome_locked(
        self,
        *,
        service_slug: str,
        outcome: str,
        quantity: int,
        closed_at: float | None = None,
    ) -> None:
        """
        Permanently increment all-time and daily report counters for a Done or Cancelled order.
        Works for BOTH World Services (with stock) and Extra Services (no stock).
        """
        if outcome not in {"done", "cancelled"}:
            return

        qty = max(0, int(quantity))
        ts = closed_at or time.time()
        day_key = datetime.fromtimestamp(ts, tz=STORAGE_TZ).strftime("%Y-%m-%d")

        stats = self._state.setdefault("stats", {"all_time": {}, "daily": {}})
        all_time: dict[str, dict[str, int]] = stats.setdefault("all_time", {})
        daily: dict[str, dict[str, dict[str, int]]] = stats.setdefault("daily", {})

        all_bucket = all_time.setdefault(service_slug, _blank_stat_bucket())
        day_map = daily.setdefault(day_key, {})
        day_bucket = day_map.setdefault(service_slug, _blank_stat_bucket())

        order_field = f"{outcome}_orders"
        qty_field = f"{outcome}_quantity"

        all_bucket[order_field] = int(all_bucket.get(order_field, 0)) + 1
        all_bucket[qty_field] = int(all_bucket.get(qty_field, 0)) + qty

        day_bucket[order_field] = int(day_bucket.get(order_field, 0)) + 1
        day_bucket[qty_field] = int(day_bucket.get(qty_field, 0)) + qty

    def _prune_state(self) -> None:
        """Keep state.json compact by pruning expired cooldowns, old closed orders, and >180d daily buckets."""
        now = time.time()
        cooldowns = self._state.get("cooldowns", {})
        expired_keys = [k for k, exp in cooldowns.items() if float(exp) <= now]
        for k in expired_keys:
            cooldowns.pop(k, None)

        orders: dict[str, dict[str, Any]] = self._state.get("orders", {})
        closed_orders = [
            (oid, float(o.get("closed_at") or o.get("created_at") or 0.0))
            for oid, o in orders.items()
            if o.get("status") in {"done", "cancelled"}
        ]
        if len(closed_orders) > MAX_CLOSED_ORDER_HISTORY:
            closed_orders.sort(key=lambda item: item[1], reverse=True)
            for oid, _ in closed_orders[MAX_CLOSED_ORDER_HISTORY:]:
                orders.pop(oid, None)

        daily = self._state.get("stats", {}).get("daily", {})
        if isinstance(daily, dict) and len(daily) > 180:
            for old_day in sorted(daily.keys())[:-180]:
                daily.pop(old_day, None)

        reviews = self._state.get("reviews", [])
        if isinstance(reviews, list) and len(reviews) > 300:
            self._state["reviews"] = reviews[-300:]

    def _write_local_atomic(self, payload_text: str) -> None:
        self.local_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.local_path.with_suffix(".json.tmp")
        tmp_path.write_text(payload_text, encoding="utf-8")
        os.replace(tmp_path, self.local_path)

    async def _load_from_gist(self) -> dict[str, Any] | None:
        client = self._get_http()
        url = f"https://api.github.com/gists/{self.gist_id}"
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
        files = data.get("files") or {}
        file_obj = files.get(GIST_FILENAME)
        if not file_obj:
            logger.info("Gist %s has no %s yet; initializing fresh state.", self.gist_id, GIST_FILENAME)
            return None

        if file_obj.get("truncated") and file_obj.get("raw_url"):
            raw_resp = await client.get(file_obj["raw_url"])
            raw_resp.raise_for_status()
            content = raw_resp.text
        else:
            content = file_obj.get("content") or ""

        content = content.strip()
        if not content or content == "{}":
            return None
        return json.loads(content)

    async def _save_to_gist(self, payload_text: str) -> None:
        client = self._get_http()
        url = f"https://api.github.com/gists/{self.gist_id}"
        body = {"files": {GIST_FILENAME: {"content": payload_text}}}

        last_exc: Exception | None = None
        for attempt, delay in enumerate((0.5, 1.5, 3.0), start=1):
            try:
                resp = await client.patch(url, json=body)
                resp.raise_for_status()
                return
            except Exception as exc:
                last_exc = exc
                logger.warning(
                    "GitHub Gist save attempt %d/3 failed (%s); retrying in %.1fs...",
                    attempt,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)

        logger.error("Failed to sync state.json to GitHub Gist after 3 attempts: %s", last_exc)

    async def load(self) -> dict[str, Any]:
        """Load state on bot startup (Gist in production, local JSON in dev)."""
        async with self.lock:
            loaded: dict[str, Any] | None = None
            if self.use_gist:
                try:
                    loaded = await self._load_from_gist()
                    logger.info("Loaded state from Private GitHub Gist (%s).", self.gist_id)
                except Exception as exc:
                    logger.error(
                        "Failed to load state from GitHub Gist (%s): %s. Falling back to local file.",
                        self.gist_id,
                        exc,
                    )

            if loaded is None and self.local_path.exists():
                try:
                    loaded = json.loads(self.local_path.read_text(encoding="utf-8"))
                    logger.info("Loaded state from local file: %s", self.local_path)
                except Exception as exc:
                    logger.warning("Could not parse local state file %s: %s", self.local_path, exc)

            self._state = self._normalize_state(loaded or {})
            self.reconcile_reservations()
            return self._state

    async def save_locked(self) -> None:
        """Persist current state. Caller MUST hold `self.lock`."""
        self.reconcile_reservations()
        self._prune_state()
        payload_text = json.dumps(self._state, indent=2, ensure_ascii=False)
        self._write_local_atomic(payload_text)
        if self.use_gist:
            await self._save_to_gist(payload_text)

    async def save(self) -> None:
        """Acquire lock and persist state."""
        async with self.lock:
            await self.save_locked()

    # ------------------------------------------------------------------
    # Cooldown Helpers
    # ------------------------------------------------------------------
    @staticmethod
    def cooldown_key(user_id: int, service_slug: str) -> str:
        return f"{user_id}:{service_slug}"

    def get_cooldown_expiry(self, user_id: int, service_slug: str) -> float:
        key = self.cooldown_key(user_id, service_slug)
        return float(self._state["cooldowns"].get(key, 0.0))

    def set_cooldown(self, user_id: int, service_slug: str, seconds: int) -> float:
        expires_at = time.time() + max(0, int(seconds))
        key = self.cooldown_key(user_id, service_slug)
        self._state["cooldowns"][key] = expires_at
        return expires_at

    def clear_cooldown(self, user_id: int, service_slug: str | None = None) -> int:
        cooldowns = self._state["cooldowns"]
        if service_slug:
            key = self.cooldown_key(user_id, service_slug)
            return 1 if cooldowns.pop(key, None) is not None else 0

        prefix = f"{user_id}:"
        keys = [k for k in cooldowns if k.startswith(prefix)]
        for k in keys:
            cooldowns.pop(k, None)
        return len(keys)

    # ------------------------------------------------------------------
    # Order & Stock Helpers (Caller MUST hold self.lock)
    # ------------------------------------------------------------------
    def get_service(self, slug: str) -> dict[str, Any] | None:
        return self._state["services"].get(slug)

    def get_order(self, order_id: int | str) -> dict[str, Any] | None:
        return self._state["orders"].get(str(order_id))

    def snapshot_service(self, slug: str) -> dict[str, Any] | None:
        svc = self._state["services"].get(slug)
        return copy.deepcopy(svc) if svc else None

    def allocate_order_locked(
        self,
        *,
        service_slug: str,
        user_id: int,
        user_tag: str,
        growid: str,
        quantity: int,
        cooldown_seconds: int,
    ) -> dict[str, Any]:
        svc = self._state["services"].get(service_slug)
        if not svc:
            raise KeyError(f"Service '{service_slug}' not found.")

        uses_stock = service_uses_stock(svc)
        if uses_stock:
            available = get_available_stock(svc)
            if quantity > available:
                raise ValueError(f"Only {available} stock available for {svc['name']}.")

        order_num = int(self._state.get("next_order_num", 1))
        self._state["next_order_num"] = order_num + 1
        order_code = f"ZAI-{order_num:04d}"

        order: dict[str, Any] = {
            "id": order_num,
            "order_code": order_code,
            "service_slug": service_slug,
            "service_name": svc["name"],
            "service_emoji": svc.get("emoji", "⚡"),
            "service_category": svc.get("category", CATEGORY_WORLD if uses_stock else CATEGORY_EXTRA),
            "uses_stock": uses_stock,
            "unit_label": svc.get("unit_label", "world(s)"),
            "user_id": user_id,
            "user_tag": user_tag,
            "growid": growid,
            "quantity": quantity,
            "status": "pending",
            "meeting_world": None,
            "admin_note": None,
            "cancel_reason": None,
            "claimed_by_id": None,
            "claimed_by_name": None,
            "closed_by_id": None,
            "closed_by_name": None,
            "admin_channel_id": self._state.get("admin_orders_channel_id"),
            "admin_message_id": None,
            "created_at": time.time(),
            "confirmed_at": None,
            "closed_at": None,
        }

        self._state["orders"][str(order_num)] = order
        if uses_stock:
            svc["reserved"] = int(svc.get("reserved", 0)) + quantity
        self.set_cooldown(user_id, service_slug, cooldown_seconds)
        return order
