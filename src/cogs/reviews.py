"""
Trusted Reviews & Star Ratings Cog for Zai Service.
- #reviews-and-ratings (under ⭐ • Trusted & Reviews):
  - Pinned live Trust & Rating Summary Board (avg rating, 5★..1★ breakdown, Leave a Review button)
  - Formatted verified review cards posted by the bot
- Order Completed DMs automatically include a "⭐ Rate Your Service" button linked to that Order ID
  (1 review per completed order, stamped with ✅ Verified Order).
- Only Verified Buyers / users with a completed Done order (or Admins) can post reviews.
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import (
    build_review_card_embed,
    is_service_admin,
)

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.reviews")

GENERAL_REVIEW_COOLDOWN_SECONDS = 600  # 10 minutes between general reviews


def build_trust_board_view() -> discord.ui.View:
    """Persistent View attached to the Trust & Rating Summary Board in #reviews-and-ratings."""
    view = discord.ui.View(timeout=None)
    view.add_item(LeaveReviewButton())
    return view


def build_dm_rate_order_view(order: dict[str, Any]) -> discord.ui.View:
    """Persistent View attached to a client's Order Completed DM."""
    view = discord.ui.View(timeout=None)
    view.add_item(RateOrderButton(order_id=int(order["id"])))
    return view


def _is_verified_reviewer(interaction: discord.Interaction, bot: ZaiServiceBot) -> bool:
    """Return True if user is an admin, has Verified Buyer role, or has at least 1 Done order."""
    if is_service_admin(interaction, bot.store.state):
        return True

    uid = interaction.user.id
    vb_role_id = bot.store.state.get("verified_buyer_role_id")
    if vb_role_id and isinstance(interaction.user, discord.Member):
        if any(r.id == int(vb_role_id) for r in interaction.user.roles):
            return True

    for order in bot.store.state.get("orders", {}).values():
        if int(order.get("user_id", 0)) == uid and order.get("status") == "done":
            return True
    return False


