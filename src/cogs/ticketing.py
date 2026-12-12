"""
Client-side Service Ticketing Cog for Zai Service.
- Persistent per-service Order button (DynamicItem -> survives restarts forever)
- Supports BOTH:
  - World Services (uses_stock=True): enforces stock & soft reservations
  - Extra Services (uses_stock=False): open whenever enabled, no stock cap
- Minimal client modal (GrowID + Quantity)
- 10-minute per-service cooldown per user
- DM receipt verification before committing order
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from utils.helpers import (
    build_admin_order_embed,
    build_dm_order_received_embed,
    format_cooldown_label,
)
from utils.rate_limiter import safe_send_dm
from utils.storage import get_available_stock, service_uses_stock

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.ticketing")

MAX_NO_STOCK_QUANTITY = 10000


def build_service_panel_view(service: dict[str, Any]) -> discord.ui.View:
    """Build the persistent View attached to a service channel's panel embed."""
    slug = str(service["slug"])
    enabled = bool(service.get("enabled", True))
    uses_stock = service_uses_stock(service)
    available = get_available_stock(service) if uses_stock else 1

    view = discord.ui.View(timeout=None)
    view.add_item(
        OrderServiceButton(
            service_slug=slug,
            available=available,
            enabled=enabled,
            uses_stock=uses_stock,
        )
    )
    return view


