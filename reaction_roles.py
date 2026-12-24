import discord


class ReactionRoleManager:
    def __init__(self, bot, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config_fn = save_config_fn
        self.config.setdefault("reaction_roles", {})

    @property
    def data(self) -> dict:
        return self.config["reaction_roles"]

    async def create_panel(
        self,
        channel_id: int,
        title: str,
        description: str,
        mappings: list[dict],  # [{"emoji": "⚔️", "role_id": "123..."}]
    ) -> str:
        ch = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        lines = [description.strip()] if description.strip() else []
        clean_map = {}

        for item in mappings:
            emoji = str(item["emoji"]).strip()
            role_id = int(item["role_id"])
            role = ch.guild.get_role(role_id)
            if not emoji or not role:
                continue
            clean_map[emoji] = role_id
            lines.append(f"{emoji} → {role.mention}")

        embed = discord.Embed(
            title=title.strip() or "Reaction Roles",
            description="\n".join(lines) or "React below to get roles.",
            color=0x68B85B,
        )
        msg = await ch.send(embed=embed)

        for emoji in clean_map:
            try:
                await msg.add_reaction(emoji)
            except Exception:
                pass

        self.data[str(msg.id)] = {
            "guild_id": ch.guild.id,
            "channel_id": ch.id,
            "title": title.strip() or "Reaction Roles",
            "roles": clean_map,
        }
        self.save_config_fn(self.config)
        return str(msg.id)

    def list_panels(self) -> list[dict]:
        out = []
        for mid, entry in self.data.items():
            guild = self.bot.get_guild(int(entry.get("guild_id", 0)))
            roles_list = []
            for emoji, rid in (entry.get("roles") or {}).items():
                role = guild.get_role(int(rid)) if guild else None
                roles_list.append({
                    "emoji": emoji,
                    "role_id": str(rid),
                    "role_name": role.name if role else str(rid),
                })
            out.append({
                "message_id": mid,
                "channel_id": str(entry.get("channel_id", "")),
                "title": entry.get("title", "Reaction Roles"),
                "roles": roles_list,
            })
        return out

    async def delete_panel(self, message_id: str):
        entry = self.data.pop(str(message_id), None)
        self.save_config_fn(self.config)
        if entry:
            try:
                ch = self.bot.get_channel(int(entry["channel_id"])) or await self.bot.fetch_channel(int(entry["channel_id"]))
                msg = await ch.fetch_message(int(message_id))
                await msg.delete()
            except Exception:
                pass

    async def handle_reaction(self, payload: discord.RawReactionActionEvent, add: bool):
        if payload.user_id == self.bot.user.id:
            return
        entry = self.data.get(str(payload.message_id))
        if not entry:
            return
        emoji_key = str(payload.emoji)
        role_id = (entry.get("roles") or {}).get(emoji_key)
        if not role_id:
            return

        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        member = guild.get_member(payload.user_id) or await guild.fetch_member(payload.user_id)
        role = guild.get_role(int(role_id))
        if not member or not role:
            return

        try:
            if add:
                await member.add_roles(role, reason="Reaction Role")
            else:
                await member.remove_roles(role, reason="Reaction Role")
        except Exception:
            pass
