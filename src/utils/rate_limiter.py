"""
Discord 429 rate-limit protection utilities for Zai Service:
- PanelRefreshDebouncer: Coalesces rapid stock/panel edits per channel into 1 edit
  and uses PartialMessage.edit() (1 REST call instead of fetch + edit).
- ButtonSpamGuard: Short per-user anti-spam cooldown on interactive buttons.
- OrderLockManager: Per-order asyncio.Lock preventing concurrent double-clicks.
- safe_send_dm: Cache-first DM helper with graceful Forbidden / 429 handling.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Callable

import discord

from utils.helpers import build_service_panel_embed
from utils.storage import StateStore

if TYPE_CHECKING:
    from discord.ext import commands

logger = logging.getLogger("zai_service.rate_limiter")


class ButtonSpamGuard:
    """Short per-user cooldown on button clicks so spam-clicking never floods Discord."""

    def __init__(self, cooldown_seconds: float = 3.0) -> None:
        self.cooldown_seconds = cooldown_seconds
        self._last_click: dict[tuple[int, str], float] = {}

    def check(self, user_id: int, bucket: str) -> float:
        """Return remaining seconds if rate-limited, or 0.0 if allowed."""
        now = time.monotonic()
        key = (user_id, bucket)
        last = self._last_click.get(key, 0.0)
        elapsed = now - last
        if elapsed < self.cooldown_seconds:
            return self.cooldown_seconds - elapsed
        self._last_click[key] = now

        # Periodic lightweight cleanup to keep dict tiny
        if len(self._last_click) > 1000:
            cutoff = now - max(self.cooldown_seconds * 4, 30.0)
            stale = [k for k, ts in self._last_click.items() if ts < cutoff]
            for k in stale:
                self._last_click.pop(k, None)
        return 0.0


class OrderLockManager:
    """Provides a dedicated asyncio.Lock per order_id to prevent race conditions."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}

    def get(self, order_id: int | str) -> asyncio.Lock:
        key = str(order_id)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        if len(self._locks) > 1000:
            # Prune unlocked entries only
            removable = [k for k, lk in self._locks.items() if not lk.locked() and k != key]
            for k in removable[:500]:
                self._locks.pop(k, None)
        return lock


class PanelRefreshDebouncer:
    """
    Coalesces multiple rapid stock updates for the same service channel into a single
    Discord message edit, preventing channel edit 429 rate limits.
    """

    def __init__(
        self,
        bot: commands.Bot,
        store: StateStore,
        view_factory: Callable[[dict], discord.ui.View],
        *,
        cooldown_seconds: int = 600,
        debounce_seconds: float = 2.0,
        min_interval_seconds: float = 3.5,
    ) -> None:
        self.bot = bot
        self.store = store
        self.view_factory = view_factory
        self.cooldown_seconds = cooldown_seconds
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self._pending_tasks: dict[str, asyncio.Task[None]] = {}
        self._dirty: set[str] = set()
        self._last_edit_at: dict[str, float] = {}

    def schedule(self, service_slug: str) -> None:
        """Schedule a debounced panel refresh for `service_slug`."""
        self._dirty.add(service_slug)
        existing = self._pending_tasks.get(service_slug)
        if existing is not None and not existing.done():
            return
        self._pending_tasks[service_slug] = asyncio.create_task(
            self._worker(service_slug),
            name=f"panel-refresh-{service_slug}",
        )

    async def _worker(self, service_slug: str) -> None:
        try:
            while service_slug in self._dirty:
                self._dirty.discard(service_slug)
                await asyncio.sleep(self.debounce_seconds)

                last_edit = self._last_edit_at.get(service_slug, 0.0)
                since_last = time.monotonic() - last_edit
                if since_last < self.min_interval_seconds:
                    await asyncio.sleep(self.min_interval_seconds - since_last)

                await self.refresh_now(service_slug)
                self._last_edit_at[service_slug] = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Panel refresh worker error for '%s': %s", service_slug, exc)
        finally:
            self._pending_tasks.pop(service_slug, None)

    async def refresh_now(self, service_slug: str, repost_if_missing: bool = True) -> bool:
        """Immediately edit (or repost if missing) the service channel's persistent panel."""
        async with self.store.lock:
            svc = self.store.snapshot_service(service_slug)

        if not svc:
            return False

        channel_id = svc.get("channel_id")
        if not channel_id:
            return False

        channel = self.bot.get_channel(int(channel_id))
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(int(channel_id))
            except Exception as exc:
                logger.warning("Cannot access channel %s for '%s': %s", channel_id, service_slug, exc)
                return False

        if not isinstance(channel, discord.TextChannel):
            return False

        embed = build_service_panel_embed(svc, cooldown_seconds=self.cooldown_seconds)
        view = self.view_factory(svc)
        panel_msg_id = svc.get("panel_message_id")

        if panel_msg_id:
            try:
                partial = channel.get_partial_message(int(panel_msg_id))
                await partial.edit(embed=embed, view=view)
                return True
            except discord.NotFound:
                logger.info("Panel message missing in #%s; reposting.", channel.name)
            except discord.HTTPException as exc:
                logger.warning("Failed to edit panel in #%s (HTTP %s): %s", channel.name, exc.status, exc)
                return False

        if not repost_if_missing:
            return False

        try:
            sent = await channel.send(embed=embed, view=view)
            async with self.store.lock:
                live_svc = self.store.get_service(service_slug)
                if live_svc is not None:
                    live_svc["panel_message_id"] = sent.id
                    await self.store.save_locked()
            return True
        except discord.HTTPException as exc:
            logger.warning("Failed to post panel in #%s (HTTP %s): %s", channel.name, exc.status, exc)
            return False

    async def shutdown(self) -> None:
        for task in list(self._pending_tasks.values()):
            if not task.done():
                task.cancel()
        self._pending_tasks.clear()


