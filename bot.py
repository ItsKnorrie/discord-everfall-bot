import os
import re
import json
import time
import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import aiohttp
import xml.etree.ElementTree as ET
import uvicorn
import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

from api import create_api
from tickets import TicketManager
from reaction_roles import ReactionRoleManager
from automod import AutoModManager
from polls import PollManager
from security import SecurityManager
from backup import BackupManager
from applications import ApplicationManager
from characters import CharacterManager
from storage import load_remote_config, save_remote_config

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

CONFIG_FILE = "config.json"
DEFAULT_TZ = "Europe/Brussels"

DEFAULT_CONFIG = {
    "youtube_channel_id": None,
    "youtubers": {},
    "faqs": [
        {
            "keywords": ["ip", "server ip", "how to join"],
            "answer": "Check `#info` for the server IP and whitelist details!"
        }
    ],
    "tickets": {
        "counter": 0,
        "category_id": None,
        "staff_role_id": None,
        "transcript_channel_id": None,
        "open": {}
    },
    "reaction_roles": {},
    "recording_hosts": [
        {"user_id": "", "label": "Knorrie", "color": "#68b85b"}
    ],
    "recordings": {},
    "polls": {},
    "mod_logs": [],
    "backups": {},
    "applications": [],
    "application_panels": {},
    "characters_state": {
        "mode": "hardcore",
        "default_lives": 1,
        "items": {}
    },
    "automod": dict(AutoModManager.DEFAULT_SETTINGS),
    "security": dict(SecurityManager.DEFAULT_SETTINGS),
}


def load_config() -> dict:
    remote = load_remote_config(DEFAULT_CONFIG)
    if remote is not None:
        for k, v in DEFAULT_CONFIG.items():
            remote.setdefault(k, json.loads(json.dumps(v)))
        return remote

    if not os.path.exists(CONFIG_FILE):
        save_config(DEFAULT_CONFIG)
        return json.loads(json.dumps(DEFAULT_CONFIG))
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    for k, v in DEFAULT_CONFIG.items():
        data.setdefault(k, json.loads(json.dumps(v)))
    return data


def save_config(data: dict) -> None:
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    save_remote_config(data)


config = load_config()

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

ticket_manager = TicketManager(bot, config, save_config)
reaction_role_manager = ReactionRoleManager(bot, config, save_config)
automod_manager = AutoModManager(bot, config, save_config)
poll_manager = PollManager(bot, config, save_config)
security_manager = SecurityManager(bot, config, save_config)
backup_manager = BackupManager(bot, config, save_config)
app_manager = ApplicationManager(bot, config, save_config)
char_manager = CharacterManager(bot, config, save_config)


async def log_mod_action(
    guild: discord.Guild | None,
    action: str,
    target: str,
    moderator: str,
    reason: str,
    extra: str = "",
):
    logs = config.setdefault("mod_logs", [])
    case_num = len(logs) + 1
    entry = {
        "case": case_num,
        "action": action,
        "target": target,
        "moderator": moderator,
        "reason": reason,
        "extra": extra,
        "timestamp": int(time.time()),
    }
    logs.append(entry)
    if len(logs) > 200:
        del logs[:-200]
    save_config(config)

    log_ch_id = (config.get("automod") or {}).get("log_channel_id")
    if guild and log_ch_id:
        ch = guild.get_channel(int(log_ch_id))
        if ch and isinstance(ch, discord.TextChannel):
            embed = discord.Embed(
                title=f"🔨 Mod Case #{case_num:04d} — {action}",
                color=discord.Color.orange(),
            )
            embed.add_field(name="Target", value=target, inline=True)
            embed.add_field(name="Moderator", value=moderator, inline=True)
            embed.add_field(name="Reason", value=reason or "No reason provided", inline=False)
            if extra:
                embed.add_field(name="Details", value=extra, inline=True)
            try:
                await ch.send(embed=embed)
            except Exception:
                pass


def parse_hex_color(hex_str: str | None) -> discord.Color:
    if not hex_str:
        return discord.Color.orange()
    cleaned = hex_str.strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", cleaned):
        return discord.Color(int(cleaned, 16))
    return discord.Color.orange()


async def resolve_person_label(client: discord.Client, person: str) -> str:
    text = person.strip()
    match = re.fullmatch(r"<@!?(\d+)>", text)
    if not match:
        return text
    uid = int(match.group(1))
    user = client.get_user(uid)
    if user is None:
        try:
            user = await client.fetch_user(uid)
        except Exception:
            return f"@{uid}"
    return f"@{user.name}"


