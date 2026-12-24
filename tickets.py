import io
from datetime import datetime, timezone
import discord


class TicketOpenView(discord.ui.View):
    def __init__(self, manager):
        super().__init__(timeout=None)
        self.manager = manager

    @discord.ui.button(
        label="Open Ticket",
        style=discord.ButtonStyle.success,
        emoji="🎟️",
        custom_id="everfall_ticket_open",
    )
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if guild is None:
            return await interaction.followup.send("Server only.", ephemeral=True)

        existing = self.manager.find_user_ticket(guild.id, interaction.user.id)
        if existing:
            return await interaction.followup.send(f"You already have an open ticket: {existing.mention}", ephemeral=True)

        channel = await self.manager.create_ticket(guild, interaction.user)
        await interaction.followup.send(f"Ticket created: {channel.mention}", ephemeral=True)


class TicketControlView(discord.ui.View):
    def __init__(self, manager):
        super().__init__(timeout=None)
        self.manager = manager

    @discord.ui.button(
        label="Claim",
        style=discord.ButtonStyle.secondary,
        emoji="✋",
        custom_id="everfall_ticket_claim",
    )
    async def claim_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        meta = self.manager.data["open"].get(str(interaction.channel.id))
        if not meta:
            return await interaction.response.send_message("Ticket data not found.", ephemeral=True)

        if interaction.user.id == meta.get("owner_id"):
            return await interaction.response.send_message("You can't claim your own ticket.", ephemeral=True)

        staff_role_id = self.manager.data.get("staff_role_id")
        member = interaction.user
        is_staff = (
            getattr(member.guild_permissions, "administrator", False)
            or getattr(member.guild_permissions, "manage_channels", False)
            or (staff_role_id and any(r.id == int(staff_role_id) for r in getattr(member, "roles", [])))
        )
        if not is_staff:
            return await interaction.response.send_message("Only staff can claim tickets.", ephemeral=True)

        claimed_by = meta.get("claimed_by")
        if claimed_by is not None:
            return await interaction.response.send_message(f"Already claimed by <@{claimed_by}>.", ephemeral=True)

        claimed = await self.manager.claim_channel(interaction.channel, interaction.user)
        if not claimed:
            return await interaction.response.send_message("Already claimed.", ephemeral=True)

        button.disabled = True
        button.label = f"Claimed by {interaction.user.display_name}"[:80]
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(f"Claimed by {interaction.user.mention}.")

    @discord.ui.button(
        label="Close",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="everfall_ticket_close",
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Closing ticket and saving transcript...")
        await self.manager.close_channel(interaction.channel, closed_by=str(interaction.user))


class TicketManager:
    def __init__(self, bot, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config_fn = save_config_fn
        self.config.setdefault("tickets", {
            "counter": 0,
            "category_id": None,
            "staff_role_id": None,
            "transcript_channel_id": None,
            "open": {},
        })

    @property
    def data(self) -> dict:
        return self.config["tickets"]

    def register_views(self):
        self.bot.add_view(TicketOpenView(self))
        self.bot.add_view(TicketControlView(self))

    def find_user_ticket(self, guild_id: int, user_id: int):
        guild = self.bot.get_guild(guild_id)
        if not guild:
            return None
        for cid_str, meta in self.data["open"].items():
            if meta.get("owner_id") == user_id:
                ch = guild.get_channel(int(cid_str))
                if ch is not None:
                    return ch
        return None

    async def create_ticket(self, guild: discord.Guild, owner: discord.Member) -> discord.TextChannel:
        self.data["counter"] += 1
        num = self.data["counter"]
        name = f"ticket-{num:04d}"

        category = guild.get_channel(int(self.data["category_id"])) if self.data.get("category_id") else None
        if not isinstance(category, discord.CategoryChannel):
            category = None

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            owner: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
        }

        staff_role_id = self.data.get("staff_role_id")
        if staff_role_id:
            role = guild.get_role(int(staff_role_id))
            if role:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True)

        channel = await guild.create_text_channel(name=name, category=category, overwrites=overwrites, reason=f"Ticket by {owner}")

        self.data["open"][str(channel.id)] = {
            "guild_id": guild.id,
            "number": num,
            "owner_id": owner.id,
            "owner_name": str(owner),
            "claimed_by": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.save_config_fn(self.config)

        embed = discord.Embed(
            title=f"Ticket #{num:04d}",
            description=f"Opened by {owner.mention}. Staff will respond shortly.",
            color=0x68B85B,
        )
        await channel.send(content=owner.mention, embed=embed, view=TicketControlView(self))
        return channel

    async def post_panel(self, channel_id: int, title: str, description: str, category_id: int | None = None, staff_role_id: int | None = None, transcript_channel_id: int | None = None):
        channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if category_id is not None:
            self.data["category_id"] = category_id
        if staff_role_id is not None:
            self.data["staff_role_id"] = staff_role_id
        if transcript_channel_id is not None:
            self.data["transcript_channel_id"] = transcript_channel_id
        self.save_config_fn(self.config)

        embed = discord.Embed(title=title, description=description, color=0x68B85B)
        msg = await channel.send(embed=embed, view=TicketOpenView(self))
        return str(msg.id)

    def list_tickets(self) -> list[dict]:
        out = []
        stale = []
        for cid_str, meta in self.data["open"].items():
            ch = self.bot.get_channel(int(cid_str))
            if ch is None:
                stale.append(cid_str)
                continue
            out.append({
                "id": cid_str,
                "name": ch.name,
                "guild": ch.guild.name if hasattr(ch, "guild") else "",
                "number": meta.get("number"),
                "owner_id": str(meta.get("owner_id", "")),
                "owner_name": meta.get("owner_name", "Unknown"),
                "claimed_by": str(meta["claimed_by"]) if meta.get("claimed_by") else None,
                "created_at": meta.get("created_at", ""),
            })
        if stale:
            for k in stale:
                self.data["open"].pop(k, None)
            self.save_config_fn(self.config)
        return out

    async def rename_channel(self, channel_id: int, new_name: str):
        ch = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        clean = new_name.strip().lower().replace(" ", "-")[:95]
        await ch.edit(name=clean)
        return ch.name

    async def claim_channel(self, ch, user: discord.abc.User) -> bool:
        cid_str = str(ch.id)
        meta = self.data["open"].get(cid_str)
        if meta is None:
            return False
        if meta.get("claimed_by") is not None:
            return False
        meta["claimed_by"] = user.id
        self.save_config_fn(self.config)
        return True

    async def set_member(self, channel_id: int, user_id: int, allow: bool):
        ch = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        member = ch.guild.get_member(user_id) or await ch.guild.fetch_member(user_id)
        if allow:
            await ch.set_permissions(member, view_channel=True, send_messages=True, read_message_history=True)
        else:
            await ch.set_permissions(member, overwrite=None)

    async def collect_transcript_data(self, ch: discord.TextChannel) -> tuple[bytes, dict[int, discord.User | discord.Member]]:
        lines = [f"Transcript for #{ch.name} ({ch.id})", "=" * 50]
        senders: dict[int, discord.User | discord.Member] = {}
        async for msg in ch.history(limit=500, oldest_first=True):
            if not msg.author.bot:
                senders[msg.author.id] = msg.author
            ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            content = msg.content or ""
            if msg.attachments:
                content += " " + " ".join(a.url for a in msg.attachments)
            lines.append(f"[{ts}] {msg.author}: {content}")
        return ("\n".join(lines)).encode("utf-8"), senders

    async def close_channel(self, ch, closed_by: str = "Dashboard"):
        cid_str = str(ch.id)
        meta = self.data["open"].pop(cid_str, {})
        self.save_config_fn(self.config)

        transcript_cid = self.data.get("transcript_channel_id")
        if transcript_cid and isinstance(ch, discord.TextChannel):
            try:
                log_ch = self.bot.get_channel(int(transcript_cid)) or await self.bot.fetch_channel(int(transcript_cid))
                data, senders = await self.collect_transcript_data(ch)
                file = discord.File(io.BytesIO(data), filename=f"{ch.name}-transcript.txt")

                owner_id = meta.get("owner_id")
                owner_name = meta.get("owner_name", "Unknown")
                opened_line = f"{owner_name} (<@{owner_id}>)" if owner_id else owner_name

                active_users = ", ".join(f"{u} (<@{uid}>)" for uid, u in senders.items()) or "*Geen*"

                embed = discord.Embed(
                    title=f"Ticket Closed: #{ch.name}",
                    description=(
                        f"Closed by: **{closed_by}**\n"
                        f"Opened by: **{opened_line}**\n"
                        f"Active users: {active_users}"
                    ),
                    color=0xC94A4A,
                )
                await log_ch.send(embed=embed, file=file)
            except Exception:
                pass

        await ch.delete(reason=f"Ticket closed by {closed_by}")
