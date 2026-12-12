"""
Embed builders, permission checks, and formatting helpers for Zai Service.
"""

from __future__ import annotations

from datetime import datetime
import os
import re
from typing import Any
from zoneinfo import ZoneInfo

import discord

from utils.storage import (
    CATEGORY_EXTRA,
    CATEGORY_QUEST,
    CATEGORY_WORLD,
    get_available_stock,
    service_uses_stock,
)

FOOTER_TEXT = "⚡ Zai Service"
TIMEZONE_NAME = os.getenv("TIMEZONE", "Asia/Manila")
LOCAL_TZ = ZoneInfo(TIMEZONE_NAME)

COLOR_BRAND = discord.Color.from_rgb(88, 101, 242)        # Blurple
COLOR_AVAILABLE = discord.Color.from_rgb(46, 204, 113)    # Emerald Green
COLOR_OUT_OF_STOCK = discord.Color.from_rgb(231, 76, 60)  # Soft Red
COLOR_PENDING = discord.Color.from_rgb(241, 196, 15)      # Gold
COLOR_IN_PROGRESS = discord.Color.from_rgb(52, 152, 219)  # Blue
COLOR_DONE = discord.Color.from_rgb(46, 204, 113)         # Green
COLOR_CANCELLED = discord.Color.from_rgb(231, 76, 60)     # Red


def now_local() -> datetime:
    return datetime.now(LOCAL_TZ)


