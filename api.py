import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ChannelPayload(BaseModel):
    channel_id: str


class YoutuberPayload(BaseModel):
    channel_query: str


class FaqPayload(BaseModel):
    keywords: list[str]
    answer: str


class RecordingHostItem(BaseModel):
    user_id: str = ""
    label: str
    color: str = "#68b85b"


class RecordingHostsPayload(BaseModel):
    hosts: list[RecordingHostItem]


class RecordingPayload(BaseModel):
    channel_id: str
    person: str
    players: int | None = None
    unlimited: bool = False
    date_time: str
    notes: str = ""
    color: str | None = None


class TicketPanelPayload(BaseModel):
    channel_id: str
    title: str = "Support Tickets"
    description: str = "Click below to open a ticket."
    category_id: str | None = None
    staff_role_id: str | None = None
    transcript_channel_id: str | None = None


class TicketRenamePayload(BaseModel):
    name: str


class TicketMemberPayload(BaseModel):
    user_id: str
    allow: bool = True


class ReactionRoleItem(BaseModel):
    emoji: str
    role_id: str


class ReactionRolePanelPayload(BaseModel):
    channel_id: str
    title: str = "Reaction Roles"
    description: str = "React below to get roles."
    mappings: list[ReactionRoleItem]


class AutoModPayload(BaseModel):
    enabled: bool = True
    log_channel_id: str | None = None
    exempt_role_ids: list[str] = []
    exempt_channel_ids: list[str] = []
    blocked_words: list[str] = []
    block_invites: bool = True
    block_links: bool = False
    max_mentions: int = 5
    max_lines: int = 15
    caps_percent: int = 75
    spam_max_messages: int = 5
    spam_window_seconds: float = 6.0
    warn_timeout_threshold: int = 3
    timeout_minutes: int = 10


