import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
from fastapi import FastAPI, Header, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

DASHBOARD_KEY = os.getenv("DASHBOARD_KEY", "").strip()
ALLOWED_ORIGINS = [
    "https://itsknorrie.github.io",
    "http://localhost:3000",
    "http://localhost:5500",
    "http://127.0.0.1:5500",
]


def verify_key(x_dashboard_key: str | None = Header(default=None)):
    if not DASHBOARD_KEY or x_dashboard_key != DASHBOARD_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing dashboard key")


def _to_int_id(value: str | int | None) -> int | None:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    try:
        return int(s)
    except ValueError:
        return None


def _cors_headers(request: Request) -> dict[str, str]:
    origin = request.headers.get("origin", "")
    allow_origin = origin if origin in ALLOWED_ORIGINS else "*"
    return {
        "Access-Control-Allow-Origin": allow_origin,
        "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, X-Dashboard-Key, Authorization",
        "Vary": "Origin",
    }


def _normalize_rr_panel(panel: dict) -> dict:
    raw_list = panel.get("mappings") or panel.get("roles") or panel.get("entries") or []
    norm = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        rid = _to_int_id(item.get("role_id") or item.get("id"))
        emoji = str(item.get("emoji", "")).strip()
        if emoji and rid:
            norm.append({"emoji": emoji, "role_id": str(rid)})
    out = dict(panel)
    out["mappings"] = norm
    return out


class YouTubeChannelPayload(BaseModel):
    channel_id: str | int


class YouTubeAddPayload(BaseModel):
    query: str


class FaqPayload(BaseModel):
    keywords: list[str]
    answer: str


class RecordingPayload(BaseModel):
    channel_id: str | int
    person: str
    date_time: str
    reminder_date_time: str | None = None
    players: int = 0
    notes: str = ""
    ping_role_id: str | int | None = None
    as_much_as_possible: bool = False
    color: str | None = None


class RecordingHostPayload(BaseModel):
    user_id: str = ""
    label: str
    color: str = "#68b85b"


class TicketSettingsPayload(BaseModel):
    category_id: str | int | None = None
    staff_role_id: str | int | None = None
    transcript_channel_id: str | int | None = None


class TicketPanelPayload(BaseModel):
    channel_id: str | int
    title: str = "🎫 Support Tickets"
    description: str = "Need help, want to report an issue, or apply? Click below to open a private ticket."


class ReactionRoleCreatePayload(BaseModel):
    channel_id: str | int
    title: str = "🎭 Self-Assignable Roles"
    description: str = "React below to grab or remove your roles!"
    mappings: list[dict]


class PollCreatePayload(BaseModel):
    channel_id: str | int
    question: str
    options: list[str]
    allow_multiple: bool = False
    duration_minutes: int = 0


