import time
from collections import defaultdict, deque
import discord


def _parse_id(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return None


class SecurityManager:
    DEFAULT_SETTINGS = {
        "raid_enabled": True,
        "raid_joins_threshold": 8,
        "raid_window_seconds": 15,
        "raid_min_account_days": 3,
        "raid_action": "lockdown",  # "lockdown" | "alert_only"
        "raid_active": False,
        "nuke_enabled": True,
        "nuke_threshold": 3,
        "nuke_window_seconds": 60,
        "nuke_strip_roles": True,
        "whitelist_user_ids": [],
        "visible_role_ids": [],
        "alert_channel_id": None,
        "lockdown_active": False,
        "lockdown_snapshots": {},  # guild_id -> {channel_id: {"send_messages": bool|None}}
    }

    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn
        self._joins: dict[int, deque[float]] = defaultdict(deque)
        self._nuke_events: dict[tuple[int, int, str], deque[float]] = defaultdict(deque)

    @property
    def settings(self) -> dict:
        sec = self.config.setdefault("security", {})
        for k, v in self.DEFAULT_SETTINGS.items():
            if k not in sec:
                sec[k] = list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v
        return sec

    def _is_whitelisted(self, guild: discord.Guild, user_id: int) -> bool:
        if user_id == guild.owner_id or user_id == getattr(self.bot.user, "id", None):
            return True
        wl = {str(x) for x in self.settings.get("whitelist_user_ids", [])}
        return str(user_id) in wl

    async def _send_alert(self, guild: discord.Guild, embed: discord.Embed) -> None:
        ch_id = _parse_id(self.settings.get("alert_channel_id")) or _parse_id(
            (self.config.get("automod") or {}).get("log_channel_id")
        )
        if not ch_id:
            return
        ch = guild.get_channel(ch_id)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(ch_id)
            except Exception:
                ch = None
        if isinstance(ch, discord.TextChannel):
            try:
                await ch.send(embed=embed)
            except Exception:
                pass

    # --- Panic Lockdown ---
    async def lockdown(self, guild: discord.Guild, reason: str = "Panic lockdown") -> int:
        sec = self.settings
        snapshots = sec.setdefault("lockdown_snapshots", {})
        guild_snap = snapshots.setdefault(str(guild.id), {})
        locked_count = 0

        for channel in guild.text_channels:
            cid = str(channel.id)
            current = channel.overwrites_for(guild.default_role)
            if cid not in guild_snap:
                guild_snap[cid] = {"send_messages": current.send_messages}
            if current.send_messages is not False:
                current.send_messages = False
                try:
                    await channel.set_permissions(guild.default_role, overwrite=current, reason=reason)
                    locked_count += 1
                except Exception:
                    pass

        sec["lockdown_active"] = True
        self.save_config(self.config)
        return locked_count

    async def unlockdown(self, guild: discord.Guild, reason: str = "Lockdown lifted") -> int:
        sec = self.settings
        snapshots = sec.get("lockdown_snapshots") or {}
        guild_snap = snapshots.pop(str(guild.id), {})
        restored = 0

        for channel in guild.text_channels:
            cid = str(channel.id)
            if cid not in guild_snap:
                continue
            prev = guild_snap[cid].get("send_messages")
            current = channel.overwrites_for(guild.default_role)
            current.send_messages = prev
            try:
                await channel.set_permissions(guild.default_role, overwrite=current, reason=reason)
                restored += 1
            except Exception:
                pass

        sec["lockdown_active"] = False
        sec["raid_active"] = False
        self.save_config(self.config)
        return restored

    # --- Anti-Raid ---
    async def handle_member_join(self, member: discord.Member) -> None:
        sec = self.settings
        if not sec.get("raid_enabled", True):
            return

        guild = member.guild
        now = time.monotonic()
        window = max(1, int(sec.get("raid_window_seconds", 15)))
        threshold = max(2, int(sec.get("raid_joins_threshold", 8)))
        min_days = max(0, int(sec.get("raid_min_account_days", 3)))

        bucket = self._joins[guild.id]
        bucket.append(now)
        while bucket and now - bucket[0] > window:
            bucket.popleft()

        age_days = (discord.utils.utcnow() - member.created_at).total_seconds() / 86400
        suspicious_new = min_days > 0 and age_days < min_days

        if len(bucket) >= threshold and not sec.get("raid_active"):
            sec["raid_active"] = True
            self.save_config(self.config)

            action = sec.get("raid_action", "lockdown")
            locked = await self.lockdown(guild, reason="Anti-Raid auto-lockdown") if action == "lockdown" else 0

            embed = discord.Embed(
                title="🚨 Anti-Raid Triggered",
                description=f"**{len(bucket)}** joins in **{window}s**."
                + (f" Auto-locked **{locked}** channels." if locked else ""),
                color=discord.Color.red(),
            )
            embed.add_field(name="Latest Join", value=f"{member.mention} (`{member.id}`)", inline=True)
            embed.add_field(name="Account Age", value=f"{age_days:.1f} days", inline=True)
            await self._send_alert(guild, embed)
        elif sec.get("raid_active") and suspicious_new:
            embed = discord.Embed(
                title="⚠️ Raid Wave Join",
                description=f"{member.mention} (`{member.id}`) joined during active raid (age: **{age_days:.1f}d**).",
                color=discord.Color.orange(),
            )
            await self._send_alert(guild, embed)

    # --- Anti-Nuke ---
    async def record_nuke_action(self, guild: discord.Guild, action_type: str, target_label: str) -> None:
        sec = self.settings
        if not sec.get("nuke_enabled", True):
            return
        if not guild.me or not guild.me.guild_permissions.view_audit_log:
            return

        audit_map = {
            "channel_delete": discord.AuditLogAction.channel_delete,
            "role_delete": discord.AuditLogAction.role_delete,
            "member_ban": discord.AuditLogAction.ban,
            "webhook_create": discord.AuditLogAction.webhook_create,
        }
        audit_action = audit_map.get(action_type)
        if not audit_action:
            return

        actor: discord.abc.User | None = None
        try:
            async for entry in guild.audit_logs(limit=3, action=audit_action):
                if (discord.utils.utcnow() - entry.created_at).total_seconds() <= 10:
                    actor = entry.user
                    break
        except Exception:
            return

        if not actor or self._is_whitelisted(guild, actor.id):
            return

        now = time.monotonic()
        window = max(5, int(sec.get("nuke_window_seconds", 60)))
        threshold = max(1, int(sec.get("nuke_threshold", 3)))

        key = (guild.id, actor.id, action_type)
        bucket = self._nuke_events[key]
        bucket.append(now)
        while bucket and now - bucket[0] > window:
            bucket.popleft()

        if len(bucket) < threshold:
            return

        bucket.clear()
        stripped_roles = 0
        member = guild.get_member(actor.id)

        if sec.get("nuke_strip_roles", True) and member and member.top_role < guild.me.top_role:
            removable = [r for r in member.roles if not r.is_default() and not r.managed and r < guild.me.top_role]
            if removable:
                try:
                    await member.remove_roles(*removable, reason=f"Anti-Nuke: {action_type}")
                    stripped_roles = len(removable)
                except Exception:
                    stripped_roles = 0

        embed = discord.Embed(
            title="🛡️ Anti-Nuke Triggered",
            description=f"**{actor}** (`{actor.id}`) hit **{threshold}x** `{action_type}` in **{window}s**.",
            color=discord.Color.red(),
        )
        embed.add_field(name="Latest Target", value=target_label, inline=True)
        embed.add_field(name="Roles Stripped", value=str(stripped_roles), inline=True)
        await self._send_alert(guild, embed)