async def resolve_youtube_channel(session: aiohttp.ClientSession, query: str):
    query = query.strip()

    if re.fullmatch(r"UC[a-zA-Z0-9_-]{22}", query):
        rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={query}"
        async with session.get(rss_url) as resp:
            if resp.status == 200:
                xml_text = await resp.text()
                root = ET.fromstring(xml_text)
                title_el = root.find("{http://www.w3.org/2005/Atom}title")
                name = title_el.text if title_el is not None else query
                return query, name

    if query.startswith("http"):
        url = query
    else:
        handle = query if query.startswith("@") else f"@{query}"
        url = f"https://www.youtube.com/{handle}"

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
        "Cookie": "SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiA_LyaBg"
    }

    async with session.get(url, headers=headers, allow_redirects=True) as resp:
        if resp.status != 200:
            return None, None
        html = await resp.text()

    patterns = [
        r'"externalId":"(UC[a-zA-Z0-9_-]{22})"',
        r'"channelId":"(UC[a-zA-Z0-9_-]{22})"',
        r'channel_id=(UC[a-zA-Z0-9_-]{22})',
        r'https://www\.youtube\.com/channel/(UC[a-zA-Z0-9_-]{22})'
    ]
    channel_id = None
    for pat in patterns:
        match = re.search(pat, html)
        if match:
            channel_id = match.group(1)
            break

    if not channel_id:
        return None, None

    title_match = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    channel_name = title_match.group(1) if title_match else channel_id
    return channel_id, channel_name


class RecordingView(discord.ui.View):
    def __init__(
        self,
        person: str,
        max_players: int | None,
        unix_ts: int,
        notes: str,
        title_person: str | None = None,
        color_hex: str | None = None,
        message_id: str | None = None,
        joined: list[int] | None = None,
        backups: list[int] | None = None,
        channel_id: int | None = None,
    ):
        super().__init__(timeout=None)
        self.person = person
        self.title_person = title_person if title_person is not None else person
        self.max_players = max_players
        self.unix_ts = unix_ts
        self.notes = notes
        self.color_hex = color_hex or "#ffa500"
        self.message_id = message_id
        self.channel_id = channel_id
        self.joined: list[int] = list(joined or [])
        self.backups: list[int] = list(backups or [])

    def _persist_state(self, channel_id: int | None = None):
        if not self.message_id:
            return
        recs = config.setdefault("recordings", {})
        entry = recs.setdefault(self.message_id, {
            "person": self.person,
            "title_person": self.title_person,
            "max_players": self.max_players,
            "unix_ts": self.unix_ts,
            "reminder_ts": None,
            "reminded": False,
            "notes": self.notes,
            "color_hex": self.color_hex,
            "joined": [],
            "backups": [],
        })
        if channel_id is not None:
            self.channel_id = channel_id
            entry["channel_id"] = channel_id
        entry["joined"] = list(self.joined)
        entry["backups"] = list(self.backups)
        save_config(config)

    def build_embed(self) -> discord.Embed:
        clean_person = re.sub(r"<@!?(\d+)>", r"@\1", self.title_person)
        embed = discord.Embed(
            title=f"🎬 Recording Session — {clean_person}",
            description=self.notes or "Click below to claim a spot for this recording!",
            color=parse_hex_color(self.color_hex)
        )
        embed.add_field(
            name="🕒 When (Your Local Time)",
            value=f"<t:{self.unix_ts}:F>\n(<t:{self.unix_ts}:R>)",
            inline=False
        )
        mentions = "\n".join(f"• <@{uid}>" for uid in self.joined) or "*No one signed up yet*"
        label = (
            f"👥 Players Joined ({len(self.joined)} / As much as possible)"
            if self.max_players is None
            else f"👥 Players Needed ({len(self.joined)}/{self.max_players})"
        )
        embed.add_field(name=label, value=mentions, inline=False)

        backup_mentions = "\n".join(f"• <@{uid}>" for uid in self.backups) or "*None*"
        embed.add_field(name=f"🪑 Backup / Maybe ({len(self.backups)})", value=backup_mentions, inline=False)
        return embed

    @discord.ui.button(label="Join Recording", style=discord.ButtonStyle.success, emoji="✅", custom_id="everfall_rec_join")
    async def join_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.message_id and interaction.message:
            self.message_id = str(interaction.message.id)
        uid = interaction.user.id
        if uid in self.joined:
            await interaction.response.send_message("You're already signed up!", ephemeral=True)
            return
        if self.max_players is not None and len(self.joined) >= self.max_players:
            await interaction.response.send_message("Main roster is full—hit **Backup / Maybe** to queue up!", ephemeral=True)
            return
        if uid in self.backups:
            self.backups.remove(uid)
        self.joined.append(uid)
        self._persist_state(interaction.channel_id)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Backup / Maybe", style=discord.ButtonStyle.primary, emoji="🪑", custom_id="everfall_rec_backup")
    async def backup_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.message_id and interaction.message:
            self.message_id = str(interaction.message.id)
        uid = interaction.user.id
        if uid in self.backups:
            await interaction.response.send_message("You're already on the backup list.", ephemeral=True)
            return
        if uid in self.joined:
            self.joined.remove(uid)
        self.backups.append(uid)
        self._persist_state(interaction.channel_id)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Leave", style=discord.ButtonStyle.secondary, emoji="❌", custom_id="everfall_rec_leave")
    async def leave_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.message_id and interaction.message:
            self.message_id = str(interaction.message.id)
        uid = interaction.user.id
        removed = False
        if uid in self.joined:
            self.joined.remove(uid)
            removed = True
        if uid in self.backups:
            self.backups.remove(uid)
            removed = True
        if not removed:
            await interaction.response.send_message("You aren't on the list.", ephemeral=True)
            return
        self._persist_state(interaction.channel_id)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


