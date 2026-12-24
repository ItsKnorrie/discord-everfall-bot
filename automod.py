import re
import time
from datetime import timedelta
import discord


class AutoModManager:
    DEFAULT_SETTINGS = {
        "enabled": True,
        "log_channel_id": None,
        "exempt_role_ids": [],
        "exempt_channel_ids": [],
        "blocked_words": [],
        "block_invites": True,
        "block_links": False,
        "max_mentions": 5,
        "max_lines": 15,
        "caps_percent": 75,
        "spam_max_messages": 5,
        "spam_window_seconds": 6,
        "warn_timeout_threshold": 3,
        "timeout_minutes": 10,
        "warnings": {},  # user_id_str: int
    }

    def __init__(self, bot, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config_fn = save_config_fn
        self.recent_messages: dict[tuple[int, int], list[float]] = {}

        raw = self.config.setdefault("automod", {})
        for k, v in self.DEFAULT_SETTINGS.items():
            raw.setdefault(k, v if not isinstance(v, (dict, list)) else list(v) if isinstance(v, list) else dict(v))

    @property
    def data(self) -> dict:
        return self.config["automod"]

    def is_exempt(self, message: discord.Message) -> bool:
        member = message.author
        if not isinstance(member, discord.Member):
            return True
        if member.bot or member.guild_permissions.administrator or member.guild_permissions.manage_guild:
            return True
        if str(message.channel.id) in {str(x) for x in self.data.get("exempt_role_ids", [])}:
            return False
        exempt_channels = {str(x) for x in self.data.get("exempt_channel_ids", [])}
        if str(message.channel.id) in exempt_channels:
            return True
        exempt_roles = {str(x) for x in self.data.get("exempt_role_ids", [])}
        return any(str(r.id) in exempt_roles for r in member.roles)

    def check_message(self, message: discord.Message) -> str | None:
        if not self.data.get("enabled", True) or self.is_exempt(message):
            return None

        content = message.content or ""
        lower = content.lower()

        for word in self.data.get("blocked_words", []):
            w = str(word).strip().lower()
            if w and re.search(rf"\b{re.escape(w)}\b", lower):
                return f"Blocked word: `{w}`"

        if self.data.get("block_invites") and re.search(r"(discord\.gg|discordapp\.com/invite|discord\.com/invite)/\S+", lower):
            return "Discord invite link"

        if self.data.get("block_links") and re.search(r"https?://\S+", lower):
            return "External link"

        max_mentions = int(self.data.get("max_mentions", 5))
        if max_mentions > 0 and (len(message.mentions) + len(message.role_mentions)) > max_mentions:
            return f"Mention spam ({len(message.mentions) + len(message.role_mentions)} > {max_mentions})"

        max_lines = int(self.data.get("max_lines", 15))
        if max_lines > 0 and (content.count("\n") + 1) > max_lines:
            return f"Line spam ({content.count(chr(10)) + 1} > {max_lines})"

        caps_threshold = int(self.data.get("caps_percent", 75))
        letters = [c for c in content if c.isalpha()]
        if len(letters) >= 10 and caps_threshold > 0:
            ratio = (sum(1 for c in letters if c.isupper()) / len(letters)) * 100
            if ratio >= caps_threshold:
                return f"Caps spam ({ratio:.0f}%)"

        spam_max = int(self.data.get("spam_max_messages", 5))
        spam_window = float(self.data.get("spam_window_seconds", 6))
        if spam_max > 0 and message.guild:
            key = (message.guild.id, message.author.id)
            now = time.monotonic()
            bucket = [t for t in self.recent_messages.get(key, []) if now - t <= spam_window]
            bucket.append(now)
            self.recent_messages[key] = bucket
            if len(bucket) > spam_max:
                self.recent_messages[key] = []
                return f"Message spam ({len(bucket)} in {spam_window:.0f}s)"

        return None

    async def enforce(self, message: discord.Message, reason: str) -> bool:
        try:
            await message.delete()
        except Exception:
            pass

        uid_str = str(message.author.id)
        warnings = self.data.setdefault("warnings", {})
        count = int(warnings.get(uid_str, 0)) + 1
        warnings[uid_str] = count
        self.save_config_fn(self.config)

        threshold = int(self.data.get("warn_timeout_threshold", 3))
        timeout_mins = int(self.data.get("timeout_minutes", 10))
        timed_out = False

        if threshold > 0 and count >= threshold and isinstance(message.author, discord.Member):
            try:
                until = discord.utils.utcnow() + timedelta(minutes=timeout_mins)
                await message.author.timeout(until, reason=f"AutoMod: {reason}")
                warnings[uid_str] = 0
                self.save_config_fn(self.config)
                timed_out = True
            except Exception:
                pass

        try:
            msg = f"⚠️ {message.author.mention}, message removed ({reason}). Warning `{count}/{threshold}`."
            if timed_out:
                msg += f" Timed out for **{timeout_mins}m**."
            await message.channel.send(msg, delete_after=8)
        except Exception:
            pass

        log_cid = self.data.get("log_channel_id")
        if log_cid:
            try:
                log_ch = self.bot.get_channel(int(log_cid)) or await self.bot.fetch_channel(int(log_cid))
                embed = discord.Embed(
                    title="🛡️ AutoMod Action",
                    color=0xC94A4A,
                    description=(
                        f"**User:** {message.author.mention} (`{message.author.id}`)\n"
                        f"**Channel:** {message.channel.mention}\n"
                        f"**Reason:** {reason}\n"
                        f"**Warnings:** {count}/{threshold}\n"
                        f"**Timed out:** {'Yes' if timed_out else 'No'}"
                    ),
                )
                if message.content:
                    embed.add_field(name="Message", value=message.content[:1000], inline=False)
                await log_ch.send(embed=embed)
            except Exception:
                pass

        return True
