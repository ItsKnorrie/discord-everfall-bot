import time
import uuid
import discord


class ApplicationModal(discord.ui.Modal, title="Everfall SMP — Staff Application"):
    age_tz = discord.ui.TextInput(
        label="Age & Timezone",
        placeholder="e.g. 18, CET / Europe/Brussels",
        max_length=80,
        required=True,
    )
    experience = discord.ui.TextInput(
        label="Moderation / SMP Experience",
        style=discord.TextStyle.paragraph,
        placeholder="Any Discord mod, ticket, or Minecraft SMP experience...",
        max_length=600,
        required=True,
    )
    why_everfall = discord.ui.TextInput(
        label="Why Everfall SMP?",
        style=discord.TextStyle.paragraph,
        placeholder="What makes you a good fit for the team?",
        max_length=600,
        required=True,
    )
    availability = discord.ui.TextInput(
        label="Weekly Availability",
        placeholder="e.g. 10-15h/week, evenings & weekends",
        max_length=120,
        required=True,
    )

    def __init__(self, manager: "ApplicationManager", panel_id: str):
        super().__init__()
        self.manager = manager
        self.panel_id = panel_id

    async def on_submit(self, interaction: discord.Interaction):
        sub = self.manager.add_submission(
            panel_id=self.panel_id,
            user_id=interaction.user.id,
            username=str(interaction.user),
            display_name=interaction.user.display_name,
            answers={
                "age_tz": self.age_tz.value.strip(),
                "experience": self.experience.value.strip(),
                "why_everfall": self.why_everfall.value.strip(),
                "availability": self.availability.value.strip(),
            },
        )
        await interaction.response.send_message(
            f"✅ Application submitted (`{sub['id']}`). Staff will review it soon!",
            ephemeral=True,
        )


class ApplyButtonView(discord.ui.View):
    def __init__(self, manager: "ApplicationManager"):
        super().__init__(timeout=None)
        self.manager = manager

    @discord.ui.button(
        label="Apply for Staff",
        style=discord.ButtonStyle.success,
        emoji="📝",
        custom_id="everfall_apply_staff_btn",
    )
    async def apply_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        panel_id = str(interaction.message.id) if interaction.message else "default"
        await interaction.response.send_modal(ApplicationModal(self.manager, panel_id))


class ApplicationManager:
    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn

    def register_views(self):
        self.bot.add_view(ApplyButtonView(self))

    def _store(self) -> list[dict]:
        return self.config.setdefault("applications", [])

    def list_submissions(self, status: str | None = None) -> list[dict]:
        items = list(self._store())
        if status and status != "all":
            items = [x for x in items if x.get("status") == status]
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return items

    def add_submission(self, panel_id: str, user_id: int, username: str, display_name: str, answers: dict) -> dict:
        entry = {
            "id": f"app_{int(time.time())}_{uuid.uuid4().hex[:5]}",
            "panel_id": str(panel_id),
            "user_id": str(user_id),
            "username": username,
            "display_name": display_name,
            "answers": answers,
            "status": "pending",
            "reviewer_note": "",
            "reviewed_at": None,
            "created_at": int(time.time()),
        }
        store = self._store()
        store.append(entry)
        if len(store) > 300:
            del store[:-300]
        self.save_config(self.config)
        return entry

    async def review_submission(self, app_id: str, status: str, note: str = "") -> dict | None:
        if status not in ("pending", "approved", "denied"):
            raise ValueError("Invalid status")
        target = None
        for item in self._store():
            if item.get("id") == app_id:
                item["status"] = status
                item["reviewer_note"] = note.strip()
                item["reviewed_at"] = int(time.time())
                target = item
                break
        if not target:
            return None
        self.save_config(self.config)

        try:
            user = self.bot.get_user(int(target["user_id"])) or await self.bot.fetch_user(int(target["user_id"]))
            if user and status in ("approved", "denied"):
                label = "Approved ✅" if status == "approved" else "Denied ❌"
                msg = f"**Everfall SMP Staff Application:** {label}"
                if note.strip():
                    msg += f"\nNote: {note.strip()}"
                await user.send(msg)
        except Exception:
            pass

        return target

    def delete_submission(self, app_id: str) -> bool:
        store = self._store()
        before = len(store)
        self.config["applications"] = [x for x in store if x.get("id") != app_id]
        if len(self.config["applications"]) == before:
            return False
        self.save_config(self.config)
        return True

    async def post_apply_embed(
        self,
        channel: discord.TextChannel,
        title: str = "📝 Apply for Everfall Staff",
        description: str = "Click **Apply for Staff** below to fill out the application form.",
        color_hex: str = "#68b85b",
    ) -> discord.Message:
        cleaned = (color_hex or "#68b85b").lstrip("#")
        color = discord.Color(int(cleaned, 16)) if len(cleaned) == 6 else discord.Color.green()
        embed = discord.Embed(title=title, description=description, color=color)
        view = ApplyButtonView(self)
        msg = await channel.send(embed=embed, view=view)
        panels = self.config.setdefault("application_panels", {})
        panels[str(msg.id)] = {"channel_id": str(channel.id), "title": title}
        self.save_config(self.config)
        return msg
