import hashlib
import hmac
import os
import re
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel


def create_api(
    bot,
    config: dict,
    save_config,
    resolve_youtube_channel,
    RecordingView,
    default_tz: str = "Europe/Brussels",
    ticket_manager=None,
    reaction_role_manager=None,
    automod_manager=None,
    poll_manager=None,
    security_manager=None,
    backup_manager=None,
    app_manager=None,
    char_manager=None,
) -> FastAPI:
    app = FastAPI(title="Everfall Bot API")

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    dashboard_key = (os.getenv("DASHBOARD_KEY") or os.getenv("DASHBOARD_API_KEY") or "").strip()

    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def _role_rank(role: str) -> int:
        return {"viewer": 1, "moderator": 2, "admin": 3, "owner": 4}.get((role or "").lower(), 0)

    def _cleanup_expired_sessions() -> None:
        sessions = config.get("auth_sessions")
        if not isinstance(sessions, dict):
            return
        now = int(time.time())
        expired = []
        for tok, rec in sessions.items():
            exp = (rec or {}).get("expires_at")
            if exp is not None and exp < now:
                expired.append(tok)
        for tok in expired:
            sessions.pop(tok, None)

    async def verify_auth(
        x_dashboard_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict:
        if not dashboard_key:
            raise HTTPException(status_code=503, detail="DASHBOARD_KEY is not configured")

        bearer = authorization.replace("Bearer ", "").strip() if authorization else ""
        supplied_key = (x_dashboard_key or "").strip()

        if supplied_key and hmac.compare_digest(supplied_key, dashboard_key):
            return {"username": "owner", "role": "owner", "token": None, "bootstrap": True}

        token = bearer or (supplied_key if supplied_key.startswith("ef_ses_") else "")
        if token:
            _cleanup_expired_sessions()
            sessions = config.setdefault("auth_sessions", {})
            rec = sessions.get(token)
            exp = (rec or {}).get("expires_at")
            if rec and (exp is None or exp >= int(time.time())):
                return {
                    "username": rec.get("username", "staff"),
                    "role": rec.get("role", "moderator"),
                    "token": token,
                    "bootstrap": False,
                }

        raise HTTPException(status_code=401, detail="Unauthorized")

    def require_role(min_role: str):
        min_rank = _role_rank(min_role)

        async def _guard(auth: dict = Depends(verify_auth)) -> dict:
            if _role_rank(auth.get("role", "")) < min_rank:
                raise HTTPException(status_code=403, detail=f"Requires {min_role} role")
            return auth

        return _guard

    async def verify_admin(
        x_dashboard_key: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict:
        auth = await verify_auth(x_dashboard_key=x_dashboard_key, authorization=authorization)
        if _role_rank(auth.get("role", "")) < _role_rank("admin"):
            raise HTTPException(status_code=403, detail="Admin or owner role required")
        return auth

    def _get_guild(guild_id: str | None = None) -> discord.Guild:
        if not bot.guilds:
            raise HTTPException(status_code=404, detail="Bot is not connected to any Discord server")
        if guild_id:
            try:
                target = bot.get_guild(int(guild_id))
                if target:
                    return target
            except ValueError:
                pass
        return bot.guilds[0]

    async def _collect_members(guild: discord.Guild) -> list[discord.Member]:
        by_id: dict[int, discord.Member] = {m.id: m for m in guild.members}
        if guild.member_count and len(by_id) < guild.member_count:
            try:
                async for m in guild.fetch_members(limit=None):
                    by_id[m.id] = m
            except Exception:
                pass
        return sorted(by_id.values(), key=lambda x: x.display_name.lower())

    # --- Schemas ---
    class YoutubeChannelPayload(BaseModel):
        channel_id: str | None = None

    class YoutubeAddPayload(BaseModel):
        query: str

    class FaqAddPayload(BaseModel):
        keywords: list[str]
        answer: str

    class RecordingHostPayload(BaseModel):
        label: str
        user_id: str = ""
        color: str = "#68b85b"

    class RecordingPostPayload(BaseModel):
        channel_id: str
        person: str
        date_time: str
        reminder_date_time: str | None = None
        players: int = 0
        notes: str = ""
        ping_role_id: str | None = None
        as_much_as_possible: bool = False
        color: str = "#68b85b"

    class TicketSettingsPayload(BaseModel):
        category_id: str | None = None
        staff_role_id: str | None = None
        transcript_channel_id: str | None = None

    class TicketPanelPayload(BaseModel):
        channel_id: str
        title: str = "🎫 Support Tickets"
        description: str = "Click below to open a private support ticket."

    class ReactionRolePayload(BaseModel):
        channel_id: str
        message_id: str | None = None
        title: str = "🎭 Self-Assignable Roles"
        description: str = "React below to grab or remove your roles!"
        mappings: list[dict]

    class AutoModPayload(BaseModel):
        enabled: bool = True
        log_channel_id: str | None = None
        block_invites: bool = True
        block_links: bool = False
        allowed_domains: list[str] = []
        blocked_words: list[str] = []
        max_mentions: int = 5
        max_lines: int = 12
        caps_percent: int = 75
        spam_messages: int = 5
        spam_seconds: int = 6
        warn_threshold: int = 3
        timeout_minutes: int = 10

    class PollCreatePayload(BaseModel):
        channel_id: str
        question: str
        options: list[str]
        allow_multiple: bool = False
        duration_minutes: int = 0

    class SecuritySettingsPayload(BaseModel):
        raid_enabled: bool = True
        raid_joins_threshold: int = 8
        raid_window_seconds: int = 15
        raid_min_account_days: int = 3
        raid_action: str = "lockdown"
        nuke_enabled: bool = True
        nuke_threshold: int = 3
        nuke_window_seconds: int = 60
        nuke_strip_roles: bool = True
        whitelist_user_ids: list[str] = []
        alert_channel_id: str | None = None

    class VisibleRolesPayload(BaseModel):
        role_ids: list[str]

    class RoleMemberPayload(BaseModel):
        user_id: str

    class BackupCreatePayload(BaseModel):
        name: str = ""

    class BackupRestorePayload(BaseModel):
        restore_roles: bool = True
        restore_channels: bool = True
        restore_overwrites: bool = True
        dry_run: bool = False

    class ApplyPanelPayload(BaseModel):
        channel_id: str
        title: str = "📝 Apply for Everfall Staff"
        description: str = "Click **Apply for Staff** below to fill out the application form."
        color: str = "#68b85b"

    class AppReviewPayload(BaseModel):
        status: str
        note: str = ""

    class LivesDeltaPayload(BaseModel):
        delta: int

    # --- Auth & Per-User Sessions ---
    @app.post("/api/auth/invites", dependencies=[Depends(verify_admin)])
    async def create_invite(
        username: str = Body(...),
        role: str = Body("moderator"),
        ttl_hours: int = Body(168),
        never_expires: bool = Body(False),
    ):
        clean_role = role.strip().lower()
        if clean_role not in ("viewer", "moderator", "admin", "owner"):
            raise HTTPException(status_code=400, detail="Invalid role")
        raw = f"ef_inv_{secrets.token_urlsafe(20)}"
        key = username.strip().lower()
        if not key:
            raise HTTPException(status_code=400, detail="Username is required")
        now = int(time.time())
        expires_at = None if never_expires else now + max(1, int(ttl_hours)) * 3600
        config.setdefault("auth_invites", {})[key] = {
            "username": key,
            "role": clean_role,
            "hash": _hash_token(raw),
            "created_at": now,
            "expires_at": expires_at,
            "never_expires": bool(never_expires),
            "revoked": False,
        }
        save_config(config)
        return {
            "ok": True,
            "username": key,
            "role": clean_role,
            "invite_token": raw,
            "expires_at": expires_at,
        }

    @app.get("/api/auth/invites", dependencies=[Depends(verify_admin)])
    async def list_invites():
        invites = config.get("auth_invites") or {}
        out = []
        for key, rec in invites.items():
            out.append(
                {
                    "username": key,
                    "role": rec.get("role", "moderator"),
                    "created_at": rec.get("created_at", 0),
                    "expires_at": rec.get("expires_at"),
                    "never_expires": bool(rec.get("never_expires", False)),
                    "revoked": bool(rec.get("revoked", False)),
                }
            )
        return {"invites": out}

    @app.post("/api/auth/invites/{username}/revoke", dependencies=[Depends(verify_admin)])
    async def revoke_invite(username: str):
        key = username.strip().lower()
        invites = config.get("auth_invites") or {}
        if key not in invites:
            raise HTTPException(status_code=404, detail="Invite not found")
        invites[key]["revoked"] = True
        sessions = config.get("auth_sessions") or {}
        to_remove = [tok for tok, s in sessions.items() if (s or {}).get("username") == key]
        for tok in to_remove:
            sessions.pop(tok, None)
        save_config(config)
        return {"ok": True, "username": key, "revoked_sessions": len(to_remove)}

    @app.post("/api/auth/login")
    async def auth_login(username: str = Body(...), token: str = Body(...)):
        key = username.strip().lower()
        raw_token = (token or "").strip()
        if not key or not raw_token:
            raise HTTPException(status_code=401, detail="Invalid or expired invite")

        inv = (config.get("auth_invites") or {}).get(key)
        if not inv or not isinstance(inv, dict):
            raise HTTPException(status_code=401, detail="Invalid or expired invite")
        if inv.get("revoked"):
            raise HTTPException(status_code=401, detail="Invite revoked")

        now = int(time.time())
        exp = inv.get("expires_at")
        if exp is not None and exp < now:
            raise HTTPException(status_code=401, detail="Invite expired")

        expected_hash = (inv.get("hash") or "").strip()
        actual_hash = _hash_token(raw_token)
        if not expected_hash or not hmac.compare_digest(actual_hash, expected_hash):
            raise HTTPException(status_code=401, detail="Invalid invite token")

        role = inv.get("role", "moderator")
        session_token = f"ef_ses_{secrets.token_urlsafe(24)}"
        config.setdefault("auth_sessions", {})[session_token] = {
            "username": key,
            "role": role,
            "created_at": now,
            "expires_at": now + 86400,
        }
        save_config(config)
        return {
            "ok": True,
            "username": key,
            "role": role,
            "session_token": session_token,
            "expires_at": now + 86400,
        }

    @app.post("/api/auth/logout")
    async def auth_logout(authorization: str | None = Header(default=None)):
        tok = (authorization or "").replace("Bearer ", "").strip()
        if tok:
            (config.get("auth_sessions") or {}).pop(tok, None)
            save_config(config)
        return {"ok": True}

    @app.get("/api/auth/me", dependencies=[Depends(verify_auth)])
    async def auth_me(auth: dict = Depends(verify_auth)):
        return {"ok": True, "username": auth["username"], "role": auth["role"]}

    # --- Health & Overview ---
    @app.get("/")
    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "bot_ready": bot.is_ready(),
            "bot_name": str(bot.user) if bot.user else None,
            "guilds": len(bot.guilds),
        }

    @app.get("/api/overview", dependencies=[Depends(verify_auth)])
    async def get_overview(guild_id: str | None = None, auth: dict = Depends(verify_auth)):
        guild = _get_guild(guild_id)
        guild_members = await _collect_members(guild)
        guilds_list = [
            {
                "id": str(g.id),
                "name": g.name,
                "member_count": g.member_count or 0,
                "icon": str(g.icon.url) if g.icon else "",
            }
            for g in bot.guilds
        ]
        channels = [
            {"id": str(c.id), "name": c.name, "category": c.category.name if c.category else None}
            for c in sorted(guild.text_channels, key=lambda x: x.position)
        ]
        categories = [
            {"id": str(c.id), "name": c.name}
            for c in sorted(guild.categories, key=lambda x: x.position)
        ]
        roles = [
            {
                "id": str(r.id),
                "name": r.name,
                "color": f"#{r.color.value:06x}" if r.color.value else "#68b85b",
                "managed": r.managed,
            }
            for r in sorted(guild.roles, key=lambda x: x.position, reverse=True)
            if not r.is_default()
        ]
        members = [
            {"id": str(m.id), "name": m.display_name, "username": m.name, "bot": m.bot}
            for m in guild_members
        ]
        invite_url = ""
        if bot.user:
            invite_url = f"https://discord.com/oauth2/authorize?client_id={bot.user.id}&permissions=8&scope=bot%20applications.commands"

        return {
            "session_user": auth["username"],
            "session_role": auth["role"],
            "bot_name": str(bot.user) if bot.user else "Everfall",
            "bot_id": str(bot.user.id) if bot.user else "",
            "bot_avatar": str(bot.user.display_avatar.url) if bot.user and bot.user.display_avatar else "",
            "invite_url": invite_url,
            "guilds": guilds_list,
            "guild_id": str(guild.id),
            "guild_name": guild.name,
            "guild_icon": str(guild.icon.url) if guild.icon else "",
            "member_count": guild.member_count or len(members),
            "channels": channels,
            "categories": categories,
            "roles": roles,
            "members": members,
            "youtube_channel_id": config.get("youtube_channel_id"),
            "youtubers": config.get("youtubers", {}),
            "faqs": config.get("faqs", []),
            "tickets": config.get("tickets", {}),
            "reaction_roles": config.get("reaction_roles", {}),
            "recording_hosts": config.get("recording_hosts", []),
            "recordings": config.get("recordings", {}),
            "polls": config.get("polls", {}),
            "mod_logs": (config.get("mod_logs") or [])[-50:],
            "automod": config.get("automod", {}),
        }

    # --- YouTube ---
    @app.post("/api/youtube/channel", dependencies=[Depends(require_role("moderator"))])
    async def set_youtube_channel(payload: YoutubeChannelPayload):
        config["youtube_channel_id"] = int(payload.channel_id) if payload.channel_id else None
        save_config(config)
        return {"ok": True}

    @app.post("/api/youtube/add", dependencies=[Depends(require_role("moderator"))])
    async def add_youtuber(payload: YoutubeAddPayload):
        async with aiohttp.ClientSession() as session:
            cid, name = await resolve_youtube_channel(session, payload.query)
        if not cid:
            raise HTTPException(status_code=404, detail="YouTube channel not found")
        config.setdefault("youtubers", {})[cid] = {"name": name, "last_video_id": None}
        save_config(config)
        return {"ok": True, "channel_id": cid, "name": name}

    @app.delete("/api/youtube/{channel_id}", dependencies=[Depends(require_role("moderator"))])
    async def delete_youtuber(channel_id: str):
        youtubers = config.get("youtubers", {})
        if channel_id not in youtubers:
            raise HTTPException(status_code=404, detail="Channel not tracked")
        youtubers.pop(channel_id)
        save_config(config)
        return {"ok": True}

    # --- FAQs ---
    @app.post("/api/faqs", dependencies=[Depends(require_role("moderator"))])
    async def add_faq(payload: FaqAddPayload):
        kws = [k.strip().lower() for k in payload.keywords if k.strip()]
        if not kws or not payload.answer.strip():
            raise HTTPException(status_code=400, detail="Keywords and answer are required")
        config.setdefault("faqs", []).append({"keywords": kws, "answer": payload.answer.strip()})
        save_config(config)
        return {"ok": True}

    @app.delete("/api/faqs/{index}", dependencies=[Depends(require_role("moderator"))])
    async def delete_faq(index: int):
        faqs = config.get("faqs", [])
        if index < 0 or index >= len(faqs):
            raise HTTPException(status_code=404, detail="FAQ index out of range")
        faqs.pop(index)
        save_config(config)
        return {"ok": True}

    # --- Recordings ---
    @app.post("/api/recording-hosts", dependencies=[Depends(require_role("admin"))])
    async def add_recording_host(payload: RecordingHostPayload):
        hosts = config.setdefault("recording_hosts", [])
        hosts.append({"label": payload.label.strip(), "user_id": payload.user_id.strip(), "color": payload.color})
        save_config(config)
        return {"ok": True}

    @app.delete("/api/recording-hosts/{index}", dependencies=[Depends(require_role("admin"))])
    async def delete_recording_host(index: int):
        hosts = config.get("recording_hosts", [])
        if index < 0 or index >= len(hosts):
            raise HTTPException(status_code=404, detail="Host not found")
        hosts.pop(index)
        save_config(config)
        return {"ok": True}

    @app.post("/api/recording", dependencies=[Depends(require_role("moderator"))])
    async def post_recording(payload: RecordingPostPayload, guild_id: str | None = None):
        guild = _get_guild(guild_id)
        channel = guild.get_channel(int(payload.channel_id))
        if not isinstance(channel, discord.TextChannel):
            raise HTTPException(status_code=404, detail="Target channel not found")

        try:
            dt = datetime.strptime(payload.date_time.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(default_tz))
            unix_ts = int(dt.timestamp())
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid date_time format")

        reminder_ts = None
        if payload.reminder_date_time and payload.reminder_date_time.strip():
            try:
                r_dt = datetime.strptime(payload.reminder_date_time.strip(), "%Y-%m-%d %H:%M").replace(
                    tzinfo=ZoneInfo(default_tz)
                )
                reminder_ts = int(r_dt.timestamp())
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid reminder_date_time format")

        title_person = payload.person.strip()
        m_match = re.fullmatch(r"<@!?(\d+)>", title_person)
        if m_match:
            member = guild.get_member(int(m_match.group(1)))
            if member:
                title_person = f"@{member.name}"

        max_p = None if (payload.as_much_as_possible or payload.players <= 0) else payload.players
        view = RecordingView(
            person=payload.person,
            max_players=max_p,
            unix_ts=unix_ts,
            notes=payload.notes,
            title_person=title_person,
            color_hex=payload.color,
        )

        ping_parts = []
        if payload.ping_role_id:
            role = guild.get_role(int(payload.ping_role_id))
            if role:
                ping_parts.append(role.mention)
        if m_match:
            ping_parts.append(payload.person.strip())

        msg = await channel.send(
            content=" ".join(ping_parts) if ping_parts else None,
            embed=view.build_embed(),
            view=view,
        )
        view.message_id = str(msg.id)
        view._persist_state(channel.id)
        config["recordings"][str(msg.id)]["reminder_ts"] = reminder_ts
        config["recordings"][str(msg.id)]["reminded"] = False
        save_config(config)
        return {"ok": True, "message_id": str(msg.id)}

    @app.delete("/api/recordings/{message_id}", dependencies=[Depends(require_role("moderator"))])
    async def delete_recording(message_id: str):
        recs = config.get("recordings", {})
        entry = recs.pop(message_id, None)
        if not entry:
            raise HTTPException(status_code=404, detail="Recording not found")
        save_config(config)
        return {"ok": True}

    # --- Tickets ---
    @app.post("/api/tickets/settings", dependencies=[Depends(require_role("admin"))])
    async def update_ticket_settings(payload: TicketSettingsPayload):
        t = config.setdefault("tickets", {})
        t["category_id"] = payload.category_id or None
        t["staff_role_id"] = payload.staff_role_id or None
        t["transcript_channel_id"] = payload.transcript_channel_id or None
        save_config(config)
        return {"ok": True}

    @app.post("/api/tickets/panel", dependencies=[Depends(require_role("admin"))])
    async def post_ticket_panel(payload: TicketPanelPayload, guild_id: str | None = None):
        if not ticket_manager:
            raise HTTPException(status_code=503, detail="Ticket manager unavailable")
        guild = _get_guild(guild_id)
        ch = guild.get_channel(int(payload.channel_id))
        if not isinstance(ch, discord.TextChannel):
            raise HTTPException(status_code=404, detail="Channel not found")
        msg = await ticket_manager.send_panel(ch, title=payload.title, description=payload.description)
        return {"ok": True, "message_id": str(msg.id)}

    @app.post("/api/tickets/{channel_id}/close", dependencies=[Depends(require_role("moderator"))])
    async def close_ticket(channel_id: str, guild_id: str | None = None):
        guild = _get_guild(guild_id)
        ch = guild.get_channel(int(channel_id))
        if ticket_manager and isinstance(ch, discord.TextChannel):
            await ticket_manager.close_ticket_channel(ch, closed_by="Dashboard")
        config.setdefault("tickets", {}).setdefault("open", {}).pop(str(channel_id), None)
        save_config(config)
        return {"ok": True}

    # --- Reaction Roles ---
    @app.post("/api/reaction-roles", dependencies=[Depends(require_role("admin"))])
    async def create_reaction_role(payload: ReactionRolePayload, guild_id: str | None = None):
        if not reaction_role_manager:
            raise HTTPException(status_code=503, detail="Reaction role manager unavailable")
        guild = _get_guild(guild_id)
        ch = guild.get_channel(int(payload.channel_id))
        if not isinstance(ch, discord.TextChannel):
            raise HTTPException(status_code=404, detail="Channel not found")
        msg = await reaction_role_manager.setup_panel(
            channel=ch,
            mappings=payload.mappings,
            title=payload.title,
            description=payload.description,
            existing_message_id=payload.message_id,
        )
        return {"ok": True, "message_id": str(msg.id)}

    @app.delete("/api/reaction-roles/{message_id}", dependencies=[Depends(require_role("admin"))])
    async def delete_reaction_role(message_id: str):
        rr = config.get("reaction_roles", {})
        if message_id not in rr:
            raise HTTPException(status_code=404, detail="Panel not found")
        rr.pop(message_id)
        save_config(config)
        return {"ok": True}

    # --- AutoMod ---
    @app.put("/api/automod", dependencies=[Depends(require_role("moderator"))])
    async def save_automod(payload: AutoModPayload):
        am = config.setdefault("automod", {})
        am["enabled"] = payload.enabled
        am["log_channel_id"] = payload.log_channel_id or None
        am["block_invites"] = payload.block_invites
        am["block_links"] = payload.block_links
        am["allowed_domains"] = [d.strip().lower() for d in payload.allowed_domains if d.strip()]
        am["blocked_words"] = [w.strip().lower() for w in payload.blocked_words if w.strip()]
        am["max_mentions"] = max(1, payload.max_mentions)
        am["max_lines"] = max(2, payload.max_lines)
        am["caps_percent"] = min(100, max(30, payload.caps_percent))
        am["spam_messages"] = max(2, payload.spam_messages)
        am["spam_seconds"] = max(2, payload.spam_seconds)
        am["warn_threshold"] = max(1, payload.warn_threshold)
        am["timeout_minutes"] = max(0, payload.timeout_minutes)
        save_config(config)
        return {"ok": True}

    @app.post("/api/automod/warnings/clear", dependencies=[Depends(require_role("moderator"))])
    async def clear_warnings(user_id: str | None = None):
        am = config.setdefault("automod", {})
        if user_id:
            am.setdefault("warnings", {}).pop(str(user_id), None)
            am.setdefault("warning_history", {}).pop(str(user_id), None)
        else:
            am["warnings"] = {}
            am["warning_history"] = {}
        save_config(config)
        return {"ok": True}

    # --- Polls ---
    @app.post("/api/polls", dependencies=[Depends(require_role("moderator"))])
    async def create_poll(payload: PollCreatePayload, guild_id: str | None = None):
        if not poll_manager:
            raise HTTPException(status_code=503, detail="Poll manager unavailable")
        guild = _get_guild(guild_id)
        ch = guild.get_channel(int(payload.channel_id))
        if not isinstance(ch, discord.TextChannel):
            raise HTTPException(status_code=404, detail="Channel not found")
        opts = [o.strip() for o in payload.options if o.strip()]
        if len(opts) < 2 or len(opts) > 10:
            raise HTTPException(status_code=400, detail="Provide 2 to 10 options")
        msg = await poll_manager.create_poll(
            channel=ch,
            question=payload.question.strip(),
            options=opts,
            allow_multiple=payload.allow_multiple,
            duration_minutes=payload.duration_minutes or None,
            creator_name="Dashboard",
        )
        return {"ok": True, "message_id": str(msg.id)}

    @app.post("/api/polls/{message_id}/close", dependencies=[Depends(require_role("moderator"))])
    async def close_poll(message_id: str):
        if not poll_manager:
            raise HTTPException(status_code=503, detail="Poll manager unavailable")
        await poll_manager.close_poll(message_id)
        return {"ok": True}

    @app.delete("/api/polls/{message_id}", dependencies=[Depends(require_role("moderator"))])
    async def delete_poll(message_id: str):
        polls = config.get("polls", {})
        if message_id not in polls:
            raise HTTPException(status_code=404, detail="Poll not found")
        polls.pop(message_id)
        save_config(config)
        return {"ok": True}

    # --- Security & Role Roster ---
    @app.get("/api/security", dependencies=[Depends(verify_auth)])
    async def get_security():
        sec = dict(security_manager.settings if security_manager else (config.get("security") or {}))
        sec.pop("lockdown_snapshots", None)
        return {"security": sec}

    @app.post("/api/security", dependencies=[Depends(require_role("admin"))])
    async def update_security(payload: SecuritySettingsPayload):
        sec = security_manager.settings if security_manager else config.setdefault("security", {})
        sec["raid_enabled"] = payload.raid_enabled
        sec["raid_joins_threshold"] = max(2, payload.raid_joins_threshold)
        sec["raid_window_seconds"] = max(1, payload.raid_window_seconds)
        sec["raid_min_account_days"] = max(0, payload.raid_min_account_days)
        sec["raid_action"] = payload.raid_action if payload.raid_action in ("lockdown", "alert_only") else "lockdown"
        sec["nuke_enabled"] = payload.nuke_enabled
        sec["nuke_threshold"] = max(1, payload.nuke_threshold)
        sec["nuke_window_seconds"] = max(5, payload.nuke_window_seconds)
        sec["nuke_strip_roles"] = payload.nuke_strip_roles
        sec["whitelist_user_ids"] = [x.strip() for x in payload.whitelist_user_ids if x.strip()]
        sec["alert_channel_id"] = payload.alert_channel_id.strip() if payload.alert_channel_id else None
        save_config(config)
        clean = dict(sec)
        clean.pop("lockdown_snapshots", None)
        return {"ok": True, "security": clean}

    @app.post("/api/security/lockdown", dependencies=[Depends(require_role("admin"))])
    async def trigger_lockdown(guild_id: str | None = None):
        if not security_manager:
            raise HTTPException(status_code=503, detail="Security manager unavailable")
        guild = _get_guild(guild_id)
        count = await security_manager.lockdown(guild, reason="Dashboard Panic Lockdown")
        return {"ok": True, "locked_channels": count, "lockdown_active": True}

    @app.post("/api/security/unlockdown", dependencies=[Depends(require_role("admin"))])
    async def trigger_unlockdown(guild_id: str | None = None):
        if not security_manager:
            raise HTTPException(status_code=503, detail="Security manager unavailable")
        guild = _get_guild(guild_id)
        count = await security_manager.unlockdown(guild, reason="Dashboard Lockdown Lifted")
        return {"ok": True, "restored_channels": count, "lockdown_active": False}

    @app.get("/api/security/roles", dependencies=[Depends(verify_auth)])
    async def get_security_roles(guild_id: str | None = None):
        guild = _get_guild(guild_id)
        guild_members = await _collect_members(guild)
        sec = security_manager.settings if security_manager else config.setdefault("security", {})
        visible_ids = [str(r) for r in sec.get("visible_role_ids", [])]

        members_by_role: dict[int, list[dict]] = {}
        for m in guild_members:
            entry = {
                "id": str(m.id),
                "name": m.display_name,
                "username": m.name,
                "bot": m.bot,
                "avatar": str(m.display_avatar.url) if m.display_avatar else "",
            }
            for r in m.roles:
                if not r.is_default():
                    members_by_role.setdefault(r.id, []).append(entry)

        roles_data = []
        for role in sorted(guild.roles, key=lambda r: r.position, reverse=True):
            if role.is_default():
                continue
            members_list = members_by_role.get(role.id, [])
            roles_data.append(
                {
                    "id": str(role.id),
                    "name": role.name,
                    "color": f"#{role.color.value:06x}" if role.color.value else "#68b85b",
                    "managed": role.managed,
                    "member_count": len(members_list),
                    "members": members_list,
                }
            )
        all_members = [
            {"id": str(m.id), "name": m.display_name, "username": m.name, "bot": m.bot}
            for m in guild_members
        ]
        return {"roles": roles_data, "visible_role_ids": visible_ids, "members": all_members}

    @app.post("/api/security/roles/visible", dependencies=[Depends(require_role("admin"))])
    async def save_visible_roles(payload: VisibleRolesPayload):
        sec = security_manager.settings if security_manager else config.setdefault("security", {})
        sec["visible_role_ids"] = [str(r).strip() for r in payload.role_ids if str(r).strip()]
        save_config(config)
        return {"ok": True, "visible_role_ids": sec["visible_role_ids"]}

    @app.post("/api/security/roles/{role_id}/members", dependencies=[Depends(require_role("admin"))])
    async def add_role_member(role_id: str, payload: RoleMemberPayload, guild_id: str | None = None):
        guild = _get_guild(guild_id)
        try:
            r_id = int(role_id)
            u_id = int(payload.user_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid role ID or user ID")
        role = guild.get_role(r_id)
        if not role or role.is_default() or role.managed:
            raise HTTPException(status_code=400, detail="Role cannot be assigned")
        member = guild.get_member(u_id)
        if not member:
            try:
                member = await guild.fetch_member(u_id)
            except Exception:
                raise HTTPException(status_code=404, detail="Member not found")
        try:
            await member.add_roles(role, reason="Updated via Everfall Dashboard")
        except discord.Forbidden:
            raise HTTPException(status_code=403, detail="Bot lacks Manage Roles permission or its role is below this role")
        except discord.HTTPException as exc:
            raise HTTPException(status_code=400, detail=f"Discord error: {exc}")
        return {"ok": True}

    @app.delete("/api/security/roles/{role_id}/members/{user_id}", dependencies=[Depends(require_role("admin"))])
    async def remove_role_member(role_id: str, user_id: str, guild_id: str | None = None):
        guild = _get_guild(guild_id)
        try:
            r_id = int(role_id)
            u_id = int(user_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid role ID or user ID")
        role = guild.get_role(r_id)
        if not role or role.is_default() or role.managed:
            raise HTTPException(status_code=400, detail="Role cannot be modified")
        member = guild.get_member(u_id)
        if not member:
            try:
                member = await guild.fetch_member(u_id)
            except Exception:
                raise HTTPException(status_code=404, detail="Member not found")
        try:
            await member.remove_roles(role, reason="Updated via Everfall Dashboard")
        except discord.Forbidden:
            raise HTTPException(status_code=403, detail="Bot lacks Manage Roles permission or its role is below this role")
        except discord.HTTPException as exc:
            raise HTTPException(status_code=400, detail=f"Discord error: {exc}")
        return {"ok": True}

    # --- Backups ---
    @app.get("/api/backups", dependencies=[Depends(verify_auth)])
    async def list_backups_route(guild_id: str | None = None):
        g = _get_guild(guild_id)
        items = backup_manager.list_backups(str(g.id)) if backup_manager else []
        return {"backups": items}

    @app.post("/api/backups/create", dependencies=[Depends(require_role("admin"))])
    async def create_backup_route(payload: BackupCreatePayload, guild_id: str | None = None):
        if not backup_manager:
            raise HTTPException(status_code=503, detail="Backup manager unavailable")
        guild = _get_guild(guild_id)
        snap = backup_manager.create_snapshot(guild, name=payload.name, created_by="Dashboard")
        return {"ok": True, "backup": snap}

    @app.post("/api/backups/{backup_id}/restore", dependencies=[Depends(require_role("owner"))])
    async def restore_backup_route(backup_id: str, payload: BackupRestorePayload, guild_id: str | None = None):
        if not backup_manager:
            raise HTTPException(status_code=503, detail="Backup manager unavailable")
        guild = _get_guild(guild_id)
        try:
            return await backup_manager.restore_snapshot(
                guild,
                backup_id,
                restore_roles=payload.restore_roles,
                restore_channels=payload.restore_channels,
                restore_overwrites=payload.restore_overwrites,
                dry_run=payload.dry_run,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="Backup not found")

    @app.delete("/api/backups/{backup_id}", dependencies=[Depends(require_role("admin"))])
    async def delete_backup_route(backup_id: str):
        if not backup_manager or not backup_manager.delete_backup(backup_id):
            raise HTTPException(status_code=404, detail="Backup not found")
        return {"ok": True}

    # --- Applications ---
    @app.get("/api/applications", dependencies=[Depends(verify_auth)])
    async def list_applications_route(status: str = "all"):
        items = app_manager.list_submissions(status=status) if app_manager else []
        return {"applications": items}

    @app.post("/api/applications/panel", dependencies=[Depends(require_role("admin"))])
    async def post_application_panel_route(payload: ApplyPanelPayload, guild_id: str | None = None):
        if not app_manager:
            raise HTTPException(status_code=503, detail="Application manager unavailable")
        guild = _get_guild(guild_id)
        ch = guild.get_channel(int(payload.channel_id))
        if not isinstance(ch, discord.TextChannel):
            raise HTTPException(status_code=404, detail="Channel not found")
        msg = await app_manager.post_apply_embed(
            ch, title=payload.title, description=payload.description, color_hex=payload.color
        )
        return {"ok": True, "message_id": str(msg.id)}

    @app.post("/api/applications/{app_id}/review", dependencies=[Depends(require_role("moderator"))])
    async def review_application_route(app_id: str, payload: AppReviewPayload):
        if not app_manager:
            raise HTTPException(status_code=503, detail="Application manager unavailable")
        try:
            item = await app_manager.review_submission(app_id, payload.status, payload.note)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid review status")
        if not item:
            raise HTTPException(status_code=404, detail="Application not found")
        return {"ok": True, "application": item}

    @app.delete("/api/applications/{app_id}", dependencies=[Depends(require_role("admin"))])
    async def delete_application_route(app_id: str):
        if not app_manager or not app_manager.delete_submission(app_id):
            raise HTTPException(status_code=404, detail="Application not found")
        return {"ok": True}

    # --- Characters & Info ---
    @app.get("/api/characters", dependencies=[Depends(verify_auth)])
    async def get_characters_route():
        if not char_manager:
            return {"mode": "hardcore", "max_lives": 1, "characters": []}
        return char_manager.get_overview()

    @app.post("/api/characters", dependencies=[Depends(require_role("moderator"))])
    async def create_character_route(
        channel_id: str = Form(...),
        name: str = Form(...),
        arc: str = Form("Arc I"),
        status: str = Form("Alive"),
        bio: str = Form(""),
        color: str = Form("#68b85b"),
        image: UploadFile | None = File(default=None),
        guild_id: str | None = None,
    ):
        if not char_manager:
            raise HTTPException(status_code=503, detail="Character manager unavailable")
        guild = _get_guild(guild_id)
        ch = guild.get_channel(int(channel_id))
        if not isinstance(ch, discord.TextChannel):
            raise HTTPException(status_code=404, detail="Channel not found")

        image_bytes = await image.read() if image is not None else None
        image_filename = image.filename if image is not None else None

        char = await char_manager.create_character(
            channel=ch,
            name=name,
            arc=arc,
            status=status,
            bio=bio,
            image_bytes=image_bytes if image_bytes else None,
            image_filename=image_filename,
            color=color,
        )
        return {"ok": True, "character": char}

    @app.patch("/api/characters/{char_id}", dependencies=[Depends(require_role("moderator"))])
    async def update_character_route(
        char_id: str,
        name: str | None = Form(default=None),
        arc: str | None = Form(default=None),
        status: str | None = Form(default=None),
        bio: str | None = Form(default=None),
        color: str | None = Form(default=None),
        lives: int | None = Form(default=None),
        image: UploadFile | None = File(default=None),
    ):
        if not char_manager:
            raise HTTPException(status_code=503, detail="Character manager unavailable")
        patch = {
            "name": name,
            "arc": arc,
            "status": status,
            "bio": bio,
            "color": color,
            "lives": lives,
        }
        clean_patch = {k: v for k, v in patch.items() if v is not None}
        image_bytes = await image.read() if image is not None else None
        image_filename = image.filename if image is not None else None

        char = await char_manager.update_character(
            char_id,
            clean_patch,
            image_bytes=image_bytes if image_bytes else None,
            image_filename=image_filename,
        )
        if not char:
            raise HTTPException(status_code=404, detail="Character not found")
        return {"ok": True, "character": char}

    @app.post("/api/characters/{char_id}/lives", dependencies=[Depends(require_role("moderator"))])
    async def adjust_character_lives_route(char_id: str, payload: LivesDeltaPayload):
        if not char_manager:
            raise HTTPException(status_code=503, detail="Character manager unavailable")
        char = await char_manager.adjust_lives(char_id, payload.delta)
        if not char:
            raise HTTPException(status_code=404, detail="Character not found")
        return {"ok": True, "character": char}

    @app.post("/api/characters/switch-lifesmp", dependencies=[Depends(require_role("admin"))])
    async def switch_lifesmp_route():
        if not char_manager:
            raise HTTPException(status_code=503, detail="Character manager unavailable")
        overview = await char_manager.switch_to_lifesmp()
        return {"ok": True, **overview}

    @app.post("/api/characters/switch-hardcore", dependencies=[Depends(require_role("admin"))])
    async def switch_hardcore_route():
        if not char_manager:
            raise HTTPException(status_code=503, detail="Character manager unavailable")
        overview = await char_manager.switch_to_hardcore()
        return {"ok": True, **overview}

    @app.delete("/api/characters/{char_id}", dependencies=[Depends(require_role("admin"))])
    async def delete_character_route(char_id: str):
        if not char_manager or not await char_manager.delete_character(char_id):
            raise HTTPException(status_code=404, detail="Character not found")
        return {"ok": True}

    return app