class OrderServiceModal(discord.ui.Modal):
    """Minimal modal collecting only GrowID and Quantity."""

    def __init__(
        self,
        bot: ZaiServiceBot,
        service_slug: str,
        service_name: str,
        unit_label: str,
        uses_stock: bool,
        max_available: int | None = None,
    ) -> None:
        title_text = f"Order: {service_name}"[:45]
        super().__init__(title=title_text, timeout=300)
        self.bot = bot
        self.service_slug = service_slug

        self.growid_input = discord.ui.TextInput(
            label="GrowID",
            placeholder="Enter your exact Growtopia GrowID",
            required=True,
            min_length=1,
            max_length=32,
        )
        if uses_stock and max_available is not None:
            qty_label = f"Quantity ({unit_label} — max {max_available})"[:45]
            qty_placeholder = f"Enter a number from 1 to {max_available}"
        else:
            qty_label = f"Quantity ({unit_label})"[:45]
            qty_placeholder = "e.g. 1, 2, 5"

        self.quantity_input = discord.ui.TextInput(
            label=qty_label,
            placeholder=qty_placeholder,
            required=True,
            min_length=1,
            max_length=6,
        )
        self.add_item(self.growid_input)
        self.add_item(self.quantity_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        growid = self.growid_input.value.strip()
        raw_qty = self.quantity_input.value.strip()

        if not growid:
            await interaction.response.send_message(
                "❌ Please enter a valid **GrowID**.",
                ephemeral=True,
            )
            return

        if not raw_qty.isdigit():
            await interaction.response.send_message(
                "❌ **Quantity** must be a whole number (e.g., `1`, `2`, `5`).",
                ephemeral=True,
            )
            return

        quantity = int(raw_qty)
        if quantity <= 0:
            await interaction.response.send_message(
                "❌ **Quantity** must be at least `1`.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        admin_channel_id = self.bot.store.state.get("admin_orders_channel_id")
        if not admin_channel_id:
            await interaction.followup.send(
                "⚠️ The admin order queue channel isn't configured yet. Please notify a server admin.",
                ephemeral=True,
            )
            return

        admin_channel = self.bot.get_channel(int(admin_channel_id))
        if admin_channel is None:
            try:
                admin_channel = await self.bot.fetch_channel(int(admin_channel_id))
            except Exception:
                admin_channel = None

        if not isinstance(admin_channel, discord.TextChannel):
            await interaction.followup.send(
                "⚠️ Could not access the admin order queue channel. Please notify a server admin.",
                ephemeral=True,
            )
            return

        prev_cooldown_expiry = 0.0
        allocated_order: dict[str, Any] | None = None
        svc_snapshot: dict[str, Any] | None = None
        uses_stock = True

        async with self.bot.store.lock:
            svc = self.bot.store.get_service(self.service_slug)
            if not svc:
                await interaction.followup.send(
                    "❌ This service is no longer available.",
                    ephemeral=True,
                )
                return

            if not svc.get("enabled", True):
                await interaction.followup.send(
                    f"⏸️ **{svc['name']}** is currently closed. Please check back later.",
                    ephemeral=True,
                )
                return

            now = time.time()
            expires_at = self.bot.store.get_cooldown_expiry(interaction.user.id, self.service_slug)
            if now < expires_at:
                exp_ts = int(expires_at)
                cd_label = format_cooldown_label(self.bot.order_cooldown_seconds)
                await interaction.followup.send(
                    f"⏳ **Cooldown Active!** You can order **{svc['name']}** again <t:{exp_ts}:R> (at <t:{exp_ts}:T>).\n"
                    f"*(There is a {cd_label} cooldown per service.)*",
                    ephemeral=True,
                )
                return

            uses_stock = service_uses_stock(svc)
            if uses_stock:
                available = get_available_stock(svc)
                if available <= 0:
                    await interaction.followup.send(
                        f"🔴 **{svc['name']}** is currently **Out of Stock**! Please wait for a restock.",
                        ephemeral=True,
                    )
                    return
                if quantity > available:
                    unit_label = svc.get("unit_label", "world(s)")
                    await interaction.followup.send(
                        f"❌ Only **`{available}` {unit_label}** available right now for **{svc['name']}**. "
                        f"Please enter `{available}` or less.",
                        ephemeral=True,
                    )
                    return
            elif quantity > MAX_NO_STOCK_QUANTITY:
                await interaction.followup.send(
                    f"❌ Quantity must be `{MAX_NO_STOCK_QUANTITY}` or less.",
                    ephemeral=True,
                )
                return

            prev_cooldown_expiry = expires_at
            allocated_order = self.bot.store.allocate_order_locked(
                service_slug=self.service_slug,
                user_id=interaction.user.id,
                user_tag=str(interaction.user),
                growid=growid,
                quantity=quantity,
                cooldown_seconds=self.bot.order_cooldown_seconds,
            )
            svc_snapshot = self.bot.store.snapshot_service(self.service_slug)

        # Verify client DM delivery BEFORE finalizing the ticket
        assert allocated_order is not None and svc_snapshot is not None
        dm_embed = build_dm_order_received_embed(allocated_order, svc_snapshot)
        dm_ok, dm_err = await safe_send_dm(self.bot, interaction.user.id, embed=dm_embed)

        if not dm_ok:
            async with self.bot.store.lock:
                oid_str = str(allocated_order["id"])
                self.bot.store.state["orders"].pop(oid_str, None)
                if self.bot.store.state.get("next_order_num") == allocated_order["id"] + 1:
                    self.bot.store.state["next_order_num"] = allocated_order["id"]
                if prev_cooldown_expiry > 0:
                    cd_key = self.bot.store.cooldown_key(interaction.user.id, self.service_slug)
                    self.bot.store.state["cooldowns"][cd_key] = prev_cooldown_expiry
                else:
                    self.bot.store.clear_cooldown(interaction.user.id, self.service_slug)
                self.bot.store.reconcile_reservations()

            if dm_err == "dm_closed":
                await interaction.followup.send(
                    "❌ **Couldn't send you a Direct Message!**\n"
                    "Please enable **Direct Messages** for this server (*Server Name → Privacy Settings → Direct Messages*) "
                    "so our admins can send your receipt and Meeting World, then click **Order Service** again.\n"
                    "*(No cooldown or stock was used.)*",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(
                    "⚠️ Discord couldn't deliver your confirmation DM right now. Please try again in a moment.\n"
                    "*(No cooldown or stock was used.)*",
                    ephemeral=True,
                )
            return

        # Post interactive Order Card to private #admin-orders queue
        from cogs.admin_orders import build_admin_order_view  # local import avoids circular dependency

        admin_embed = build_admin_order_embed(allocated_order, svc_snapshot)
        admin_view = build_admin_order_view(allocated_order)

        try:
            admin_msg = await admin_channel.send(embed=admin_embed, view=admin_view)
        except discord.HTTPException as exc:
            logger.error("Failed to post admin order card for %s: %s", allocated_order["order_code"], exc)
            async with self.bot.store.lock:
                self.bot.store.state["orders"].pop(str(allocated_order["id"]), None)
                self.bot.store.clear_cooldown(interaction.user.id, self.service_slug)
                self.bot.store.reconcile_reservations()
            await interaction.followup.send(
                "⚠️ Something went wrong posting your order to the admin queue. Please notify an admin and try again.",
                ephemeral=True,
            )
            return

        async with self.bot.store.lock:
            live_order = self.bot.store.get_order(allocated_order["id"])
            if live_order is not None:
                live_order["admin_channel_id"] = admin_channel.id
                live_order["admin_message_id"] = admin_msg.id
            await self.bot.store.save_locked()

        # Only need to edit the client panel & stock control board if this service displays live stock
        if uses_stock:
            self.bot.panel_refresher.schedule(self.service_slug)
            self.bot.stock_refresher.schedule()
        self.bot.report_refresher.schedule()

        unit_label = allocated_order.get("unit_label", "world(s)")
        await interaction.followup.send(
            f"✅ **Order `{allocated_order['order_code']}` Received!**\n"
            f"• **Service:** {allocated_order['service_emoji']} {allocated_order['service_name']}\n"
            f"• **GrowID:** `{allocated_order['growid']}`\n"
            f"• **Quantity:** `{allocated_order['quantity']} {unit_label}`\n\n"
            "📬 Check your **Direct Messages** for your receipt—we'll DM you the **Meeting World** as soon as an admin confirms!",
            ephemeral=True,
        )


class OrderServiceButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:order:(?P<slug>[a-z0-9-]+)",
):
    """Persistent Order button rendered on every service channel panel."""

    def __init__(
        self,
        service_slug: str,
        available: int = 1,
        enabled: bool = True,
        uses_stock: bool = True,
    ) -> None:
        if not enabled:
            label = "Service Closed"
            style = discord.ButtonStyle.secondary
            emoji = "⏸️"
            disabled = True
        elif uses_stock and available <= 0:
            label = "Out of Stock"
            style = discord.ButtonStyle.danger
            emoji = "🔴"
            disabled = True
        else:
            label = "Order Service"
            style = discord.ButtonStyle.success
            emoji = "🛒"
            disabled = False

        super().__init__(
            discord.ui.Button(
                label=label,
                style=style,
                emoji=emoji,
                disabled=disabled,
                custom_id=f"zai:order:{service_slug}",
            )
        )
        self.service_slug = service_slug

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> OrderServiceButton:
        return cls(service_slug=match.group("slug"))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]

        spam_wait = bot.button_guard.check(interaction.user.id, f"order:{self.service_slug}")
        if spam_wait > 0:
            await interaction.response.send_message(
                f"⏳ Slow down! Please wait `{spam_wait:.1f}s` before clicking again.",
                ephemeral=True,
            )
            return

        async with bot.store.lock:
            svc = bot.store.snapshot_service(self.service_slug)
            expires_at = bot.store.get_cooldown_expiry(interaction.user.id, self.service_slug)

        if not svc:
            await interaction.response.send_message(
                "❌ This service is no longer active.",
                ephemeral=True,
            )
            return

        if not svc.get("enabled", True):
            await interaction.response.send_message(
                f"⏸️ **{svc['name']}** is currently closed. Please check back later!",
                ephemeral=True,
            )
            return

        uses_stock = service_uses_stock(svc)
        available: int | None = None
        if uses_stock:
            available = get_available_stock(svc)
            if available <= 0:
                await interaction.response.send_message(
                    f"🔴 **{svc['name']}** is currently **Out of Stock**! Please wait for an admin to restock.",
                    ephemeral=True,
                )
                return

        now = time.time()
        if now < expires_at:
            exp_ts = int(expires_at)
            cd_label = format_cooldown_label(bot.order_cooldown_seconds)
            await interaction.response.send_message(
                f"⏳ **Cooldown Active!** You can request **{svc['name']}** again <t:{exp_ts}:R> (at <t:{exp_ts}:T>).\n"
                f"*(Each service has a {cd_label} cooldown per user.)*",
                ephemeral=True,
            )
            return

        modal = OrderServiceModal(
            bot=bot,
            service_slug=self.service_slug,
            service_name=svc["name"],
            unit_label=svc.get("unit_label", "world(s)"),
            uses_stock=uses_stock,
            max_available=available,
        )
        await interaction.response.send_modal(modal)


class TicketingCog(commands.Cog):
    """Registers the client ticketing system."""

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(TicketingCog(bot))
