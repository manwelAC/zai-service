"""
Admin Order Fulfillment Queue Cog for Zai Service.
- Interactive persistent buttons on every Order Card in #admin-orders:
  - Confirm & Set World (Modal -> sets meeting world + DMs client)
  - Mark Done (Deducts stock for World Services, logs to Report for ALL services, DMs client)
  - Cancel Order (Releases 100% reserved stock for World Services, logs to Report for ALL services, DMs client)
- /orders command to view currently active pending/in-progress orders.
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from cogs.reviews import build_dm_rate_order_view
from cogs.roles import grant_verified_buyer_role
from utils.helpers import (
    COLOR_BRAND,
    FOOTER_TEXT,
    build_admin_order_embed,
    build_dm_order_cancelled_embed,
    build_dm_order_confirmed_embed,
    build_dm_order_done_embed,
    build_order_log_embed,
    build_public_receipt_embed,
    is_service_admin,
    now_local,
)
from utils.rate_limiter import post_order_log, post_public_receipt, safe_send_dm
from utils.storage import get_available_stock, service_uses_stock

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.admin_orders")


def build_admin_order_view(order: dict[str, Any]) -> discord.ui.View:
    """Build persistent action buttons matching the order's current lifecycle state."""
    oid = int(order["id"])
    status = order.get("status", "pending")
    view = discord.ui.View(timeout=None)

    if status == "pending":
        view.add_item(ConfirmOrderButton(order_id=oid))
        view.add_item(CancelOrderButton(order_id=oid))
    elif status == "in_progress":
        view.add_item(DoneOrderButton(order_id=oid))
        view.add_item(CancelOrderButton(order_id=oid))
    elif status == "done":
        view.add_item(
            discord.ui.Button(
                label="Order Completed",
                style=discord.ButtonStyle.success,
                emoji="✅",
                disabled=True,
                custom_id=f"zai:closed:{oid}:done",
            )
        )
    else:
        view.add_item(
            discord.ui.Button(
                label="Order Cancelled",
                style=discord.ButtonStyle.secondary,
                emoji="❌",
                disabled=True,
                custom_id=f"zai:closed:{oid}:cancelled",
            )
        )
    return view


async def _edit_admin_card(
    bot: ZaiServiceBot,
    order: dict[str, Any],
    service: dict[str, Any] | None,
    fallback_message: discord.Message | None = None,
) -> None:
    """Update the admin order card message using PartialMessage (1 REST call)."""
    embed = build_admin_order_embed(order, service)
    view = build_admin_order_view(order)

    if fallback_message is not None:
        try:
            await fallback_message.edit(embed=embed, view=view)
            return
        except discord.HTTPException as exc:
            logger.warning("Direct message edit failed for %s: %s", order["order_code"], exc)

    ch_id = order.get("admin_channel_id")
    msg_id = order.get("admin_message_id")
    if not ch_id or not msg_id:
        return

    ch = bot.get_channel(int(ch_id))
    if ch is None:
        try:
            ch = await bot.fetch_channel(int(ch_id))
        except Exception:
            return
    if isinstance(ch, discord.TextChannel):
        try:
            await ch.get_partial_message(int(msg_id)).edit(embed=embed, view=view)
        except discord.HTTPException as exc:
            logger.warning("PartialMessage edit failed for %s: %s", order["order_code"], exc)


