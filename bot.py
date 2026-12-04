"""
ALL-IN-ONE DISCORD BOT (single file)
====================================
Install:  pip install -U discord.py
Run:      python bot.py

Put your token in the DISCORD_TOKEN environment variable (or write it into TOKEN below).

Features:
  - Moderation: kick, ban, unban, timeout, untimeout, warn, warnings, clearwarns,
                clear, slowmode, lock, unlock
  - Ticket system (button panel, close button, support role)
  - Welcome / leave messages + autorole
  - Invite tracking (who invited whom) + leaderboard -> helps grow the server
  - Giveaway, poll
  - Info: ping, userinfo, serverinfo, avatar, help
  - Fun: 8ball, coinflip, dice
  - Optional: $command -> Minecraft console via RCON (if enabled)
"""

import asyncio
import json
import os
import random
import socket
import struct
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands
from discord.ext import commands

# ------------------------------------------------------------------ CONFIG ---
TOKEN = os.getenv("DISCORD_TOKEN", "PUT_YOUR_TOKEN_HERE")
print("TOKEN FOUND:", bool(os.getenv("DISCORD_TOKEN")))
DATA_FILE = "bot_data.json"
EMBED_COLOR = 0x5865F2

# Minecraft RCON ($ prefix commands). Leave RCON_PASSWORD empty to disable.
RCON_HOST = os.getenv("RCON_HOST", "127.0.0.1")
RCON_PORT = int(os.getenv("RCON_PORT", "25575"))
RCON_PASSWORD = os.getenv("RCON_PASSWORD", "")
CONSOLE_PREFIX = "$"
CONSOLE_ROLE_ID = 1571529205844410408  # role allowed to use $ commands

TICKET_CATEGORY_NAME = "Tickets"

# ---------------------------------------------------------------- STORAGE ---
_default_data = {
    "guilds": {},     # gid -> {welcome_channel, leave_channel, autorole, support_role, log_channel}
    "warns": {},      # gid -> uid -> [ {reason, mod, time} ]
    "invites": {},    # gid -> inviter_id -> count
    "joined_by": {},  # gid -> member_id -> inviter_id
}


def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            for k, v in _default_data.items():
                loaded.setdefault(k, json.loads(json.dumps(v)))
            return loaded
        except Exception:
            pass
    return json.loads(json.dumps(_default_data))


data = load_data()


def save_data():
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def gcfg(guild_id: int) -> dict:
    return data["guilds"].setdefault(str(guild_id), {})


def embed(title=None, desc=None, color=EMBED_COLOR) -> discord.Embed:
    return discord.Embed(title=title, description=desc, color=color, timestamp=datetime.now(timezone.utc))


# -------------------------------------------------------------------- RCON ---
def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("RCON connection closed")
        buf += chunk
    return buf


def rcon_command(command: str) -> str:
    with socket.create_connection((RCON_HOST, RCON_PORT), timeout=5) as s:
        def send(pid, ptype, body):
            payload = struct.pack("<ii", pid, ptype) + body.encode("utf-8") + b"\x00\x00"
            s.sendall(struct.pack("<i", len(payload)) + payload)

        def recv():
            length = struct.unpack("<i", _recv_exact(s, 4))[0]
            payload = _recv_exact(s, length)
            pid, ptype = struct.unpack("<ii", payload[:8])
            return pid, ptype, payload[8:-2].decode("utf-8", errors="replace")

        send(1, 3, RCON_PASSWORD)
        pid, _, _ = recv()
        if pid == -1:
            raise PermissionError("Wrong RCON password")
        send(2, 2, command)
        _, _, body = recv()
        return body


# --------------------------------------------------------------------- BOT ---
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.invites = True


class AllInOneBot(commands.Bot):
    def __init__(self):
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.invite_cache: dict[int, dict[str, int]] = {}

    async def setup_hook(self):
        self.add_view(TicketPanelView())
        self.add_view(TicketCloseView())
        await self.tree.sync()


bot = AllInOneBot()


async def cache_invites(guild: discord.Guild):
    try:
        invs = await guild.invites()
        bot.invite_cache[guild.id] = {i.code: i.uses or 0 for i in invs}
    except discord.Forbidden:
        bot.invite_cache[guild.id] = {}


async def send_log(guild: discord.Guild, emb: discord.Embed):
    ch_id = gcfg(guild.id).get("log_channel")
    if ch_id:
        ch = guild.get_channel(ch_id)
        if ch:
            try:
                await ch.send(embed=emb)
            except discord.HTTPException:
                pass


