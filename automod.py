import re
import time
from datetime import timedelta
import discord


class AutoModManager:
    DEFAULT_SETTINGS = {
        "enabled": True,
        "log_channel_id": None,
        "block_invites": True,
        "block_links": False,
        "max_mentions": 5,
        "max_lines": 12,
        "caps_percent": 75,
        "caps_min_length": 12,
        "spam_messages": 5,
        "spam_seconds": 6,
        "timeout_minutes": 10,
        "warn_threshold": 3,
        "blocked_words": [],
        "exempt_role_ids": [],
        "exempt_channel_ids": [],
        "warnings": {},
        "warning_history": {},
    }

    INVITE_RE = re.compile(
        r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord(?:app)?\.com/invite)/[a-zA-Z0-9-]+",
        re.I,
    )
    URL_RE = re.compile(r"https?://[^\s<>]+", re.I)

    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn
        self._recent: dict[int, list[float]] = {}

    @property
    def settings(self) -> dict:
        am = self.config.setdefault("automod", {})
        for k, v in self.DEFAULT_SETTINGS.items():
            if k not in am:
                am[k] = list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v
        return am

    def _is_exempt(self, message: discord.Message) -> bool:
        if not isinstance(message.author, discord.Member):
            return True
        if message.author.guild_permissions.manage_messages or message.author.guild_permissions.administrator:
            return True
        am = self.settings
        if str(message.channel.id) in [str(x) for x in am.get("exempt_channel_ids", [])]:
            return True
        exempt_roles = {str(x) for x in am.get("exempt_role_ids", [])}
        if any(str(r.id) in exempt_roles for r in message.author.roles):
            return True
        return False

    def check_message(self, message: discord.Message) -> str | None:
        am = self.settings
        if not am.get("enabled", True):
            return None
        if self._is_exempt(message):
            return None

        content = message.content or ""
        lower = content.lower()

        for word in am.get("blocked_words", []):
            w = str(word).strip().lower()
            if w and re.search(rf"\b{re.escape(w)}\b", lower):
                return f"Blocked word (`{w}`)"

        if am.get("block_invites", True) and self.INVITE_RE.search(content):
            return "Discord invite link"

        if am.get("block_links", False) and self.URL_RE.search(content):
            return "External link"

        max_mentions = int(am.get("max_mentions", 5))
        if max_mentions > 0 and len(message.mentions) + len(message.role_mentions) > max_mentions:
            return f"Mass mentions (>{max_mentions})"

        max_lines = int(am.get("max_lines", 12))
        if max_lines > 0 and content.count("\n") + 1 > max_lines:
            return f"Line spam (>{max_lines} lines)"

        caps_min = int(am.get("caps_min_length", 12))
        caps_pct = int(am.get("caps_percent", 75))
        letters = [c for c in content if c.isalpha()]
        if caps_min > 0 and len(letters) >= caps_min:
            upper = sum(1 for c in letters if c.isupper())
            if (upper / len(letters)) * 100 >= caps_pct:
                return f"Excessive caps ({int((upper / len(letters)) * 100)}%)"

        spam_msgs = int(am.get("spam_messages", 5))
        spam_secs = int(am.get("spam_seconds", 6))
        if spam_msgs > 0 and spam_secs > 0:
            now = time.monotonic()
            bucket = self._recent.setdefault(message.author.id, [])
            bucket.append(now)
            bucket[:] = [t for t in bucket if now - t <= spam_secs]
            if len(bucket) >= spam_msgs:
                bucket.clear()
                return f"Message flood ({spam_msgs} msgs / {spam_secs}s)"

        return None

    async def warn_user(
        self,
        member: discord.Member,
        reason: str,
        channel: discord.abc.Messageable | None = None,
        content_preview: str | None = None,
    ) -> tuple[int, bool]:
        am = self.settings
        uid = str(member.id)
        warnings = am.setdefault("warnings", {})
        count = int(warnings.get(uid, 0)) + 1
        warnings[uid] = count

        history = am.setdefault("warning_history", {}).setdefault(uid, [])
        history.append({
            "reason": reason,
            "channel": getattr(channel, "name", None) or "DM/System",
            "timestamp": int(discord.utils.utcnow().timestamp()),
            "source": "content" if content_preview else "manual",
        })
        self.save_config(self.config)

        threshold = int(am.get("warn_threshold", 3))
        timeout_mins = int(am.get("timeout_minutes", 10))
        timed_out = False

        if threshold > 0 and count >= threshold and timeout_mins > 0:
            try:
                await member.timeout(
                    discord.utils.utcnow() + timedelta(minutes=timeout_mins),
                    reason=f"AutoMod: {reason} ({count} warnings)",
                )
                timed_out = True
            except Exception:
                timed_out = False

        log_ch_id = am.get("log_channel_id")
        if log_ch_id:
            log_ch = self.bot.get_channel(int(log_ch_id))
            if log_ch:
                embed = discord.Embed(
                    title="🛡️ AutoMod Action",
                    color=discord.Color.red() if timed_out else discord.Color.orange(),
                )
                embed.add_field(name="User", value=f"{member.mention} (`{member.id}`)", inline=True)
                if channel and hasattr(channel, "mention"):
                    embed.add_field(name="Channel", value=channel.mention, inline=True)
                embed.add_field(name="Reason", value=reason, inline=True)
                embed.add_field(name="Warnings", value=str(count), inline=True)
                if timed_out:
                    embed.add_field(name="Punishment", value=f"Timeout {timeout_mins}m", inline=True)
                if content_preview:
                    embed.add_field(name="Content", value=content_preview[:1000], inline=False)
                try:
                    await log_ch.send(embed=embed)
                except Exception:
                    pass

        return count, timed_out

    async def enforce(self, message: discord.Message, reason: str) -> None:
        am = self.settings
        try:
            await message.delete()
        except Exception:
            pass

        if not isinstance(message.author, discord.Member):
            return

        count, timed_out = await self.warn_user(
            message.author,
            reason,
            channel=message.channel,
            content_preview=message.content,
        )
        timeout_mins = int(am.get("timeout_minutes", 10))

        note = f"⚠️ {message.author.mention}, message removed: **{reason}** (Warning #{count})"
        if timed_out:
            note += f" — Timed out for **{timeout_mins}m**."

        try:
            await message.channel.send(note, delete_after=8)
        except Exception:
            pass
