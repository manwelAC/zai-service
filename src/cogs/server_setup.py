"""
Server Setup & Dynamic Service Management Cog for Zai Service.
- /setup_server: One-click idempotent provisioning & migration of:
  - 🌍 • World Services (3 stocked channels)
  - ✨ • Extra Services (10 no-stock channels, included in /report)
  - 🔒 • Admin (#admin-orders) & @Zai Service Staff role
- /service add|edit|remove|refresh: Manage services dynamically without touching code.
- /set_admin_channel, /set_admin_role, /sync
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from cogs.roles import ensure_server_roles
from cogs.stock_manager import service_slug_autocomplete
from utils.helpers import (
    COLOR_BRAND,
    FOOTER_TEXT,
    is_service_admin,
    now_local,
    slugify_service,
)
from utils.storage import (
    CATEGORY_EXTRA,
    CATEGORY_QUEST,
    CATEGORY_WORLD,
    DEFAULT_SERVICES,
    RETIRED_SERVICE_SLUGS,
)

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.setup")


async def _find_or_create_category(
    guild: discord.Guild,
    saved_id: int | None,
    name: str,
    fallback_names: tuple[str, ...] = (),
    overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] | None = None,
) -> discord.CategoryChannel:
    if saved_id:
        existing = guild.get_channel(int(saved_id))
        if isinstance(existing, discord.CategoryChannel):
            if existing.name != name:
                try:
                    await existing.edit(name=name, reason="Zai Service category rename")
                except discord.HTTPException as exc:
                    logger.warning("Could not rename category %s: %s", existing.id, exc)
            return existing

    candidates = (name.lower(), *(n.lower() for n in fallback_names))
    for cat in guild.categories:
        if cat.name.lower() in candidates:
            if cat.name != name:
                try:
                    await cat.edit(name=name, reason="Zai Service category rename")
                except discord.HTTPException as exc:
                    logger.warning("Could not rename category %s: %s", cat.id, exc)
            return cat

    return await guild.create_category(name=name, overwrites=overwrites or {}, reason="Zai Service setup")


async def _find_or_create_text_channel(
    guild: discord.Guild,
    saved_id: int | None,
    name: str,
    category: discord.CategoryChannel | None,
    overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite],
    topic: str = "",
) -> discord.TextChannel:
    existing_ch: discord.TextChannel | None = None
    if saved_id:
        ch = guild.get_channel(int(saved_id))
        if isinstance(ch, discord.TextChannel):
            existing_ch = ch

    if existing_ch is None:
        for ch in guild.text_channels:
            if ch.name.lower() == name.lower():
                existing_ch = ch
                break

    if existing_ch is not None:
        needs_edit = (
            (category is not None and existing_ch.category_id != category.id)
            or (topic and existing_ch.topic != topic)
        )
        if needs_edit:
            try:
                await existing_ch.edit(
                    category=category,
                    topic=topic or existing_ch.topic,
                    overwrites=overwrites,
                    reason="Zai Service channel sync",
                )
            except discord.HTTPException as exc:
                logger.warning("Could not update channel #%s: %s", existing_ch.name, exc)
        return existing_ch

    return await guild.create_text_channel(
        name=name,
        category=category,
        overwrites=overwrites,
        topic=topic,
        reason="Zai Service setup",
    )


def _build_service_channel_overwrites(
    guild: discord.Guild,
    staff_roles: list[discord.Role],
) -> dict[discord.Role | discord.Member, discord.PermissionOverwrite]:
    """Clients can view & click Order button, but cannot chat/clutter the service channel."""
    overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            add_reactions=False,
            create_public_threads=False,
            create_private_threads=False,
        ),
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            manage_messages=True,
            read_message_history=True,
        )
    for role in staff_roles:
        overwrites[role] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_messages=True,
            read_message_history=True,
        )
    return overwrites


def _build_admin_channel_overwrites(
    guild: discord.Guild,
    staff_roles: list[discord.Role],
    *,
    read_only_for_staff: bool = False,
) -> dict[discord.Role | discord.Member, discord.PermissionOverwrite]:
    """Private admin channel hidden from @everyone, accessible to Owner/Admin/Staff roles."""
    overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
    }
    if guild.me:
        overwrites[guild.me] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            embed_links=True,
            manage_messages=True,
            read_message_history=True,
        )
    for role in staff_roles:
        if read_only_for_staff:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=False,
                add_reactions=False,
            )
        else:
            overwrites[role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
            )
    return overwrites


class ServerSetupCog(commands.Cog):
    """Server provisioning and dynamic service catalog commands."""

    service_group = app_commands.Group(
        name="service",
        description="Add, edit, remove, or refresh Zai Service channels (Admin only)",
    )

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="setup_server",
        description="Create/migrate World Services, Extra Services, private #admin-orders & live panels",
    )
    async def setup_server(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild

        # 1. Ensure all 5 Zai Service roles exist & are ordered cleanly
        roles_map = await ensure_server_roles(guild, self.bot, assign_defaults=True)
        owner_role = roles_map.get("owner_role_id")
        full_admin_role = roles_map.get("full_admin_role_id")
        staff_role = roles_map.get("admin_role_id")
        privileged_roles = [r for r in (owner_role, full_admin_role, staff_role) if r is not None]

        # 2. Reuse/rename or create categories
        world_cat = await _find_or_create_category(
            guild,
            self.bot.store.state.get("world_services_category_id"),
            "🌍 • World Services",
            fallback_names=("⚡ • Services", "World Services"),
        )
        extra_cat = await _find_or_create_category(
            guild,
            self.bot.store.state.get("extra_services_category_id"),
            "✨ • Extra Services",
            fallback_names=("Extra Services",),
        )
        quest_cat = await _find_or_create_category(
            guild,
            self.bot.store.state.get("quest_services_category_id"),
            "🎯 • Quest Services",
            fallback_names=("Quest Services", "Quest Service"),
        )
        trusted_cat = await _find_or_create_category(
            guild,
            self.bot.store.state.get("trusted_category_id"),
            "⭐ • Trusted & Reviews",
            fallback_names=("Trusted", "Trusted & Reviews", "Reviews"),
        )
        admin_overwrites = _build_admin_channel_overwrites(guild, privileged_roles)
        admin_cat = await _find_or_create_category(
            guild,
            self.bot.store.state.get("admin_category_id"),
            "🔒 • Admin",
            overwrites=admin_overwrites,
        )

        # 3. Reuse or create private admin channels (#admin-orders, #service-reports, #order-logs)
        admin_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("admin_orders_channel_id"),
            "admin-orders",
            admin_cat,
            overwrites=admin_overwrites,
            topic="Private Zai Service order queue — Confirm meeting worlds, mark Done, or Cancel orders here.",
        )
        await asyncio.sleep(0.35)

        report_overwrites = _build_admin_channel_overwrites(
            guild,
            privileged_roles,
            read_only_for_staff=True,
        )
        report_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("report_channel_id"),
            "service-reports",
            admin_cat,
            overwrites=report_overwrites,
            topic="Live auto-updating fulfillment report board across all World Services & Extra Services.",
        )
        await asyncio.sleep(0.35)

        logs_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("order_logs_channel_id"),
            "order-logs",
            admin_cat,
            overwrites=report_overwrites,
            topic="Chronological audit log of all Done/Cancelled orders (World & Extra Services) and stock updates.",
        )
        await asyncio.sleep(0.35)

        stock_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("stock_channel_id"),
            "stock-control",
            admin_cat,
            overwrites=report_overwrites,
            topic="Live stock control panel — click Restock, Manual Deduct, or Set Stock for World Services.",
        )
        await asyncio.sleep(0.35)

        # 4. Clean up retired legacy channels (e.g. #auto-water-world) if they have no active orders
        cleaned_retired: list[str] = []
        for retired_slug in RETIRED_SERVICE_SLUGS:
            has_active = any(
                o.get("service_slug") == retired_slug and o.get("status") in {"pending", "in_progress"}
                for o in self.bot.store.state.get("orders", {}).values()
            )
            if has_active:
                continue

            old_svc = self.bot.store.get_service(retired_slug)
            old_ch: discord.TextChannel | None = None
            if old_svc and old_svc.get("channel_id"):
                ch_obj = guild.get_channel(int(old_svc["channel_id"]))
                if isinstance(ch_obj, discord.TextChannel):
                    old_ch = ch_obj
            if old_ch is None:
                for ch_obj in guild.text_channels:
                    if ch_obj.name.lower() == retired_slug:
                        old_ch = ch_obj
                        break

            if old_ch is not None:
                try:
                    await old_ch.delete(reason="Retired service channel during Zai Service migration")
                    cleaned_retired.append(f"`#{retired_slug}`")
                    await asyncio.sleep(0.35)
                except discord.HTTPException as exc:
                    logger.warning("Could not delete retired channel #%s: %s", retired_slug, exc)

            async with self.bot.store.lock:
                self.bot.store.state["services"].pop(retired_slug, None)

        # 5. Provision Trusted & Reviews channels + World (3), Extra (10), and Quest (12) Services
        svc_overwrites = _build_service_channel_overwrites(guild, privileged_roles)

        reviews_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("reviews_channel_id"),
            "reviews-and-ratings",
            trusted_cat,
            overwrites=svc_overwrites,
            topic="⭐ Verified client ratings & comments for Zai Service — Click 'Leave a Review' or rate from your DM!",
        )
        await asyncio.sleep(0.35)

        vouches_overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=True,
                attach_files=True,
                embed_links=True,
            ),
        }
        vouches_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("vouches_channel_id"),
            "vouches",
            trusted_cat,
            overwrites=vouches_overwrites,
            topic="⭐ Drop your vouches & trade screenshots after completing a service at Zai Service!",
        )
        await asyncio.sleep(0.35)

        receipt_channel = await _find_or_create_text_channel(
            guild,
            self.bot.store.state.get("receipt_channel_id"),
            "receipt-order",
            trusted_cat,
            overwrites=svc_overwrites,
            topic="🧾 Verified completed order receipts automatically posted by Zai Service.",
        )
        await asyncio.sleep(0.35)

        world_mentions: list[str] = []
        extra_mentions: list[str] = []
        quest_mentions: list[str] = []

        async with self.bot.store.lock:
            self.bot.store.state["guild_id"] = guild.id
            self.bot.store.state["world_services_category_id"] = world_cat.id
            self.bot.store.state["extra_services_category_id"] = extra_cat.id
            self.bot.store.state["quest_services_category_id"] = quest_cat.id
            self.bot.store.state["trusted_category_id"] = trusted_cat.id
            self.bot.store.state["reviews_channel_id"] = reviews_channel.id
            self.bot.store.state["vouches_channel_id"] = vouches_channel.id
            self.bot.store.state["receipt_channel_id"] = receipt_channel.id
            self.bot.store.state["admin_category_id"] = admin_cat.id
            self.bot.store.state["admin_orders_channel_id"] = admin_channel.id
            self.bot.store.state["report_channel_id"] = report_channel.id
            self.bot.store.state["order_logs_channel_id"] = logs_channel.id
            self.bot.store.state["stock_channel_id"] = stock_channel.id
            if staff_role:
                self.bot.store.state["admin_role_id"] = staff_role.id

        for tpl in DEFAULT_SERVICES:
            slug = tpl["slug"]
            if tpl["category"] == CATEGORY_WORLD:
                target_cat = world_cat
            elif tpl["category"] == CATEGORY_QUEST:
                target_cat = quest_cat
            else:
                target_cat = extra_cat

            existing_svc = self.bot.store.get_service(slug)
            saved_ch_id = existing_svc.get("channel_id") if existing_svc else None

            ch = await _find_or_create_text_channel(
                guild,
                saved_ch_id,
                slug,
                target_cat,
                overwrites=svc_overwrites,
                topic=f"{tpl['emoji']} {tpl['name']} — {tpl['description']}",
            )

            async with self.bot.store.lock:
                services_map = self.bot.store.state["services"]
                if slug not in services_map:
                    services_map[slug] = {
                        "slug": slug,
                        "name": tpl["name"],
                        "emoji": tpl["emoji"],
                        "category": tpl["category"],
                        "uses_stock": tpl["uses_stock"],
                        "description": tpl["description"],
                        "unit_label": tpl["unit_label"],
                        "price_note": tpl["price_note"],
                        "channel_id": ch.id,
                        "panel_message_id": None,
                        "stock": 0,
                        "reserved": 0,
                        "enabled": True,
                    }
                else:
                    svc = services_map[slug]
                    svc["name"] = tpl["name"]
                    svc["emoji"] = tpl["emoji"]
                    svc["category"] = tpl["category"]
                    svc["uses_stock"] = tpl["uses_stock"]
                    svc["description"] = tpl["description"]
                    svc["unit_label"] = tpl["unit_label"]
                    svc["channel_id"] = ch.id
                    if not tpl["uses_stock"]:
                        svc["stock"] = 0
                        svc["reserved"] = 0

            if tpl["category"] == CATEGORY_WORLD:
                world_mentions.append(f"{tpl['emoji']} {ch.mention}")
            elif tpl["category"] == CATEGORY_QUEST:
                quest_mentions.append(f"{tpl['emoji']} {ch.mention}")
            else:
                extra_mentions.append(f"{tpl['emoji']} {ch.mention}")

            await asyncio.sleep(0.35)

        await self.bot.store.save()

        # 6. Post or refresh all service panels + live #service-reports board
        for tpl in DEFAULT_SERVICES:
            await self.bot.panel_refresher.refresh_now(tpl["slug"], repost_if_missing=True)
            await asyncio.sleep(0.35)

        await self.bot.report_refresher.refresh_now(repost_if_missing=True)
        await self.bot.stock_refresher.refresh_now(repost_if_missing=True)
        await self.bot.reviews_refresher.refresh_now(repost_if_missing=True)

        embed = discord.Embed(
            title="⚡ Zai Service — Server Setup Complete!",
            description="Your **World Services**, **Extra Services**, **Quest Services**, private admin channels, and live panels are ready.",
            color=COLOR_BRAND,
            timestamp=now_local(),
        )
        embed.add_field(
            name="🌍 World Services (With Stock)",
            value="\n".join(world_mentions),
            inline=False,
        )
        embed.add_field(
            name="✨ Extra Services (No Stock • Included in Reports)",
            value="\n".join(extra_mentions),
            inline=False,
        )
        embed.add_field(
            name="🎯 Quest Services (No Stock • Included in Reports)",
            value="\n".join(quest_mentions),
            inline=False,
        )
        embed.add_field(
            name="⭐ Trusted & Reviews",
            value=(
                f"⭐ {reviews_channel.mention} *(Verified Ratings)*\n"
                f"🧾 {receipt_channel.mention} *(Completed Order Receipts)*\n"
                f"💬 {vouches_channel.mention} *(Open Vouches & Proofs)*"
            ),
            inline=False,
        )
        embed.add_field(
            name="🔒 Private Admin Channels",
            value=(
                f"📋 {admin_channel.mention} *(Order Queue)*\n"
                f"📦 {stock_channel.mention} *(Live Stock Control Panel)*\n"
                f"📊 {report_channel.mention} *(Live Report Board)*\n"
                f"🧾 {logs_channel.mention} *(Order & Stock Audit Logs)*"
            ),
            inline=False,
        )
        embed.add_field(
            name="👮 Staff Role",
            value=staff_role.mention if staff_role else "Server Admins only",
            inline=True,
        )
        if cleaned_retired:
            embed.add_field(
                name="🧹 Cleaned Legacy Channels",
                value=", ".join(cleaned_retired),
                inline=False,
            )
        embed.add_field(
            name="➡️ Next Steps",
            value=(
                "• Use **`/stock restock`** to add stocks to **World Services**.\n"
                "• **Extra Services** and **Quest Services** are already **Open for Orders** with no stock limit.\n"
                "• View **`#service-reports`** or run **`/report`** anytime to see totals across all 3 categories!"
            ),
            inline=False,
        )
        embed.set_footer(text=FOOTER_TEXT)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @service_group.command(name="add", description="Add a new service channel & panel dynamically")
    @app_commands.describe(
        name="Display name (e.g. Auto Farm Service)",
        category="World Service (uses stock) or Extra Service (no stock, included in report)",
        emoji="Optional emoji (default: ⚡)",
        description="Short service description shown on the client panel",
        unit_label="Unit label (e.g. world(s), service(s))",
        price_note="Optional rate/price display (e.g. 50 WL / world)",
        initial_stock="Initial stock count (only used for World Services)",
        channel="Optional existing channel (leave blank to auto-create one)",
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name="🌍 World Service (With Stock)", value=CATEGORY_WORLD),
            app_commands.Choice(name="✨ Extra Service (No Stock)", value=CATEGORY_EXTRA),
            app_commands.Choice(name="🎯 Quest Service (No Stock)", value=CATEGORY_QUEST),
        ]
    )
    async def service_add(
        self,
        interaction: discord.Interaction,
        name: str,
        category: str = CATEGORY_EXTRA,
        emoji: str = "⚡",
        description: str = "Click the button below to avail this service.",
        unit_label: str = "world(s)",
        price_note: str = "",
        initial_stock: app_commands.Range[int, 0, 100000] = 0,
        channel: discord.TextChannel | None = None,
    ) -> None:
        if not interaction.guild or not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        slug = slugify_service(name)
        uses_stock = category == CATEGORY_WORLD

        if self.bot.store.get_service(slug):
            await interaction.followup.send(
                f"❌ A service with slug `{slug}` already exists. Use `/service edit` instead.",
                ephemeral=True,
            )
            return

        if channel is None:
            privileged_roles = [
                r
                for k in ("owner_role_id", "full_admin_role_id", "admin_role_id")
                if self.bot.store.state.get(k)
                and (r := guild.get_role(int(self.bot.store.state[k]))) is not None
            ]

            if category == CATEGORY_WORLD:
                cat = await _find_or_create_category(
                    guild,
                    self.bot.store.state.get("world_services_category_id"),
                    "🌍 • World Services",
                )
            elif category == CATEGORY_QUEST:
                cat = await _find_or_create_category(
                    guild,
                    self.bot.store.state.get("quest_services_category_id"),
                    "🎯 • Quest Services",
                )
            else:
                cat = await _find_or_create_category(
                    guild,
                    self.bot.store.state.get("extra_services_category_id"),
                    "✨ • Extra Services",
                )

            overwrites = _build_service_channel_overwrites(guild, privileged_roles)
            channel = await _find_or_create_text_channel(
                guild,
                None,
                slug,
                cat,
                overwrites=overwrites,
                topic=f"{emoji} {name} — {description}",
            )

        async with self.bot.store.lock:
            self.bot.store.state["services"][slug] = {
                "slug": slug,
                "name": name.strip(),
                "emoji": emoji.strip() or "⚡",
                "category": category,
                "uses_stock": uses_stock,
                "description": description.strip(),
                "unit_label": unit_label.strip() or "world(s)",
                "price_note": price_note.strip(),
                "channel_id": channel.id,
                "panel_message_id": None,
                "stock": initial_stock if uses_stock else 0,
                "reserved": 0,
                "enabled": True,
            }
            await self.bot.store.save_locked()

        await self.bot.panel_refresher.refresh_now(slug, repost_if_missing=True)
        if uses_stock:
            self.bot.stock_refresher.schedule()
        self.bot.report_refresher.schedule()
        if uses_stock:
            mode_note = f"initial stock **`{initial_stock}`**"
        elif category == CATEGORY_QUEST:
            mode_note = "**No Stock (Quest Service)**"
        else:
            mode_note = "**No Stock (Extra Service)**"
        await interaction.followup.send(
            f"✅ Created service {emoji} **{name}** (`{slug}`) in {channel.mention} ({mode_note})!",
            ephemeral=True,
        )

    @service_group.command(name="edit", description="Edit a service's display details, stock mode, price, or status")
    @app_commands.describe(
        service="Service to edit",
        name="New display name",
        emoji="New emoji",
        description="New description",
        unit_label="New unit label",
        price_note="New price/rate text (pass 'none' to clear)",
        enabled="Open (True) or temporarily close (False) orders for this service",
        uses_stock="Enable (True) or disable (False) stock tracking for this service",
    )
    @app_commands.autocomplete(service=service_slug_autocomplete)
    async def service_edit(
        self,
        interaction: discord.Interaction,
        service: str,
        name: str | None = None,
        emoji: str | None = None,
        description: str | None = None,
        unit_label: str | None = None,
        price_note: str | None = None,
        enabled: bool | None = None,
        uses_stock: bool | None = None,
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

            if name is not None:
                svc["name"] = name.strip()
            if emoji is not None:
                svc["emoji"] = emoji.strip() or "⚡"
            if description is not None:
                svc["description"] = description.strip()
            if unit_label is not None:
                svc["unit_label"] = unit_label.strip() or "world(s)"
            if price_note is not None:
                svc["price_note"] = "" if price_note.strip().lower() == "none" else price_note.strip()
            if enabled is not None:
                svc["enabled"] = enabled
            if uses_stock is not None:
                svc["uses_stock"] = uses_stock
                svc["category"] = CATEGORY_WORLD if uses_stock else CATEGORY_EXTRA

            await self.bot.store.save_locked()
            display_name = svc["name"]

        self.bot.panel_refresher.schedule(service)
        self.bot.stock_refresher.schedule()
        self.bot.report_refresher.schedule()
        await interaction.followup.send(
            f"✅ Updated **{display_name}** (`{service}`). Client panel will refresh automatically!",
            ephemeral=True,
        )

    @service_group.command(name="remove", description="Remove a service from Zai Service")
    @app_commands.describe(
        service="Service to remove",
        delete_channel="Also delete the Discord channel (default: False)",
    )
    @app_commands.autocomplete(service=service_slug_autocomplete)
    async def service_remove(
        self,
        interaction: discord.Interaction,
        service: str,
        delete_channel: bool = False,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        channel_id_to_delete: int | None = None
        async with self.bot.store.lock:
            svc = self.bot.store.get_service(service)
            if not svc:
                await interaction.followup.send(f"❌ Service `{service}` not found.", ephemeral=True)
                return

            active_orders = [
                o
                for o in self.bot.store.state.get("orders", {}).values()
                if o.get("service_slug") == service and o.get("status") in {"pending", "in_progress"}
            ]
            if active_orders:
                await interaction.followup.send(
                    f"❌ Cannot remove **{svc['name']}** while `{len(active_orders)}` order(s) are still Pending/In Progress. "
                    "Please complete or cancel them first.",
                    ephemeral=True,
                )
                return

            channel_id_to_delete = svc.get("channel_id") if delete_channel else None
            removed_name = svc["name"]
            self.bot.store.state["services"].pop(service, None)
            await self.bot.store.save_locked()

        if channel_id_to_delete and interaction.guild:
            ch = interaction.guild.get_channel(int(channel_id_to_delete))
            if ch:
                try:
                    await ch.delete(reason=f"Removed service {service}")
                except discord.HTTPException as exc:
                    logger.warning("Could not delete channel %s: %s", channel_id_to_delete, exc)

        await interaction.followup.send(
            f"🗑️ Removed service **{removed_name}** (`{service}`).",
            ephemeral=True,
        )

    @service_group.command(name="refresh", description="Refresh (or repost if missing) service panels")
    @app_commands.describe(service="Optional specific service (leave blank to refresh all)")
    @app_commands.autocomplete(service=service_slug_autocomplete)
    async def service_refresh(
        self,
        interaction: discord.Interaction,
        service: str | None = None,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        slugs = [service] if service else list(self.bot.store.state.get("services", {}).keys())
        ok_count = 0
        for slug in slugs:
            if await self.bot.panel_refresher.refresh_now(slug, repost_if_missing=True):
                ok_count += 1
            if len(slugs) > 1:
                await asyncio.sleep(0.35)
        await interaction.followup.send(
            f"✅ Refreshed `{ok_count}/{len(slugs)}` service panel(s).",
            ephemeral=True,
        )

    @app_commands.command(name="set_admin_channel", description="Set the private channel where order cards are posted")
    async def set_admin_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        async with self.bot.store.lock:
            self.bot.store.state["admin_orders_channel_id"] = channel.id
            await self.bot.store.save_locked()

        await interaction.response.send_message(
            f"✅ Admin order queue channel set to {channel.mention}.",
            ephemeral=True,
        )

    @app_commands.command(name="set_report_channel", description="Set the private channel for the live report board")
    async def set_report_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.bot.store.lock:
            self.bot.store.state["report_channel_id"] = channel.id
            self.bot.store.state["report_message_id"] = None
            await self.bot.store.save_locked()

        await self.bot.report_refresher.refresh_now(repost_if_missing=True)
        await self.bot.stock_refresher.refresh_now(repost_if_missing=True)
        await self.bot.reviews_refresher.refresh_now(repost_if_missing=True)
        await interaction.followup.send(
            f"✅ Live report board channel set to {channel.mention} and board posted!",
            ephemeral=True,
        )

    @app_commands.command(name="set_logs_channel", description="Set the private channel for order & stock audit logs")
    async def set_logs_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        async with self.bot.store.lock:
            self.bot.store.state["order_logs_channel_id"] = channel.id
            await self.bot.store.save_locked()

        await interaction.response.send_message(
            f"✅ Order & stock audit logs channel set to {channel.mention}.",
            ephemeral=True,
        )

    @app_commands.command(name="set_stock_channel", description="Set the private channel for the live stock control panel")
    async def set_stock_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.bot.store.lock:
            self.bot.store.state["stock_channel_id"] = channel.id
            self.bot.store.state["stock_message_id"] = None
            await self.bot.store.save_locked()

        await self.bot.stock_refresher.refresh_now(repost_if_missing=True)
        await interaction.followup.send(
            f"✅ Live stock control panel channel set to {channel.mention} and panel posted!",
            ephemeral=True,
        )

    @app_commands.command(name="set_receipt_channel", description="Set the public channel where completed order receipts are posted")
    async def set_receipt_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        async with self.bot.store.lock:
            self.bot.store.state["receipt_channel_id"] = channel.id
            await self.bot.store.save_locked()

        await interaction.response.send_message(
            f"✅ Public completed-order receipt channel set to {channel.mention}.",
            ephemeral=True,
        )

    @app_commands.command(name="set_admin_role", description="Set the staff role allowed to manage orders & stock")
    async def set_admin_role(
        self,
        interaction: discord.Interaction,
        role: discord.Role,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        async with self.bot.store.lock:
            self.bot.store.state["admin_role_id"] = role.id
            await self.bot.store.save_locked()

        await interaction.response.send_message(
            f"✅ Service Staff role set to {role.mention}.",
            ephemeral=True,
        )

    @app_commands.command(name="sync", description="Manually force-sync slash commands to this server (Admin only)")
    async def manual_sync(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        count = await self.bot.sync_commands_smart(force=True, target_guild_id=interaction.guild.id)
        await interaction.followup.send(
            f"✅ Synced `{count}` slash command(s) to **{interaction.guild.name}**.",
            ephemeral=True,
        )


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(ServerSetupCog(bot))
