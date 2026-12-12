"""
Stock & Cooldown Management Cog for Zai Service.
- /stock restock <service> <amount>  (World Services / stocked services only)
- /stock deduct <service> <amount> [reason]
- /stock set <service> <amount>
- /stock view
- /cooldown_clear <user> [service]
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import build_stock_log_embed, build_stock_overview_embed, is_service_admin
from utils.rate_limiter import post_order_log
from utils.storage import CATEGORY_QUEST, get_available_stock, service_uses_stock

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.stock")


async def service_slug_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete across ALL configured services (World Services + Extra Services)."""
    bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
    services = bot.store.state.get("services", {})
    query = current.strip().lower()
    choices: list[app_commands.Choice[str]] = []
    for slug, svc in services.items():
        name = svc.get("name", slug)
        if not query or query in slug.lower() or query in name.lower():
            if service_uses_stock(svc):
                avail = get_available_stock(svc)
                tag = f"Avail: {avail}"
            elif svc.get("category") == CATEGORY_QUEST:
                tag = "Quest / No Stock"
            else:
                tag = "Extra / No Stock"
            label = f"{svc.get('emoji', '⚡')} {name} ({tag})"
            choices.append(app_commands.Choice(name=label[:100], value=slug))
    return choices[:25]


async def stocked_service_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete ONLY for stocked services (World Services)."""
    bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
    services = bot.store.state.get("services", {})
    query = current.strip().lower()
    choices: list[app_commands.Choice[str]] = []
    for slug, svc in services.items():
        if not service_uses_stock(svc):
            continue
        name = svc.get("name", slug)
        if not query or query in slug.lower() or query in name.lower():
            avail = get_available_stock(svc)
            label = f"{svc.get('emoji', '🌍')} {name} (Avail: {avail})"
            choices.append(app_commands.Choice(name=label[:100], value=slug))
    return choices[:25]


class StockManagerCog(commands.Cog):
    """Admin commands for restocking, manually deducting, and inspecting World Service stocks."""

    stock_group = app_commands.Group(
        name="stock",
        description="Restock, deduct, set, or inspect World Service stock levels (Admin only)",
    )

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @stock_group.command(name="restock", description="Add available stock to a World Service")
    @app_commands.describe(service="World Service to restock", amount="Number of stocks to add")
    @app_commands.autocomplete(service=stocked_service_autocomplete)
    async def stock_restock(
        self,
        interaction: discord.Interaction,
        service: str,
        amount: app_commands.Range[int, 1, 100000],
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self.bot.store.lock:
            svc = self.bot.store.get_service(service)
            if not svc:
                await interaction.followup.send(f"❌ Service `{service}` not found.", ephemeral=True)
                return
            if not service_uses_stock(svc):
                await interaction.followup.send(
                    f"ℹ️ **{svc['name']}** is an **Extra Service** (no stock tracking).",
                    ephemeral=True,
                )
                return

            old_total = max(0, int(svc.get("stock", 0)))
            svc["stock"] = old_total + amount
            await self.bot.store.save_locked()
            svc_snapshot = self.bot.store.snapshot_service(service)
            avail = get_available_stock(svc)
            reserved = int(svc.get("reserved", 0))
            total = int(svc.get("stock", 0))
            name = svc["name"]
            emoji = svc.get("emoji", "🌍")
            unit = svc.get("unit_label", "world(s)")

        self.bot.panel_refresher.schedule(service)
        self.bot.report_refresher.schedule()
        if svc_snapshot:
            log_embed = build_stock_log_embed(
                service=svc_snapshot,
                action="restock",
                amount=amount,
                old_total=old_total,
                new_total=total,
                admin_id=interaction.user.id,
                admin_name=interaction.user.display_name,
            )
            await post_order_log(self.bot, self.bot.store, log_embed)
        await interaction.followup.send(
            f"✅ Restocked {emoji} **{name}** by **`+{amount}`** {unit}!\n"
            f"📊 Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{total}`\n"
            "*(Client service panel will refresh automatically.)*",
            ephemeral=True,
        )

    @stock_group.command(name="deduct", description="Manually deduct stock from a World Service")
    @app_commands.describe(
        service="World Service to deduct stock from",
        amount="Number of stocks to deduct",
        reason="Optional note for this manual deduction",
    )
    @app_commands.autocomplete(service=stocked_service_autocomplete)
    async def stock_deduct(
        self,
        interaction: discord.Interaction,
        service: str,
        amount: app_commands.Range[int, 1, 100000],
        reason: str | None = None,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self.bot.store.lock:
            svc = self.bot.store.get_service(service)
            if not svc:
                await interaction.followup.send(f"❌ Service `{service}` not found.", ephemeral=True)
                return
            if not service_uses_stock(svc):
                await interaction.followup.send(
                    f"ℹ️ **{svc['name']}** is an **Extra Service** (no stock tracking).",
                    ephemeral=True,
                )
                return

            old_total = max(0, int(svc.get("stock", 0)))
            new_total = max(0, old_total - amount)
            actual_deducted = old_total - new_total
            svc["stock"] = new_total
            await self.bot.store.save_locked()
            svc_snapshot = self.bot.store.snapshot_service(service)

            avail = get_available_stock(svc)
            reserved = int(svc.get("reserved", 0))
            name = svc["name"]
            emoji = svc.get("emoji", "🌍")
            unit = svc.get("unit_label", "world(s)")

        self.bot.panel_refresher.schedule(service)
        self.bot.report_refresher.schedule()
        if svc_snapshot:
            log_embed = build_stock_log_embed(
                service=svc_snapshot,
                action="deduct",
                amount=actual_deducted,
                old_total=old_total,
                new_total=new_total,
                admin_id=interaction.user.id,
                admin_name=interaction.user.display_name,
                reason=reason,
            )
            await post_order_log(self.bot, self.bot.store, log_embed)
        warn = (
            f"\n⚠️ *Note: Total stock (`{new_total}`) is now below currently reserved orders (`{reserved}`).*"
            if new_total < reserved
            else ""
        )
        reason_line = f"\n📝 Reason: {reason}" if reason else ""
        await interaction.followup.send(
            f"📉 Manually deducted **`-{actual_deducted}`** {unit} from {emoji} **{name}**.\n"
            f"📊 Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{new_total}`{reason_line}{warn}",
            ephemeral=True,
        )

    @stock_group.command(name="set", description="Set the exact total stock count for a World Service")
    @app_commands.describe(service="World Service to update", amount="Exact total stock count (0 or more)")
    @app_commands.autocomplete(service=stocked_service_autocomplete)
    async def stock_set(
        self,
        interaction: discord.Interaction,
        service: str,
        amount: app_commands.Range[int, 0, 100000],
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self.bot.store.lock:
            svc = self.bot.store.get_service(service)
            if not svc:
                await interaction.followup.send(f"❌ Service `{service}` not found.", ephemeral=True)
                return
            if not service_uses_stock(svc):
                await interaction.followup.send(
                    f"ℹ️ **{svc['name']}** is an **Extra Service** (no stock tracking).",
                    ephemeral=True,
                )
                return

            old_total = max(0, int(svc.get("stock", 0)))
            svc["stock"] = amount
            await self.bot.store.save_locked()
            svc_snapshot = self.bot.store.snapshot_service(service)
            avail = get_available_stock(svc)
            reserved = int(svc.get("reserved", 0))
            name = svc["name"]
            emoji = svc.get("emoji", "🌍")
            unit = svc.get("unit_label", "world(s)")

        self.bot.panel_refresher.schedule(service)
        self.bot.report_refresher.schedule()
        if svc_snapshot:
            log_embed = build_stock_log_embed(
                service=svc_snapshot,
                action="set",
                amount=amount,
                old_total=old_total,
                new_total=amount,
                admin_id=interaction.user.id,
                admin_name=interaction.user.display_name,
            )
            await post_order_log(self.bot, self.bot.store, log_embed)
        await interaction.followup.send(
            f"⚙️ Set {emoji} **{name}** total stock to **`{amount}`** {unit}.\n"
            f"📊 Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{amount}`",
            ephemeral=True,
        )

    @stock_group.command(name="view", description="View live stock counts across all World Services")
    async def stock_view(self, interaction: discord.Interaction) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        embed = build_stock_overview_embed(self.bot.store.state.get("services", {}))
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(
        name="cooldown_clear",
        description="Reset a user's 10-minute order cooldown (Admin only)",
    )
    @app_commands.describe(
        user="User whose cooldown to clear",
        service="Optional specific service (leave blank to clear all services)",
    )
    @app_commands.autocomplete(service=service_slug_autocomplete)
    async def cooldown_clear(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        service: str | None = None,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        async with self.bot.store.lock:
            removed = self.bot.store.clear_cooldown(user.id, service)
            if removed:
                await self.bot.store.save_locked()

        scope = f"`{service}`" if service else "all services"
        if removed:
            await interaction.response.send_message(
                f"✅ Cleared `{removed}` active cooldown(s) for {user.mention} ({scope}).",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"ℹ️ {user.mention} had no active cooldown for {scope}.",
                ephemeral=True,
            )


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(StockManagerCog(bot))
