import os
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ChannelPayload(BaseModel):
    channel_id: int


class YoutuberPayload(BaseModel):
    channel_query: str


class FaqPayload(BaseModel):
    keywords: list[str]
    answer: str


class RecordingPayload(BaseModel):
    channel_id: int
    person: str
    players: int
    date_time: str
    notes: str = ""


def create_api(bot, config: dict, save_config_fn, resolve_fn, recording_view_cls, default_tz: str) -> FastAPI:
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
        for guild in bot.guilds:
            for ch in guild.text_channels:
                channels.append({"id": str(ch.id), "name": f"{guild.name} / #{ch.name}"})
        return {
            "youtube_channel_id": str(config["youtube_channel_id"]) if config.get("youtube_channel_id") else None,
            "youtubers": config.get("youtubers", {}),
            "faqs": config.get("faqs", []),
            "channels": channels,
        }

    @app.post("/api/channel", dependencies=[Depends(require_key)])
    def set_channel(payload: ChannelPayload):
        config["youtube_channel_id"] = payload.channel_id
        save_config_fn(config)
        return {"ok": True, "youtube_channel_id": str(payload.channel_id)}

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
        channel = bot.get_channel(payload.channel_id)
        if channel is None:
            try:
                channel = await bot.fetch_channel(payload.channel_id)
            except discord.HTTPException as e:
                raise HTTPException(status_code=400, detail=f"Discord fetch failed: {e.text}")
        if not hasattr(channel, "send"):
            raise HTTPException(status_code=400, detail=f"Unsupported channel type: {type(channel).__name__}")
        try:
            dt = datetime.strptime(payload.date_time.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(default_tz))
            unix_ts = int(dt.timestamp())
        except ValueError:
            raise HTTPException(status_code=400, detail="Use YYYY-MM-DD HH:MM")

        players = max(1, min(50, payload.players))
        view = recording_view_cls(person=payload.person, max_players=players, unix_ts=unix_ts, notes=payload.notes)
        try:
            msg = await channel.send(embed=view.build_embed(), view=view)
        except discord.HTTPException as e:
            raise HTTPException(status_code=403, detail=f"Discord send failed: {e.text}")
        return {"ok": True, "message_id": str(msg.id)}

    return app