def register_recording_views():
    for mid, entry in (config.get("recordings") or {}).items():
        view = RecordingView(
            person=entry.get("person", ""),
            max_players=entry.get("max_players"),
            unix_ts=int(entry.get("unix_ts", 0)),
            notes=entry.get("notes", ""),
            title_person=entry.get("title_person"),
            color_hex=entry.get("color_hex"),
            message_id=str(mid),
            joined=entry.get("joined", []),
            backups=entry.get("backups", []),
            channel_id=entry.get("channel_id"),
        )
        bot.add_view(view, message_id=int(mid))


@tasks.loop(seconds=30)
async def background_timers_loop():
    now = int(datetime.now(ZoneInfo(DEFAULT_TZ)).timestamp())
    changed = False

    for mid, entry in (config.get("recordings") or {}).items():
        reminder_ts = entry.get("reminder_ts")
        if not reminder_ts or entry.get("reminded") is True:
            continue
        if now < int(reminder_ts):
            continue
        ch_id = entry.get("channel_id")
        channel = bot.get_channel(int(ch_id)) if ch_id else None
        if not channel:
            continue
        ts = int(entry.get("unix_ts") or 0)
        joined = entry.get("joined") or []
        backups = entry.get("backups") or []
        title_person = entry.get("title_person") or entry.get("person") or "Recording"
        mentions = " ".join(f"<@{u}>" for u in joined) if joined else "*No players joined yet*"
        backup_line = f"\n🪑 **Backup / Maybe:** {', '.join(f'<@{u}>' for u in backups)}" if backups else ""
        await channel.send(
            f"⏰ **Recording Reminder** — **{title_person}** starts <t:{ts}:R> (<t:{ts}:t>)!\n"
            f"👥 **Roster:** {mentions}{backup_line}"
        )
        entry["reminded"] = True
        changed = True

    now_utc = int(time.time())
    for mid, poll in list((config.get("polls") or {}).items()):
        ends_at = poll.get("ends_at")
        if ends_at and not poll.get("closed") and now_utc >= int(ends_at):
            await poll_manager.close_poll(mid)
            changed = True

    if changed:
        save_config(config)


@background_timers_loop.before_loop
async def before_background_timers():
    await bot.wait_until_ready()


@tasks.loop(minutes=3)
async def check_youtube_uploads():
    alert_channel_id = config.get("youtube_channel_id")
    youtubers = config.get("youtubers", {})
    if not alert_channel_id or not youtubers:
        return

    channel = bot.get_channel(int(alert_channel_id))
    if not channel:
        return

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015"
    }

    async with aiohttp.ClientSession() as session:
        updated = False
        for cid, info in list(youtubers.items()):
            feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}"
            try:
                async with session.get(feed_url, timeout=10) as resp:
                    if resp.status != 200:
                        continue
                    xml_text = await resp.text()

                root = ET.fromstring(xml_text)
                entry = root.find("atom:entry", ns)
                if entry is None:
                    continue

                video_id = entry.find("yt:videoId", ns).text
                title = entry.find("atom:title", ns).text
                link = f"https://www.youtube.com/watch?v={video_id}"

                if not info.get("last_video_id"):
                    info["last_video_id"] = video_id
                    updated = True
                    continue

                if video_id != info["last_video_id"]:
                    info["last_video_id"] = video_id
                    updated = True
                    await channel.send(
                        f"📢 **{info['name']}** just uploaded a new video!\n**{title}**\n{link}"
                    )
            except Exception as e:
                print(f"[YouTube Check Error] {cid}: {e}")

        if updated:
            save_config(config)