def create_api(
    bot: discord.Client,
    config: dict,
    save_config_fn,
    resolve_yt_fn,
    recording_view_cls,
    default_tz: str,
    ticket_manager=None,
    reaction_role_manager=None,
    automod_manager=None,
    poll_manager=None,
) -> FastAPI:
    app = FastAPI(title="Everfall Bot API")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS + ["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=_cors_headers(request),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        return JSONResponse(
            status_code=500,
            content={"detail": f"Server error: {exc}"},
            headers=_cors_headers(request),
        )

    @app.options("/{rest_of_path:path}")
    async def preflight(rest_of_path: str, request: Request):
        return Response(status_code=204, headers=_cors_headers(request))

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    async def resolve_text_channel(raw_id: str | int):
        cid = _to_int_id(raw_id)
        if cid is None:
            return None
        ch = bot.get_channel(cid)
        if ch is None:
            try:
                ch = await bot.fetch_channel(cid)
            except Exception:
                return None
        return ch if isinstance(ch, discord.TextChannel) else None

    @app.get("/health")
    def health():
        return {"ok": True, "ready": bot.is_ready()}

    @app.get("/api/overview")
    def overview(_=Depends(verify_key)):
        guild = bot.guilds[0] if bot.guilds else None
        channels = []
        roles = []
        categories = []
        members = []
        if guild:
            channels = [{"id": str(c.id), "name": c.name} for c in guild.text_channels]
            categories = [{"id": str(c.id), "name": c.name} for c in guild.categories]
            roles = [
                {"id": str(r.id), "name": r.name}
                for r in sorted(guild.roles, key=lambda x: x.position, reverse=True)
                if not r.is_default() and not r.managed
            ]
            members = [
                {"id": str(m.id), "name": m.display_name, "username": m.name}
                for m in guild.members
                if not m.bot
            ]

        return {
            "bot_name": str(bot.user) if bot.user else "Connecting...",
            "guild_name": guild.name if guild else "No server",
            "member_count": guild.member_count if guild else 0,
            "channels": channels,
            "categories": categories,
            "roles": roles,
            "members": members,
            "youtube_channel_id": str(config["youtube_channel_id"]) if config.get("youtube_channel_id") else "",
            "youtubers": config.get("youtubers", {}),
            "faqs": config.get("faqs", []),
            "recording_hosts": config.get("recording_hosts", []),
            "recordings": config.get("recordings", {}),
            "tickets": config.get("tickets", {}),
            "reaction_roles": {
                str(mid): _normalize_rr_panel(p if isinstance(p, dict) else {})
                for mid, p in (config.get("reaction_roles") or {}).items()
            },
            "polls": config.get("polls", {}),
            "mod_logs": (config.get("mod_logs") or [])[-30:],
            "automod": config.get("automod", {}),
        }

    # --- YouTube ---
    @app.post("/api/youtube/channel")
    def set_yt_channel(payload: YouTubeChannelPayload, _=Depends(verify_key)):
        cid = _to_int_id(payload.channel_id)
        if cid is None:
            raise HTTPException(status_code=400, detail="Invalid channel ID")
        config["youtube_channel_id"] = cid
        save_config_fn(config)
        return {"ok": True}

    @app.post("/api/youtube/add")
    async def add_youtuber(payload: YouTubeAddPayload, _=Depends(verify_key)):
        async with aiohttp.ClientSession() as session:
            cid, name = await resolve_yt_fn(session, payload.query)
        if not cid:
            raise HTTPException(status_code=400, detail="Could not resolve YouTube channel")
        config.setdefault("youtubers", {})[cid] = {"name": name, "last_video_id": None}
        save_config_fn(config)
        return {"ok": True, "channel_id": cid, "name": name}

    @app.delete("/api/youtube/{channel_id}")
    def remove_youtuber(channel_id: str, _=Depends(verify_key)):
        if channel_id not in config.get("youtubers", {}):
            raise HTTPException(status_code=404, detail="Channel not tracked")
        config["youtubers"].pop(channel_id)
        save_config_fn(config)
        return {"ok": True}

    # --- FAQs ---
    @app.post("/api/faqs")
    def add_faq(payload: FaqPayload, _=Depends(verify_key)):
        kws = [k.strip().lower() for k in payload.keywords if k.strip()]
        if not kws or not payload.answer.strip():
            raise HTTPException(status_code=400, detail="Keywords and answer required")
        config.setdefault("faqs", []).append({"keywords": kws, "answer": payload.answer.strip()})
        save_config_fn(config)
        return {"ok": True}

    @app.delete("/api/faqs/{index}")
    def delete_faq(index: int, _=Depends(verify_key)):
        faqs = config.get("faqs", [])
        if index < 0 or index >= len(faqs):
            raise HTTPException(status_code=404, detail="FAQ not found")
        faqs.pop(index)
        save_config_fn(config)
        return {"ok": True}

    # --- Recording Hosts & Embeds ---
    @app.post("/api/recording-hosts")
    def add_recording_host(payload: RecordingHostPayload, _=Depends(verify_key)):
        label = payload.label.strip()
        if not label:
            raise HTTPException(status_code=400, detail="Label required")
        color = payload.color.strip() or "#68b85b"
        if not color.startswith("#"):
            color = f"#{color}"
        hosts = config.setdefault("recording_hosts", [])
        hosts.append({"user_id": payload.user_id.strip(), "label": label, "color": color})
        save_config_fn(config)
        return {"ok": True, "recording_hosts": hosts}

    @app.delete("/api/recording-hosts/{index}")
    def delete_recording_host(index: int, _=Depends(verify_key)):
        hosts = config.get("recording_hosts", [])
        if index < 0 or index >= len(hosts):
            raise HTTPException(status_code=404, detail="Host not found")
        hosts.pop(index)
        save_config_fn(config)
        return {"ok": True, "recording_hosts": hosts}

    @app.post("/api/recording")
    async def post_recording(payload: RecordingPayload, _=Depends(verify_key)):
        channel = await resolve_text_channel(payload.channel_id)
        if not channel:
            raise HTTPException(status_code=404, detail="Discord channel not found (check bot permissions)")

        try:
            dt = datetime.strptime(payload.date_time.strip(), "%Y-%m-%d %H:%M").replace(
                tzinfo=ZoneInfo(default_tz)
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_time format (use YYYY-MM-DD HH:MM)")

        reminder_ts = None
        if payload.reminder_date_time and payload.reminder_date_time.strip():
            try:
                r_dt = datetime.strptime(payload.reminder_date_time.strip(), "%Y-%m-%d %H:%M").replace(
                    tzinfo=ZoneInfo(default_tz)
                )
                reminder_ts = int(r_dt.timestamp())
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid reminder_date_time format (use YYYY-MM-DD HH:MM)")

        person_str = payload.person.strip()
        title_person = person_str
        match = re.fullmatch(r"<@!?(\d+)>", person_str)
        if match:
            uid = int(match.group(1))
            user = bot.get_user(uid)
            if user is None:
                try:
                    user = await bot.fetch_user(uid)
                except Exception:
                    user = None
            title_person = f"@{user.name}" if user else f"@{uid}"

        max_players = None if (payload.as_much_as_possible or payload.players <= 0) else payload.players
        color_hex = payload.color or "#ffa500"
        ping_role_id = _to_int_id(payload.ping_role_id)

        view = recording_view_cls(
            person=person_str,
            max_players=max_players,
            unix_ts=int(dt.timestamp()),
            notes=payload.notes,
            title_person=title_person,
            color_hex=color_hex,
            channel_id=channel.id,
        )

        parts = []
        if ping_role_id:
            parts.append(f"<@&{ping_role_id}>")
        if match:
            parts.append(person_str)
        content = " ".join(parts) if parts else None

        try:
            msg = await channel.send(content=content, embed=view.build_embed(), view=view)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Discord send failed: {exc}")

        view.message_id = str(msg.id)
        config.setdefault("recordings", {})[str(msg.id)] = {
            "channel_id": channel.id,
            "person": person_str,
            "title_person": title_person,
            "max_players": max_players,
            "unix_ts": int(dt.timestamp()),
            "reminder_ts": reminder_ts,
            "reminded": False,
            "notes": payload.notes,
            "color_hex": color_hex,
            "joined": [],
            "backups": [],
        }
        save_config_fn(config)
        return {"ok": True, "message_id": str(msg.id)}

    @app.delete("/api/recordings/{message_id}")
    def delete_recording_record(message_id: str, _=Depends(verify_key)):
        recs = config.get("recordings", {})
        if message_id not in recs:
            raise HTTPException(status_code=404, detail="Recording not found")
        recs.pop(message_id)
        save_config_fn(config)
        return {"ok": True}

    # --- Polls ---
    @app.post("/api/polls")
    async def create_poll_api(payload: PollCreatePayload, _=Depends(verify_key)):
        if not poll_manager:
            raise HTTPException(status_code=500, detail="Poll manager unavailable")
        channel = await resolve_text_channel(payload.channel_id)
        if not channel:
            raise HTTPException(status_code=404, detail="Discord channel not found (check bot permissions)")
        try:
            msg = await poll_manager.create_poll(
                channel=channel,
                question=payload.question,
                options=payload.options,
                allow_multiple=payload.allow_multiple,
                duration_minutes=payload.duration_minutes or None,
                creator_name="Dashboard",
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to post poll: {exc}")
        return {"ok": True, "message_id": str(msg.id)}

    @app.post("/api/polls/{message_id}/close")
    async def close_poll_api(message_id: str, _=Depends(verify_key)):
        if not poll_manager:
            raise HTTPException(status_code=500, detail="Poll manager unavailable")
        await poll_manager.close_poll(message_id)
        return {"ok": True}

    @app.delete("/api/polls/{message_id}")
    async def delete_poll_api(message_id: str, _=Depends(verify_key)):
        if not poll_manager:
            raise HTTPException(status_code=500, detail="Poll manager unavailable")
        await poll_manager.delete_poll(message_id)
        return {"ok": True}

    # --- Tickets ---
    @app.post("/api/tickets/settings")
    def update_ticket_settings(payload: TicketSettingsPayload, _=Depends(verify_key)):
        t_cfg = config.setdefault("tickets", {})
        t_cfg["category_id"] = _to_int_id(payload.category_id)
        t_cfg["staff_role_id"] = _to_int_id(payload.staff_role_id)
        t_cfg["transcript_channel_id"] = _to_int_id(payload.transcript_channel_id)
        save_config_fn(config)
        return {"ok": True}

    @app.post("/api/tickets/panel")
    async def send_ticket_panel(payload: TicketPanelPayload, _=Depends(verify_key)):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager unavailable")
        channel = await resolve_text_channel(payload.channel_id)
        if not channel:
            raise HTTPException(status_code=404, detail="Discord channel not found (check bot permissions)")
        try:
            msg = await ticket_manager.post_panel(channel, payload.title, payload.description)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to post ticket panel: {exc}")
        return {"ok": True, "message_id": str(msg.id)}

    @app.post("/api/tickets/{channel_id}/close")
    async def close_ticket_api(channel_id: str, _=Depends(verify_key)):
        if not ticket_manager:
            raise HTTPException(status_code=500, detail="Ticket manager unavailable")
        channel = await resolve_text_channel(channel_id)
        if not channel:
            config.get("tickets", {}).get("open", {}).pop(str(channel_id), None)
            save_config_fn(config)
            return {"ok": True}
        try:
            await ticket_manager.close_ticket(channel, closed_by="Dashboard Admin")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to close ticket: {exc}")
        return {"ok": True}

    # --- Reaction Roles ---
    @app.post("/api/reaction-roles")
    async def create_reaction_role(payload: ReactionRoleCreatePayload, _=Depends(verify_key)):
        if not reaction_role_manager:
            raise HTTPException(status_code=500, detail="Reaction role manager unavailable")
        channel = await resolve_text_channel(payload.channel_id)
        if not channel:
            raise HTTPException(status_code=404, detail="Discord channel not found (check bot permissions)")
        normalized = []
        for m in payload.mappings or []:
            rid = _to_int_id(m.get("role_id"))
            emoji = str(m.get("emoji", "")).strip()
            if emoji and rid:
                normalized.append({"emoji": emoji, "role_id": rid})
        if not normalized:
            raise HTTPException(status_code=400, detail="Add at least one valid emoji + role mapping")
        try:
            msg = await reaction_role_manager.create_panel(
                channel, payload.title, payload.description, normalized
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to post reaction role panel: {exc}")
        return {"ok": True, "message_id": str(msg.id)}

    @app.delete("/api/reaction-roles/{message_id}")
    async def delete_reaction_role(message_id: str, _=Depends(verify_key)):
        if not reaction_role_manager:
            raise HTTPException(status_code=500, detail="Reaction role manager unavailable")
        await reaction_role_manager.delete_panel(message_id)
        return {"ok": True}

    # --- AutoMod ---
    @app.get("/api/automod")
    def get_automod(_=Depends(verify_key)):
        if automod_manager:
            return automod_manager.settings
        return config.get("automod", {})

    @app.put("/api/automod")
    def update_automod(payload: dict, _=Depends(verify_key)):
        current = automod_manager.settings if automod_manager else config.setdefault("automod", {})
        cleaned = dict(payload)
        if "log_channel_id" in cleaned:
            cleaned["log_channel_id"] = _to_int_id(cleaned["log_channel_id"])
        current.update(cleaned)
        save_config_fn(config)
        return {"ok": True, "automod": current}

    @app.post("/api/automod/warnings/clear")
    def clear_automod_warnings(user_id: str | None = None, _=Depends(verify_key)):
        am = automod_manager.settings if automod_manager else config.setdefault("automod", {})
        warnings = am.setdefault("warnings", {})
        history = am.setdefault("warning_history", {})
        if user_id:
            warnings.pop(str(user_id), None)
            history.pop(str(user_id), None)
        else:
            warnings.clear()
            history.clear()
        save_config_fn(config)
        return {"ok": True, "warnings": warnings, "warning_history": history}

    return app