def create_api(
    bot,
    config: dict,
    save_config_fn,
    resolve_fn,
    recording_view_cls,
    default_tz: str,
    ticket_manager=None,
    reaction_role_manager=None,
    automod_manager=None,
) -> FastAPI:
    app = FastAPI(title="Discord Bot Dashboard API")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        origin = request.headers.get("origin", "*")
        return JSONResponse(
            status_code=500,
            content={"detail": f"{type(exc).__name__}: {exc}"},
            headers={"Access-Control-Allow-Origin": origin if origin else "*"},
        )

    expected_key = os.getenv("DASHBOARD_KEY", "")

    def require_key(x_dashboard_key: str = Header(default="")):
        if not expected_key or x_dashboard_key != expected_key:
            raise HTTPException(status_code=401, detail="Unauthorized")

    @app.get("/")
    @app.get("/health")
    def health_check():
        return {"status": "online", "bot": str(bot.user) if bot.user else "starting"}

    @app.get("/api/state", dependencies=[Depends(require_key)])
    def get_state():
        channels = []
        categories = []
        roles = []
        members = []
        seen_members = set()

        for guild in bot.guilds:
            for ch in guild.text_channels:
                channels.append({"id": str(ch.id), "name": f"{guild.name} / #{ch.name}"})
            for cat in guild.categories:
                categories.append({"id": str(cat.id), "name": f"{guild.name} / {cat.name}"})
            for role in guild.roles:
                if not role.is_default():
                    roles.append({"id": str(role.id), "name": f"{guild.name} / @{role.name}"})
            for m in guild.members:
                if not m.bot and m.id not in seen_members:
                    seen_members.add(m.id)
                    members.append({"id": str(m.id), "name": m.display_name, "username": m.name})

        t_cfg = config.get("tickets", {})
        return {
            "youtube_channel_id": str(config["youtube_channel_id"]) if config.get("youtube_channel_id") else None,
            "youtubers": config.get("youtubers", {}),
            "faqs": config.get("faqs", []),
            "recording_hosts": config.get("recording_hosts", []),
            "automod": config.get("automod", {}),
            "channels": channels,
            "categories": categories,
            "roles": roles,
            "members": members,
            "ticket_settings": {
                "category_id": str(t_cfg["category_id"]) if t_cfg.get("category_id") else None,
                "staff_role_id": str(t_cfg["staff_role_id"]) if t_cfg.get("staff_role_id") else None,
                "transcript_channel_id": str(t_cfg["transcript_channel_id"]) if t_cfg.get("transcript_channel_id") else None,
            },
        }

    @app.put("/api/recording-hosts", dependencies=[Depends(require_key)])
    def save_recording_hosts(payload: RecordingHostsPayload):
        cleaned = [
            {
                "user_id": h.user_id.strip(),
                "label": h.label.strip(),
                "color": h.color.strip() if re.fullmatch(r"#?[0-9a-fA-F]{6}", h.color.strip()) else "#68b85b",
            }
            for h in payload.hosts
            if h.label.strip()
        ]
        for item in cleaned:
            if not item["color"].startswith("#"):
                item["color"] = "#" + item["color"]
        config["recording_hosts"] = cleaned
        save_config_fn(config)
        return {"ok": True, "recording_hosts": cleaned}

    @app.post("/api/channel", dependencies=[Depends(require_key)])
    def set_channel(payload: ChannelPayload):
        cid = int(payload.channel_id)
        config["youtube_channel_id"] = cid
        save_config_fn(config)
        return {"ok": True, "youtube_channel_id": str(cid)}

    @app.post("/api/youtubers", dependencies=[Depends(require_key)])
    async def add_youtuber(payload: YoutuberPayload):
        async with aiohttp.ClientSession() as session:
            cid, name = await resolve_fn(session, payload.channel_query)
        if not cid:
            raise HTTPException(status_code=400, detail="Could not resolve YouTube channel")
        config["youtubers"][cid] = {"name": name, "last_video_id": None}
        save_config_fn(config)
        return {"ok": True, "id": cid, "name": name}

    @app.delete("/api/youtubers/{cid}", dependencies=[Depends(require_key)])
    def remove_youtuber(cid: str):
        if cid not in config["youtubers"]:
            raise HTTPException(status_code=404, detail="Channel not found")
        removed = config["youtubers"].pop(cid)
        save_config_fn(config)
        return {"ok": True, "removed": removed}

    @app.post("/api/faqs", dependencies=[Depends(require_key)])
    def add_faq(payload: FaqPayload):
        cleaned = [k.strip().lower() for k in payload.keywords if k.strip()]
        if not cleaned or not payload.answer.strip():
            raise HTTPException(status_code=400, detail="Keywords and answer are required")
        config["faqs"].append({"keywords": cleaned, "answer": payload.answer.strip()})
        save_config_fn(config)
        return {"ok": True, "count": len(config["faqs"])}

    @app.put("/api/faqs/{index}", dependencies=[Depends(require_key)])
    def edit_faq(index: int, payload: FaqPayload):
        faqs = config.get("faqs", [])
        if index < 0 or index >= len(faqs):
            raise HTTPException(status_code=404, detail="FAQ index out of range")
        cleaned = [k.strip().lower() for k in payload.keywords if k.strip()]
        if not cleaned or not payload.answer.strip():
            raise HTTPException(status_code=400, detail="Keywords and answer are required")
        faqs[index] = {"keywords": cleaned, "answer": payload.answer.strip()}
        save_config_fn(config)
        return {"ok": True, "faq": faqs[index]}

    @app.delete("/api/faqs/{index}", dependencies=[Depends(require_key)])
    def remove_faq(index: int):
        faqs = config.get("faqs", [])
        if index < 0 or index >= len(faqs):
            raise HTTPException(status_code=404, detail="FAQ index out of range")
        removed = faqs.pop(index)
        save_config_fn(config)
        return {"ok": True, "removed": removed}

    @app.post("/api/recording", dependencies=[Depends(require_key)])
    async def post_recording(payload: RecordingPayload):
        cid = int(payload.channel_id)
        channel = bot.get_channel(cid)
        if channel is None:
            for guild in bot.guilds:
                ch = discord.utils.get(guild.text_channels, id=cid)
                if ch is not None:
                    channel = ch
                    break
        if channel is None:
            channel = await bot.fetch_channel(cid)

        hosts = config.get("recording_hosts", [])
        person_str = payload.person.strip()
        matched_host = None
        if hosts:
            for h in hosts:
                uid = str(h.get("user_id", "")).strip()
                label = str(h.get("label", "")).strip()
                if person_str in {f"<@{uid}>", f"<@!{uid}>", uid, label, f"@{label}"}:
                    matched_host = h
                    break
            if matched_host is None:
                raise HTTPException(status_code=400, detail="Selected person is not in allowed recording hosts.")

        dt = datetime.strptime(payload.date_time.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(default_tz))
        max_players = None if (payload.unlimited or not payload.players or payload.players <= 0) else max(1, min(50, payload.players))

        mention_str = None
        title_person = person_str
        if matched_host and matched_host.get("user_id"):
            uid = int(matched_host["user_id"])
            mention_str = f"<@{uid}>"
            title_person = f"@{matched_host['label']}"
        else:
            match = re.fullmatch(r"<@!?(\d+)>", person_str)
            if match:
                uid = int(match.group(1))
                mention_str = f"<@{uid}>"
                user = bot.get_user(uid)
                if user is None:
                    try:
                        user = await bot.fetch_user(uid)
                    except Exception:
                        user = None
                title_person = f"@{user.name}" if user else f"@{uid}"

        color_hex = payload.color or (matched_host.get("color") if matched_host else "#ffa500")

        view = recording_view_cls(
            person=person_str,
            max_players=max_players,
            unix_ts=int(dt.timestamp()),
            notes=payload.notes,
            title_person=title_person,
            color_hex=color_hex,
        )
        content = mention_str
        msg = await channel.send(content=content, embed=view.build_embed(), view=view)
                config.setdefault("recordings", {})[str(msg.id)] = {
            "person": person_str,
            "title_person": title_person,
            "max_players": max_players,
            "unix_ts": int(dt.timestamp()),
            "notes": payload.notes,
            "color_hex": color_hex,
            "joined": [],
        }
        save_config_fn(config)

        return {"ok": True, "message_id": str(msg.id)}

    @app.get("/api/tickets", dependencies=[Depends(require_key)])
    def get_tickets():
        if not ticket_manager:
            return {"tickets": []}
        return {"tickets": ticket_manager.list_tickets()}

    @app.post("/api/tickets/panel", dependencies=[Depends(require_key)])
    async def post_ticket_panel(payload: TicketPanelPayload):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager not configured")
        msg_id = await ticket_manager.post_panel(
            channel_id=int(payload.channel_id),
            title=payload.title.strip() or "Support Tickets",
            description=payload.description.strip() or "Click below to open a ticket.",
            category_id=int(payload.category_id) if payload.category_id else None,
            staff_role_id=int(payload.staff_role_id) if payload.staff_role_id else None,
            transcript_channel_id=int(payload.transcript_channel_id) if payload.transcript_channel_id else None,
        )
        return {"ok": True, "message_id": msg_id}

    @app.post("/api/tickets/{channel_id}/rename", dependencies=[Depends(require_key)])
    async def rename_ticket(channel_id: str, payload: TicketRenamePayload):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager not configured")
        new_name = await ticket_manager.rename_channel(int(channel_id), payload.name)
        return {"ok": True, "name": new_name}

    @app.post("/api/tickets/{channel_id}/claim", dependencies=[Depends(require_key)])
    async def claim_ticket(channel_id: str):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager not configured")
        ch = bot.get_channel(int(channel_id)) or await bot.fetch_channel(int(channel_id))
        claimed = await ticket_manager.claim_channel(ch, bot.user)
        if not claimed:
            raise HTTPException(status_code=409, detail="Already claimed")
        await ch.send("Claimed via Everfall SMP Dashboard.")
        return {"ok": True}

    @app.post("/api/tickets/{channel_id}/members", dependencies=[Depends(require_key)])
    async def ticket_member(channel_id: str, payload: TicketMemberPayload):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager not configured")
        await ticket_manager.set_member(int(channel_id), int(payload.user_id), payload.allow)
        return {"ok": True}

    @app.post("/api/tickets/{channel_id}/close", dependencies=[Depends(require_key)])
    async def close_ticket(channel_id: str):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager not configured")
        ch = bot.get_channel(int(channel_id)) or await bot.fetch_channel(int(channel_id))
        await ticket_manager.close_channel(ch, closed_by="Dashboard")
        return {"ok": True}

    @app.get("/api/reaction-roles", dependencies=[Depends(require_key)])
    def get_reaction_roles():
        if not reaction_role_manager:
            return {"panels": []}
        return {"panels": reaction_role_manager.list_panels()}

    @app.post("/api/reaction-roles", dependencies=[Depends(require_key)])
    async def create_reaction_role_panel(payload: ReactionRolePanelPayload):
        if not reaction_role_manager:
            raise HTTPException(status_code=500, detail="Reaction role manager not configured")
        msg_id = await reaction_role_manager.create_panel(
            channel_id=int(payload.channel_id),
            title=payload.title,
            description=payload.description,
            mappings=[m.model_dump() for m in payload.mappings],
        )
        return {"ok": True, "message_id": msg_id}

    @app.delete("/api/reaction-roles/{message_id}", dependencies=[Depends(require_key)])
    async def delete_reaction_role_panel(message_id: str):
        if not reaction_role_manager:
            raise HTTPException(status_code=500, detail="Reaction role manager not configured")
        await reaction_role_manager.delete_panel(message_id)
        return {"ok": True}

    @app.get("/api/automod", dependencies=[Depends(require_key)])
    def get_automod():
        return config.get("automod", {})

    @app.put("/api/automod", dependencies=[Depends(require_key)])
    def save_automod(payload: AutoModPayload):
        current = config.setdefault("automod", {})
        warnings = current.get("warnings", {})
        updated = payload.model_dump()
        updated["blocked_words"] = [w.strip().lower() for w in updated["blocked_words"] if w.strip()]
        updated["warnings"] = warnings
        config["automod"] = updated
        save_config_fn(config)
        return {"ok": True, "automod": updated}

    return app