@check_youtube_uploads.before_loop
async def before_youtube_check():
    await bot.wait_until_ready()


# --- YouTube Commands ---
yt_group = app_commands.Group(name="youtuber", description="Manage tracked YouTube channels")


@yt_group.command(name="channel", description="Set the Discord channel for YouTube upload alerts")
@app_commands.checks.has_permissions(manage_guild=True)
async def yt_set_channel(interaction: discord.Interaction, channel: discord.TextChannel):
    config["youtube_channel_id"] = channel.id
    save_config(config)
    await interaction.response.send_message(f"✅ YouTube upload alerts will post in {channel.mention}.", ephemeral=True)


@yt_group.command(name="add", description="Track a YouTube channel by @handle, URL, or UC... ID")
@app_commands.checks.has_permissions(manage_guild=True)
async def yt_add(interaction: discord.Interaction, channel_query: str):
    await interaction.response.defer(ephemeral=True)
    async with aiohttp.ClientSession() as session:
        cid, name = await resolve_youtube_channel(session, channel_query)

    if not cid:
        await interaction.followup.send("❌ Could not find that YouTube channel. Try pasting the `UC...` channel ID directly.")
        return

    config["youtubers"][cid] = {"name": name, "last_video_id": None}
    save_config(config)
    await interaction.followup.send(f"✅ Now tracking **{name}** (`{cid}`). Next new upload will post automatically!")


@yt_group.command(name="remove", description="Stop tracking a YouTube channel")
@app_commands.checks.has_permissions(manage_guild=True)
async def yt_remove(interaction: discord.Interaction, channel_id_or_name: str):
    target = channel_id_or_name.lower()
    for cid, info in list(config["youtubers"].items()):
        if cid.lower() == target or info["name"].lower() == target:
            removed = config["youtubers"].pop(cid)
            save_config(config)
            await interaction.response.send_message(f"🗑️ Removed **{removed['name']}**.", ephemeral=True)
            return
    await interaction.response.send_message("❌ Channel not found in tracked list.", ephemeral=True)


@yt_group.command(name="list", description="Show all tracked YouTube channels")
async def yt_list(interaction: discord.Interaction):
    youtubers = config.get("youtubers", {})
    if not youtubers:
        await interaction.response.send_message("No YouTube channels tracked yet.", ephemeral=True)
        return
    lines = [f"• **{info['name']}** (`{cid}`)" for cid, info in youtubers.items()]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


bot.tree.add_command(yt_group)


# --- Recording Command ---
@bot.tree.command(name="recording", description="Post a recording session signup embed")
@app_commands.describe(
    person="Who is recording (e.g. @knorrie or Knorrie)",
    date_time="Date & time in YYYY-MM-DD HH:MM (24h, e.g. 2026-12-26 20:00)",
    reminder_date_time="Optional reminder date & time in YYYY-MM-DD HH:MM",
    players="Number of players needed (0 or leave blank for as much as possible)",
    notes="Optional details",
    ping_role="Optional role to ping",
    as_much_as_possible="Allow unlimited players",
    color="Hex embed color (e.g. #68b85b)"
)
async def recording(
    interaction: discord.Interaction,
    person: str,
    date_time: str,
    reminder_date_time: str | None = None,
    players: app_commands.Range[int, 0, 50] = 0,
    notes: str = "",
    ping_role: discord.Role | None = None,
    as_much_as_possible: bool = False,
    color: str = "#ffa500"
):
    try:
        dt = datetime.strptime(date_time.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(DEFAULT_TZ))
        unix_ts = int(dt.timestamp())
    except ValueError:
        await interaction.response.send_message(
            "❌ Invalid date format. Use `YYYY-MM-DD HH:MM` (example: `2026-12-26 20:00`).",
            ephemeral=True
        )
        return

    reminder_ts = None
    if reminder_date_time and reminder_date_time.strip():
        try:
            r_dt = datetime.strptime(reminder_date_time.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(DEFAULT_TZ))
            reminder_ts = int(r_dt.timestamp())
        except ValueError:
            await interaction.response.send_message(
                "❌ Invalid reminder date format. Use `YYYY-MM-DD HH:MM`.",
                ephemeral=True
            )
            return

    max_p = None if (as_much_as_possible or players <= 0) else players
    title_person = await resolve_person_label(bot, person)
    view = RecordingView(
        person=person,
        max_players=max_p,
        unix_ts=unix_ts,
        notes=notes,
        title_person=title_person,
        color_hex=color,
    )
    parts = [p for p in (ping_role.mention if ping_role else None, person.strip() if re.fullmatch(r"<@!?\d+>", person.strip()) else None) if p]
    content = " ".join(parts) if parts else None
    await interaction.response.send_message(content=content, embed=view.build_embed(), view=view)
    msg = await interaction.original_response()
    view.message_id = str(msg.id)
    view._persist_state(interaction.channel_id)
    config["recordings"][str(msg.id)]["reminder_ts"] = reminder_ts
    config["recordings"][str(msg.id)]["reminded"] = False
    save_config(config)