# ------------------------------------------------------------------ EVENTS ---
@bot.event
async def on_ready():
    for g in bot.guilds:
        await cache_invites(g)
    await bot.change_presence(activity=discord.Activity(type=discord.ActivityType.watching, name="/help & zonesmp (M93 Guardian)"))
    print(f"Bot is online as {bot.user} ({len(bot.guilds)} servers)")


@bot.event
async def on_guild_join(guild):
    await cache_invites(guild)


@bot.event
async def on_invite_create(invite):
    bot.invite_cache.setdefault(invite.guild.id, {})[invite.code] = invite.uses or 0


@bot.event
async def on_invite_delete(invite):
    bot.invite_cache.get(invite.guild.id, {}).pop(invite.code, None)


@bot.event
async def on_member_join(member: discord.Member):
    guild = member.guild
    cfg = gcfg(guild.id)

    # --- invite tracking
    inviter = None
    before = bot.invite_cache.get(guild.id, {})
    try:
        after_list = await guild.invites()
        for inv in after_list:
            if (inv.uses or 0) > before.get(inv.code, 0):
                inviter = inv.inviter
                break
        bot.invite_cache[guild.id] = {i.code: i.uses or 0 for i in after_list}
    except discord.Forbidden:
        pass
    if inviter and not member.bot:
        inv_map = data["invites"].setdefault(str(guild.id), {})
        inv_map[str(inviter.id)] = inv_map.get(str(inviter.id), 0) + 1
        data["joined_by"].setdefault(str(guild.id), {})[str(member.id)] = inviter.id
        save_data()

    # --- autorole
    role_id = cfg.get("autorole")
    if role_id:
        role = guild.get_role(role_id)
        if role:
            try:
                await member.add_roles(role, reason="Autorole")
            except discord.HTTPException:
                pass

    # --- welcome
    ch = guild.get_channel(cfg.get("welcome_channel", 0))
    if ch:
        e = embed("Welcome! 👋",
                  f"{member.mention} just joined **{guild.name}**!\n"
                  f"You are member number **{guild.member_count}**."
                  + (f"\nInvited by: {inviter.mention}" if inviter else ""))
        e.set_thumbnail(url=member.display_avatar.url)
        await ch.send(embed=e)


@bot.event
async def on_member_remove(member: discord.Member):
    guild = member.guild
    cfg = gcfg(guild.id)

    inviter_id = data["joined_by"].get(str(guild.id), {}).pop(str(member.id), None)
    if inviter_id:
        inv_map = data["invites"].setdefault(str(guild.id), {})
        inv_map[str(inviter_id)] = max(0, inv_map.get(str(inviter_id), 0) - 1)
        save_data()

    ch = guild.get_channel(cfg.get("leave_channel", 0))
    if ch:
        await ch.send(embed=embed("Goodbye", f"**{member}** has left the server.", 0xED4245))


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    # $ console -> Minecraft via RCON
    if RCON_PASSWORD and message.content.startswith(CONSOLE_PREFIX):
        if not any(r.id == CONSOLE_ROLE_ID for r in message.author.roles):
            return await message.reply("❌ You don't have permission to use the console.")
        cmd = message.content[len(CONSOLE_PREFIX):].strip()
        if not cmd:
            return
        try:
            out = await asyncio.to_thread(rcon_command, cmd)
            out = out.strip() or "(command executed, no output)"
            await message.reply(f"```\n{out[:1900]}\n```")
        except Exception as ex:
            await message.reply(f"❌ RCON error: `{ex}`")
        return

    await bot.process_commands(message)


@bot.tree.error
async def on_app_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.MissingPermissions):
        msg = "❌ You don't have the required permissions for this command."
    elif isinstance(error, app_commands.BotMissingPermissions):
        msg = "❌ The bot is missing the required permissions."
    else:
        msg = f"❌ Error: `{error}`"
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ------------------------------------------------------------------- HELP ---
@bot.tree.command(name="help", description="List of all commands")
async def help_cmd(interaction: discord.Interaction):
    e = embed("📖 Commands")
    e.add_field(name="🛡️ Moderation",
                value="`/kick` `/ban` `/unban` `/timeout` `/untimeout` `/warn` `/warnings` "
                      "`/clearwarns` `/clear` `/slowmode` `/lock` `/unlock`", inline=False)
    e.add_field(name="🎫 Tickets", value="`/ticketpanel` `/setsupport`", inline=False)
    e.add_field(name="⚙️ Settings", value="`/setwelcome` `/setleave` `/setautorole` `/setlogs`", inline=False)
    e.add_field(name="📈 Server growth", value="`/invites` `/topinvites` `/giveaway`", inline=False)
    e.add_field(name="ℹ️ Info", value="`/ping` `/userinfo` `/serverinfo` `/avatar` `/poll`", inline=False)
    e.add_field(name="🎲 Fun", value="`/8ball` `/coinflip` `/dice`", inline=False)
    if RCON_PASSWORD:
        e.add_field(name="🖥️ Console", value=f"`{CONSOLE_PREFIX}<command>` (approved role only)", inline=False)
    await interaction.response.send_message(embed=e)


