"""
Admin Reporting Cog & Live #service-reports Dashboard for Zai Service.
- Clean Growcom-inspired visual dashboard inside private #service-reports:
  - Top KPI summary cards (Completed, Active Queue, Cancelled + Completion Rate)
  - Visual █░ Category Share bar chart (World vs. Extra vs. Quest)
  - Perfectly aligned monospace tables (zero awkward wrapping)
  - Compact View (active services only) <-> Full Table (all services) toggle button
  - Latest Completed Orders feed
- Persistent interactive buttons (Today / Last 7 Days / This Month / All Time / Full Table / Refresh)
- /report [period] [show_all]: Pull an instant ephemeral report from any channel.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import COLOR_BRAND, FOOTER_TEXT, LOCAL_TZ, is_service_admin, now_local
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
        label = f"Today • {now.strftime('%b %d, %Y')}"
    elif period == "7d":
        day_keys = {(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}
        label = "Last 7 Days"
    else:  # month
        month_prefix = now.strftime("%Y-%m-")
        day_keys = {k for k in daily.keys() if k.startswith(month_prefix)}
        label = f"This Month • {now.strftime('%B %Y')}"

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


def _make_bar(value: int, total: int, width: int = 10) -> tuple[str, int]:
    pct = int(round((value / total) * 100)) if total > 0 else 0
    filled = int(round((value / total) * width)) if total > 0 else 0
    return "█" * filled + "░" * (width - filled), pct


def _trunc(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: width - 1] + "…"


def _format_table_block(
    rows: list[dict[str, Any]],
    *,
    include_stock: bool = False,
) -> list[str]:
    """Render crisp Unicode box-drawing tables guaranteed <= 1000 chars per embed field."""
    if include_stock:
        name_w = 20
        top = f"┌{'─' * (name_w + 2)}┬────┬────┬────┬───────┐"
        hdr = f"│ {'Service':<{name_w}} │Done│ Qty│ Act│ Stock │"
        mid = f"├{'─' * (name_w + 2)}┼────┼────┼────┼───────┤"
        bot = f"└{'─' * (name_w + 2)}┴────┴────┴────┴───────┘"
    else:
        name_w = 23
        top = f"┌{'─' * (name_w + 2)}┬────┬────┬────┬────┐"
        hdr = f"│ {'Service':<{name_w}} │Done│ Qty│ Can│ Act│"
        mid = f"├{'─' * (name_w + 2)}┼────┼────┼────┼────┤"
        bot = f"└{'─' * (name_w + 2)}┴────┴────┴────┴────┘"

    def _cell_num(val: int) -> str:
        s = str(val)
        return f"{s:>3} " if len(s) <= 3 else s[:4]

    formatted_rows: list[str] = []
    for r in rows:
        nm = _trunc(r["name"], name_w)
        if include_stock:
            stock_str = f"{r['avail']}/{r['total_stock']}"
            line = (
                f"│ {nm:<{name_w}} │{_cell_num(r['done_o'])}│{_cell_num(r['done_q'])}"
                f"│{_cell_num(r['act_o'])}│{stock_str:>6} │"
            )
        else:
            line = (
                f"│ {nm:<{name_w}} │{_cell_num(r['done_o'])}│{_cell_num(r['done_q'])}"
                f"│{_cell_num(r['canc_o'])}│{_cell_num(r['act_o'])}│"
            )
        formatted_rows.append(line)

    # Chunk cleanly if table has many rows, preserving complete top/bottom borders on each chunk
    blocks: list[str] = []
    overhead = len(top) + len(hdr) + len(mid) + len(bot) + 18  # ```text\n...\n```
    cur_rows: list[str] = []
    cur_len = overhead

    for line in formatted_rows:
        if cur_rows and cur_len + len(line) + 1 > 980:
            blocks.append("```text\n" + "\n".join([top, hdr, mid, *cur_rows, bot]) + "\n```")
            cur_rows = [line]
            cur_len = overhead + len(line) + 1
        else:
            cur_rows.append(line)
            cur_len += len(line) + 1

    if cur_rows:
        blocks.append("```text\n" + "\n".join([top, hdr, mid, *cur_rows, bot]) + "\n```")
    return blocks


def _period_matches_timestamp(ts: float, period: str) -> bool:
    if period == "all":
        return True
    if not ts:
        return False
    now = now_local()
    dt = datetime.fromtimestamp(ts, tz=LOCAL_TZ)
    if period == "today":
        return dt.strftime("%Y-%m-%d") == now.strftime("%Y-%m-%d")
    if period == "7d":
        return dt >= (now - timedelta(days=7))
    # month
    return dt.strftime("%Y-%m") == now.strftime("%Y-%m")


def build_report_embed(
    state: dict[str, Any],
    period: str = "all",
    *,
    show_all: bool | None = None,
) -> discord.Embed:
    """Build a clean, dashboard-grade fulfillment report covering World, Extra & Quest Services."""
    services: dict[str, dict[str, Any]] = state.get("services", {})
    orders: dict[str, dict[str, Any]] = state.get("orders", {})
    expand_all = bool(state.get("report_show_all", False)) if show_all is None else show_all

    period_label, stats_by_slug = _aggregate_stats(state, period)

    active_by_slug: dict[str, int] = {}
    total_pending = 0
    total_in_progress = 0
    recent_done: list[dict[str, Any]] = []

    for o in orders.values():
        st = o.get("status")
        if st in {"pending", "in_progress"}:
            slug = str(o.get("service_slug", ""))
            active_by_slug[slug] = active_by_slug.get(slug, 0) + 1
            if st == "pending":
                total_pending += 1
            else:
                total_in_progress += 1
        elif st == "done" and _period_matches_timestamp(float(o.get("closed_at") or 0.0), period):
            recent_done.append(o)

    recent_done.sort(key=lambda o: float(o.get("closed_at") or 0.0), reverse=True)

    world_rows: list[dict[str, Any]] = []
    extra_rows: list[dict[str, Any]] = []
    quest_rows: list[dict[str, Any]] = []

    cat_totals = {
        "world": {"done_o": 0, "done_q": 0},
        "extra": {"done_o": 0, "done_q": 0},
        "quest": {"done_o": 0, "done_q": 0},
    }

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

        name = svc.get("name", slug) if svc else f"{slug} (removed)"
        is_world = (
            svc.get("category") == CATEGORY_WORLD or service_uses_stock(svc)
            if svc
            else False
        )
        is_quest = (svc.get("category") == CATEGORY_QUEST) if svc else False

        row: dict[str, Any] = {
            "slug": slug,
            "name": name,
            "done_o": done_o,
            "done_q": done_q,
            "canc_o": canc_o,
            "act_o": act_o,
            "has_activity": (done_o > 0 or canc_o > 0 or act_o > 0),
        }

        if is_world and svc is not None:
            row["avail"] = get_available_stock(svc)
            row["total_stock"] = int(svc.get("stock", 0))
            world_rows.append(row)
            cat_totals["world"]["done_o"] += done_o
            cat_totals["world"]["done_q"] += done_q
        elif is_quest:
            quest_rows.append(row)
            cat_totals["quest"]["done_o"] += done_o
            cat_totals["quest"]["done_q"] += done_q
        else:
            extra_rows.append(row)
            cat_totals["extra"]["done_o"] += done_o
            cat_totals["extra"]["done_q"] += done_q

    # Build category bar chart (Growcom-style visual breakdown)
    closed_total = grand_done_orders + grand_cancel_orders
    success_rate = int(round((grand_done_orders / closed_total) * 100)) if closed_total > 0 else 100

    w_bar, w_pct = _make_bar(cat_totals["world"]["done_o"], grand_done_orders)
    e_bar, e_pct = _make_bar(cat_totals["extra"]["done_o"], grand_done_orders)
    q_bar, q_pct = _make_bar(cat_totals["quest"]["done_o"], grand_done_orders)

    bar_section = (
        f"🌍 `World ` `{w_bar}` **{cat_totals['world']['done_o']}** done (`{cat_totals['world']['done_q']}` qty) • {w_pct}%\n"
        f"✨ `Extra ` `{e_bar}` **{cat_totals['extra']['done_o']}** done (`{cat_totals['extra']['done_q']}` qty) • {e_pct}%\n"
        f"🎯 `Quest ` `{q_bar}` **{cat_totals['quest']['done_o']}** done (`{cat_totals['quest']['done_q']}` qty) • {q_pct}%"
    )

    mode_badge = "📋 Full Table" if expand_all else "⚡ Compact View"
    embed = discord.Embed(
        title="📊 Zai Service — Sales & Fulfillment Dashboard",
        description=(
            f"> 🗓️ **Period:** `{period_label}`  •  **Mode:** `{mode_badge}`\n\n"
            f"### 📈 Category Share\n{bar_section}"
        ),
        color=COLOR_BRAND,
        timestamp=now_local(),
    )

    # 3 Clean Inline KPI Cards
    embed.add_field(
        name="✅ Completed",
        value=f"**`{grand_done_orders}`** orders\n(`{grand_done_qty}` units)",
        inline=True,
    )
    embed.add_field(
        name="⏳ Active Queue",
        value=f"**`{total_pending + total_in_progress}`** live\n(`{total_pending}` Pend • `{total_in_progress}` Prog)",
        inline=True,
    )
    embed.add_field(
        name="❌ Cancelled",
        value=f"**`{grand_cancel_orders}`** orders\n(`{success_rate}%` success)",
        inline=True,
    )

    # 1. 🌍 World Services (always shown with live stock!)
    if world_rows:
        for idx, blk in enumerate(_format_table_block(world_rows, include_stock=True)):
            title = "🌍 World Services (Live Stock)" if idx == 0 else "🌍 World Services (cont.)"
            embed.add_field(name=title, value=blk, inline=False)
    else:
        embed.add_field(name="🌍 World Services (Live Stock)", value="*No World Services configured.*", inline=False)

    # 2. ✨ Extra Services (Compact shows active rows only; Full shows all)
    extra_display = extra_rows if expand_all else [r for r in extra_rows if r["has_activity"]]
    hidden_extra = len(extra_rows) - len(extra_display)
    if extra_display:
        blocks = _format_table_block(extra_display, include_stock=False)
        for idx, blk in enumerate(blocks):
            title = "✨ Extra Services" if idx == 0 else "✨ Extra Services (cont.)"
            suffix = (
                f"\n*+{hidden_extra} idle Extra Service(s) hidden — click **Full Table** to expand*"
                if (idx == len(blocks) - 1 and hidden_extra > 0)
                else ""
            )
            embed.add_field(name=title, value=blk + suffix, inline=False)
    else:
        embed.add_field(
            name="✨ Extra Services",
            value=f"*No activity in this period (`{len(extra_rows)}` services open • click **Full Table** to view all).*",
            inline=False,
        )

    # 3. 🎯 Quest Services (Compact shows active rows only; Full shows all)
    quest_display = quest_rows if expand_all else [r for r in quest_rows if r["has_activity"]]
    hidden_quest = len(quest_rows) - len(quest_display)
    if quest_display:
        blocks = _format_table_block(quest_display, include_stock=False)
        for idx, blk in enumerate(blocks):
            title = "🎯 Quest Services" if idx == 0 else "🎯 Quest Services (cont.)"
            suffix = (
                f"\n*+{hidden_quest} idle Quest Service(s) hidden — click **Full Table** to expand*"
                if (idx == len(blocks) - 1 and hidden_quest > 0)
                else ""
            )
            embed.add_field(name=title, value=blk + suffix, inline=False)
    else:
        embed.add_field(
            name="🎯 Quest Services",
            value=f"*No activity in this period (`{len(quest_rows)}` quests open • click **Full Table** to view all).*",
            inline=False,
        )

    # 4. 🕒 Latest Completed Orders snippet (Growcom-style live feed)
    if recent_done:
        rec_lines: list[str] = []
        for o in recent_done[:4]:
            ts = int(o.get("closed_at") or o.get("created_at") or 0)
            ts_str = f" • <t:{ts}:R>" if ts else ""
            rec_lines.append(
                f"• **`{o['order_code']}`** — {o.get('service_emoji', '⚡')} **{o['service_name']}** "
                f"(`{o['quantity']}` • `{o['growid']}`){ts_str}"
            )
        embed.add_field(name="🧾 Latest Completed Orders", value="\n".join(rec_lines), inline=False)

    embed.set_footer(text=f"{FOOTER_TEXT} • Live Sales Dashboard (World + Extra + Quest)")
    return embed


def build_report_board_view(active_period: str = "all", show_all: bool = False) -> discord.ui.View:
    """Build 2-row persistent control buttons for the live #service-reports dashboard."""
    view = discord.ui.View(timeout=None)
    # Row 0: Period selector
    for key, label, emoji in REPORT_PERIOD_BUTTONS:
        style = discord.ButtonStyle.primary if key == active_period else discord.ButtonStyle.secondary
        view.add_item(ReportPeriodButton(period_key=key, label=label, emoji=emoji, style=style, row=0))

    # Row 1: Compact/Full Table toggle + Refresh
    if show_all:
        view.add_item(
            ReportPeriodButton(
                period_key="toggle_mode",
                label="Compact View",
                emoji="⚡",
                style=discord.ButtonStyle.secondary,
                row=1,
            )
        )
    else:
        view.add_item(
            ReportPeriodButton(
                period_key="toggle_mode",
                label="Full Table",
                emoji="📋",
                style=discord.ButtonStyle.secondary,
                row=1,
            )
        )

    view.add_item(
        ReportPeriodButton(
            period_key="refresh",
            label="Refresh",
            emoji="🔄",
            style=discord.ButtonStyle.success,
            row=1,
        )
    )
    return view


class ReportPeriodButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:report:(?P<period>today|7d|month|all|refresh|toggle_mode)",
):
    """Persistent button on #service-reports allowing admins to switch period, view mode, or refresh."""

    def __init__(
        self,
        period_key: str,
        label: str = "Report",
        emoji: str = "📊",
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        row: int | None = None,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                row=row,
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
            if self.period_key == "toggle_mode":
                bot.store.state["report_show_all"] = not bool(bot.store.state.get("report_show_all", False))
                await bot.store.save_locked()
            elif self.period_key != "refresh":
                bot.store.state["report_period"] = self.period_key
                await bot.store.save_locked()

            active_period = str(bot.store.state.get("report_period") or "all")
            show_all = bool(bot.store.state.get("report_show_all", False))
            embed = build_report_embed(bot.store.state, active_period, show_all=show_all)

        view = build_report_board_view(active_period, show_all=show_all)
        await interaction.response.edit_message(embed=embed, view=view)


class ReportsCog(commands.Cog):
    """Admin reporting commands across all World Services, Extra Services, and Quest Services."""

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="report",
        description="View Sales & Fulfillment Dashboard across World, Extra & Quest Services (Admin only)",
    )
    @app_commands.describe(
        period="Time range for the report",
        show_all="Show all services including those with 0 activity (default: False = Compact View)",
    )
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
        show_all: bool = False,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        embed = build_report_embed(self.bot.store.state, period, show_all=show_all)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(ReportsCog(bot))