# --- FAQ Commands ---
faq_group = app_commands.Group(name="faq", description="Manage automatic keyword replies")


@faq_group.command(name="add", description="Add a keyword auto-reply")
@app_commands.checks.has_permissions(manage_guild=True)
async def faq_add(interaction: discord.Interaction, keywords: str, answer: str):
    kw_list = [k.strip().lower() for k in keywords.split(",") if k.strip()]
    if not kw_list:
        await interaction.response.send_message("❌ Provide at least one keyword.", ephemeral=True)
        return
    config["faqs"].append({"keywords": kw_list, "answer": answer})
    save_config(config)
    await interaction.response.send_message(f"✅ Added auto-reply for: `{', '.join(kw_list)}`", ephemeral=True)


@faq_group.command(name="remove", description="Remove an auto-reply by its index number")
@app_commands.checks.has_permissions(manage_guild=True)
async def faq_remove(interaction: discord.Interaction, index: int):
    faqs = config.get("faqs", [])
    if index < 1 or index > len(faqs):
        await interaction.response.send_message("❌ Invalid FAQ number. Check `/faq list`.", ephemeral=True)
        return
    removed = faqs.pop(index - 1)
    save_config(config)
    await interaction.response.send_message(f"🗑️ Removed FAQ `{', '.join(removed['keywords'])}`.", ephemeral=True)


@faq_group.command(name="list", description="List all configured keyword replies")
async def faq_list(interaction: discord.Interaction):
    faqs = config.get("faqs", [])
    if not faqs:
        await interaction.response.send_message("No keyword replies configured.", ephemeral=True)
        return
    lines = [
        f"**{i}.** `{', '.join(item['keywords'])}` → {item['answer']}"
        for i, item in enumerate(faqs, start=1)
    ]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


bot.tree.add_command(faq_group)


# --- Warn Commands ---
warn_group = app_commands.Group(name="warn", description="Manage member warnings")


@warn_group.command(name="add", description="Warn a member and persist to Firestore")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn_add(interaction: discord.Interaction, member: discord.Member, reason: str = "Rule violation"):
    count, timed_out = await automod_manager.warn_user(member, reason, channel=interaction.channel)
    await log_mod_action(interaction.guild, "Warn", f"{member} ({member.id})", str(interaction.user), reason, f"Total: {count}")
    msg = f"⚠️ Warned {member.mention} (**{reason}**). Total warnings: **{count}**."
    if timed_out:
        msg += f" Timed out for **{automod_manager.settings.get('timeout_minutes', 10)}m**."
    await interaction.response.send_message(msg)


@warn_group.command(name="check", description="Check a member's warning count")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn_check(interaction: discord.Interaction, member: discord.Member):
    count = int((config.get("automod", {}).get("warnings") or {}).get(str(member.id), 0))
    await interaction.response.send_message(f"ℹ️ {member.mention} has **{count}** warning(s).", ephemeral=True)


@warn_group.command(name="clear", description="Clear warnings for a member")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn_clear(interaction: discord.Interaction, member: discord.Member):
    am = config.setdefault("automod", {})
    am.setdefault("warnings", {}).pop(str(member.id), None)
    am.setdefault("warning_history", {}).pop(str(member.id), None)
    save_config(config)
    await interaction.response.send_message(f"🧹 Cleared warnings for {member.mention}.", ephemeral=True)