class ReportBoardDebouncer:
    """
    Debounced live-board updater for #service-reports so rapid orders/restocks
    coalesce into a single PartialMessage.edit() call (preventing 429s).
    """

    def __init__(
        self,
        bot: commands.Bot,
        store: StateStore,
        embed_factory: Callable[[dict, str], discord.Embed],
        view_factory: Callable[..., discord.ui.View],
        *,
        debounce_seconds: float = 2.5,
        min_interval_seconds: float = 4.0,
    ) -> None:
        self.bot = bot
        self.store = store
        self.embed_factory = embed_factory
        self.view_factory = view_factory
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._dirty = False
        self._last_edit_at = 0.0

    def schedule(self) -> None:
        self._dirty = True
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._worker(), name="report-board-refresh")

    async def _worker(self) -> None:
        try:
            while self._dirty:
                self._dirty = False
                await asyncio.sleep(self.debounce_seconds)

                since_last = time.monotonic() - self._last_edit_at
                if since_last < self.min_interval_seconds:
                    await asyncio.sleep(self.min_interval_seconds - since_last)

                await self.refresh_now(repost_if_missing=True)
                self._last_edit_at = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Report board refresh worker error: %s", exc)
        finally:
            self._task = None

    async def refresh_now(
        self,
        *,
        period: str | None = None,
        repost_if_missing: bool = True,
    ) -> bool:
        async with self.store.lock:
            ch_id = self.store.state.get("report_channel_id")
            msg_id = self.store.state.get("report_message_id")
            if period is not None:
                self.store.state["report_period"] = period
            active_period = str(self.store.state.get("report_period") or "all")
            show_all = bool(self.store.state.get("report_show_all", False))
            embed = self.embed_factory(self.store.state, active_period)

        if not ch_id:
            return False

        ch = self.bot.get_channel(int(ch_id))
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(int(ch_id))
            except Exception as exc:
                logger.warning("Cannot access report channel %s: %s", ch_id, exc)
                return False

        if not isinstance(ch, discord.TextChannel):
            return False

        view = self.view_factory(active_period, show_all)

        if msg_id:
            try:
                await ch.get_partial_message(int(msg_id)).edit(embed=embed, view=view)
                return True
            except discord.NotFound:
                logger.info("Live report board missing in #%s; reposting.", ch.name)
            except discord.HTTPException as exc:
                logger.warning("Failed to edit report board in #%s (HTTP %s): %s", ch.name, exc.status, exc)
                return False

        if not repost_if_missing:
            return False

        try:
            sent = await ch.send(embed=embed, view=view)
            async with self.store.lock:
                self.store.state["report_message_id"] = sent.id
                await self.store.save_locked()
            return True
        except discord.HTTPException as exc:
            logger.warning("Failed to post report board in #%s (HTTP %s): %s", ch.name, exc.status, exc)
            return False

    async def shutdown(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None


class StockBoardDebouncer:
    """
    Debounced live-board updater for #stock-control so rapid stock changes or orders
    coalesce into a single PartialMessage.edit() call (preventing 429s).
    """

    def __init__(
        self,
        bot: commands.Bot,
        store: StateStore,
        embed_factory: Callable[[dict], discord.Embed],
        view_factory: Callable[[], discord.ui.View],
        *,
        debounce_seconds: float = 2.0,
        min_interval_seconds: float = 3.5,
    ) -> None:
        self.bot = bot
        self.store = store
        self.embed_factory = embed_factory
        self.view_factory = view_factory
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._dirty = False
        self._last_edit_at = 0.0

    def schedule(self) -> None:
        self._dirty = True
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._worker(), name="stock-board-refresh")

    async def _worker(self) -> None:
        try:
            while self._dirty:
                self._dirty = False
                await asyncio.sleep(self.debounce_seconds)

                since_last = time.monotonic() - self._last_edit_at
                if since_last < self.min_interval_seconds:
                    await asyncio.sleep(self.min_interval_seconds - since_last)

                await self.refresh_now(repost_if_missing=True)
                self._last_edit_at = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Stock board refresh worker error: %s", exc)
        finally:
            self._task = None

    async def refresh_now(self, *, repost_if_missing: bool = True) -> bool:
        async with self.store.lock:
            ch_id = self.store.state.get("stock_channel_id")
            msg_id = self.store.state.get("stock_message_id")
            services_copy = dict(self.store.state.get("services", {}))
            embed = self.embed_factory(services_copy)

        if not ch_id:
            return False

        ch = self.bot.get_channel(int(ch_id))
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(int(ch_id))
            except Exception as exc:
                logger.warning("Cannot access stock-control channel %s: %s", ch_id, exc)
                return False

        if not isinstance(ch, discord.TextChannel):
            return False

        view = self.view_factory()

        if msg_id:
            try:
                await ch.get_partial_message(int(msg_id)).edit(embed=embed, view=view)
                return True
            except discord.NotFound:
                logger.info("Stock control board missing in #%s; reposting.", ch.name)
            except discord.HTTPException as exc:
                logger.warning("Failed to edit stock board in #%s (HTTP %s): %s", ch.name, exc.status, exc)
                return False

        if not repost_if_missing:
            return False

        try:
            sent = await ch.send(embed=embed, view=view)
            async with self.store.lock:
                self.store.state["stock_message_id"] = sent.id
                await self.store.save_locked()
            return True
        except discord.HTTPException as exc:
            logger.warning("Failed to post stock board in #%s (HTTP %s): %s", ch.name, exc.status, exc)
            return False

    async def shutdown(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None


class ReviewsBoardDebouncer:
    """Debounced updater for the top Trust & Rating Summary Board in #reviews-and-ratings."""

    def __init__(
        self,
        bot: commands.Bot,
        store: StateStore,
        embed_factory: Callable[[dict], discord.Embed],
        view_factory: Callable[[], discord.ui.View],
        *,
        debounce_seconds: float = 2.5,
        min_interval_seconds: float = 4.0,
    ) -> None:
        self.bot = bot
        self.store = store
        self.embed_factory = embed_factory
        self.view_factory = view_factory
        self.debounce_seconds = debounce_seconds
        self.min_interval_seconds = min_interval_seconds
        self._task: asyncio.Task[None] | None = None
        self._dirty = False
        self._last_edit_at = 0.0

    def schedule(self) -> None:
        self._dirty = True
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._worker(), name="reviews-board-refresh")

    async def _worker(self) -> None:
        try:
            while self._dirty:
                self._dirty = False
                await asyncio.sleep(self.debounce_seconds)

                since_last = time.monotonic() - self._last_edit_at
                if since_last < self.min_interval_seconds:
                    await asyncio.sleep(self.min_interval_seconds - since_last)

                await self.refresh_now(repost_if_missing=True)
                self._last_edit_at = time.monotonic()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Reviews board refresh worker error: %s", exc)
        finally:
            self._task = None

    async def refresh_now(self, *, repost_if_missing: bool = True) -> bool:
        async with self.store.lock:
            ch_id = self.store.state.get("reviews_channel_id")
            msg_id = self.store.state.get("reviews_board_message_id")
            embed = self.embed_factory(self.store.state)

        if not ch_id:
            return False

        ch = self.bot.get_channel(int(ch_id))
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(int(ch_id))
            except Exception as exc:
                logger.warning("Cannot access reviews channel %s: %s", ch_id, exc)
                return False

        if not isinstance(ch, discord.TextChannel):
            return False

        view = self.view_factory()

        if msg_id:
            try:
                await ch.get_partial_message(int(msg_id)).edit(embed=embed, view=view)
                return True
            except discord.NotFound:
                logger.info("Reviews summary board missing in #%s; reposting.", ch.name)
            except discord.HTTPException as exc:
                logger.warning("Failed to edit reviews board in #%s (HTTP %s): %s", ch.name, exc.status, exc)
                return False

        if not repost_if_missing:
            return False

        try:
            sent = await ch.send(embed=embed, view=view)
            try:
                await sent.pin(reason="Pin live Zai Service Trust & Rating Summary Board")
            except discord.HTTPException:
                pass
            async with self.store.lock:
                self.store.state["reviews_board_message_id"] = sent.id
                await self.store.save_locked()
            return True
        except discord.HTTPException as exc:
            logger.warning("Failed to post reviews board in #%s (HTTP %s): %s", ch.name, exc.status, exc)
            return False

    async def shutdown(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None


async def post_order_log(bot: commands.Bot, store: StateStore, embed: discord.Embed) -> bool:
    """Post an audit log embed into the private #order-logs channel if configured."""
    ch_id = store.state.get("order_logs_channel_id")
    if not ch_id:
        return False

    ch = bot.get_channel(int(ch_id))
    if ch is None:
        try:
            ch = await bot.fetch_channel(int(ch_id))
        except Exception as exc:
            logger.warning("Cannot access order-logs channel %s: %s", ch_id, exc)
            return False

    if not isinstance(ch, discord.TextChannel):
        return False

    try:
        await ch.send(embed=embed)
        return True
    except discord.HTTPException as exc:
        logger.warning("Failed to post order log in #%s (HTTP %s): %s", ch.name, exc.status, exc)
        return False


async def post_public_receipt(bot: commands.Bot, store: StateStore, embed: discord.Embed) -> bool:
    """Post a public completed-order receipt into #receipt-order if configured."""
    ch_id = store.state.get("receipt_channel_id")
    if not ch_id:
        return False

    ch = bot.get_channel(int(ch_id))
    if ch is None:
        try:
            ch = await bot.fetch_channel(int(ch_id))
        except Exception as exc:
            logger.warning("Cannot access receipt-order channel %s: %s", ch_id, exc)
            return False

    if not isinstance(ch, discord.TextChannel):
        return False

    try:
        await ch.send(embed=embed)
        return True
    except discord.HTTPException as exc:
        logger.warning("Failed to post public receipt in #%s (HTTP %s): %s", ch.name, exc.status, exc)
        return False


async def safe_send_dm(
    bot: commands.Bot,
    user_id: int,
    *,
    embed: discord.Embed,
    content: str | None = None,
    view: discord.ui.View | None = None,
) -> tuple[bool, str | None]:
    """
    Send a DM to a user using cache-first lookup.
    Returns (True, None) on success or (False, error_code) on failure.
    """
    user = bot.get_user(user_id)
    if user is None:
        try:
            user = await bot.fetch_user(user_id)
        except discord.NotFound:
            return False, "user_not_found"
        except discord.HTTPException as exc:
            logger.warning("fetch_user(%s) failed (HTTP %s): %s", user_id, exc.status, exc)
            return False, f"http_{exc.status}"

    try:
        if view is not None:
            await user.send(content=content, embed=embed, view=view)
        else:
            await user.send(content=content, embed=embed)
        return True, None
    except discord.Forbidden:
        return False, "dm_closed"
    except discord.HTTPException as exc:
        logger.warning("DM send to %s failed (HTTP %s): %s", user_id, exc.status, exc)
        return False, f"http_{exc.status}"