# ------------------------------------------------------------- MODERATION ---
@bot.tree.command(name="kick", description="Kick a member")
@app_commands.checks.has_permissions(kick_members=True)
async def kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    if member.top_role >= interaction.user.top_role and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("❌ You can't kick someone with an equal or higher role.", ephemeral=True)
    await member.kick(reason=reason)
    await interaction.response.send_message(embed=embed("👢 Kick", f"{member} was kicked.\n**Reason:** {reason}"))
    await send_log(interaction.guild, embed("Kick", f"{member} <- {interaction.user}\n{reason}", 0xFEE75C))


@bot.tree.command(name="ban", description="Ban a member")
@app_commands.checks.has_permissions(ban_members=True)
async def ban(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    if member.top_role >= interaction.user.top_role and interaction.user.id != interaction.guild.owner_id:
        return await interaction.response.send_message("❌ You can't ban someone with an equal or higher role.", ephemeral=True)
    await member.ban(reason=reason, delete_message_days=0)
    await interaction.response.send_message(embed=embed("🔨 Ban", f"{member} was banned.\n**Reason:** {reason}", 0xED4245))
    await send_log(interaction.guild, embed("Ban", f"{member} <- {interaction.user}\n{reason}", 0xED4245))


@bot.tree.command(name="unban", description="Unban a user by ID")
@app_commands.checks.has_permissions(ban_members=True)
async def unban(interaction: discord.Interaction, user_id: str):
    try:
        user = await bot.fetch_user(int(user_id))
        await interaction.guild.unban(user)
        await interaction.response.send_message(embed=embed("✅ Unban", f"{user} was unbanned.", 0x57F287))
    except (ValueError, discord.NotFound):
        await interaction.response.send_message("❌ User not found or not banned.", ephemeral=True)


@bot.tree.command(name="timeout", description="Mute (timeout) a member for X minutes")
@app_commands.checks.has_permissions(moderate_members=True)
async def timeout(interaction: discord.Interaction, member: discord.Member,
                  minutes: app_commands.Range[int, 1, 40320], reason: str = "No reason provided"):
    await member.timeout(timedelta(minutes=minutes), reason=reason)
    await interaction.response.send_message(
        embed=embed("🔇 Timeout", f"{member.mention} -> **{minutes} min**\n**Reason:** {reason}", 0xFEE75C))
    await send_log(interaction.guild, embed("Timeout", f"{member} {minutes}min <- {interaction.user}\n{reason}", 0xFEE75C))


@bot.tree.command(name="untimeout", description="Remove a timeout")
@app_commands.checks.has_permissions(moderate_members=True)
async def untimeout(interaction: discord.Interaction, member: discord.Member):
    await member.timeout(None)
    await interaction.response.send_message(embed=embed("🔊 Unmute", f"{member.mention} is no longer muted.", 0x57F287))


@bot.tree.command(name="warn", description="Warn a member")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn(interaction: discord.Interaction, member: discord.Member, reason: str):
    w = data["warns"].setdefault(str(interaction.guild.id), {}).setdefault(str(member.id), [])
    w.append({"reason": reason, "mod": interaction.user.id, "time": datetime.now(timezone.utc).isoformat()})
    save_data()
    await interaction.response.send_message(
        embed=embed("⚠️ Warn", f"{member.mention} was warned (total: **{len(w)}**).\n**Reason:** {reason}", 0xFEE75C))
    try:
        await member.send(f"⚠️ You were warned in **{interaction.guild.name}**: {reason}")
    except discord.HTTPException:
        pass
    await send_log(interaction.guild, embed("Warn", f"{member} <- {interaction.user}\n{reason}", 0xFEE75C))


@bot.tree.command(name="warnings", description="Show a member's warnings")
@app_commands.checks.has_permissions(moderate_members=True)
async def warnings(interaction: discord.Interaction, member: discord.Member):
    w = data["warns"].get(str(interaction.guild.id), {}).get(str(member.id), [])
    if not w:
        return await interaction.response.send_message(f"✅ {member} has no warnings.", ephemeral=True)
    lines = [f"**{i}.** {x['reason']} — <@{x['mod']}> ({x['time'][:10]})" for i, x in enumerate(w, 1)]
    await interaction.response.send_message(embed=embed(f"Warnings: {member}", "\n".join(lines)[:4000]))


@bot.tree.command(name="clearwarns", description="Clear all of a member's warnings")
@app_commands.checks.has_permissions(moderate_members=True)
async def clearwarns(interaction: discord.Interaction, member: discord.Member):
    data["warns"].get(str(interaction.guild.id), {}).pop(str(member.id), None)
    save_data()
    await interaction.response.send_message(f"✅ Cleared warnings for {member.mention}.")


@bot.tree.command(name="clear", description="Delete X messages")
@app_commands.checks.has_permissions(manage_messages=True)
async def clear(interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100]):
    await interaction.response.defer(ephemeral=True)
    deleted = await interaction.channel.purge(limit=amount)
    await interaction.followup.send(f"🧹 Deleted **{len(deleted)}** messages.", ephemeral=True)


