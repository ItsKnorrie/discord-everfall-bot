import os
import re
import json
import asyncio
from datetime import datetime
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
    "automod": dict(AutoModManager.DEFAULT_SETTINGS),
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
async def recording_reminders_loop():
    recs = config.get("recordings") or {}
    now = int(datetime.now(ZoneInfo(DEFAULT_TZ)).timestamp())
    changed = False

    for mid, entry in recs.items():
        reminder_ts = entry.get("reminder_ts")
        if not reminder_ts or entry.get("reminded") is True:
            continue
        if now < int(reminder_ts):
            continue

        ch_id = entry.get("channel_id")
        if not ch_id:
            continue
        channel = bot.get_channel(int(ch_id))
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

    if changed:
        save_config(config)


@recording_reminders_loop.before_loop
async def before_recording_reminders():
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


faq_group = app_commands.Group(name="faq", description="Manage automatic keyword replies")


@faq_group.command(name="add", description="Add a keyword auto-reply")
@app_commands.describe(
    keywords="Comma-separated trigger phrases (e.g. 'server ip, how to join, modpack')",
    answer="The reply the bot will send"
)
@app_commands.checks.has_permissions(manage_guild=True)
async def faq_add(interaction: discord.Interaction, keywords: str, answer: str):
    kw_list = [k.strip().lower() for k in keywords.split(",") if k.strip()]
    if not kw_list:
        await interaction.response.send_message("❌ Provide at least one keyword.", ephemeral=True)
        return
    config["faqs"].append({"keywords": kw_list, "answer": answer})
    save_config(config)
    await interaction.response.send_message(f"✅ Added auto-reply for: `{', '.join(kw_list)}`", ephemeral=True)


@faq_group.command(name="remove", description="Remove an auto-reply by its index number (see /faq list)")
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

warn_group = app_commands.Group(name="warn", description="Manage member warnings")


@warn_group.command(name="add", description="Warn a member and persist to Firestore")
@app_commands.checks.has_permissions(moderate_members=True)
async def warn_add(interaction: discord.Interaction, member: discord.Member, reason: str = "Rule violation"):
    count, timed_out = await automod_manager.warn_user(member, reason, channel=interaction.channel)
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
    warnings = config.setdefault("automod", {}).setdefault("warnings", {})
    warnings.pop(str(member.id), None)
    save_config(config)
    await interaction.response.send_message(f"🧹 Cleared warnings for {member.mention}.", ephemeral=True)


bot.tree.add_command(warn_group)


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
    await bot.tree.sync()
    if not check_youtube_uploads.is_running():
        check_youtube_uploads.start()
    if not recording_reminders_loop.is_running():
        recording_reminders_loop.start()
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
