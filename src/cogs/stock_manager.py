"""
Stock & Cooldown Management Cog + Live #stock-control Panel for Zai Service.
- Interactive persistent buttons inside private #stock-control:
  - 📈 Restock | 📉 Manual Deduct | ⚙️ Set Stock | 🔄 Refresh
- Slash commands (still available from any channel):
  - /stock restock <service> <amount>
  - /stock deduct <service> <amount> [reason]
  - /stock set <service> <amount>
  - /stock view
  - /cooldown_clear <user> [service]
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import build_stock_log_embed, build_stock_overview_embed, is_service_admin
from utils.rate_limiter import post_order_log
from utils.storage import CATEGORY_QUEST, get_available_stock, service_uses_stock

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.stock")

STOCK_ACTION_BUTTONS: list[tuple[str, str, str, discord.ButtonStyle]] = [
    ("restock", "Restock", "📈", discord.ButtonStyle.success),
    ("deduct", "Manual Deduct", "📉", discord.ButtonStyle.danger),
    ("set", "Set Stock", "⚙️", discord.ButtonStyle.primary),
    ("refresh", "Refresh", "🔄", discord.ButtonStyle.secondary),
]


async def service_slug_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    """Autocomplete across ALL configured services (World, Extra, and Quest Services)."""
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
    """Autocomplete ONLY for stocked services (World Services or stock-enabled services)."""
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


async def _apply_stock_change(
    bot: ZaiServiceBot,
    *,
    service_slug: str,
    action: str,
    amount: int,
    admin_id: int,
    admin_name: str,
    reason: str | None = None,
) -> tuple[bool, str]:
    """Shared atomic handler for restock, deduct, and set (used by both panel & slash commands)."""
    async with bot.store.lock:
        svc = bot.store.get_service(service_slug)
        if not svc:
            return False, f"❌ Service `{service_slug}` not found."
        if not service_uses_stock(svc):
            return False, f"ℹ️ **{svc['name']}** does not use stock tracking."

        old_total = max(0, int(svc.get("stock", 0)))
        if action == "restock":
            new_total = old_total + amount
            logged_amount = amount
        elif action == "deduct":
            new_total = max(0, old_total - amount)
            logged_amount = old_total - new_total
        else:  # set
            new_total = max(0, amount)
            logged_amount = new_total

        svc["stock"] = new_total
        await bot.store.save_locked()
        svc_snapshot = bot.store.snapshot_service(service_slug)

        avail = get_available_stock(svc)
        reserved = int(svc.get("reserved", 0))
        name = svc["name"]
        emoji = svc.get("emoji", "🌍")
        unit = svc.get("unit_label", "world(s)")

    bot.panel_refresher.schedule(service_slug)
    bot.report_refresher.schedule()
    bot.stock_refresher.schedule()

    if svc_snapshot:
        log_embed = build_stock_log_embed(
            service=svc_snapshot,
            action=action,
            amount=logged_amount,
            old_total=old_total,
            new_total=new_total,
            admin_id=admin_id,
            admin_name=admin_name,
            reason=reason,
        )
        await post_order_log(bot, bot.store, log_embed)

    if action == "restock":
        msg = (
            f"✅ Restocked {emoji} **{name}** by **`+{amount}`** {unit}!\n"
            f"📊 Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{new_total}`"
        )
    elif action == "deduct":
        warn = (
            f"\n⚠️ *Note: Total stock (`{new_total}`) is now below currently reserved orders (`{reserved}`).*"
            if new_total < reserved
            else ""
        )
        reason_line = f"\n📝 Reason: {reason}" if reason else ""
        msg = (
            f"📉 Manually deducted **`-{logged_amount}`** {unit} from {emoji} **{name}**.\n"
            f"📊 Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{new_total}`{reason_line}{warn}"
        )
    else:
        msg = (
            f"⚙️ Set {emoji} **{name}** total stock to **`{new_total}`** {unit}.\n"
            f"📊 Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{new_total}`"
        )
    return True, msg


class StockAdjustModal(discord.ui.Modal):
    """Popup modal launched from #stock-control for restock, manual deduct, or set stock."""

    def __init__(
        self,
        bot: ZaiServiceBot,
        service_slug: str,
        service_name: str,
        action: str,
        current_available: int,
        current_total: int,
    ) -> None:
        action_titles = {
            "restock": f"Restock: {service_name}",
            "deduct": f"Deduct: {service_name}",
            "set": f"Set Stock: {service_name}",
        }
        super().__init__(title=action_titles[action][:45], timeout=300)
        self.bot = bot
        self.service_slug = service_slug
        self.action = action

        if action == "restock":
            amt_label = f"Amount to Add (Current Avail: {current_available})"[:45]
            amt_placeholder = "e.g. 5, 10, 20"
        elif action == "deduct":
            amt_label = f"Amount to Deduct (Current Total: {current_total})"[:45]
            amt_placeholder = "e.g. 1, 2, 5"
        else:
            amt_label = f"New Exact Total Stock (Current: {current_total})"[:45]
            amt_placeholder = "e.g. 0, 10, 25"

        self.amount_input = discord.ui.TextInput(
            label=amt_label,
            placeholder=amt_placeholder,
            required=True,
            min_length=1,
            max_length=6,
        )
        self.add_item(self.amount_input)

        self.reason_input: discord.ui.TextInput | None = None
        if action == "deduct":
            self.reason_input = discord.ui.TextInput(
                label="Reason (Optional)",
                placeholder="e.g. Direct/walk-in sale outside bot",
                required=False,
                max_length=150,
            )
            self.add_item(self.reason_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw = self.amount_input.value.strip()
        if not raw.isdigit():
            await interaction.response.send_message(
                "❌ Amount must be a whole number (e.g., `1`, `5`, `10`).",
                ephemeral=True,
            )
            return

        amount = int(raw)
        if self.action in {"restock", "deduct"} and amount <= 0:
            await interaction.response.send_message(
                "❌ Amount must be at least `1`.",
                ephemeral=True,
            )
            return
        if amount > 100000:
            await interaction.response.send_message("❌ Amount cannot exceed `100000`.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        reason = self.reason_input.value.strip() if self.reason_input else None

        _, reply_text = await _apply_stock_change(
            self.bot,
            service_slug=self.service_slug,
            action=self.action,
            amount=amount,
            admin_id=interaction.user.id,
            admin_name=interaction.user.display_name,
            reason=reason or None,
        )
        await interaction.followup.send(reply_text, ephemeral=True)


class StockServiceSelect(discord.ui.Select):
    """Ephemeral dropdown letting the admin pick which stocked service to adjust."""

    def __init__(
        self,
        bot: ZaiServiceBot,
        action: str,
        stocked_services: list[dict[str, Any]],
    ) -> None:
        self.bot = bot
        self.action = action
        placeholder_map = {
            "restock": "Select a service to restock...",
            "deduct": "Select a service to deduct stock from...",
            "set": "Select a service to set exact stock...",
        }
        options: list[discord.SelectOption] = []
        for svc in stocked_services[:25]:
            avail = get_available_stock(svc)
            total = int(svc.get("stock", 0))
            reserved = int(svc.get("reserved", 0))
            options.append(
                discord.SelectOption(
                    label=svc["name"][:100],
                    value=svc["slug"],
                    emoji=svc.get("emoji") or "🌍",
                    description=f"Available: {avail} • Reserved: {reserved} • Total: {total}"[:100],
                )
            )
        super().__init__(
            placeholder=placeholder_map.get(action, "Select a service..."),
            min_values=1,
            max_values=1,
            options=options,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        slug = self.values[0]
        svc = self.bot.store.snapshot_service(slug)
        if not svc:
            await interaction.response.send_message("❌ Service not found.", ephemeral=True)
            return

        modal = StockAdjustModal(
            bot=self.bot,
            service_slug=slug,
            service_name=svc["name"],
            action=self.action,
            current_available=get_available_stock(svc),
            current_total=int(svc.get("stock", 0)),
        )
        await interaction.response.send_modal(modal)


class StockServicePickerView(discord.ui.View):
    def __init__(self, bot: ZaiServiceBot, action: str, stocked_services: list[dict[str, Any]]) -> None:
        super().__init__(timeout=120)
        self.add_item(StockServiceSelect(bot, action, stocked_services))


def build_stock_control_view() -> discord.ui.View:
    """Build persistent Restock / Manual Deduct / Set Stock / Refresh buttons for #stock-control."""
    view = discord.ui.View(timeout=None)
    for action_key, label, emoji, style in STOCK_ACTION_BUTTONS:
        view.add_item(StockControlButton(action_key=action_key, label=label, emoji=emoji, style=style))
    return view


class StockControlButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:stock:(?P<action>restock|deduct|set|refresh)",
):
    """Persistent button rendered on the #stock-control panel."""

    def __init__(
        self,
        action_key: str,
        label: str = "Stock",
        emoji: str = "📦",
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"zai:stock:{action_key}",
            )
        )
        self.action_key = action_key

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> StockControlButton:
        return cls(action_key=match.group("action"))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        if not is_service_admin(interaction, bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        spam_wait = bot.button_guard.check(interaction.user.id, f"stock_panel:{self.action_key}")
        if spam_wait > 0:
            await interaction.response.send_message(
                f"⏳ Please wait `{spam_wait:.1f}s` before clicking again.",
                ephemeral=True,
            )
            return

        if self.action_key == "refresh":
            embed = build_stock_overview_embed(bot.store.state.get("services", {}))
            await interaction.response.edit_message(embed=embed, view=build_stock_control_view())
            return

        stocked_services = [
            svc
            for svc in bot.store.state.get("services", {}).values()
            if service_uses_stock(svc)
        ]
        if not stocked_services:
            await interaction.response.send_message(
                "⚠️ No stocked services are configured yet. Run `/setup_server` or `/service add`.",
                ephemeral=True,
            )
            return

        if len(stocked_services) == 1:
            svc = stocked_services[0]
            modal = StockAdjustModal(
                bot=bot,
                service_slug=svc["slug"],
                service_name=svc["name"],
                action=self.action_key,
                current_available=get_available_stock(svc),
                current_total=int(svc.get("stock", 0)),
            )
            await interaction.response.send_modal(modal)
            return

        action_verb = {
            "restock": "restock",
            "deduct": "manually deduct stock from",
            "set": "set exact stock for",
        }[self.action_key]
        view = StockServicePickerView(bot, self.action_key, stocked_services)
        await interaction.response.send_message(
            f"📦 Pick which **World Service** you want to **{action_verb}**:",
            view=view,
            ephemeral=True,
        )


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
        _, msg = await _apply_stock_change(
            self.bot,
            service_slug=service,
            action="restock",
            amount=amount,
            admin_id=interaction.user.id,
            admin_name=interaction.user.display_name,
        )
        await interaction.followup.send(msg, ephemeral=True)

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
        _, msg = await _apply_stock_change(
            self.bot,
            service_slug=service,
            action="deduct",
            amount=amount,
            admin_id=interaction.user.id,
            admin_name=interaction.user.display_name,
            reason=reason,
        )
        await interaction.followup.send(msg, ephemeral=True)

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
        _, msg = await _apply_stock_change(
            self.bot,
            service_slug=service,
            action="set",
            amount=amount,
            admin_id=interaction.user.id,
            admin_name=interaction.user.display_name,
        )
        await interaction.followup.send(msg, ephemeral=True)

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