@bot.tree.command(name="slowmode", description="Set slowmode in seconds (0 = off)")
@app_commands.checks.has_permissions(manage_channels=True)
async def slowmode(interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
    await interaction.channel.edit(slowmode_delay=seconds)
    await interaction.response.send_message(f"🐌 Slowmode: **{seconds}s**")


@bot.tree.command(name="lock", description="Lock this channel")
@app_commands.checks.has_permissions(manage_channels=True)
async def lock(interaction: discord.Interaction):
    ow = interaction.channel.overwrites_for(interaction.guild.default_role)
    ow.send_messages = False
    await interaction.channel.set_permissions(interaction.guild.default_role, overwrite=ow)
    await interaction.response.send_message("🔒 Channel locked.")


@bot.tree.command(name="unlock", description="Unlock this channel")
@app_commands.checks.has_permissions(manage_channels=True)
async def unlock(interaction: discord.Interaction):
    ow = interaction.channel.overwrites_for(interaction.guild.default_role)
    ow.send_messages = None
    await interaction.channel.set_permissions(interaction.guild.default_role, overwrite=ow)
    await interaction.response.send_message("🔓 Channel unlocked.")


# ---------------------------------------------------------------- SETTINGS ---
@bot.tree.command(name="setwelcome", description="Set the welcome message channel")
@app_commands.checks.has_permissions(administrator=True)
async def setwelcome(interaction: discord.Interaction, channel: discord.TextChannel):
    gcfg(interaction.guild.id)["welcome_channel"] = channel.id
    save_data()
    await interaction.response.send_message(f"✅ Welcome channel: {channel.mention}")


@bot.tree.command(name="setleave", description="Set the leave message channel")
@app_commands.checks.has_permissions(administrator=True)
async def setleave(interaction: discord.Interaction, channel: discord.TextChannel):
    gcfg(interaction.guild.id)["leave_channel"] = channel.id
    save_data()
    await interaction.response.send_message(f"✅ Leave channel: {channel.mention}")


@bot.tree.command(name="setautorole", description="Role given automatically to new members")
@app_commands.checks.has_permissions(administrator=True)
async def setautorole(interaction: discord.Interaction, role: discord.Role):
    gcfg(interaction.guild.id)["autorole"] = role.id
    save_data()
    await interaction.response.send_message(f"✅ Autorole: {role.mention}")


@bot.tree.command(name="setlogs", description="Set the moderation log channel")
@app_commands.checks.has_permissions(administrator=True)
async def setlogs(interaction: discord.Interaction, channel: discord.TextChannel):
    gcfg(interaction.guild.id)["log_channel"] = channel.id
    save_data()
    await interaction.response.send_message(f"✅ Log channel: {channel.mention}")


@bot.tree.command(name="setsupport", description="Set the support role that can see tickets")
@app_commands.checks.has_permissions(administrator=True)
async def setsupport(interaction: discord.Interaction, role: discord.Role):
    gcfg(interaction.guild.id)["support_role"] = role.id
    save_data()
    await interaction.response.send_message(f"✅ Support role: {role.mention}")


# ----------------------------------------------------------------- TICKETS ---
class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open a ticket", emoji="🎫", style=discord.ButtonStyle.primary,
                       custom_id="aio:ticket_open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, user = interaction.guild, interaction.user
        for ch in guild.text_channels:
            if ch.topic == f"ticket:{user.id}":
                return await interaction.response.send_message(f"❌ You already have a ticket: {ch.mention}", ephemeral=True)

        category = discord.utils.get(guild.categories, name=TICKET_CATEGORY_NAME)
        if category is None:
            category = await guild.create_category(
                TICKET_CATEGORY_NAME,
                overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False)})

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }
        support = guild.get_role(gcfg(guild.id).get("support_role", 0))
        if support:
            overwrites[support] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        name = f"ticket-{user.name}"[:90]
        channel = await guild.create_text_channel(name, category=category, overwrites=overwrites,
                                                  topic=f"ticket:{user.id}")
        e = embed("🎫 Ticket opened", f"Hi {user.mention}! Describe your issue and someone will reply soon.")
        ping = f"{user.mention} {support.mention if support else ''}"
        await channel.send(ping, embed=e, view=TicketCloseView())
        await interaction.response.send_message(f"✅ Ticket opened: {channel.mention}", ephemeral=True)
        await send_log(guild, embed("Ticket opened", f"{user} -> {channel.mention}", 0x57F287))


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Close ticket", emoji="🔒", style=discord.ButtonStyle.danger,
                       custom_id="aio:ticket_close")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        ch = interaction.channel
        if not (ch.topic or "").startswith("ticket:"):
            return await interaction.response.send_message("❌ This is not a ticket.", ephemeral=True)
        owner_id = int(ch.topic.split(":")[1])
        support = interaction.guild.get_role(gcfg(interaction.guild.id).get("support_role", 0))
        allowed = (interaction.user.id == owner_id
                   or interaction.user.guild_permissions.manage_channels
                   or (support and support in interaction.user.roles))
        if not allowed:
            return await interaction.response.send_message("❌ You can't close this ticket.", ephemeral=True)
        await interaction.response.send_message("🔒 Closing this ticket in 5 seconds...")
        await send_log(interaction.guild, embed("Ticket closed", f"#{ch.name} <- {interaction.user}", 0xED4245))
        await asyncio.sleep(5)
        await ch.delete(reason=f"Ticket closed by {interaction.user}")