bot.tree.add_command(warn_group)


# --- Moderation Commands ---
@bot.tree.command(name="kick", description="Kick a member from the server")
@app_commands.checks.has_permissions(kick_members=True)
async def mod_kick(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    if interaction.guild and member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message("❌ I cannot kick someone with a role equal to or higher than mine.", ephemeral=True)
        return
    await member.kick(reason=f"{interaction.user}: {reason}")
    await log_mod_action(interaction.guild, "Kick", f"{member} ({member.id})", str(interaction.user), reason)
    await interaction.response.send_message(f"👢 Kicked **{member}** — {reason}")


@bot.tree.command(name="ban", description="Ban a member from the server")
@app_commands.checks.has_permissions(ban_members=True)
@app_commands.describe(delete_days="Days of message history to delete (0–7)")
async def mod_ban(
    interaction: discord.Interaction,
    member: discord.Member,
    reason: str = "No reason provided",
    delete_days: app_commands.Range[int, 0, 7] = 0,
):
    if interaction.guild and member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message("❌ I cannot ban someone with a role equal to or higher than mine.", ephemeral=True)
        return
    await member.ban(reason=f"{interaction.user}: {reason}", delete_message_seconds=delete_days * 86400)
    await log_mod_action(interaction.guild, "Ban", f"{member} ({member.id})", str(interaction.user), reason)
    await interaction.response.send_message(f"🔨 Banned **{member}** — {reason}")


@bot.tree.command(name="timeout", description="Timeout (mute) a member for a number of minutes")
@app_commands.checks.has_permissions(moderate_members=True)
async def mod_timeout(
    interaction: discord.Interaction,
    member: discord.Member,
    minutes: app_commands.Range[int, 1, 40320],
    reason: str = "No reason provided",
):
    if interaction.guild and member.top_role >= interaction.guild.me.top_role:
        await interaction.response.send_message("❌ I cannot timeout someone with a role equal to or higher than mine.", ephemeral=True)
        return
    await member.timeout(discord.utils.utcnow() + timedelta(minutes=minutes), reason=f"{interaction.user}: {reason}")
    await log_mod_action(interaction.guild, "Timeout", f"{member} ({member.id})", str(interaction.user), reason, f"{minutes}m")
    await interaction.response.send_message(f"⏳ Timed out {member.mention} for **{minutes}m** — {reason}")


@bot.tree.command(name="untimeout", description="Remove timeout from a member")
@app_commands.checks.has_permissions(moderate_members=True)
async def mod_untimeout(interaction: discord.Interaction, member: discord.Member, reason: str = "Timeout lifted"):
    await member.timeout(None, reason=f"{interaction.user}: {reason}")
    await log_mod_action(interaction.guild, "Untimeout", f"{member} ({member.id})", str(interaction.user), reason)
    await interaction.response.send_message(f"✅ Removed timeout from {member.mention}.")


@bot.tree.command(name="purge", description="Bulk-delete recent messages in this channel")
@app_commands.checks.has_permissions(manage_messages=True)
async def mod_purge(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 100],
    user: discord.Member | None = None,
):
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message("❌ Only works in text channels.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    check = (lambda m: m.author.id == user.id) if user else (lambda m: True)
    deleted = await interaction.channel.purge(limit=amount, check=check)
    await log_mod_action(
        interaction.guild,
        "Purge",
        f"#{interaction.channel.name}",
        str(interaction.user),
        f"Deleted {len(deleted)} messages" + (f" from {user}" if user else ""),
    )
    await interaction.followup.send(f"🧹 Deleted **{len(deleted)}** message(s).", ephemeral=True)


@bot.tree.command(name="slowmode", description="Set channel slowmode in seconds (0 to disable)")
@app_commands.checks.has_permissions(manage_channels=True)
async def mod_slowmode(interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]):
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message("❌ Only works in text channels.", ephemeral=True)
        return
    await interaction.channel.edit(slowmode_delay=seconds)
    await interaction.response.send_message(
        f"🐢 Slowmode set to **{seconds}s**." if seconds > 0 else "🐇 Slowmode disabled."
    )


