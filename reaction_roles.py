import re
import discord


def _parse_id(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return None


def _parse_emoji(raw: str):
    text = (raw or "").strip()
    if not text:
        return None
    m = re.fullmatch(r"<a?:([a-zA-Z0-9_]+):(\d+)>", text)
    if m:
        return discord.PartialEmoji(name=m.group(1), id=int(m.group(2)), animated=text.startswith("<a:"))
    return text


class ReactionRoleManager:
    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn

    def _panels_cfg(self) -> dict:
        return self.config.setdefault("reaction_roles", {})

    async def create_panel(
        self,
        channel: discord.TextChannel,
        title: str,
        description: str,
        mappings: list[dict],
    ) -> discord.Message:
        if not isinstance(channel, discord.TextChannel):
            raise ValueError("Reaction role target must be a Discord text channel.")

        guild = channel.guild
        clean_mappings: list[dict] = []
        lines: list[str] = []

        for item in mappings or []:
            if not isinstance(item, dict):
                continue
            emoji_str = str(item.get("emoji", "")).strip()
            role_id = _parse_id(item.get("role_id") or item.get("id"))
            if not emoji_str or not role_id:
                continue
            role = guild.get_role(role_id)
            role_mention = role.mention if role else f"<@&{role_id}>"
            clean_mappings.append({"emoji": emoji_str, "role_id": role_id})
            lines.append(f"{emoji_str} → {role_mention}")

        if not clean_mappings:
            raise ValueError("At least one valid emoji + role mapping is required.")

        embed = discord.Embed(
            title=title or "🎭 Self-Assignable Roles",
            description=(description or "React below to grab or remove your roles!") + "\n\n" + "\n".join(lines),
            color=discord.Color.from_str("#68b85b"),
        )

        msg = await channel.send(embed=embed)

        for entry in clean_mappings:
            emoji_obj = _parse_emoji(entry["emoji"])
            if emoji_obj is not None:
                try:
                    await msg.add_reaction(emoji_obj)
                except Exception:
                    pass

        panels = self._panels_cfg()
        panels[str(msg.id)] = {
            "channel_id": channel.id,
            "guild_id": guild.id,
            "title": title or "🎭 Self-Assignable Roles",
            "description": description or "",
            "mappings": clean_mappings,
        }
        self.save_config(self.config)
        return msg

    async def delete_panel(self, message_id: str) -> None:
        panels = self._panels_cfg()
        key = str(message_id)
        entry = panels.pop(key, None)
        self.save_config(self.config)

        if not entry:
            return

        ch_id = _parse_id(entry.get("channel_id"))
        msg_id = _parse_id(key)
        if not ch_id or not msg_id:
            return

        channel = self.bot.get_channel(ch_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(ch_id)
            except Exception:
                channel = None

        if isinstance(channel, discord.TextChannel):
            try:
                msg = await channel.fetch_message(msg_id)
                await msg.delete()
            except Exception:
                pass

    async def handle_reaction(self, payload: discord.RawReactionActionEvent, add: bool) -> None:
        if not payload.guild_id or payload.user_id == getattr(self.bot.user, "id", None):
            return

        panels = self._panels_cfg()
        panel = panels.get(str(payload.message_id))
        if not panel:
            return

        mappings = panel.get("mappings") or panel.get("roles") or panel.get("entries") or []
        emoji_str = str(payload.emoji)
        emoji_name = payload.emoji.name
        emoji_id = payload.emoji.id

        matched_role_id = None
        for entry in mappings:
            if not isinstance(entry, dict):
                continue
            target = str(entry.get("emoji", "")).strip()
            custom_match = re.fullmatch(r"<a?:([a-zA-Z0-9_]+):(\d+)>", target)
            if custom_match and emoji_id is not None and int(custom_match.group(2)) == int(emoji_id):
                matched_role_id = _parse_id(entry.get("role_id"))
                break
            if target == emoji_str or (emoji_name and target == emoji_name):
                matched_role_id = _parse_id(entry.get("role_id"))
                break

        if not matched_role_id:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return

        role = guild.get_role(matched_role_id)
        if not role:
            return

        member = payload.member
        if member is None:
            try:
                member = await guild.fetch_member(payload.user_id)
            except Exception:
                return

        try:
            if add:
                await member.add_roles(role, reason="Reaction Role Panel")
            else:
                await member.remove_roles(role, reason="Reaction Role Panel")
        except Exception:
            pass