def slugify_service(raw: str) -> str:
    """Convert a service name into a valid Discord channel slug."""
    cleaned = re.sub(r"[^a-zA-Z0-9\s-]", "", raw.strip().lower())
    cleaned = re.sub(r"[\s_]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    return cleaned[:50] or "service"


def is_service_admin(interaction: discord.Interaction, state: dict[str, Any]) -> bool:
    """Allow Server Owner, Administrators, Manage Server, or Owner/Admin/Staff roles."""
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False

    member = interaction.user
    perms = member.guild_permissions
    if perms.administrator or perms.manage_guild or interaction.guild.owner_id == member.id:
        return True

    allowed_role_ids = {
        int(state[k])
        for k in ("owner_role_id", "full_admin_role_id", "admin_role_id")
        if state.get(k)
    }
    if allowed_role_ids:
        return any(role.id in allowed_role_ids for role in member.roles)
    return False


def get_category_label(category: str, uses_stock: bool) -> str:
    if category == CATEGORY_WORLD or uses_stock:
        return "🌍 World Service"
    if category == CATEGORY_QUEST:
        return "🎯 Quest Service (No Stock)"
    return "✨ Extra Service (No Stock)"


def format_cooldown_label(seconds: int) -> str:
    if seconds % 60 == 0 and seconds >= 60:
        mins = seconds // 60
        return f"{mins} minute" if mins == 1 else f"{mins} minutes"
    return f"{seconds} seconds"


def build_service_panel_embed(service: dict[str, Any], cooldown_seconds: int = 600) -> discord.Embed:
    """Client-facing persistent panel embed shown inside each service channel."""
    emoji = service.get("emoji") or "⚡"
    name = service.get("name") or service.get("slug", "Service")
    description = service.get("description") or "Click the button below to avail this service."
    unit_label = service.get("unit_label") or "world(s)"
    price_note = (service.get("price_note") or "").strip()
    enabled = bool(service.get("enabled", True))
    uses_stock = service_uses_stock(service)

    if uses_stock:
        available = get_available_stock(service)
        is_open = enabled and available > 0
        if not enabled:
            status_title = "📦 Stock Status"
            status_text = "⏸️ **Temporarily Closed**"
            color = COLOR_OUT_OF_STOCK
            footer_suffix = "World Service • Closed"
        elif available > 0:
            status_title = "📦 Stock Status"
            status_text = f"🟢 **Available Stock:** `{available}` {unit_label}"
            color = COLOR_AVAILABLE
            footer_suffix = "World Service • Live Stock"
        else:
            status_title = "📦 Stock Status"
            status_text = f"🔴 **Out of Stock** (`0` {unit_label} available)"
            color = COLOR_OUT_OF_STOCK
            footer_suffix = "World Service • Restocking Soon"
    else:
        is_open = enabled
        status_title = "📌 Service Status"
        cat_name = "Quest Service" if service.get("category") == CATEGORY_QUEST else "Extra Service"
        if enabled:
            status_text = "🟢 **Open for Orders**"
            color = COLOR_AVAILABLE
            footer_suffix = f"{cat_name} • Always Available"
        else:
            status_text = "⏸️ **Temporarily Closed**"
            color = COLOR_OUT_OF_STOCK
            footer_suffix = f"{cat_name} • Closed"

    embed = discord.Embed(
        title=f"{emoji} {name}",
        description=description,
        color=color,
        timestamp=now_local(),
    )

    embed.add_field(name=status_title, value=status_text, inline=False)

    if price_note:
        embed.add_field(name="💎 Rate / Price", value=price_note, inline=False)

    cooldown_label = format_cooldown_label(cooldown_seconds)
    how_to = (
        "1️⃣ Click **Order Service** below and enter your **GrowID** & **Quantity**.\n"
        "2️⃣ Make sure your **Server DMs are ON** to receive your receipt & meeting world.\n"
        f"3️⃣ Cooldown: **{cooldown_label}** per user for this service."
    )
    embed.add_field(name="📋 How to Order", value=how_to, inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT} • {footer_suffix}")
    return embed


def build_dm_order_received_embed(order: dict[str, Any], service: dict[str, Any]) -> discord.Embed:
    """Client DM receipt sent immediately upon submitting the Order Modal."""
    emoji = order.get("service_emoji") or service.get("emoji") or "⚡"
    unit_label = order.get("unit_label") or service.get("unit_label") or "world(s)"
    created_ts = int(order.get("created_at") or 0)

    embed = discord.Embed(
        title="🧾 Order Received — Zai Service",
        description=(
            "Thank you for ordering! Your service request has been submitted to our team.\n"
            "You will receive another DM here with the **Meeting World** once an admin confirms your order."
        ),
        color=COLOR_PENDING,
        timestamp=now_local(),
    )
    embed.add_field(name="🆔 Order ID", value=f"`{order['order_code']}`", inline=True)
    embed.add_field(name="📌 Status", value="🟡 **Pending Confirmation**", inline=True)
    embed.add_field(name="🛠️ Service", value=f"{emoji} **{order['service_name']}**", inline=False)
    embed.add_field(name="👤 GrowID", value=f"```{order['growid']}```", inline=True)
    embed.add_field(name="📦 Quantity", value=f"```{order['quantity']} {unit_label}```", inline=True)
    if created_ts:
        embed.add_field(name="🕒 Submitted", value=f"<t:{created_ts}:F>", inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT} • Order Receipt")
    return embed


def build_dm_order_confirmed_embed(order: dict[str, Any]) -> discord.Embed:
    """Client DM sent when an admin confirms the order and sets the meeting world."""
    emoji = order.get("service_emoji") or "⚡"
    unit_label = order.get("unit_label") or "world(s)"
    world = order.get("meeting_world") or "N/A"
    note = (order.get("admin_note") or "").strip()

    embed = discord.Embed(
        title="🌍 Order Confirmed — Go to Meeting World!",
        description="An admin has confirmed your order! Please head to the world below to proceed with your service.",
        color=COLOR_IN_PROGRESS,
        timestamp=now_local(),
    )
    embed.add_field(name="🆔 Order ID", value=f"`{order['order_code']}`", inline=True)
    embed.add_field(name="📌 Status", value="🔵 **In Progress**", inline=True)
    embed.add_field(name="🌍 Meeting World", value=f"```{world}```", inline=False)
    embed.add_field(name="🛠️ Service", value=f"{emoji} **{order['service_name']}**", inline=True)
    embed.add_field(name="👤 GrowID", value=f"`{order['growid']}`", inline=True)
    embed.add_field(name="📦 Quantity", value=f"`{order['quantity']} {unit_label}`", inline=True)
    if note:
        embed.add_field(name="📝 Admin Instructions", value=note, inline=False)
    if order.get("claimed_by_name"):
        embed.add_field(name="👮 Handled By", value=order["claimed_by_name"], inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT} • Please proceed to the world above")
    return embed


def build_dm_order_done_embed(order: dict[str, Any]) -> discord.Embed:
    """Client DM sent when an admin marks the order Done."""
    emoji = order.get("service_emoji") or "⚡"
    unit_label = order.get("unit_label") or "world(s)"

    embed = discord.Embed(
        title="✅ Order Completed — Thank You!",
        description="Your service order has been marked as **Done**. Thank you for availing at **Zai Service**!",
        color=COLOR_DONE,
        timestamp=now_local(),
    )
    embed.add_field(name="🆔 Order ID", value=f"`{order['order_code']}`", inline=True)
    embed.add_field(name="📌 Status", value="✅ **Done**", inline=True)
    embed.add_field(name="🛠️ Service", value=f"{emoji} **{order['service_name']}**", inline=False)
    embed.add_field(name="👤 GrowID", value=f"`{order['growid']}`", inline=True)
    embed.add_field(name="📦 Quantity", value=f"`{order['quantity']} {unit_label}`", inline=True)
    if order.get("meeting_world"):
        embed.add_field(name="🌍 World", value=f"`{order['meeting_world']}`", inline=True)
    embed.set_footer(text=f"{FOOTER_TEXT} • Transaction Complete")
    return embed


def build_dm_order_cancelled_embed(order: dict[str, Any]) -> discord.Embed:
    """Client DM sent when an admin cancels the order."""
    emoji = order.get("service_emoji") or "⚡"
    unit_label = order.get("unit_label") or "world(s)"
    reason = (order.get("cancel_reason") or "").strip() or "No reason specified."

    embed = discord.Embed(
        title="❌ Order Cancelled",
        description="Your service order has been cancelled by an admin.",
        color=COLOR_CANCELLED,
        timestamp=now_local(),
    )
    embed.add_field(name="🆔 Order ID", value=f"`{order['order_code']}`", inline=True)
    embed.add_field(name="📌 Status", value="❌ **Cancelled**", inline=True)
    embed.add_field(name="🛠️ Service", value=f"{emoji} **{order['service_name']}**", inline=False)
    embed.add_field(name="👤 GrowID", value=f"`{order['growid']}`", inline=True)
    embed.add_field(name="📦 Quantity", value=f"`{order['quantity']} {unit_label}`", inline=True)
    embed.add_field(name="💬 Reason", value=reason, inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT} • Order Cancelled")
    return embed


def build_admin_order_embed(order: dict[str, Any], service: dict[str, Any] | None = None) -> discord.Embed:
    """Interactive Order Card posted inside the private #admin-orders channel."""
    status = order.get("status", "pending")
    emoji = order.get("service_emoji") or (service.get("emoji") if service else "⚡")
    unit_label = order.get("unit_label") or (service.get("unit_label") if service else "world(s)")
    uses_stock = (
        service_uses_stock(service)
        if service is not None
        else bool(order.get("uses_stock", True))
    )
    category = (
        str(service.get("category"))
        if service is not None
        else str(order.get("service_category", CATEGORY_WORLD if uses_stock else CATEGORY_EXTRA))
    )
    category_label = get_category_label(category, uses_stock)

    if status == "pending":
        color = COLOR_PENDING
        status_label = "🟡 PENDING"
    elif status == "in_progress":
        color = COLOR_IN_PROGRESS
        status_label = "🔵 IN PROGRESS"
    elif status == "done":
        color = COLOR_DONE
        status_label = "✅ DONE (Stock Deducted)" if uses_stock else "✅ DONE (Logged to Report)"
    else:
        color = COLOR_CANCELLED
        status_label = "❌ CANCELLED (No Stock Deducted)" if uses_stock else "❌ CANCELLED (Logged to Report)"

    embed = discord.Embed(
        title=f"📋 Order {order['order_code']} — {emoji} {order['service_name']}",
        color=color,
        timestamp=now_local(),
    )
    embed.add_field(name="📌 Status", value=f"**{status_label}**", inline=True)
    embed.add_field(name="🏷️ Category", value=category_label, inline=True)
    embed.add_field(
        name="🧑 Client",
        value=f"<@{order['user_id']}> (`{order.get('user_tag', 'unknown')}`)",
        inline=False,
    )
    embed.add_field(name="👤 GrowID", value=f"```{order['growid']}```", inline=True)
    embed.add_field(name="📦 Quantity", value=f"```{order['quantity']} {unit_label}```", inline=True)

    if service is not None and uses_stock:
        avail = get_available_stock(service)
        total = int(service.get("stock", 0))
        reserved = int(service.get("reserved", 0))
        embed.add_field(
            name="📊 Service Stock",
            value=f"Available: `{avail}` • Reserved: `{reserved}` • Total: `{total}`",
            inline=False,
        )

    if order.get("meeting_world"):
        embed.add_field(name="🌍 Meeting World", value=f"```{order['meeting_world']}```", inline=False)
    if order.get("admin_note"):
        embed.add_field(name="📝 Admin Note", value=order["admin_note"], inline=False)
    if order.get("claimed_by_id"):
        embed.add_field(
            name="👮 Confirmed By",
            value=f"<@{order['claimed_by_id']}> (`{order.get('claimed_by_name', '')}`)",
            inline=True,
        )
    if order.get("closed_by_id"):
        action_word = "Completed By" if status == "done" else "Cancelled By"
        embed.add_field(
            name=f"🏁 {action_word}",
            value=f"<@{order['closed_by_id']}> (`{order.get('closed_by_name', '')}`)",
            inline=True,
        )
    if status == "cancelled" and order.get("cancel_reason"):
        embed.add_field(name="💬 Cancel Reason", value=order["cancel_reason"], inline=False)

    created_ts = int(order.get("created_at") or 0)
    timeline_parts = []
    if created_ts:
        timeline_parts.append(f"Created: <t:{created_ts}:R>")
    if order.get("confirmed_at"):
        timeline_parts.append(f"Confirmed: <t:{int(order['confirmed_at'])}:R>")
    if order.get("closed_at"):
        timeline_parts.append(f"Closed: <t:{int(order['closed_at'])}:R>")
    if timeline_parts:
        embed.add_field(name="🕒 Timeline", value=" • ".join(timeline_parts), inline=False)

    embed.set_footer(text=f"{FOOTER_TEXT} • Admin Order Queue")
    return embed


def build_stock_overview_embed(services: dict[str, dict[str, Any]]) -> discord.Embed:
    """Admin overview embed listing World Services stock counts and Extra Services status."""
    embed = discord.Embed(
        title="📦 Zai Service — Live Stock Overview",
        color=COLOR_BRAND,
        timestamp=now_local(),
    )
    if not services:
        embed.description = "No services configured yet. Run `/setup_server` or `/service add`."
        embed.set_footer(text=FOOTER_TEXT)
        return embed

    stocked_lines: list[str] = []
    extra_count = 0
    quest_count = 0
    for slug, svc in services.items():
        if not service_uses_stock(svc):
            if svc.get("category") == CATEGORY_QUEST:
                quest_count += 1
            else:
                extra_count += 1
            continue
        emoji = svc.get("emoji") or "🌍"
        name = svc.get("name") or slug
        avail = get_available_stock(svc)
        reserved = int(svc.get("reserved", 0))
        total = int(svc.get("stock", 0))
        unit = svc.get("unit_label") or "world(s)"
        enabled = bool(svc.get("enabled", True))
        ch_id = svc.get("channel_id")
        ch_mention = f"<#{ch_id}>" if ch_id else "`unlinked`"
        status_dot = "🟢" if (enabled and avail > 0) else ("⏸️" if not enabled else "🔴")
        stocked_lines.append(
            f"{status_dot} {emoji} **{name}** ({ch_mention})\n"
            f"┗ Available: **`{avail}`** • Reserved: `{reserved}` • Total: `{total}` {unit}"
        )

    embed.add_field(
        name="🌍 World Services (With Stock)",
        value="\n\n".join(stocked_lines) if stocked_lines else "No stocked services configured.",
        inline=False,
    )
    if extra_count or quest_count:
        embed.add_field(
            name="✨ Extra & 🎯 Quest Services (No Stock)",
            value=(
                f"`{extra_count}` Extra Service(s) and `{quest_count}` Quest Service(s) active without stock limits — "
                "view **`#service-reports`** or run **`/report`** for full fulfillment totals across all categories."
            ),
            inline=False,
        )

    embed.set_footer(text=f"{FOOTER_TEXT} • Available = Total - Reserved")
    return embed


def build_order_log_embed(
    order: dict[str, Any],
    service: dict[str, Any] | None = None,
    *,
    stock_before: int | None = None,
    stock_after: int | None = None,
) -> discord.Embed:
    """Chronological audit log embed posted to #order-logs on every Done or Cancelled order."""
    status = order.get("status", "done")
    is_done = status == "done"
    emoji = order.get("service_emoji") or (service.get("emoji") if service else "⚡")
    unit_label = order.get("unit_label") or (service.get("unit_label") if service else "world(s)")
    uses_stock = (
        service_uses_stock(service)
        if service is not None
        else bool(order.get("uses_stock", True))
    )
    category = (
        str(service.get("category"))
        if service is not None
        else str(order.get("service_category", CATEGORY_WORLD if uses_stock else CATEGORY_EXTRA))
    )
    cat_label = get_category_label(category, uses_stock)

    embed = discord.Embed(
        title=f"{'✅ Order Done' if is_done else '❌ Order Cancelled'} — {order['order_code']}",
        color=COLOR_DONE if is_done else COLOR_CANCELLED,
        timestamp=now_local(),
    )
    embed.add_field(name="🛠️ Service", value=f"{emoji} **{order['service_name']}**", inline=True)
    embed.add_field(name="🏷️ Category", value=cat_label, inline=True)
    embed.add_field(name="📦 Quantity", value=f"`{order['quantity']} {unit_label}`", inline=True)
    embed.add_field(
        name="🧑 Client",
        value=f"<@{order['user_id']}> (`{order.get('user_tag', 'unknown')}`)",
        inline=True,
    )
    embed.add_field(name="👤 GrowID", value=f"`{order['growid']}`", inline=True)
    if order.get("meeting_world"):
        embed.add_field(name="🌍 Meeting World", value=f"`{order['meeting_world']}`", inline=True)

    if uses_stock and stock_before is not None and stock_after is not None:
        if is_done:
            stock_txt = f"Total: `{stock_before}` ➔ **`{stock_after}`** (`-{order['quantity']}`)"
        else:
            stock_txt = f"Total: `{stock_after}` *(No stock deducted — reserved released)*"
        embed.add_field(name="📊 Stock Impact", value=stock_txt, inline=False)

    if not is_done and order.get("cancel_reason"):
        embed.add_field(name="💬 Cancel Reason", value=order["cancel_reason"], inline=False)

    if order.get("closed_by_id"):
        label = "Completed By" if is_done else "Cancelled By"
        embed.add_field(
            name=f"👮 {label}",
            value=f"<@{order['closed_by_id']}> (`{order.get('closed_by_name', '')}`)",
            inline=False,
        )

    embed.set_footer(text=f"{FOOTER_TEXT} • Order Audit Log")
    return embed


def build_stock_log_embed(
    *,
    service: dict[str, Any],
    action: str,
    amount: int,
    old_total: int,
    new_total: int,
    admin_id: int,
    admin_name: str,
    reason: str | None = None,
) -> discord.Embed:
    """Audit log embed posted to #order-logs on /stock restock, deduct, or set."""
    emoji = service.get("emoji") or "🌍"
    unit = service.get("unit_label") or "world(s)"
    avail = get_available_stock(service)
    reserved = int(service.get("reserved", 0))

    if action == "restock":
        title = f"📈 Stock Restocked — {emoji} {service['name']}"
        change_txt = f"`+{amount}` {unit}"
        color = COLOR_AVAILABLE
    elif action == "deduct":
        title = f"📉 Manual Stock Deduction — {emoji} {service['name']}"
        change_txt = f"`-{amount}` {unit}"
        color = COLOR_PENDING
    else:
        title = f"⚙️ Stock Set — {emoji} {service['name']}"
        change_txt = f"Set to `{new_total}` {unit}"
        color = COLOR_BRAND

    embed = discord.Embed(title=title, color=color, timestamp=now_local())
    embed.add_field(name="🔄 Change", value=change_txt, inline=True)
    embed.add_field(name="📊 Total Stock", value=f"`{old_total}` ➔ **`{new_total}`**", inline=True)
    embed.add_field(name="🟢 Available Now", value=f"**`{avail}`** (Reserved: `{reserved}`)", inline=True)
    if reason:
        embed.add_field(name="📝 Reason", value=reason, inline=False)
    embed.add_field(name="👮 Admin", value=f"<@{admin_id}> (`{admin_name}`)", inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT} • Stock Audit Log")
    return embed


def format_stars(rating: int) -> str:
    r = max(1, min(5, int(rating)))
    return "⭐" * r + "☆" * (5 - r)


def build_trust_board_embed(state: dict[str, Any]) -> discord.Embed:
    """Live pinned Trust & Rating Summary Board inside #reviews-and-ratings."""
    stats = state.get("review_stats", {})
    total = int(stats.get("total", 0))
    rating_sum = int(stats.get("sum", 0))
    counts = stats.get("counts", {})

    if total > 0:
        avg = rating_sum / total
        avg_stars = format_stars(round(avg))
        headline = f"{avg_stars} **{avg:.2f} / 5.00** *(from `{total}` Verified Review{'s' if total != 1 else ''})*"
    else:
        headline = "☆☆☆☆☆ **No reviews yet** — Be the first verified client to leave a rating!"

    bar_lines: list[str] = []
    for star in (5, 4, 3, 2, 1):
        cnt = int(counts.get(str(star), 0))
        pct = int(round((cnt / total) * 100)) if total > 0 else 0
        filled = round(pct / 10)
        bar = "█" * filled + "░" * (10 - filled)
        bar_lines.append(f"`{star}★` `{bar}` **{cnt}** ({pct}%)")

    embed = discord.Embed(
        title="⭐ Zai Service — Verified Reviews & Ratings",
        description=(
            f"{headline}\n\n"
            "Every review posted below comes from a **Verified Buyer** or a **Completed Order** to keep our ratings 100% authentic and trustworthy."
        ),
        color=COLOR_AVAILABLE if total == 0 or (rating_sum / total) >= 4.0 else COLOR_PENDING,
        timestamp=now_local(),
    )
    embed.add_field(name="📊 Rating Breakdown", value="\n".join(bar_lines), inline=False)
    embed.add_field(
        name="✍️ How to Leave a Review",
        value=(
            "• Click **`⭐ Rate Your Service`** directly inside your **Order Completed DM**, **OR**\n"
            "• Click **`⭐ Leave a Review`** below *(available to Verified Buyers)*."
        ),
        inline=False,
    )
    embed.set_footer(text=f"{FOOTER_TEXT} • Verified Client Reviews")
    return embed


def build_review_card_embed(review: dict[str, Any]) -> discord.Embed:
    """Individual verified review card posted into #reviews-and-ratings."""
    rating = max(1, min(5, int(review.get("rating", 5))))
    stars = format_stars(rating)
    if rating >= 4:
        color = COLOR_DONE
    elif rating == 3:
        color = COLOR_PENDING
    else:
        color = COLOR_CANCELLED

    order_code = review.get("order_code")
    badge = f"✅ Verified Order (`{order_code}`)" if order_code else "🛒 Verified Buyer"
    service_name = review.get("service_name") or "Zai Service"
    comment = (review.get("comment") or "").strip()

    embed = discord.Embed(
        title=f"{stars}  ({rating}/5)",
        description=f"> {comment}",
        color=color,
        timestamp=now_local(),
    )
    embed.add_field(
        name="🧑 Client",
        value=f"<@{review['user_id']}> (`{review.get('user_tag', 'buyer')}`)",
        inline=True,
    )
    embed.add_field(name="🛠️ Service", value=f"**{service_name}**", inline=True)
    embed.add_field(name="🛡️ Verification", value=badge, inline=True)
    embed.set_footer(text=f"{FOOTER_TEXT} • Trusted Review")
    return embed


def build_public_receipt_embed(
    order: dict[str, Any],
    service: dict[str, Any] | None = None,
) -> discord.Embed:
    """Public verified transaction receipt posted in #receipt-order when an order is marked Done."""
    emoji = order.get("service_emoji") or (service.get("emoji") if service else "⚡")
    unit_label = order.get("unit_label") or (service.get("unit_label") if service else "world(s)")
    uses_stock = (
        service_uses_stock(service)
        if service is not None
        else bool(order.get("uses_stock", True))
    )
    category = (
        str(service.get("category"))
        if service is not None
        else str(order.get("service_category", CATEGORY_WORLD if uses_stock else CATEGORY_EXTRA))
    )
    cat_label = get_category_label(category, uses_stock).replace(" (No Stock)", "")
    closed_ts = int(order.get("closed_at") or 0)

    embed = discord.Embed(
        title=f"🧾 Verified Order Receipt — {order['order_code']}",
        description="✅ **Transaction Completed** — Verified by Zai Service.",
        color=COLOR_DONE,
        timestamp=now_local(),
    )
    embed.add_field(name="🛠️ Service", value=f"{emoji} **{order['service_name']}**", inline=True)
    embed.add_field(name="🏷️ Category", value=cat_label, inline=True)
    embed.add_field(name="📦 Quantity", value=f"`{order['quantity']} {unit_label}`", inline=True)
    embed.add_field(name="🧑 Client", value=f"<@{order['user_id']}>", inline=True)
    embed.add_field(name="👤 GrowID", value=f"`{order['growid']}`", inline=True)
    if order.get("closed_by_name"):
        embed.add_field(name="👮 Handled By", value=f"`{order['closed_by_name']}`", inline=True)
    if closed_ts:
        embed.add_field(name="🕒 Completed", value=f"<t:{closed_ts}:F>", inline=False)
    embed.set_footer(text=f"{FOOTER_TEXT} • Verified Completed Transaction")
    return embed
