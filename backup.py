import time
import uuid
import discord


class BackupManager:
    def __init__(self, bot: discord.Client, config: dict, save_config_fn):
        self.bot = bot
        self.config = config
        self.save_config = save_config_fn

    def _store(self) -> dict:
        return self.config.setdefault("backups", {})

    def list_backups(self, guild_id: int | str | None = None) -> list[dict]:
        store = self._store()
        items = []
        for bid, snap in store.items():
            if guild_id is not None and str(snap.get("guild_id")) != str(guild_id):
                continue
            items.append({
                "id": bid,
                "name": snap.get("name", bid),
                "guild_id": str(snap.get("guild_id", "")),
                "guild_name": snap.get("guild_name", ""),
                "created_at": snap.get("created_at", 0),
                "created_by": snap.get("created_by", "System"),
                "role_count": len(snap.get("roles", [])),
                "category_count": len(snap.get("categories", [])),
                "channel_count": len(snap.get("channels", [])),
            })
        items.sort(key=lambda x: x.get("created_at", 0), reverse=True)
        return items

    def get_backup(self, backup_id: str) -> dict | None:
        return self._store().get(backup_id)

    def delete_backup(self, backup_id: str) -> bool:
        store = self._store()
        if backup_id not in store:
            return False
        store.pop(backup_id)
        self.save_config(self.config)
        return True

    def create_snapshot(self, guild: discord.Guild, name: str = "", created_by: str = "Dashboard") -> dict:
        backup_id = f"snap_{int(time.time())}_{uuid.uuid4().hex[:6]}"
        label = name.strip() or f"{guild.name} Backup"

        roles_data = []
        for r in sorted(guild.roles, key=lambda x: x.position):
            if r.is_default() or r.managed:
                continue
            roles_data.append({
                "id": str(r.id),
                "name": r.name,
                "permissions": r.permissions.value,
                "color": r.color.value,
                "hoist": r.hoist,
                "mentionable": r.mentionable,
                "position": r.position,
            })

        categories_data = [
            {
                "id": str(c.id),
                "name": c.name,
                "position": c.position,
            }
            for c in sorted(guild.categories, key=lambda x: x.position)
        ]

        channels_data = []
        for ch in guild.channels:
            if isinstance(ch, discord.CategoryChannel):
                continue
            ctype = "voice" if isinstance(ch, discord.VoiceChannel) else "stage" if isinstance(ch, discord.StageChannel) else "text"
            overwrites = []
            for target, ow in ch.overwrites.items():
                allow, deny = ow.pair()
                overwrites.append({
                    "id": str(target.id),
                    "type": "role" if isinstance(target, discord.Role) else "member",
                    "name": getattr(target, "name", str(target.id)),
                    "allow": allow.value,
                    "deny": deny.value,
                })
            channels_data.append({
                "id": str(ch.id),
                "name": ch.name,
                "type": ctype,
                "category_id": str(ch.category_id) if ch.category_id else None,
                "category_name": ch.category.name if ch.category else None,
                "position": ch.position,
                "topic": getattr(ch, "topic", None),
                "nsfw": getattr(ch, "nsfw", False),
                "slowmode_delay": getattr(ch, "slowmode_delay", 0),
                "overwrites": overwrites,
            })

        snapshot = {
            "id": backup_id,
            "name": label,
            "guild_id": str(guild.id),
            "guild_name": guild.name,
            "created_at": int(time.time()),
            "created_by": created_by,
            "roles": roles_data,
            "categories": categories_data,
            "channels": channels_data,
        }

        store = self._store()
        store[backup_id] = snapshot
        if len(store) > 25:
            oldest = sorted(store.items(), key=lambda kv: kv[1].get("created_at", 0))[:-25]
            for k, _ in oldest:
                store.pop(k, None)
        self.save_config(self.config)
        return {
            "id": backup_id,
            "name": label,
            "role_count": len(roles_data),
            "category_count": len(categories_data),
            "channel_count": len(channels_data),
            "created_at": snapshot["created_at"],
        }

    async def restore_snapshot(
        self,
        guild: discord.Guild,
        backup_id: str,
        restore_roles: bool = True,
        restore_channels: bool = True,
        restore_overwrites: bool = True,
        dry_run: bool = False,
    ) -> dict:
        snap = self.get_backup(backup_id)
        if not snap:
            raise KeyError("Backup not found")

        existing_roles_by_name = {r.name.lower(): r for r in guild.roles}
        existing_cats_by_name = {c.name.lower(): c for c in guild.categories}
        existing_ch_by_name = {(type(c).__name__, c.name.lower()): c for c in guild.channels if not isinstance(c, discord.CategoryChannel)}

        role_map: dict[str, discord.Role] = {}
        created_roles = 0
        created_categories = 0
        created_channels = 0
        updated_overwrites = 0

        if restore_roles:
            for rdata in snap.get("roles", []):
                role = existing_roles_by_name.get(rdata["name"].lower())
                if role:
                    role_map[rdata["id"]] = role
                    continue
                if dry_run:
                    created_roles += 1
                    continue
                try:
                    new_role = await guild.create_role(
                        name=rdata["name"],
                        permissions=discord.Permissions(int(rdata.get("permissions", 0))),
                        colour=discord.Colour(int(rdata.get("color", 0))),
                        hoist=bool(rdata.get("hoist", False)),
                        mentionable=bool(rdata.get("mentionable", False)),
                        reason=f"Everfall Backup Restore ({backup_id})",
                    )
                    role_map[rdata["id"]] = new_role
                    created_roles += 1
                except Exception:
                    pass

        cat_map: dict[str, discord.CategoryChannel] = {}
        if restore_channels:
            for cdata in snap.get("categories", []):
                cat = existing_cats_by_name.get(cdata["name"].lower())
                if cat:
                    cat_map[cdata["id"]] = cat
                    continue
                if dry_run:
                    created_categories += 1
                    continue
                try:
                    new_cat = await guild.create_category(
                        name=cdata["name"],
                        reason=f"Everfall Backup Restore ({backup_id})",
                    )
                    cat_map[cdata["id"]] = new_cat
                    created_categories += 1
                except Exception:
                    pass

            for chdata in snap.get("channels", []):
                ctype = chdata.get("type", "text")
                cls_name = "VoiceChannel" if ctype == "voice" else "StageChannel" if ctype == "stage" else "TextChannel"
                ch = existing_ch_by_name.get((cls_name, chdata["name"].lower()))
                parent = cat_map.get(str(chdata.get("category_id")))

                if ch is None:
                    if dry_run:
                        created_channels += 1
                        continue
                    try:
                        if ctype == "voice":
                            ch = await guild.create_voice_channel(
                                name=chdata["name"],
                                category=parent,
                                reason=f"Everfall Backup Restore ({backup_id})",
                            )
                        elif ctype == "stage":
                            ch = await guild.create_stage_channel(
                                name=chdata["name"],
                                category=parent,
                                reason=f"Everfall Backup Restore ({backup_id})",
                            )
                        else:
                            ch = await guild.create_text_channel(
                                name=chdata["name"],
                                category=parent,
                                topic=chdata.get("topic"),
                                nsfw=bool(chdata.get("nsfw", False)),
                                slowmode_delay=int(chdata.get("slowmode_delay", 0)),
                                reason=f"Everfall Backup Restore ({backup_id})",
                            )
                        created_channels += 1
                    except Exception:
                        continue

                if restore_overwrites and ch is not None:
                    for ow in chdata.get("overwrites", []):
                        target = None
                        if ow.get("type") == "role":
                            if str(ow["id"]) == str(guild.id):
                                target = guild.default_role
                            elif str(ow["id"]) in role_map:
                                target = role_map[str(ow["id"])]
                            else:
                                target = existing_roles_by_name.get((ow.get("name") or "").lower())
                        else:
                            try:
                                target = guild.get_member(int(ow["id"]))
                            except Exception:
                                target = None
                        if target is None:
                            continue
                        if dry_run:
                            updated_overwrites += 1
                            continue
                        try:
                            perm_ow = discord.PermissionOverwrite.from_pair(
                                discord.Permissions(int(ow.get("allow", 0))),
                                discord.Permissions(int(ow.get("deny", 0))),
                            )
                            await ch.set_permissions(target, overwrite=perm_ow, reason=f"Everfall Backup Restore ({backup_id})")
                            updated_overwrites += 1
                        except Exception:
                            pass

        return {
            "ok": True,
            "dry_run": dry_run,
            "backup_id": backup_id,
            "created_roles": created_roles,
            "created_categories": created_categories,
            "created_channels": created_channels,
            "updated_overwrites": updated_overwrites,
        }
