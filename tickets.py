import io
import discord


def _parse_id(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return None


class TicketCloseView(discord.ui.View):
    def __init__(self, manager: "TicketManager"):
        super().__init__(timeout=None)
        self.manager = manager

    @discord.ui.button(
        label="Close Ticket",
        style=discord.ButtonStyle.danger,
        emoji="🔒",
        custom_id="everfall_ticket_close",
    )
    async def close_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("This can only be used inside a ticket channel.", ephemeral=True)
            return
        await interaction.response.send_message("Closing ticket and saving transcript...", ephemeral=True)
        await self.manager.close_ticket(interaction.channel, closed_by=str(interaction.user))


class TicketPanelView(discord.ui.View):
    def __init__(self, manager: "TicketManager"):
        super().__init__(timeout=None)
        self.manager = manager

    @discord.ui.button(
        label="Open Ticket",
        style=discord.ButtonStyle.success,
        emoji="🎫",
        custom_id="everfall_ticket_open",
    )
    async def open_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Tickets can only be opened inside the server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        ch, err = await self.manager.create_ticket(interaction.guild, interaction.user)
        if err:
            await interaction.followup.send(f"❌ {err}", ephemeral=True)
            return
        await interaction.followup.send(f"✅ Ticket created: {ch.mention}", ephemeral=True)


class TicketManager:
    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn

    def _tickets_cfg(self) -> dict:
        t = self.config.setdefault("tickets", {})
        t.setdefault("counter", 0)
        t.setdefault("category_id", None)
        t.setdefault("staff_role_id", None)
        t.setdefault("transcript_channel_id", None)
        t.setdefault("open", {})
        return t

    def register_views(self):
        self.bot.add_view(TicketPanelView(self))
        self.bot.add_view(TicketCloseView(self))

    async def post_panel(self, channel: discord.TextChannel, title: str, description: str) -> discord.Message:
        if not isinstance(channel, discord.TextChannel):
            raise ValueError("Target must be a Discord text channel.")
        embed = discord.Embed(
            title=title or "🎫 Support Tickets",
            description=description or "Click below to open a private ticket.",
            color=discord.Color.green(),
        )
        return await channel.send(embed=embed, view=TicketPanelView(self))

    async def create_ticket(self, guild: discord.Guild, member: discord.Member):
        t = self._tickets_cfg()
        open_tickets = t["open"]

        for ch_id, info in open_tickets.items():
            if str(info.get("user_id")) == str(member.id):
                existing = guild.get_channel(_parse_id(ch_id) or 0)
                if isinstance(existing, discord.TextChannel):
                    return None, f"You already have an open ticket: {existing.mention}"

        t["counter"] = int(t.get("counter", 0)) + 1
        num = t["counter"]

        category = None
        cat_id = _parse_id(t.get("category_id"))
        if cat_id:
            ch = guild.get_channel(cat_id)
            if isinstance(ch, discord.CategoryChannel):
                category = ch

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True),
        }

        staff_role_id = _parse_id(t.get("staff_role_id"))
        staff_role = guild.get_role(staff_role_id) if staff_role_id else None
        if staff_role:
            overwrites[staff_role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )

        safe_name = f"ticket-{num:04d}-{member.name}".lower()[:95]
        channel = await guild.create_text_channel(
            name=safe_name,
            category=category,
            overwrites=overwrites,
            reason=f"Ticket opened by {member}",
        )

        open_tickets[str(channel.id)] = {
            "user_id": str(member.id),
            "name": channel.name,
            "number": num,
        }
        self.save_config(self.config)

        ping = staff_role.mention if staff_role else ""
        embed = discord.Embed(
            title=f"🎫 Ticket #{num:04d}",
            description=f"Opened by {member.mention}. Staff will be with you shortly.",
            color=discord.Color.blurple(),
        )
        await channel.send(content=ping or None, embed=embed, view=TicketCloseView(self))
        return channel, None

    async def close_ticket(self, channel: discord.TextChannel, closed_by: str = "Staff"):
        t = self._tickets_cfg()
        ticket_meta = (t.get("open") or {}).get(str(channel.id), {})
        transcript_id = _parse_id(t.get("transcript_channel_id"))
        transcript_ch = None
        if transcript_id:
            ch = self.bot.get_channel(transcript_id)
            if ch is None:
                try:
                    ch = await self.bot.fetch_channel(transcript_id)
                except Exception:
                    ch = None
            if isinstance(ch, discord.TextChannel):
                transcript_ch = ch

        if transcript_ch:
            lines = []
            async for msg in channel.history(limit=200, oldest_first=True):
                ts = msg.created_at.strftime("%Y-%m-%d %H:%M")
                body = msg.content or "[embed/attachment]"
                lines.append(f"[{ts}] {msg.author}: {body}")

            full_text = "\n".join(lines) or "(No messages)"
            file = discord.File(
                io.BytesIO(full_text.encode("utf-8")),
                filename=f"{channel.name}-transcript.txt",
            )

            # File first, then embed below it
            await transcript_ch.send(file=file)

            preview_lines = lines[-20:] if lines else ["(No messages)"]
            preview = "\n".join(preview_lines)
            if len(preview) > 3800:
                preview = "…\n" + preview[-3800:]

            embed = discord.Embed(
                title=f"📄 Ticket Transcript — #{channel.name}",
                description=f"```\n{preview}\n```",
                color=discord.Color.from_str("#68b85b"),
            )
            embed.add_field(name="Closed By", value=closed_by, inline=True)
            embed.add_field(name="Messages", value=str(len(lines)), inline=True)
            if ticket_meta.get("user_id"):
                embed.add_field(name="Opened By", value=f"<@{ticket_meta['user_id']}>", inline=True)
            await transcript_ch.send(embed=embed)

        t["open"].pop(str(channel.id), None)
        self.save_config(self.config)
        await channel.delete(reason=f"Ticket closed by {closed_by}")
