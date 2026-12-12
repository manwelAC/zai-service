"""
Admin Reporting Cog & Live #service-reports Board for Zai Service.
- Persistent live summary board inside private #service-reports with interactive
  Today / Last 7 Days / This Month / All Time / Refresh buttons.
- /report [period]: Pull an instant ephemeral report from any channel.
- Covers BOTH World Services (with stock) and Extra Services (no stock).
"""

from __future__ import annotations

from datetime import timedelta
import re
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import COLOR_BRAND, FOOTER_TEXT, is_service_admin, now_local
from utils.storage import (
    CATEGORY_QUEST,
    CATEGORY_WORLD,
    get_available_stock,
    service_uses_stock,
)

if TYPE_CHECKING:
    from bot import ZaiServiceBot

REPORT_PERIOD_BUTTONS: list[tuple[str, str, str]] = [
    ("today", "Today", "📅"),
    ("7d", "Last 7 Days", "🗓️"),
    ("month", "This Month", "📆"),
    ("all", "All Time", "♾️"),
    ("refresh", "Refresh", "🔄"),
]


def _aggregate_stats(state: dict[str, Any], period: str) -> tuple[str, dict[str, dict[str, int]]]:
    """Return (period_label, {service_slug: {done_orders, done_quantity, cancelled_orders, cancelled_quantity}})."""
    stats = state.get("stats", {})
    now = now_local()

    if period == "all":
        raw_all = stats.get("all_time", {})
        result: dict[str, dict[str, int]] = {}
        for slug, bucket in raw_all.items():
            result[slug] = {
                "done_orders": int(bucket.get("done_orders", 0)),
                "done_quantity": int(bucket.get("done_quantity", 0)),
                "cancelled_orders": int(bucket.get("cancelled_orders", 0)),
                "cancelled_quantity": int(bucket.get("cancelled_quantity", 0)),
            }
        return "All Time", result

    daily: dict[str, dict[str, dict[str, int]]] = stats.get("daily", {})
    if period == "today":
        day_keys = {now.strftime("%Y-%m-%d")}
        label = f"Today ({now.strftime('%b %d, %Y')})"
    elif period == "7d":
        day_keys = {(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}
        label = "Last 7 Days"
    else:  # month
        month_prefix = now.strftime("%Y-%m-")
        day_keys = {k for k in daily.keys() if k.startswith(month_prefix)}
        label = f"This Month ({now.strftime('%B %Y')})"

    merged: dict[str, dict[str, int]] = {}
    for day_key in day_keys:
        day_map = daily.get(day_key, {})
        for slug, bucket in day_map.items():
            target = merged.setdefault(
                slug,
                {"done_orders": 0, "done_quantity": 0, "cancelled_orders": 0, "cancelled_quantity": 0},
            )
            target["done_orders"] += int(bucket.get("done_orders", 0))
            target["done_quantity"] += int(bucket.get("done_quantity", 0))
            target["cancelled_orders"] += int(bucket.get("cancelled_orders", 0))
            target["cancelled_quantity"] += int(bucket.get("cancelled_quantity", 0))

    return label, merged


def _chunk_field_lines(lines: list[str], max_len: int = 1000) -> list[str]:
    """Split lines cleanly so no Discord embed field exceeds 1024 characters."""
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in lines:
        add_len = len(line) + (1 if current else 0)
        if current and current_len + add_len > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += add_len
    if current:
        chunks.append("\n".join(current))
    return chunks


def build_report_embed(state: dict[str, Any], period: str = "all") -> discord.Embed:
    """Build the unified fulfillment report embed covering both World & Extra Services."""
    services: dict[str, dict[str, Any]] = state.get("services", {})
    orders: dict[str, dict[str, Any]] = state.get("orders", {})

    period_label, stats_by_slug = _aggregate_stats(state, period)

    active_by_slug: dict[str, int] = {}
    total_pending = 0
    total_in_progress = 0
    for o in orders.values():
        st = o.get("status")
        if st in {"pending", "in_progress"}:
            slug = str(o.get("service_slug", ""))
            active_by_slug[slug] = active_by_slug.get(slug, 0) + 1
            if st == "pending":
                total_pending += 1
            else:
                total_in_progress += 1

    world_lines: list[str] = []
    extra_lines: list[str] = []
    quest_lines: list[str] = []

    grand_done_orders = 0
    grand_done_qty = 0
    grand_cancel_orders = 0

    all_slugs = list(services.keys()) + [s for s in stats_by_slug.keys() if s not in services]

    for slug in all_slugs:
        svc = services.get(slug)
        b = stats_by_slug.get(
            slug,
            {"done_orders": 0, "done_quantity": 0, "cancelled_orders": 0, "cancelled_quantity": 0},
        )
        done_o = b["done_orders"]
        done_q = b["done_quantity"]
        canc_o = b["cancelled_orders"]
        act_o = active_by_slug.get(slug, 0)

        grand_done_orders += done_o
        grand_done_qty += done_q
        grand_cancel_orders += canc_o

        emoji = svc.get("emoji", "⚡") if svc else "📌"
        name = svc.get("name", slug) if svc else f"{slug} (removed)"
        is_world = (
            svc.get("category") == CATEGORY_WORLD or service_uses_stock(svc)
            if svc
            else False
        )
        is_quest = (svc.get("category") == CATEGORY_QUEST) if svc else False

        if is_world and svc is not None:
            avail = get_available_stock(svc)
            total_stock = int(svc.get("stock", 0))
            line = (
                f"{emoji} **{name}** — Done: **`{done_o}`** (`{done_q}` qty) • "
                f"Cancel: `{canc_o}` • Active: `{act_o}` • Stock: `{avail}/{total_stock}`"
            )
            world_lines.append(line)
        elif is_quest:
            line = (
                f"{emoji} **{name}** — Done: **`{done_o}`** (`{done_q}` qty) • "
                f"Cancel: `{canc_o}` • Active: `{act_o}`"
            )
            quest_lines.append(line)
        else:
            line = (
                f"{emoji} **{name}** — Done: **`{done_o}`** (`{done_q}` qty) • "
                f"Cancel: `{canc_o}` • Active: `{act_o}`"
            )
            extra_lines.append(line)

    embed = discord.Embed(
        title=f"📊 Zai Service — Sales & Fulfillment Report ({period_label})",
        description=(
            f"✅ **Completed Orders:** `{grand_done_orders}` (`{grand_done_qty}` total units)\n"
            f"❌ **Cancelled Orders:** `{grand_cancel_orders}`\n"
            f"⏳ **Currently Active:** `{total_pending + total_in_progress}` "
            f"(`{total_pending}` Pending • `{total_in_progress}` In Progress)"
        ),
        color=COLOR_BRAND,
        timestamp=now_local(),
    )

    if world_lines:
        for idx, chunk in enumerate(_chunk_field_lines(world_lines)):
            field_title = "🌍 World Services (With Stock)" if idx == 0 else "🌍 World Services (cont.)"
            embed.add_field(name=field_title, value=chunk, inline=False)
    else:
        embed.add_field(name="🌍 World Services (With Stock)", value="No World Services configured.", inline=False)

    if extra_lines:
        for idx, chunk in enumerate(_chunk_field_lines(extra_lines)):
            field_title = "✨ Extra Services (No Stock)" if idx == 0 else "✨ Extra Services (cont.)"
            embed.add_field(name=field_title, value=chunk, inline=False)
    else:
        embed.add_field(name="✨ Extra Services (No Stock)", value="No Extra Services configured.", inline=False)

    if quest_lines:
        for idx, chunk in enumerate(_chunk_field_lines(quest_lines)):
            field_title = "🎯 Quest Services (No Stock)" if idx == 0 else "🎯 Quest Services (cont.)"
            embed.add_field(name=field_title, value=chunk, inline=False)
    else:
        embed.add_field(name="🎯 Quest Services (No Stock)", value="No Quest Services configured.", inline=False)

    embed.set_footer(text=f"{FOOTER_TEXT} • Live Report Board (World + Extra + Quest Services)")
    return embed


def build_report_board_view(active_period: str = "all") -> discord.ui.View:
    """Build persistent period-selector buttons for the live #service-reports board."""
    view = discord.ui.View(timeout=None)
    for key, label, emoji in REPORT_PERIOD_BUTTONS:
        if key == "refresh":
            style = discord.ButtonStyle.success
        elif key == active_period:
            style = discord.ButtonStyle.primary
        else:
            style = discord.ButtonStyle.secondary
        view.add_item(ReportPeriodButton(period_key=key, label=label, emoji=emoji, style=style))
    return view


class ReportPeriodButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:report:(?P<period>today|7d|month|all|refresh)",
):
    """Persistent button on #service-reports allowing admins to switch period or refresh."""

    def __init__(
        self,
        period_key: str,
        label: str = "Report",
        emoji: str = "📊",
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"zai:report:{period_key}",
            )
        )
        self.period_key = period_key

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> ReportPeriodButton:
        return cls(period_key=match.group("period"))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        if not is_service_admin(interaction, bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        spam_wait = bot.button_guard.check(interaction.user.id, "report_board")
        if spam_wait > 0:
            await interaction.response.send_message(
                f"⏳ Please wait `{spam_wait:.1f}s` before refreshing again.",
                ephemeral=True,
            )
            return

        async with bot.store.lock:
            if self.period_key != "refresh":
                bot.store.state["report_period"] = self.period_key
                await bot.store.save_locked()
            active_period = str(bot.store.state.get("report_period") or "all")
            embed = build_report_embed(bot.store.state, active_period)

        view = build_report_board_view(active_period)
        await interaction.response.edit_message(embed=embed, view=view)


class ReportsCog(commands.Cog):
    """Admin reporting commands across all World Services and Extra Services."""

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="report",
        description="View order & fulfillment report for ALL World Services and Extra Services (Admin only)",
    )
    @app_commands.describe(period="Time range for the report")
    @app_commands.choices(
        period=[
            app_commands.Choice(name="All Time", value="all"),
            app_commands.Choice(name="Today", value="today"),
            app_commands.Choice(name="Last 7 Days", value="7d"),
            app_commands.Choice(name="This Month", value="month"),
        ]
    )
    async def report_command(
        self,
        interaction: discord.Interaction,
        period: str = "all",
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        embed = build_report_embed(self.bot.store.state, period)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(ReportsCog(bot))
