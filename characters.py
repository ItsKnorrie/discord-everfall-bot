import time
import uuid
import discord


def _parse_color(hex_str: str | None) -> discord.Color:
    cleaned = (hex_str or "#68b85b").strip().lstrip("#")
    if len(cleaned) == 6:
        try:
            return discord.Color(int(cleaned, 16))
        except ValueError:
            pass
    return discord.Color.green()


class CharacterManager:
    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn

    def _state(self) -> dict:
        st = self.config.setdefault("characters_state", {
            "mode": "hardcore",
            "default_lives": 1,
            "items": {},
        })
        st.setdefault("mode", "hardcore")
        st.setdefault("default_lives", 1)
        st.setdefault("items", {})
        return st

    def get_overview(self) -> dict:
        st = self._state()
        items = list(st["items"].values())
        items.sort(key=lambda x: x.get("created_at", 0))
        return {
            "mode": st["mode"],
            "max_lives": 1 if st["mode"] == "hardcore" else 3,
            "characters": items,
        }

    def _build_embed(self, char: dict, mode: str) -> discord.Embed:
        max_lives = 1 if mode == "hardcore" else 3
        lives = int(char.get("lives", max_lives))
        hearts = "❤️" * max(0, lives) + "🖤" * max(0, max_lives - max(0, lives))
        mode_label = "Hardcore (1 Life)" if mode == "hardcore" else "LifeSMP (3 Lives)"

        embed = discord.Embed(
            title=char.get("name", "Character"),
            description=char.get("bio") or "*No description set.*",
            color=_parse_color(char.get("color", "#68b85b")),
        )
        embed.add_field(name="Lives", value=f"{hearts} (`{lives}/{max_lives}`)", inline=True)
        embed.add_field(name="Current Arc", value=char.get("arc") or "Unassigned", inline=True)
        embed.add_field(name="Status", value=char.get("status") or "Alive", inline=True)
        embed.set_footer(text=f"Everfall SMP • {mode_label}")

        image_url = (char.get("image_url") or "").strip()
        if image_url.startswith(("http://", "https://")):
            embed.set_thumbnail(url=image_url)
        return embed

    async def _sync_message(self, char: dict, mode: str) -> None:
        ch_id = char.get("channel_id")
        msg_id = char.get("message_id")
        if not ch_id or not msg_id:
            return
        ch = self.bot.get_channel(int(ch_id))
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(int(ch_id))
            except Exception:
                return
        if not isinstance(ch, discord.TextChannel):
            return
        try:
            msg = await ch.fetch_message(int(msg_id))
            await msg.edit(embed=self._build_embed(char, mode))
        except Exception:
            pass

    async def create_character(
        self,
        channel: discord.TextChannel,
        name: str,
        arc: str = "Arc I",
        status: str = "Alive",
        bio: str = "",
        image_url: str = "",
        color: str = "#68b85b",
    ) -> dict:
        st = self._state()
        max_lives = 1 if st["mode"] == "hardcore" else 3
        cid = f"char_{int(time.time())}_{uuid.uuid4().hex[:5]}"
        char = {
            "id": cid,
            "name": name.strip(),
            "arc": arc.strip() or "Arc I",
            "status": status.strip() or "Alive",
            "bio": bio.strip(),
            "image_url": image_url.strip(),
            "color": color or "#68b85b",
            "lives": max_lives,
            "channel_id": str(channel.id),
            "message_id": None,
            "created_at": int(time.time()),
        }
        msg = await channel.send(embed=self._build_embed(char, st["mode"]))
        char["message_id"] = str(msg.id)
        st["items"][cid] = char
        self.save_config(self.config)
        return char

    async def update_character(self, char_id: str, patch: dict) -> dict | None:
        st = self._state()
        char = st["items"].get(char_id)
        if not char:
            return None
        for field in ("name", "arc", "status", "bio", "image_url", "color"):
            if field in patch and patch[field] is not None:
                char[field] = str(patch[field]).strip()
        if "lives" in patch and patch["lives"] is not None:
            max_lives = 1 if st["mode"] == "hardcore" else 3
            char["lives"] = max(0, min(max_lives, int(patch["lives"])))
        self.save_config(self.config)
        await self._sync_message(char, st["mode"])
        return char

    async def adjust_lives(self, char_id: str, delta: int) -> dict | None:
        st = self._state()
        char = st["items"].get(char_id)
        if not char:
            return None
        max_lives = 1 if st["mode"] == "hardcore" else 3
        new_lives = max(0, min(max_lives, int(char.get("lives", max_lives)) + int(delta)))
        char["lives"] = new_lives
        if new_lives == 0 and char.get("status") == "Alive":
            char["status"] = "Eliminated"
        elif new_lives > 0 and char.get("status") == "Eliminated":
            char["status"] = "Alive"
        self.save_config(self.config)
        await self._sync_message(char, st["mode"])
        return char

    async def switch_to_lifesmp(self) -> dict:
        st = self._state()
        st["mode"] = "lifesmp"
        st["default_lives"] = 3
        for char in st["items"].values():
            char["lives"] = 3
            if char.get("status") == "Eliminated":
                char["status"] = "Alive"
        self.save_config(self.config)
        for char in st["items"].values():
            await self._sync_message(char, "lifesmp")
        return self.get_overview()

    async def delete_character(self, char_id: str) -> bool:
        st = self._state()
        char = st["items"].pop(char_id, None)
        if not char:
            return False
        self.save_config(self.config)
        return True