@bot.tree.command(name="ticketpanel", description="Send the ticket panel to this channel")
@app_commands.checks.has_permissions(administrator=True)
async def ticketpanel(interaction: discord.Interaction):
    e = embed("🎫 Support", "Need help? Click the button below to open a ticket.")
    await interaction.channel.send(embed=e, view=TicketPanelView())
    await interaction.response.send_message("✅ Panel sent.", ephemeral=True)


# ---------------------------------------------------------- SERVER GROWTH ---
@bot.tree.command(name="invites", description="How many people someone has invited")
async def invites(interaction: discord.Interaction, member: discord.Member = None):
    member = member or interaction.user
    n = data["invites"].get(str(interaction.guild.id), {}).get(str(member.id), 0)
    await interaction.response.send_message(embed=embed("📨 Invites", f"{member.mention} has invited **{n}** members."))


@bot.tree.command(name="topinvites", description="Inviter leaderboard")
async def topinvites(interaction: discord.Interaction):
    inv = data["invites"].get(str(interaction.guild.id), {})
    top = sorted(inv.items(), key=lambda x: x[1], reverse=True)[:10]
    if not top:
        return await interaction.response.send_message("No invite data yet.")
    medals = ["🥇", "🥈", "🥉"]
    lines = [f"{medals[i] if i < 3 else f'**{i + 1}.**'} <@{uid}> — **{c}**" for i, (uid, c) in enumerate(top)]
    await interaction.response.send_message(embed=embed("🏆 Top inviters", "\n".join(lines)))


