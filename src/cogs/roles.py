"""
Role Provisioning & Auto-Assignment Cog for Zai Service.
- Role Hierarchy:
  1. 👑 Owner (Gold, Administrator — full access to everything)
  2. 🛡️ Admin (Red, Manage Server/Channels/Messages/Roles + full bot admin access)
  3. ⚡ Zai Service Staff (Blurple — order queue, reports, logs, and stock management)
  4. 🛒 Verified Buyer (Green — auto-assigned on first completed Done order)
  5. 👤 Member (Soft Gray — auto-assigned when new members join)
- /setup_roles: Idempotently creates/updates all 5 roles and syncs channel access.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.helpers import COLOR_BRAND, FOOTER_TEXT, is_service_admin, now_local

if TYPE_CHECKING:
    from bot import ZaiServiceBot

logger = logging.getLogger("zai_service.roles")

ROLE_SPECS: list[dict[str, Any]] = [
    {
        "state_key": "owner_role_id",
        "name": "👑 Owner",
        "fallback_names": ("Owner", "👑 Owner"),
        "color": discord.Color.from_rgb(241, 196, 15),   # Gold
        "hoist": True,
        "mentionable": False,
        "permissions": discord.Permissions(administrator=True),
    },
    {
        "state_key": "full_admin_role_id",
        "name": "🛡️ Admin",
        "fallback_names": ("Admin", "🛡️ Admin"),
        "color": discord.Color.from_rgb(231, 76, 60),    # Red
        "hoist": True,
        "mentionable": False,
        "permissions": discord.Permissions(
            manage_guild=True,
            manage_channels=True,
            manage_messages=True,
            manage_roles=True,
            kick_members=True,
            ban_members=True,
            moderate_members=True,
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            embed_links=True,
            attach_files=True,
        ),
    },
    {
        "state_key": "admin_role_id",
        "name": "⚡ Zai Service Staff",
        "fallback_names": ("Zai Service Staff", "⚡ Zai Service Staff"),
        "color": discord.Color.from_rgb(88, 101, 242),   # Blurple
        "hoist": True,
        "mentionable": True,
        "permissions": discord.Permissions(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            embed_links=True,
            manage_messages=True,
        ),
    },
    {
        "state_key": "verified_buyer_role_id",
        "name": "🛒 Verified Buyer",
        "fallback_names": ("Verified Buyer", "🛒 Verified Buyer"),
        "color": discord.Color.from_rgb(46, 204, 113),   # Emerald Green
        "hoist": True,
        "mentionable": False,
        "permissions": discord.Permissions(
            view_channel=True,
            read_message_history=True,
            send_messages=True,
            add_reactions=True,
        ),
    },
    {
        "state_key": "member_role_id",
        "name": "👤 Member",
        "fallback_names": ("Member", "👤 Member"),
        "color": discord.Color.from_rgb(149, 165, 166),  # Soft Gray
        "hoist": False,
        "mentionable": False,
        "permissions": discord.Permissions(
            view_channel=True,
            read_message_history=True,
            send_messages=True,
            add_reactions=True,
        ),
    },
]


async def ensure_server_roles(
    guild: discord.Guild,
    bot: ZaiServiceBot,
    *,
    assign_defaults: bool = True,
) -> dict[str, discord.Role]:
    """
    Idempotently create/update all 5 Zai Service roles, order them cleanly beneath the bot role,
    save IDs into state.json, and optionally assign 👑 Owner to guild.owner & 👤 Member to members.
    """
    roles_by_key: dict[str, discord.Role] = {}

    for spec in ROLE_SPECS:
        state_key = spec["state_key"]
        saved_id = bot.store.state.get(state_key)
        role: discord.Role | None = guild.get_role(int(saved_id)) if saved_id else None

        if role is None:
            targets = {n.lower() for n in spec["fallback_names"]}
            for existing in guild.roles:
                if existing.name.lower() in targets:
                    role = existing
                    break

        if role is None:
            role = await guild.create_role(
                name=spec["name"],
                color=spec["color"],
                hoist=spec["hoist"],
                mentionable=spec["mentionable"],
                permissions=spec["permissions"],
                reason="Zai Service role setup",
            )
            await asyncio.sleep(0.35)
        else:
            needs_edit = (
                role.name != spec["name"]
                or role.color != spec["color"]
                or role.hoist != spec["hoist"]
                or role.mentionable != spec["mentionable"]
                or role.permissions != spec["permissions"]
            )
            if needs_edit:
                try:
                    await role.edit(
                        name=spec["name"],
                        color=spec["color"],
                        hoist=spec["hoist"],
                        mentionable=spec["mentionable"],
                        permissions=spec["permissions"],
                        reason="Zai Service role sync",
                    )
                    await asyncio.sleep(0.35)
                except discord.HTTPException as exc:
                    logger.warning("Could not edit role %s: %s", role.name, exc)

        roles_by_key[state_key] = role

    # Save role IDs into state
    async with bot.store.lock:
        for state_key, role in roles_by_key.items():
            bot.store.state[state_key] = role.id
        await bot.store.save_locked()

    # Order roles cleanly from highest (👑 Owner) down to lowest (👤 Member) beneath the bot's top role
    if guild.me:
        bot_top_pos = guild.me.top_role.position
        if bot_top_pos > len(ROLE_SPECS):
            positions: dict[discord.Role, int] = {}
            for offset, spec in enumerate(ROLE_SPECS):
                r = roles_by_key.get(spec["state_key"])
                if r and r.position < bot_top_pos:
                    target_pos = max(1, bot_top_pos - 1 - offset)
                    positions[r] = target_pos
            if positions:
                try:
                    await guild.edit_role_positions(positions=positions, reason="Zai Service role hierarchy")
                except discord.HTTPException as exc:
                    logger.warning("Could not reorder roles: %s", exc)

    if assign_defaults:
        owner_role = roles_by_key.get("owner_role_id")
        member_role = roles_by_key.get("member_role_id")

        # Assign 👑 Owner to the Discord server owner
        if owner_role and guild.owner_id:
            owner_member = guild.get_member(guild.owner_id)
            if owner_member is None:
                try:
                    owner_member = await guild.fetch_member(guild.owner_id)
                except discord.HTTPException:
                    owner_member = None
            if owner_member and owner_role not in owner_member.roles:
                try:
                    await owner_member.add_roles(owner_role, reason="Zai Service server owner role")
                except discord.HTTPException as exc:
                    logger.warning("Could not assign Owner role to guild owner: %s", exc)

        # Backfill 👤 Member to existing non-bot members
        if member_role:
            for member in list(guild.members):
                if member.bot or member_role in member.roles:
                    continue
                try:
                    await member.add_roles(member_role, reason="Zai Service default member role")
                    await asyncio.sleep(0.25)
                except discord.HTTPException as exc:
                    logger.warning("Could not assign Member role to %s: %s", member.id, exc)

    return roles_by_key


async def grant_verified_buyer_role(
    bot: ZaiServiceBot,
    guild_id: int | None,
    user_id: int,
) -> bool:
    """
    Auto-assign 🛒 Verified Buyer when a client completes a Done order.
    Returns True if the role was newly awarded, False if already had it or unavailable.
    """
    role_id = bot.store.state.get("verified_buyer_role_id")
    if not role_id or not guild_id:
        return False

    guild = bot.get_guild(int(guild_id))
    if guild is None:
        return False

    role = guild.get_role(int(role_id))
    if role is None:
        return False

    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.HTTPException:
            return False

    if role in member.roles:
        return False

    try:
        await member.add_roles(role, reason="Completed an order at Zai Service")
        logger.info("Awarded Verified Buyer role to %s (%s).", member, user_id)
        return True
    except discord.HTTPException as exc:
        logger.warning("Could not award Verified Buyer role to %s: %s", user_id, exc)
        return False


class RolesCog(commands.Cog):
    """Handles role provisioning and automatic Member / Verified Buyer assignment."""

    def __init__(self, bot: ZaiServiceBot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        member_role_id = self.bot.store.state.get("member_role_id")
        if not member_role_id:
            return
        role = member.guild.get_role(int(member_role_id))
        if role is None or role in member.roles:
            return
        try:
            await member.add_roles(role, reason="Auto-assigned Member role on join")
            logger.info("Auto-assigned Member role to new member %s (%s).", member, member.id)
        except discord.HTTPException as exc:
            logger.warning("Could not auto-assign Member role to %s: %s", member.id, exc)

    @app_commands.command(
        name="setup_roles",
        description="Create/sync Zai Service roles (Owner, Admin, Staff, Verified Buyer, Member)",
    )
    async def setup_roles(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not is_service_admin(interaction, self.bot.store.state):
            await interaction.response.send_message("❌ Admin permission required.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        roles = await ensure_server_roles(interaction.guild, self.bot, assign_defaults=True)

        embed = discord.Embed(
            title="🎭 Zai Service — Roles Configured!",
            description="Your role hierarchy is set up and wired into the bot.",
            color=COLOR_BRAND,
            timestamp=now_local(),
        )
        embed.add_field(
            name="👑 Staff & Admin Hierarchy",
            value=(
                f"• {roles['owner_role_id'].mention} — Full access to everything (`Administrator`)\n"
                f"• {roles['full_admin_role_id'].mention} — Full order, stock, report & server management\n"
                f"• {roles['admin_role_id'].mention} — Order queue, reports, logs & stock control"
            ),
            inline=False,
        )
        embed.add_field(
            name="🛒 Auto-Assigned Community Roles",
            value=(
                f"• {roles['verified_buyer_role_id'].mention} — **Auto-assigned** when a client completes a **Done** order\n"
                f"• {roles['member_role_id'].mention} — **Auto-assigned** automatically when new members join"
            ),
            inline=False,
        )
        embed.set_footer(text=FOOTER_TEXT)
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: ZaiServiceBot) -> None:
    await bot.add_cog(RolesCog(bot))
