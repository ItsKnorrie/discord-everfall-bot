import time
import discord


NUMBER_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]


def _parse_id(val) -> int | None:
    if val is None or val == "":
        return None
    try:
        return int(str(val).strip())
    except (ValueError, TypeError):
        return None


class PollButton(discord.ui.Button):
    def __init__(self, index: int, label_text: str, emoji: str, disabled: bool = False):
        short_label = (label_text or f"Option {index + 1}")[:70]
        super().__init__(
            label=short_label,
            emoji=emoji,
            style=discord.ButtonStyle.secondary,
            custom_id=f"everfall_poll_opt_{index}",
            disabled=disabled,
        )
        self.index = index

    async def callback(self, interaction: discord.Interaction):
        view: PollView = self.view  # type: ignore
        await view.handle_vote(interaction, self.index)


class PollCloseButton(discord.ui.Button):
    def __init__(self, disabled: bool = False):
        super().__init__(
            label="End Poll",
            emoji="🔒",
            style=discord.ButtonStyle.danger,
            custom_id="everfall_poll_close",
            disabled=disabled,
        )

    async def callback(self, interaction: discord.Interaction):
        view: PollView = self.view  # type: ignore
        await view.handle_close(interaction)


class PollView(discord.ui.View):
    def __init__(self, manager: "PollManager", message_id: str | None = None, option_count: int = 2, closed: bool = False):
        super().__init__(timeout=None)
        self.manager = manager
        self.message_id = message_id

        poll = (manager.polls_cfg().get(str(message_id)) if message_id else None) or {}
        options = poll.get("options") or [f"Option {i + 1}" for i in range(option_count)]
        is_closed = bool(poll.get("closed", closed))

        for idx, opt in enumerate(options[:10]):
            self.add_item(PollButton(idx, opt, NUMBER_EMOJIS[idx], disabled=is_closed))
        self.add_item(PollCloseButton(disabled=is_closed))

    async def handle_vote(self, interaction: discord.Interaction, option_index: int):
        mid = str(self.message_id or (interaction.message.id if interaction.message else ""))
        poll = self.manager.polls_cfg().get(mid)
        if not poll:
            await interaction.response.send_message("This poll is no longer tracked.", ephemeral=True)
            return
        if poll.get("closed"):
            await interaction.response.send_message("This poll has already ended.", ephemeral=True)
            return

        uid = str(interaction.user.id)
        votes: dict = poll.setdefault("votes", {})
        multi = bool(poll.get("allow_multiple", False))

        if multi:
            user_choices = votes.setdefault(uid, [])
            if not isinstance(user_choices, list):
                user_choices = [user_choices]
            if option_index in user_choices:
                user_choices.remove(option_index)
            else:
                user_choices.append(option_index)
            if not user_choices:
                votes.pop(uid, None)
            else:
                votes[uid] = user_choices
        else:
            current = votes.get(uid)
            if current == option_index:
                votes.pop(uid, None)
            else:
                votes[uid] = option_index

        self.manager.save_config(self.manager.config)
        embed = self.manager.build_poll_embed(poll)
        await interaction.response.edit_message(embed=embed, view=self)

    async def handle_close(self, interaction: discord.Interaction):
        mid = str(self.message_id or (interaction.message.id if interaction.message else ""))
        poll = self.manager.polls_cfg().get(mid)
        if not poll:
            await interaction.response.send_message("This poll is no longer tracked.", ephemeral=True)
            return

        is_creator = str(interaction.user.id) == str(poll.get("creator_id", ""))
        is_mod = isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.manage_messages
        if not (is_creator or is_mod):
            await interaction.response.send_message("Only the poll creator or staff can end this poll.", ephemeral=True)
            return

        poll["closed"] = True
        self.manager.save_config(self.manager.config)
        new_view = PollView(self.manager, message_id=mid, option_count=len(poll.get("options", [])), closed=True)
        await interaction.response.edit_message(embed=self.manager.build_poll_embed(poll), view=new_view)