class ReviewModal(discord.ui.Modal):
    """Modal collecting 1-5 star rating, optional service name (if general), and comment."""

    def __init__(
        self,
        bot: ZaiServiceBot,
        *,
        order_id: int | None = None,
        order_code: str | None = None,
        service_name: str | None = None,
    ) -> None:
        title = f"Rate Order {order_code}" if order_code else "Leave a Verified Review"
        super().__init__(title=title[:45], timeout=300)
        self.bot = bot
        self.order_id = order_id
        self.order_code = order_code
        self.fixed_service_name = service_name

        self.rating_input = discord.ui.TextInput(
            label="Rating (1 to 5 Stars)",
            placeholder="Enter a number: 5, 4, 3, 2, or 1",
            required=True,
            min_length=1,
            max_length=1,
            default="5",
        )
        self.add_item(self.rating_input)

        self.service_input: discord.ui.TextInput | None = None
        if not service_name:
            self.service_input = discord.ui.TextInput(
                label="Service Availed",
                placeholder="e.g. Clear World, Harvest Service, Pet Battle Quest",
                required=True,
                min_length=2,
                max_length=60,
            )
            self.add_item(self.service_input)

        self.comment_input = discord.ui.TextInput(
            label="Your Comment / Feedback",
            placeholder="Share your experience with Zai Service (speed, reliability, service quality)...",
            required=True,
            min_length=3,
            max_length=500,
            style=discord.TextStyle.paragraph,
        )
        self.add_item(self.comment_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        raw_rating = self.rating_input.value.strip()
        if raw_rating not in {"1", "2", "3", "4", "5"}:
            await interaction.response.send_message(
                "❌ **Rating** must be a whole number from **`1`** to **`5`**.",
                ephemeral=True,
            )
            return

        rating = int(raw_rating)
        comment = self.comment_input.value.strip()
        if len(comment) < 3:
            await interaction.response.send_message(
                "❌ Please write a short comment (at least 3 characters).",
                ephemeral=True,
            )
            return

        service_name = (
            self.fixed_service_name
            if self.fixed_service_name
            else (self.service_input.value.strip() if self.service_input else "Zai Service")
        )

        await interaction.response.defer(ephemeral=True, thinking=True)

        reviews_ch_id = self.bot.store.state.get("reviews_channel_id")
        if not reviews_ch_id:
            await interaction.followup.send(
                "⚠️ The reviews channel isn't configured yet. Please notify a server admin.",
                ephemeral=True,
            )
            return

        reviews_ch = self.bot.get_channel(int(reviews_ch_id))
        if reviews_ch is None:
            try:
                reviews_ch = await self.bot.fetch_channel(int(reviews_ch_id))
            except Exception:
                reviews_ch = None

        if not isinstance(reviews_ch, discord.TextChannel):
            await interaction.followup.send(
                "⚠️ Could not access the reviews channel right now.",
                ephemeral=True,
            )
            return

        review_record: dict[str, Any] | None = None

        async with self.bot.store.lock:
            if self.order_id is not None:
                order = self.bot.store.get_order(self.order_id)
                if not order:
                    await interaction.followup.send("❌ Order not found.", ephemeral=True)
                    return
                if int(order.get("user_id", 0)) != interaction.user.id:
                    await interaction.followup.send("❌ Only the buyer who placed this order can rate it.", ephemeral=True)
                    return
                if order.get("status") != "done":
                    await interaction.followup.send("❌ You can only rate orders marked as **Done**.", ephemeral=True)
                    return
                if order.get("reviewed"):
                    await interaction.followup.send(
                        f"ℹ️ You already submitted a review for order **`{order['order_code']}`**. Thank you!",
                        ephemeral=True,
                    )
                    return
                order["reviewed"] = True
                service_name = f"{order.get('service_emoji', '⚡')} {order['service_name']}"
            else:
                cd_exp = self.bot.store.get_cooldown_expiry(interaction.user.id, "__review__")
                if time.time() < cd_exp:
                    await interaction.followup.send(
                        f"⏳ You recently submitted a review! You can post another one <t:{int(cd_exp)}:R>.",
                        ephemeral=True,
                    )
                    return
                self.bot.store.set_cooldown(interaction.user.id, "__review__", GENERAL_REVIEW_COOLDOWN_SECONDS)

            review_record = {
                "user_id": interaction.user.id,
                "user_tag": str(interaction.user),
                "rating": rating,
                "service_name": service_name,
                "comment": comment,
                "order_id": self.order_id,
                "order_code": self.order_code,
                "created_at": time.time(),
            }

            rstats = self.bot.store.state.setdefault(
                "review_stats",
                {"total": 0, "sum": 0, "counts": {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0}},
            )
            rstats["total"] = int(rstats.get("total", 0)) + 1
            rstats["sum"] = int(rstats.get("sum", 0)) + rating
            counts = rstats.setdefault("counts", {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0})
            counts[str(rating)] = int(counts.get(str(rating), 0)) + 1
            self.bot.store.state.setdefault("reviews", []).append(review_record)
            await self.bot.store.save_locked()

        assert review_record is not None
        card_embed = build_review_card_embed(review_record)
        try:
            await reviews_ch.send(embed=card_embed)
        except discord.HTTPException as exc:
            logger.warning("Failed to post review card in #%s: %s", reviews_ch.name, exc)

        self.bot.reviews_refresher.schedule()
        await interaction.followup.send(
            f"⭐ **Thank you for your {rating}/5 review!** It has been published in {reviews_ch.mention}.",
            ephemeral=True,
        )


class RateOrderButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:review_order:(?P<oid>\d+)",
):
    """Persistent button on Order Completed DMs allowing the buyer to rate their completed order."""

    def __init__(self, order_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                label="Rate Your Service (1–5 ★)",
                style=discord.ButtonStyle.primary,
                emoji="⭐",
                custom_id=f"zai:review_order:{order_id}",
            )
        )
        self.order_id = order_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> RateOrderButton:
        return cls(order_id=int(match.group("oid")))

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        spam_wait = bot.button_guard.check(interaction.user.id, f"rate_order:{self.order_id}")
        if spam_wait > 0:
            await interaction.response.send_message(f"⏳ Please wait `{spam_wait:.1f}s`.", ephemeral=True)
            return

        order = bot.store.get_order(self.order_id)
        if not order:
            await interaction.response.send_message("❌ Order record not found.", ephemeral=True)
            return
        if int(order.get("user_id", 0)) != interaction.user.id:
            await interaction.response.send_message("❌ Only the buyer of this order can rate it.", ephemeral=True)
            return
        if order.get("reviewed"):
            await interaction.response.send_message(
                f"✅ You already rated order **`{order['order_code']}`** — thank you!",
                ephemeral=True,
            )
            return

        modal = ReviewModal(
            bot=bot,
            order_id=self.order_id,
            order_code=order["order_code"],
            service_name=f"{order.get('service_emoji', '⚡')} {order['service_name']}",
        )
        await interaction.response.send_modal(modal)


class LeaveReviewButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"zai:review:open",
):
    """Persistent button on the Trust & Rating Summary Board in #reviews-and-ratings."""

    def __init__(self) -> None:
        super().__init__(
            discord.ui.Button(
                label="Leave a Review",
                style=discord.ButtonStyle.success,
                emoji="⭐",
                custom_id="zai:review:open",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> LeaveReviewButton:
        return cls()

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: ZaiServiceBot = interaction.client  # type: ignore[assignment]
        spam_wait = bot.button_guard.check(interaction.user.id, "leave_review")
        if spam_wait > 0:
            await interaction.response.send_message(f"⏳ Please wait `{spam_wait:.1f}s`.", ephemeral=True)
            return

        if not _is_verified_reviewer(interaction, bot):
            await interaction.response.send_message(
                "🛡️ Only **Verified Buyers** (clients who have completed an order at Zai Service) can post a rating here—this keeps our reviews 100% genuine!",
                ephemeral=True,
            )
            return

        # Automatically link to the buyer's most recent unreviewed Done order if one exists!
        unreviewed_order: dict[str, Any] | None = None
        for o in reversed(list(bot.store.state.get("orders", {}).values())):
            if (
                int(o.get("user_id", 0)) == interaction.user.id
                and o.get("status") == "done"
                and not o.get("reviewed")
            ):
                unreviewed_order = o
                break

        if unreviewed_order is not None:
            modal = ReviewModal(
                bot=bot,
                order_id=int(unreviewed_order["id"]),
                order_code=unreviewed_order["order_code"],
                service_name=f"{unreviewed_order.get('service_emoji', '⚡')} {unreviewed_order['service_name']}",
            )
        else:
            cd_exp = bot.store.get_cooldown_expiry(interaction.user.id, "__review__")
            if time.time() < cd_exp:
                await interaction.response.send_message(
                    f"⏳ You recently submitted a review! You can post another one <t:{int(cd_exp)}:R>.",
                    ephemeral=True,
                )
                return
            modal = ReviewModal(bot=bot)

        await interaction.response.send_modal(modal)


class ReviewsCog(commands.Cog):
    """Admin command for managing the #reviews-and-ratings channel."""

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="set_reviews_channel",
        description="Set the public channel for verified client reviews & ratings (Admin only)",
    )
    async def set_reviews_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ) -> None:
        if not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.bot.store.lock:
            self.bot.store.state["reviews_channel_id"] = channel.id
            self.bot.store.state["reviews_board_message_id"] = None
            await self.bot.store.save_locked()

        await self.bot.reviews_refresher.refresh_now(repost_if_missing=True)
        await interaction.followup.send(
            f"✅ Verified reviews channel set to {channel.mention} and live rating board posted!",
            ephemeral=True,
        )


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(ReviewsCog(bot))