@bot.tree.command(name="giveaway", description="Start a giveaway")
@app_commands.checks.has_permissions(manage_guild=True)
async def giveaway(interaction: discord.Interaction, prize: str,
                   minutes: app_commands.Range[int, 1, 10080], winners: app_commands.Range[int, 1, 10] = 1):
    end = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    e = embed("🎉 GIVEAWAY 🎉",
              f"**Prize:** {prize}\n**Winners:** {winners}\n"
              f"**Ends:** {discord.utils.format_dt(end, 'R')}\n\nReact with 🎉 to enter!")
    await interaction.response.send_message("✅ Giveaway started.", ephemeral=True)
    msg = await interaction.channel.send(embed=e)
    await msg.add_reaction("🎉")

    await asyncio.sleep(minutes * 60)
    msg = await interaction.channel.fetch_message(msg.id)
    reaction = discord.utils.get(msg.reactions, emoji="🎉")
    users = [u async for u in reaction.users() if not u.bot] if reaction else []
    if not users:
        return await interaction.channel.send(f"😢 The giveaway for **{prize}** ended with no entries.")
    chosen = random.sample(users, min(winners, len(users)))
    await interaction.channel.send(
        f"🎉 Congratulations {', '.join(u.mention for u in chosen)}! You won **{prize}**!")


# -------------------------------------------------------------------- INFO ---
@bot.tree.command(name="ping", description="Bot latency")
async def ping(interaction: discord.Interaction):
    await interaction.response.send_message(f"🏓 Pong! **{round(bot.latency * 1000)}ms**")


@bot.tree.command(name="userinfo", description="Info about a user")
async def userinfo(interaction: discord.Interaction, member: discord.Member = None):
    m = member or interaction.user
    e = embed(f"👤 {m}")
    e.set_thumbnail(url=m.display_avatar.url)
    e.add_field(name="ID", value=m.id)
    e.add_field(name="Account created", value=discord.utils.format_dt(m.created_at, "D"))
    e.add_field(name="Joined server", value=discord.utils.format_dt(m.joined_at, "D") if m.joined_at else "?")
    e.add_field(name="Top role", value=m.top_role.mention)
    await interaction.response.send_message(embed=e)


@bot.tree.command(name="serverinfo", description="Info about this server")
async def serverinfo(interaction: discord.Interaction):
    g = interaction.guild
    e = embed(f"🏠 {g.name}")
    if g.icon:
        e.set_thumbnail(url=g.icon.url)
    e.add_field(name="Members", value=g.member_count)
    e.add_field(name="Channels", value=len(g.channels))
    e.add_field(name="Roles", value=len(g.roles))
    e.add_field(name="Owner", value=g.owner.mention if g.owner else "?")
    e.add_field(name="Created", value=discord.utils.format_dt(g.created_at, "D"))
    await interaction.response.send_message(embed=e)


@bot.tree.command(name="avatar", description="Show a user's avatar")
async def avatar(interaction: discord.Interaction, member: discord.Member = None):
    m = member or interaction.user
    e = embed(f"Avatar: {m}")
    e.set_image(url=m.display_avatar.url)
    await interaction.response.send_message(embed=e)


@bot.tree.command(name="poll", description="Create a poll (up to 4 options)")
async def poll(interaction: discord.Interaction, question: str, option1: str, option2: str,
               option3: str = None, option4: str = None):
    opts = [o for o in (option1, option2, option3, option4) if o]
    emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]
    desc = "\n".join(f"{emojis[i]} {o}" for i, o in enumerate(opts))
    await interaction.response.send_message(embed=embed(f"📊 {question}", desc))
    msg = await interaction.original_response()
    for i in range(len(opts)):
        await msg.add_reaction(emojis[i])


# --------------------------------------------------------------------- FUN ---
@bot.tree.command(name="8ball", description="Ask the magic 8-ball a question")
async def eightball(interaction: discord.Interaction, question: str):
    answers = ["Yes.", "No.", "Maybe.", "Definitely!", "No way.", "Ask again later.", "Looks good.", "Doubtful."]
    await interaction.response.send_message(embed=embed("🎱 8ball", f"**{question}**\n{random.choice(answers)}"))


@bot.tree.command(name="coinflip", description="Flip a coin")
async def coinflip(interaction: discord.Interaction):
    await interaction.response.send_message(f"🪙 {random.choice(['Heads', 'Tails'])}!")


@bot.tree.command(name="dice", description="Roll a die")
async def dice(interaction: discord.Interaction, sides: app_commands.Range[int, 2, 1000] = 6):
    await interaction.response.send_message(f"🎲 You rolled **{random.randint(1, sides)}** (d{sides})")


# --------------------------------------------------------------------- RUN ---
if __name__ == "__main__":
    if TOKEN == "PUT_YOUR_TOKEN_HERE":
        raise SystemExit("Set the DISCORD_TOKEN environment variable or write your token into TOKEN at the top of the file.")
    bot.run(TOKEN)