class PollManager:
    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn

    def polls_cfg(self) -> dict:
        return self.config.setdefault("polls", {})

    def register_views(self):
        for mid, poll in list(self.polls_cfg().items()):
            mid_int = _parse_id(mid)
            if not mid_int or not isinstance(poll, dict):
                continue
            opts = poll.get("options") or []
            view = PollView(self, message_id=str(mid), option_count=len(opts), closed=bool(poll.get("closed")))
            self.bot.add_view(view, message_id=mid_int)

    def build_poll_embed(self, poll: dict) -> discord.Embed:
        options = poll.get("options") or []
        votes = poll.get("votes") or {}
        closed = bool(poll.get("closed"))
        multi = bool(poll.get("allow_multiple"))
        ends_at = poll.get("ends_at")

        counts = [0] * len(options)
        unique_voters = set()
        for uid, choice in votes.items():
            if isinstance(choice, list):
                if choice:
                    unique_voters.add(uid)
                for idx in choice:
                    if isinstance(idx, int) and 0 <= idx < len(counts):
                        counts[idx] += 1
            elif isinstance(choice, int) and 0 <= choice < len(counts):
                unique_voters.add(uid)
                counts[choice] += 1

        total_votes = sum(counts)
        lines = []
        for idx, opt in enumerate(options):
            c = counts[idx]
            pct = int(round((c / total_votes) * 100)) if total_votes > 0 else 0
            filled = int(round((pct / 100) * 10))
            bar = "🟩" * filled + "⬛" * (10 - filled)
            lines.append(f"{NUMBER_EMOJIS[idx]} **{opt}**\n{bar} `{pct}%` ({c})")

        status_line = "🔒 **Poll Ended**" if closed else (f"⏳ Ends <t:{int(ends_at)}:R>" if ends_at else "🟢 **Open**")
        mode_line = "Multiple choices allowed" if multi else "Single choice"

        embed = discord.Embed(
            title=f"📊 {poll.get('question', 'Poll')}",
            description="\n\n".join(lines) + f"\n\n{status_line} • {mode_line} • **{len(unique_voters)}** voter(s)",
            color=discord.Color.dark_grey() if closed else discord.Color.from_str("#68b85b"),
        )
        if poll.get("creator_name"):
            embed.set_footer(text=f"Created by {poll['creator_name']}")
        return embed

    async def create_poll(
        self,
        channel: discord.TextChannel,
        question: str,
        options: list[str],
        allow_multiple: bool = False,
        duration_minutes: int | None = None,
        creator_id: str = "",
        creator_name: str = "Dashboard",
    ) -> discord.Message:
        clean_opts = [o.strip() for o in options if o and o.strip()][:10]
        if len(clean_opts) < 2:
            raise ValueError("Provide at least 2 poll options.")

        ends_at = int(time.time()) + (int(duration_minutes) * 60) if duration_minutes and duration_minutes > 0 else None
        poll_data = {
            "channel_id": channel.id,
            "question": question.strip(),
            "options": clean_opts,
            "allow_multiple": bool(allow_multiple),
            "ends_at": ends_at,
            "closed": False,
            "creator_id": str(creator_id),
            "creator_name": creator_name,
            "votes": {},
        }

        temp_view = PollView(self, message_id=None, option_count=len(clean_opts), closed=False)
        for idx, opt in enumerate(clean_opts):
            temp_view.children[idx].label = opt[:70]  # type: ignore

        msg = await channel.send(embed=self.build_poll_embed(poll_data), view=temp_view)
        mid = str(msg.id)
        self.polls_cfg()[mid] = poll_data
        self.save_config(self.config)

        live_view = PollView(self, message_id=mid, option_count=len(clean_opts), closed=False)
        await msg.edit(view=live_view)
        self.bot.add_view(live_view, message_id=msg.id)
        return msg

    async def close_poll(self, message_id: str) -> None:
        mid = str(message_id)
        poll = self.polls_cfg().get(mid)
        if not poll:
            return
        poll["closed"] = True
        self.save_config(self.config)

        ch_id = _parse_id(poll.get("channel_id"))
        msg_id = _parse_id(mid)
        if not ch_id or not msg_id:
            return
        ch = self.bot.get_channel(ch_id)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(ch_id)
            except Exception:
                ch = None
        if isinstance(ch, discord.TextChannel):
            try:
                msg = await ch.fetch_message(msg_id)
                closed_view = PollView(self, message_id=mid, option_count=len(poll.get("options", [])), closed=True)
                await msg.edit(embed=self.build_poll_embed(poll), view=closed_view)
            except Exception:
                pass

    async def delete_poll(self, message_id: str) -> None:
        mid = str(message_id)
        poll = self.polls_cfg().pop(mid, None)
        self.save_config(self.config)
        if not poll:
            return
        ch_id = _parse_id(poll.get("channel_id"))
        msg_id = _parse_id(mid)
        if not ch_id or not msg_id:
            return
        ch = self.bot.get_channel(ch_id)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(ch_id)
            except Exception:
                ch = None
        if isinstance(ch, discord.TextChannel):
            try:
                msg = await ch.fetch_message(msg_id)
                await msg.delete()
            except Exception:
                pass