class ConfirmWorldModal(discord.ui.Modal):
    """Modal shown to an admin when confirming an order to assign the meeting world."""

    def __init__(
        self,
        bot: ZaiServiceBot,
        order_id: int,
        order_code: str,
        admin_message: discord.Message | None,
    ) -> None:
        super().__init__(title=f"Confirm {order_code} — Set World", timeout=300)
        self.bot = bot
        self.order_id = order_id
        self.admin_message = admin_message

        self.world_input = discord.ui.TextInput(
            label="Meeting World Name",
            placeholder="e.g. ZAIWORLD",
            required=True,
            min_length=1,
            max_length=24,
        )
        self.note_input = discord.ui.TextInput(
            label="Instructions / Note (Optional)",
            placeholder="e.g. Wait at white door / drop locks in donation box",
            required=False,
            max_length=200,
            style=discord.TextStyle.paragraph,
        )
        self.add_item(self.world_input)
        self.add_item(self.note_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        world = self.world_input.value.strip().upper()
        note = self.note_input.value.strip()

        if not world:
            await interaction.response.send_message(
                "❌ Please enter a valid **Meeting World** name.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self.bot.order_locks.get(self.order_id):
            async with self.bot.store.lock:
                order = self.bot.store.get_order(self.order_id)
                if not order:
                    await interaction.followup.send("❌ Order not found.", ephemeral=True)
                    return

                if order.get("status") != "pending":
                    await interaction.followup.send(
                        f"⚠️ Order `{order['order_code']}` is already **`{order['status']}`**.",
                        ephemeral=True,
                    )
                    return

                order["status"] = "in_progress"
                order["meeting_world"] = world
                order["admin_note"] = note or None
                order["claimed_by_id"] = interaction.user.id
                order["claimed_by_name"] = interaction.user.display_name
                order["confirmed_at"] = time.time()

                await self.bot.store.save_locked()
                order_copy = dict(order)
                svc_snapshot = self.bot.store.snapshot_service(order["service_slug"])

            await _edit_admin_card(self.bot, order_copy, svc_snapshot, self.admin_message)
            self.bot.report_refresher.schedule()

            dm_embed = build_dm_order_confirmed_embed(order_copy)
            dm_ok, _ = await safe_send_dm(self.bot, int(order_copy["user_id"]), embed=dm_embed)

            if dm_ok:
                await interaction.followup.send(
                    f"✅ Confirmed **`{order_copy['order_code']}`**! Sent Meeting World **`{world}`** to <@{order_copy['user_id']}> via DM.",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(
                    f"✅ Confirmed **`{order_copy['order_code']}`** with Meeting World **`{world}`**, "
                    f"but **couldn't DM <@{order_copy['user_id']}>** (they may have turned DMs off). Please contact them manually!",
                    ephemeral=True,
                )


class CancelOrderModal(discord.ui.Modal):
    """Modal shown to an admin when cancelling an order (optional reason)."""

    def __init__(
        self,
        bot: ZaiServiceBot,
        order_id: int,
        order_code: str,
        admin_message: discord.Message | None,
    ) -> None:
        super().__init__(title=f"Cancel {order_code}", timeout=300)
        self.bot = bot
        self.order_id = order_id
        self.admin_message = admin_message

        self.reason_input = discord.ui.TextInput(
            label="Cancellation Reason (Optional)",
            placeholder="e.g. Client went offline / requested cancel",
            required=False,
            max_length=200,
            style=discord.TextStyle.paragraph,
        )
        self.add_item(self.reason_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        reason = self.reason_input.value.strip()
        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self.bot.order_locks.get(self.order_id):
            uses_stock = True
            async with self.bot.store.lock:
                order = self.bot.store.get_order(self.order_id)
                if not order:
                    await interaction.followup.send("❌ Order not found.", ephemeral=True)
                    return

                if order.get("status") not in {"pending", "in_progress"}:
                    await interaction.followup.send(
                        f"⚠️ Order `{order['order_code']}` is already closed (`{order['status']}`).",
                        ephemeral=True,
                    )
                    return

                now = time.time()
                order["status"] = "cancelled"
                order["cancel_reason"] = reason or None
                order["closed_by_id"] = interaction.user.id
                order["closed_by_name"] = interaction.user.display_name
                order["closed_at"] = now

                svc = self.bot.store.get_service(order["service_slug"])
                uses_stock = service_uses_stock(svc) if svc is not None else bool(order.get("uses_stock", True))
                stock_now = int(svc.get("stock", 0)) if (svc is not None and uses_stock) else None

                # Always log to permanent report stats (both World & Extra Services)
                self.bot.store.record_order_outcome_locked(
                    service_slug=order["service_slug"],
                    outcome="cancelled",
                    quantity=int(order.get("quantity", 0)),
                    closed_at=now,
                )

                await self.bot.store.save_locked()
                order_copy = dict(order)
                svc_snapshot = self.bot.store.snapshot_service(order["service_slug"])

            await _edit_admin_card(self.bot, order_copy, svc_snapshot, self.admin_message)
            if uses_stock:
                self.bot.panel_refresher.schedule(order_copy["service_slug"])
                self.bot.stock_refresher.schedule()
            self.bot.report_refresher.schedule()

            log_embed = build_order_log_embed(
                order_copy,
                svc_snapshot,
                stock_before=stock_now,
                stock_after=stock_now,
            )
            await post_order_log(self.bot, self.bot.store, log_embed)

            dm_embed = build_dm_order_cancelled_embed(order_copy)
            dm_ok, _ = await safe_send_dm(self.bot, int(order_copy["user_id"]), embed=dm_embed)

            dm_note = "Client notified via DM." if dm_ok else "Could not DM client (DMs closed)."
            if uses_stock and svc_snapshot:
                avail = get_available_stock(svc_snapshot)
                stock_msg = f" **No stock was deducted** (reserved qty released — Available: **`{avail}`**)."
            else:
                stock_msg = " Logged to **`/report`**."

            await interaction.followup.send(
                f"❌ Cancelled **`{order_copy['order_code']}`**!{stock_msg} {dm_note}",
                ephemeral=True,
            )


class ConfirmOrderButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:confirm:(?P<oid>\d+)",
):
    """Admin button to confirm a pending order and enter the meeting world."""

    def __init__(self, order_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Confirm & Set World",
                style=discord.ButtonStyle.primary,
                emoji="🌍",
                custom_id=f"zai:confirm:{order_id}",
            )
        )
        self.order_id = order_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> ConfirmOrderButton:
        return cls(order_id=int(match.group("oid")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        if not is_service_admin(interaction, bot.store.state):
            await interaction.response.send_message(
                "❌ Only **Zai Service Admins** can manage orders.",
                ephemeral=True,
            )
            return

        spam_wait = bot.button_guard.check(interaction.user.id, f"confirm:{self.order_id}")
        if spam_wait > 0:
            await interaction.response.send_message(
                f"⏳ Please wait `{spam_wait:.1f}s`.",
                ephemeral=True,
            )
            return

        order = bot.store.get_order(self.order_id)
        if not order:
            await interaction.response.send_message("❌ Order not found in state.", ephemeral=True)
            return
        if order.get("status") != "pending":
            await interaction.response.send_message(
                f"⚠️ Order `{order['order_code']}` is already **`{order['status']}`**.",
                ephemeral=True,
            )
            return

        modal = ConfirmWorldModal(
            bot=bot,
            order_id=self.order_id,
            order_code=order["order_code"],
            admin_message=interaction.message,
        )
        await interaction.response.send_modal(modal)


class DoneOrderButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:done:(?P<oid>\d+)",
):
    """Admin button to mark an in-progress order Done (deducts stock if stocked + logs to Report)."""

    def __init__(self, order_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Mark Done",
                style=discord.ButtonStyle.success,
                emoji="✅",
                custom_id=f"zai:done:{order_id}",
            )
        )
        self.order_id = order_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> DoneOrderButton:
        return cls(order_id=int(match.group("oid")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        if not is_service_admin(interaction, bot.store.state):
            await interaction.response.send_message(
                "❌ Only **Zai Service Admins** can manage orders.",
                ephemeral=True,
            )
            return

        spam_wait = bot.button_guard.check(interaction.user.id, f"done:{self.order_id}")
        if spam_wait > 0:
            await interaction.response.send_message(
                f"⏳ Please wait `{spam_wait:.1f}s`.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with bot.order_locks.get(self.order_id):
            uses_stock = True
            qty = 0
            async with bot.store.lock:
                order = bot.store.get_order(self.order_id)
                if not order:
                    await interaction.followup.send("❌ Order not found.", ephemeral=True)
                    return

                if order.get("status") != "in_progress":
                    await interaction.followup.send(
                        f"⚠️ Order `{order['order_code']}` cannot be marked done (current status: **`{order['status']}`**).",
                        ephemeral=True,
                    )
                    return

                svc = bot.store.get_service(order["service_slug"])
                qty = max(0, int(order.get("quantity", 0)))
                uses_stock = service_uses_stock(svc) if svc is not None else bool(order.get("uses_stock", True))
                stock_before: int | None = None
                stock_after: int | None = None

                if svc is not None and uses_stock:
                    stock_before = max(0, int(svc.get("stock", 0)))
                    stock_after = max(0, stock_before - qty)
                    svc["stock"] = stock_after

                now = time.time()
                order["status"] = "done"
                order["closed_by_id"] = interaction.user.id
                order["closed_by_name"] = interaction.user.display_name
                order["closed_at"] = now

                # Always log to permanent report stats (both World & Extra Services)
                bot.store.record_order_outcome_locked(
                    service_slug=order["service_slug"],
                    outcome="done",
                    quantity=qty,
                    closed_at=now,
                )

                await bot.store.save_locked()
                order_copy = dict(order)
                svc_snapshot = bot.store.snapshot_service(order["service_slug"])

            await _edit_admin_card(bot, order_copy, svc_snapshot, interaction.message)
            if uses_stock:
                bot.panel_refresher.schedule(order_copy["service_slug"])
                bot.stock_refresher.schedule()
            bot.report_refresher.schedule()

            log_embed = build_order_log_embed(
                order_copy,
                svc_snapshot,
                stock_before=stock_before,
                stock_after=stock_after,
            )
            await post_order_log(bot, bot.store, log_embed)

            receipt_embed = build_public_receipt_embed(order_copy, svc_snapshot)
            await post_public_receipt(bot, bot.store, receipt_embed)

            awarded_buyer = await grant_verified_buyer_role(
                bot,
                interaction.guild_id or bot.store.state.get("guild_id"),
                int(order_copy["user_id"]),
            )

            dm_embed = build_dm_order_done_embed(order_copy)
            dm_view = build_dm_rate_order_view(order_copy)
            dm_ok, _ = await safe_send_dm(
                bot,
                int(order_copy["user_id"]),
                embed=dm_embed,
                view=dm_view,
            )

            dm_note = "Client notified via DM." if dm_ok else "Could not DM client (DMs closed)."
            buyer_note = " Awarded **🛒 Verified Buyer** role!" if awarded_buyer else ""
            if uses_stock and svc_snapshot:
                avail = get_available_stock(svc_snapshot)
                total = int(svc_snapshot.get("stock", 0))
                stock_note = f" Deducted `{qty}` stock (Available: **`{avail}`** / Total: `{total}`) & logged to **`/report`**."
            else:
                stock_note = f" Logged `{qty}` unit(s) to **`/report`** (Extra Service — no stock)."

            await interaction.followup.send(
                f"✅ Marked **`{order_copy['order_code']}`** as **Done**!{stock_note}{buyer_note} {dm_note}",
                ephemeral=True,
            )


class CancelOrderButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:cancel:(?P<oid>\d+)",
):
    """Admin button to cancel a pending or in-progress order without deducting stock."""

    def __init__(self, order_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Cancel Order",
                style=discord.ButtonStyle.danger,
                emoji="❌",
                custom_id=f"zai:cancel:{order_id}",
            )
        )
        self.order_id = order_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> CancelOrderButton:
        return cls(order_id=int(match.group("oid")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        if not is_service_admin(interaction, bot.store.state):
            await interaction.response.send_message(
                "❌ Only **Zai Service Admins** can manage orders.",
                ephemeral=True,
            )
            return

        spam_wait = bot.button_guard.check(interaction.user.id, f"cancel:{self.order_id}")
        if spam_wait > 0:
            await interaction.response.send_message(
                f"⏳ Please wait `{spam_wait:.1f}s`.",
                ephemeral=True,
            )
            return

        order = bot.store.get_order(self.order_id)
        if not order:
            await interaction.response.send_message("❌ Order not found in state.", ephemeral=True)
            return
        if order.get("status") not in {"pending", "in_progress"}:
            await interaction.response.send_message(
                f"⚠️ Order `{order['order_code']}` is already closed (`{order['status']}`).",
                ephemeral=True,
            )
            return

        modal = CancelOrderModal(
            bot=bot,
            order_id=self.order_id,
            order_code=order["order_code"],
            admin_message=interaction.message,
        )
        await interaction.response.send_modal(modal)


class AdminOrdersCog(commands.Cog):
    """Admin slash commands for inspecting active orders."""

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @app_commands.command(name="orders", description="View all active Pending and In-Progress orders (Admin only)")
    async def orders_command(self, interaction: discord.Interaction) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        active = [
            o
            for o in self.bot.store.state.get("orders", {}).values()
            if o.get("status") in {"pending", "in_progress"}
        ]
        active.sort(key=lambda o: float(o.get("created_at") or 0.0))

        embed = discord.Embed(
            title=f"📋 Active Orders ({len(active)})",
            color=COLOR_BRAND,
            timestamp=now_local(),
        )
        if not active:
            embed.description = "🎉 No pending or in-progress orders right now!"
        else:
            guild_id = interaction.guild_id
            lines: list[str] = []
            for o in active[:20]:
                badge = "🟡" if o["status"] == "pending" else "🔵"
                world_txt = f" • World: `{o['meeting_world']}`" if o.get("meeting_world") else ""
                jump = ""
                if guild_id and o.get("admin_channel_id") and o.get("admin_message_id"):
                    jump = f" • [Jump](https://discord.com/channels/{guild_id}/{o['admin_channel_id']}/{o['admin_message_id']})"
                lines.append(
                    f"{badge} **`{o['order_code']}`** — {o.get('service_emoji', '⚡')} **{o['service_name']}** "
                    f"(`{o['quantity']}` • GrowID: `{o['growid']}` • <@{o['user_id']}>){world_txt}{jump}"
                )
            embed.description = "\n".join(lines)
            if len(active) > 20:
                embed.set_footer(text=f"{FOOTER_TEXT} • Showing 20 of {len(active)} active orders")
                await interaction.response.send_message(embed=embed, ephemeral=True)
                return

        embed.set_footer(text=FOOTER_TEXT)
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(AdminOrdersCog(bot))
