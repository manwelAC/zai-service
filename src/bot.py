"""
Zai Service — Main Discord Bot Entrypoint (src/bot.py)

Follows Growcom coding standards:
- Auto-discovers cogs in src/cogs/
- Persistent DynamicItem buttons (survive restarts & cloud deploys)
- Smart command-hash syncing to prevent unnecessary REST calls / 429s
- Private GitHub Gist JSON state with local fallback
- Graceful HTTP 429 startup backoff (exits with code 42 for run_bot.py supervisor)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import sys
import time

import discord
from discord.ext import commands
from dotenv import load_dotenv

SRC_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SRC_DIR.parent
sys.path.insert(0, str(SRC_DIR))

load_dotenv(PROJECT_ROOT / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | zai-service | %(message)s",
)
logger = logging.getLogger("zai_service.bot")

from cogs.admin_orders import (  # noqa: E402
    CancelOrderButton,
    ConfirmOrderButton,
    DoneOrderButton,
)
from cogs.reports import (  # noqa: E402
    ReportPeriodButton,
    build_report_board_view,
    build_report_embed,
)
from cogs.reviews import (  # noqa: E402
    LeaveReviewButton,
    RateOrderButton,
    build_trust_board_view,
)
from cogs.stock_manager import (  # noqa: E402
    StockControlButton,
    build_stock_control_view,
)
from cogs.ticketing import (  # noqa: E402
    OrderServiceButton,
    build_service_panel_view,
)
from utils.helpers import (  # noqa: E402
    build_stock_overview_embed,
    build_trust_board_embed,
)
from utils.rate_limiter import (  # noqa: E402
    ButtonSpamGuard,
    OrderLockManager,
    PanelRefreshDebouncer,
    ReportBoardDebouncer,
    ReviewsBoardDebouncer,
    StockBoardDebouncer,
)
from utils.storage import StateStore  # noqa: E402

ORDER_COOLDOWN_SECONDS = int(os.getenv("ORDER_COOLDOWN_SECONDS", "600"))
RAW_GUILD_ID = os.getenv("GUILD_ID", "").strip()
GUILD_ID = int(RAW_GUILD_ID) if RAW_GUILD_ID.isdigit() else None
FORCE_SYNC_COMMANDS = os.getenv("FORCE_SYNC_COMMANDS", "false").strip().lower() in {"1", "true", "yes"}


class ZaiServiceBot(commands.Bot):
    def __init__(self, guild_id: int | None = None) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True

        super().__init__(
            command_prefix="!",
            intents=intents,
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
        )

        self.target_guild_id = guild_id
        self.order_cooldown_seconds = ORDER_COOLDOWN_SECONDS
        self._did_initial_ready = False

        self.store = StateStore(
            github_token=os.getenv("GITHUB_TOKEN", ""),
            gist_id=os.getenv("GIST_ID", ""),
        )
        self.button_guard = ButtonSpamGuard(cooldown_seconds=3.0)
        self.order_locks = OrderLockManager()
        self.panel_refresher = PanelRefreshDebouncer(
            bot=self,
            store=self.store,
            view_factory=build_service_panel_view,
            cooldown_seconds=self.order_cooldown_seconds,
            debounce_seconds=2.0,
            min_interval_seconds=3.5,
        )
        self.report_refresher = ReportBoardDebouncer(
            bot=self,
            store=self.store,
            embed_factory=build_report_embed,
            view_factory=build_report_board_view,
            debounce_seconds=2.5,
            min_interval_seconds=4.0,
        )
        self.stock_refresher = StockBoardDebouncer(
            bot=self,
            store=self.store,
            embed_factory=build_stock_overview_embed,
            view_factory=build_stock_control_view,
            debounce_seconds=2.0,
            min_interval_seconds=3.5,
        )
        self.reviews_refresher = ReviewsBoardDebouncer(
            bot=self,
            store=self.store,
            embed_factory=build_trust_board_embed,
            view_factory=build_trust_board_view,
            debounce_seconds=2.5,
            min_interval_seconds=4.0,
        )

    def _compute_command_tree_hash(self) -> str:
        payload = [cmd.to_dict(self.tree) for cmd in self.tree.get_commands()]
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def sync_commands_smart(
        self,
        *,
        force: bool = False,
        target_guild_id: int | None = None,
    ) -> int:
        """
        Sync slash commands only when command definitions actually change (or forced),
        avoiding wasteful REST calls on every cloud restart.
        """
        gid = target_guild_id or self.target_guild_id
        current_hash = self._compute_command_tree_hash()
        stored_hash = str(self.store.state.get("command_sync_hash", ""))
        scope_key = f"{gid or 'global'}:{current_hash}"

        if not force and stored_hash == scope_key:
            logger.info("Slash commands unchanged (hash match) — skipping redundant tree.sync().")
            return 0

        if gid:
            guild_obj = discord.Object(id=gid)
            self.tree.copy_global_to(guild=guild_obj)
            synced = await self.tree.sync(guild=guild_obj)
            logger.info("Synced %d slash command(s) to guild %s.", len(synced), gid)
        else:
            synced = await self.tree.sync()
            logger.info("Synced %d slash command(s) globally.", len(synced))

        async with self.store.lock:
            self.store.state["command_sync_hash"] = scope_key
            await self.store.save_locked()
        return len(synced)

    async def setup_hook(self) -> None:
        # 1. Load persistent state (Private GitHub Gist or local data/state.json)
        await self.store.load()
        storage_mode = f"Private GitHub Gist ({self.store.gist_id})" if self.store.use_gist else "Local data/state.json"
        logger.info("State persistence active: %s", storage_mode)

        # 2. Register persistent DynamicItem handlers (survive all restarts)
        self.add_dynamic_items(
            OrderServiceButton,
            ConfirmOrderButton,
            DoneOrderButton,
            CancelOrderButton,
            ReportPeriodButton,
            StockControlButton,
            RateOrderButton,
            LeaveReviewButton,
        )

        # 3. Auto-discover and load all Cogs in src/cogs/
        cogs_dir = SRC_DIR / "cogs"
        for cog_file in sorted(cogs_dir.glob("*.py")):
            if cog_file.name.startswith("_"):
                continue
            ext_name = f"cogs.{cog_file.stem}"
            await self.load_extension(ext_name)
            logger.info("Loaded cog: %s", ext_name)

        # 4. Smart slash command sync (skips if unchanged to save Discord API quota)
        await self.sync_commands_smart(force=FORCE_SYNC_COMMANDS)

    async def on_ready(self) -> None:
        logger.info("Zai Service connected as %s (ID: %s)", self.user, self.user.id if self.user else "?")
        if self._did_initial_ready:
            return
        self._did_initial_ready = True

        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="Zai Service Orders ⚡",
            )
        )

    async def close(self) -> None:
        await self.panel_refresher.shutdown()
        await self.report_refresher.shutdown()
        await self.stock_refresher.shutdown()
        await self.reviews_refresher.shutdown()
        await self.store.close()
        await super().close()


def main() -> None:
    token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if not token:
        logger.error("DISCORD_BOT_TOKEN is not set in .env! Add your bot token to start Zai Service.")
        sys.exit(1)

    bot = ZaiServiceBot(guild_id=GUILD_ID)
    try:
        bot.run(token, log_handler=None)
    except discord.HTTPException as exc:
        if exc.status == 429:
            retry_after_raw = exc.response.headers.get("Retry-After") if exc.response else None
            try:
                retry_after = float(retry_after_raw) if retry_after_raw else 0.0
            except ValueError:
                retry_after = 0.0
            wait_sec = max(60.0, min(retry_after, 600.0))
            logger.warning(
                "Discord API 429 rate-limit during startup (Retry-After=%s). "
                "Backing off %.0fs before exit so the shared IP block can clear.",
                retry_after_raw,
                wait_sec,
            )
            time.sleep(wait_sec)
            sys.exit(42)
        raise


if __name__ == "__main__":
    main()