@bot.tree.command(name="lock", description="Lock the current channel for @everyone")
@app_commands.checks.has_permissions(manage_channels=True)
async def mod_lock(interaction: discord.Interaction, reason: str = "Channel locked by staff"):
    if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
        return
    overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = False
    await interaction.channel.set_permissions(interaction.guild.default_role, overwrite=overwrite, reason=reason)
    await interaction.response.send_message(f"🔒 Locked {interaction.channel.mention} — {reason}")


@bot.tree.command(name="unlock", description="Unlock the current channel for @everyone")
@app_commands.checks.has_permissions(manage_channels=True)
async def mod_unlock(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
        return
    overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
    overwrite.send_messages = None
    await interaction.channel.set_permissions(interaction.guild.default_role, overwrite=overwrite)
    await interaction.response.send_message(f"🔓 Unlocked {interaction.channel.mention}.")


@bot.tree.command(name="modlogs", description="View the 10 most recent moderation actions")
@app_commands.checks.has_permissions(moderate_members=True)
async def mod_logs_cmd(interaction: discord.Interaction):
    logs = (config.get("mod_logs") or [])[-10:]
    if not logs:
        await interaction.response.send_message("No moderation actions logged yet.", ephemeral=True)
        return
    lines = [
        f"**#{entry['case']:04d}** `{entry['action']}` → **{entry['target']}** by {entry['moderator']} — *{entry['reason']}*"
        for entry in reversed(logs)
    ]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


# --- Security / Lockdown Commands ---
@bot.tree.command(name="lockdown", description="Lock all text channels and save previous permissions")
@app_commands.checks.has_permissions(administrator=True)
async def lockdown_cmd(interaction: discord.Interaction, reason: str = "Emergency lockdown"):
    if not interaction.guild:
        return
    await interaction.response.defer(ephemeral=True)
    count = await security_manager.lockdown(interaction.guild, reason=reason)
    await log_mod_action(interaction.guild, "Lockdown", "All text channels", str(interaction.user), reason, f"{count} channels")
    await interaction.followup.send(f"🔒 Locked **{count}** text channel(s).", ephemeral=True)


@bot.tree.command(name="unlockdown", description="Restore channel permissions from before lockdown")
@app_commands.checks.has_permissions(administrator=True)
async def unlockdown_cmd(interaction: discord.Interaction):
    if not interaction.guild:
        return
    await interaction.response.defer(ephemeral=True)
    count = await security_manager.unlockdown(interaction.guild)
    await log_mod_action(interaction.guild, "Unlockdown", "All text channels", str(interaction.user), "Lockdown lifted", f"{count} channels")
    await interaction.followup.send(f"🔓 Restored **{count}** text channel(s).", ephemeral=True)


# --- Backup Commands ---
backup_group = app_commands.Group(name="backup", description="Server layout backup and restore")


@backup_group.command(name="create", description="Snapshot roles, categories, channels, and permissions")
@app_commands.checks.has_permissions(administrator=True)
async def backup_create_cmd(interaction: discord.Interaction, name: str = ""):
    if not interaction.guild:
        return
    await interaction.response.defer(ephemeral=True)
    snap = backup_manager.create_snapshot(interaction.guild, name=name, created_by=str(interaction.user))
    await interaction.followup.send(
        f"💾 Saved **{snap['name']}** (`{snap['id']}`) — {snap['role_count']} roles, {snap['category_count']} categories, {snap['channel_count']} channels.",
        ephemeral=True,
    )


@backup_group.command(name="list", description="List saved server backups")
@app_commands.checks.has_permissions(administrator=True)
async def backup_list_cmd(interaction: discord.Interaction):
    items = backup_manager.list_backups(interaction.guild.id if interaction.guild else None)[:10]
    if not items:
        await interaction.response.send_message("No backups saved yet.", ephemeral=True)
        return
    lines = [f"• **`{b['id']}`** — {b['name']} ({b['role_count']}R / {b['channel_count']}C)" for b in items]
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


@backup_group.command(name="restore", description="Restore missing roles/channels/overwrites from a backup")
@app_commands.checks.has_permissions(administrator=True)
async def backup_restore_cmd(interaction: discord.Interaction, backup_id: str, dry_run: bool = False):
    if not interaction.guild:
        return
    await interaction.response.defer(ephemeral=True)
    try:
        res = await backup_manager.restore_snapshot(interaction.guild, backup_id, dry_run=dry_run)
    except KeyError:
        await interaction.followup.send("❌ Backup ID not found.", ephemeral=True)
        return
    prefix = "🧪 Dry-run" if dry_run else "✅ Restored"
    await interaction.followup.send(
        f"{prefix} `{backup_id}`: +{res['created_roles']} roles, +{res['created_categories']} categories, +{res['created_channels']} channels, {res['updated_overwrites']} overwrites.",
        ephemeral=True,
    )


bot.tree.add_command(backup_group)


# --- Poll Command ---
@bot.tree.command(name="poll", description="Create an interactive persistent poll")
@app_commands.describe(
    question="Poll question",
    options="Comma-separated options (2 to 10, e.g. 'Yes, No, Maybe')",
    allow_multiple="Allow voting for multiple options",
    duration_minutes="Optional auto-close timer in minutes (0 = manual close)",
)
async def create_poll_cmd(
    interaction: discord.Interaction,
    question: str,
    options: str,
    allow_multiple: bool = False,
    duration_minutes: app_commands.Range[int, 0, 10080] = 0,
):
    if not isinstance(interaction.channel, discord.TextChannel):
        await interaction.response.send_message("❌ Polls can only be posted in text channels.", ephemeral=True)
        return
    opt_list = [o.strip() for o in options.split(",") if o.strip()]
    if len(opt_list) < 2 or len(opt_list) > 10:
        await interaction.response.send_message("❌ Provide between **2** and **10** comma-separated options.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    msg = await poll_manager.create_poll(
        channel=interaction.channel,
        question=question,
        options=opt_list,
        allow_multiple=allow_multiple,
        duration_minutes=duration_minutes or None,
        creator_id=str(interaction.user.id),
        creator_name=str(interaction.user),
    )
    await interaction.followup.send(f"✅ Poll posted: {msg.jump_url}", ephemeral=True)


# --- Security & Moderation Events ---
@bot.event
async def on_member_join(member: discord.Member):
    await security_manager.handle_member_join(member)


@bot.event
async def on_guild_channel_delete(channel: discord.abc.GuildChannel):
    if getattr(channel, "guild", None):
        await security_manager.record_nuke_action(channel.guild, "channel_delete", f"#{channel.name}")


@bot.event
async def on_guild_role_delete(role: discord.Role):
    await security_manager.record_nuke_action(role.guild, "role_delete", f"@{role.name}")


@bot.event
async def on_member_ban(guild: discord.Guild, user: discord.User):
    await security_manager.record_nuke_action(guild, "member_ban", f"{user} ({user.id})")


@bot.event
async def on_webhooks_update(channel: discord.abc.GuildChannel):
    if getattr(channel, "guild", None):
        await security_manager.record_nuke_action(channel.guild, "webhook_create", f"#{channel.name}")


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    await reaction_role_manager.handle_reaction(payload, add=True)


@bot.event
async def on_raw_reaction_remove(payload: discord.RawReactionActionEvent):
    await reaction_role_manager.handle_reaction(payload, add=False)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    reason = automod_manager.check_message(message)
    if reason:
        await automod_manager.enforce(message, reason)
        return

    content_lower = message.content.lower()
    for item in config.get("faqs", []):
        if any(re.search(rf"\b{re.escape(kw)}\b", content_lower) for kw in item["keywords"]):
            await message.reply(item["answer"], mention_author=False)
            break

    await bot.process_commands(message)


@bot.event
async def on_ready():
    ticket_manager.register_views()
    register_recording_views()
    poll_manager.register_views()
    app_manager.register_views()
    await bot.tree.sync()
    if not check_youtube_uploads.is_running():
        check_youtube_uploads.start()
    if not background_timers_loop.is_running():
        background_timers_loop.start()
    print(f"Logged in as {bot.user} | Slash commands synced.")


async def main():
    api_app = create_api(
        bot,
        config,
        save_config,
        resolve_youtube_channel,
        RecordingView,
        DEFAULT_TZ,
        ticket_manager=ticket_manager,
        reaction_role_manager=reaction_role_manager,
        automod_manager=automod_manager,
        poll_manager=poll_manager,
        security_manager=security_manager,
        backup_manager=backup_manager,
        app_manager=app_manager,
        char_manager=char_manager,
    )
    port = int(os.getenv("PORT", 8000))
    server = uvicorn.Server(
        uvicorn.Config(api_app, host="0.0.0.0", port=port, log_level="warning")
    )
    async with bot:
        api_task = asyncio.create_task(server.serve())
        try:
            await bot.start(TOKEN)
        finally:
            server.should_exit = True
            await api_task


if __name__ == "__main__":
    asyncio.run(main())
