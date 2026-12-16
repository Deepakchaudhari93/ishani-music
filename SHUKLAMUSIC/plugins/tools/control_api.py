# Control API for Hermes/MCP (2026-12-04)
# HTTP endpoints so the Hermes agent (on aracloud5) can control playback:
#   POST /play   {chat_id, query, video?, user_id?, user_name?}
#   POST /skip   {chat_id}
#   POST /pause  {chat_id}
#   POST /resume {chat_id}
#   POST /stop   {chat_id}
#   GET  /status?chat_id=
#   GET  /health
# Auth: header X-Control-Key must match CONTROL_API_KEY in .env.
import asyncio
import os
import random

from aiohttp import web

from SHUKLAMUSIC import LOGGER, YouTube, app
from SHUKLAMUSIC.core.call import SHUKLA
from SHUKLAMUSIC.misc import db
from SHUKLAMUSIC.utils import seconds_to_min
from SHUKLAMUSIC.utils.database import (
    get_autoplay, get_lang, get_assistant, get_loop, group_assistant,
    is_active_chat, set_autoplay, set_loop,
)
from pyrogram.raw.functions.phone import CreateGroupCall, DiscardGroupCall
from pyrogram.raw.functions.channels import GetFullChannel
from pyrogram.raw.functions.messages import GetFullChat
from pyrogram.raw.types import InputPeerChannel, InputPeerChat
from pyrogram.types import ChatPrivileges
from pyrogram.errors import ChatAdminRequired
from SHUKLAMUSIC.utils.exceptions import AssistantErr
from SHUKLAMUSIC.utils.stream.stream import stream
from strings import get_string

log = LOGGER(__name__)


def _env(key, default=None):
    val = os.getenv(key)
    if val:
        return val
    try:
        with open(".env") as f:
            for line in f:
                line = line.strip()
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return default


CONTROL_KEY = _env("CONTROL_API_KEY")
CONTROL_PORT = int(_env("CONTROL_PORT", "8765"))


def _auth(request):
    return CONTROL_KEY and request.headers.get("X-Control-Key") == CONTROL_KEY


def _err(msg, status=200):
    return web.json_response({"ok": False, "error": str(msg)[:300]}, status=status)


async def _strings(chat_id):
    try:
        return get_string(await get_lang(chat_id))
    except Exception:
        return get_string("en")


async def h_health(request):
    return web.json_response({"ok": True, "bot": "ishani"})


async def h_play(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    try:
        data = await request.json()
    except Exception:
        return _err("bad json", 400)
    chat_id = int(data.get("chat_id") or 0)
    query = (data.get("query") or "").strip()
    video = bool(data.get("video"))
    user_id = int(data.get("user_id") or 7361624774)
    user_name = data.get("user_name") or "OpenClaw"
    if not chat_id or not query:
        return _err("chat_id and query required", 400)
    try:
        details, vidid = await YouTube.track(query)
    except Exception as e:
        return _err(f"search failed: {e}")
    if not details:
        return _err("song not found")
    if not details.get("duration_min") or details.get("duration_min") in ("0:00", "00:00"):
        return _err("ye live stream lagta hai, nahi chalega")
    _ = await _strings(chat_id)
    was_active = await is_active_chat(chat_id)
    # No searching text in group (owner order 4 Dec 2026): only the agent's
    # own reply should appear. mystic=None is safe: youtube stream path
    # only passes mystic to YouTube.download, which ignores it.
    mystic = None

    async def _play_bg():
        try:
            await stream(
                _, mystic, user_id, details, chat_id, user_name,
                chat_id, video=video, streamtype="youtube",
            )
        except AssistantErr as e:
            log.warning(f"control play AssistantErr chat={chat_id}: {e}")
        except Exception:
            log.exception("control play failed")

    # Return fast: download+join can take 30-90s, agent tool calls time out.
    asyncio.create_task(_play_bg())
    return web.json_response({
        "ok": True,
        "title": details.get("title"),
        "duration": details.get("duration_min"),
        "vidid": vidid,
        "queued": bool(was_active),
        "position": max(0, len(db.get(chat_id) or []) - 1) if was_active else 0,
    })


async def h_skip(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not chat_id or not db.get(chat_id):
        return _err("kuch nahi baj raha")
    try:
        assistant = await group_assistant(SHUKLA, chat_id)
        await SHUKLA.change_stream(assistant, chat_id)
    except Exception as e:
        log.exception("control skip failed")
        return _err(f"skip failed: {e}")
    nxt = db.get(chat_id) or []
    return web.json_response({
        "ok": True,
        "now": (nxt[0].get("title") if nxt else None),
    })


async def h_pause(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not chat_id or not await is_active_chat(chat_id):
        return _err("kuch nahi baj raha")
    try:
        await SHUKLA.pause_stream(chat_id)
    except Exception as e:
        return _err(f"pause failed: {e}")
    return web.json_response({"ok": True})


async def h_resume(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not chat_id or not await is_active_chat(chat_id):
        return _err("kuch nahi baj raha")
    try:
        await SHUKLA.resume_stream(chat_id)
    except Exception as e:
        return _err(f"resume failed: {e}")
    return web.json_response({"ok": True})


async def h_stop(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not chat_id or not await is_active_chat(chat_id):
        return _err("kuch nahi baj raha")
    try:
        await SHUKLA.stop_stream(chat_id)
    except Exception as e:
        return _err(f"stop failed: {e}")
    return web.json_response({"ok": True})


async def h_status(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    chat_id = int(request.query.get("chat_id") or 0)
    queue = db.get(chat_id) or []
    items = [
        {"title": q.get("title"), "dur": q.get("dur"), "by": q.get("by")}
        for q in queue
    ]
    try:
        loop = await get_loop(chat_id)
    except Exception:
        loop = 0
    try:
        autoplay = await get_autoplay(chat_id)
    except Exception:
        autoplay = False
    return web.json_response({
        "ok": True,
        "playing": bool(queue),
        "current": items[0] if items else None,
        "queue": items[1:],
        "loop": loop,
        "autoplay": bool(autoplay),
    })


async def h_loop(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    count = int(data.get("count") or 0)
    if not chat_id:
        return _err("chat_id required", 400)
    count = max(0, min(10, count))
    await set_loop(chat_id, count)
    return web.json_response({"ok": True, "loop": count})


async def h_shuffle(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    check = db.get(chat_id)
    if not check or len(check) < 3:
        return _err("shuffle ke liye queue me kam se kam 2 gaane chahiye")
    popped = check.pop(0)
    random.shuffle(check)
    check.insert(0, popped)
    return web.json_response({"ok": True})


async def h_seek(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    seconds = int(data.get("seconds") or 0)
    playing = db.get(chat_id)
    if not playing:
        return _err("kuch nahi baj raha")
    duration_seconds = int(playing[0].get("seconds") or 0)
    if duration_seconds == 0:
        return _err("is gaane par seek nahi hoga")
    file_path = playing[0]["file"]
    duration_played = int(playing[0].get("played") or 0)
    duration = playing[0]["dur"]
    if seconds < 0:
        if (duration_played + seconds) <= 10:
            return _err("itna peeche nahi ja sakte")
        to_seek = duration_played + seconds + 1
    else:
        if (duration_seconds - (duration_played + seconds)) <= 10:
            return _err("itna aage nahi ja sakte")
        to_seek = duration_played + seconds + 1
    if "vid_" in file_path:
        n, file_path = await YouTube.video(playing[0]["vidid"], True)
        if n == 0:
            return _err("seek nahi hua")
    check = (playing[0]).get("speed_path")
    if check:
        file_path = check
    if "index_" in file_path:
        file_path = playing[0]["vidid"]
    try:
        await SHUKLA.seek_stream(
            chat_id, file_path, seconds_to_min(to_seek), duration,
            playing[0]["streamtype"],
        )
    except Exception as e:
        return _err(f"seek nahi hua: {type(e).__name__}")
    db[chat_id][0]["played"] = duration_played + seconds
    return web.json_response({"ok": True, "position": seconds_to_min(to_seek)})


async def h_speed(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    speed = str(data.get("speed") or "1.0")
    playing = db.get(chat_id)
    if not playing:
        return _err("kuch nahi baj raha")
    if int(playing[0].get("seconds") or 0) == 0:
        return _err("is gaane par speed nahi badlegi")
    file_path = playing[0]["file"]
    if "downloads" not in file_path:
        return _err("is gaane par speed nahi badlegi")
    try:
        await SHUKLA.speedup_stream(chat_id, file_path, speed, playing)
    except Exception as e:
        return _err(f"speed nahi badli: {type(e).__name__}")
    return web.json_response({"ok": True, "speed": speed})


async def h_autoplay(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    on = bool(data.get("on"))
    if not chat_id:
        return _err("chat_id required", 400)
    await set_autoplay(chat_id, on)
    return web.json_response({"ok": True, "autoplay": on})


async def h_queue_clear(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not db.get(chat_id):
        return _err("kuch nahi baj raha")
    db[chat_id] = db[chat_id][:1]
    return web.json_response({"ok": True})


async def h_queue_remove(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    position = int(data.get("position") or 0)
    queue = db.get(chat_id) or []
    if position < 1 or position >= len(queue):
        return _err("queue me ye number nahi hai")
    removed = queue.pop(position)
    return web.json_response({"ok": True, "removed": removed.get("title")})


async def _get_group_call(assistant, chat_id):
    """Return InputGroupCall for the chat's active VC, or None."""
    peer = await assistant.resolve_peer(chat_id)
    try:
        if isinstance(peer, InputPeerChannel):
            full = (await assistant.invoke(GetFullChannel(channel=peer))).full_chat
        else:
            full = (await assistant.invoke(GetFullChat(chat_id=peer.chat_id))).full_chat
    except Exception:
        return None
    return getattr(full, "call", None) if full else None


async def _vc_peer(assistant, chat_id):
    peer = await assistant.resolve_peer(chat_id)
    if isinstance(peer, InputPeerChannel):
        return InputPeerChannel(channel_id=peer.channel_id, access_hash=peer.access_hash)
    return InputPeerChat(chat_id=peer.chat_id)


async def _promote_assistant_vc(chat_id, assistant, allow=True):
    ass = await assistant.get_me()
    await app.promote_chat_member(chat_id, ass.id, privileges=ChatPrivileges(
        can_manage_chat=False,
        can_delete_messages=False,
        can_manage_video_chats=allow,
        can_restrict_members=False,
        can_change_info=False,
        can_invite_users=False,
        can_pin_messages=False,
        can_promote_members=False,
    ))


async def h_vc_start(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not chat_id:
        return _err("chat_id required", 400)
    assistant = await get_assistant(chat_id)
    if assistant is None:
        return _err("assistant nahi mila")
    if await _get_group_call(assistant, chat_id):
        return web.json_response({"ok": True, "already": True})
    try:
        await assistant.invoke(CreateGroupCall(
            peer=await _vc_peer(assistant, chat_id),
            random_id=assistant.rnd_id() // 9000000000,
        ))
    except ChatAdminRequired:
        try:
            await _promote_assistant_vc(chat_id, assistant, True)
            await assistant.invoke(CreateGroupCall(
                peer=await _vc_peer(assistant, chat_id),
                random_id=assistant.rnd_id() // 9000000000,
            ))
            await _promote_assistant_vc(chat_id, assistant, False)
        except Exception as e:
            return _err(f"VC start nahi hua: bot ko admin permissions do ({type(e).__name__})")
    except Exception as e:
        return _err(f"VC start nahi hua: {type(e).__name__}: {e}")
    return web.json_response({"ok": True})


async def h_vc_stop(request):
    if not _auth(request):
        return _err("unauthorized", 401)
    data = await request.json()
    chat_id = int(data.get("chat_id") or 0)
    if not chat_id:
        return _err("chat_id required", 400)
    assistant = await get_assistant(chat_id)
    if assistant is None:
        return _err("assistant nahi mila")
    call = await _get_group_call(assistant, chat_id)
    if not call:
        return web.json_response({"ok": True, "already": True})
    try:
        await assistant.invoke(DiscardGroupCall(call=call))
    except Exception as e:
        if "GROUPCALL_FORBIDDEN" in str(e) or "CHAT_ADMIN_REQUIRED" in str(e):
            try:
                await _promote_assistant_vc(chat_id, assistant, True)
                call = await _get_group_call(assistant, chat_id)
                if call:
                    await assistant.invoke(DiscardGroupCall(call=call))
                await _promote_assistant_vc(chat_id, assistant, False)
            except Exception as e2:
                return _err(f"VC band nahi hua: bot ko admin permissions do ({type(e2).__name__})")
        else:
            return _err(f"VC band nahi hua: {type(e).__name__}: {e}")
    return web.json_response({"ok": True})


async def h_userbot_play(request):
    """Zorge userbot (5 Dec 2026): the Ishani bot's OWN assistant account
    sends /play to ANOTHER music bot in a group.

    Body: {chat_id, query, bot_username?, invite_link?}
      chat_id: target group id
      query: song name or YouTube link
      bot_username: target music bot username WITHOUT @ (e.g.
        "sheryamusic_bot") — command is sent as
        /play@<bot_username> <query> so only that bot answers.
        Empty = plain /play (any music bot in the group answers).
      invite_link: if the assistant is not a member of the group yet,
        it joins via this link first (Zorge creates the link when its
        bot is admin in the group). No link + not a member = error.
    The assistant client runs INSIDE the Ishani bot process on AWS, so
    no second login/session is needed — one session, one place.
    """
    if not _auth(request):
        return _err("unauthorized", 401)
    try:
        data = await request.json()
    except Exception:
        return _err("bad json", 400)
    chat_id = int(data.get("chat_id") or 0)
    query = (data.get("query") or "").strip()
    bot_username = (data.get("bot_username") or "").strip().lstrip("@")
    invite_link = (data.get("invite_link") or "").strip()
    if not chat_id or not query:
        return _err("chat_id and query required", 400)
    assistant = await get_assistant(chat_id)
    if assistant is None:
        return _err("assistant nahi mila")
    me = await assistant.get_me()
    joined = False
    try:
        await assistant.get_chat_member(chat_id, me.id)
    except Exception:
        # Not a member (or check failed) — try joining via invite link.
        if not invite_link:
            return _err("assistant us group me nahi hai — invite link chahiye (Zorge admin hai to link bana sakta hai)")
        try:
            await assistant.join_chat(invite_link)
            joined = True
        except Exception as e:
            return _err(f"assistant group join nahi kar paya: {type(e).__name__}: {e}")
    text = f"/play@{bot_username} {query}" if bot_username else f"/play {query}"
    try:
        await assistant.send_message(chat_id, text)
    except Exception as e:
        return _err(f"/play bheja nahi gaya: {type(e).__name__}: {e}")
    return web.json_response({"ok": True, "joined": joined, "sent": text})


async def _start_server():
    if not CONTROL_KEY:
        log.error("CONTROL_API_KEY missing in .env — control API disabled")
        return
    web_app = web.Application()
    web_app.router.add_get("/health", h_health)
    web_app.router.add_post("/play", h_play)
    web_app.router.add_post("/skip", h_skip)
    web_app.router.add_post("/pause", h_pause)
    web_app.router.add_post("/resume", h_resume)
    web_app.router.add_post("/stop", h_stop)
    web_app.router.add_get("/status", h_status)
    web_app.router.add_post("/loop", h_loop)
    web_app.router.add_post("/shuffle", h_shuffle)
    web_app.router.add_post("/seek", h_seek)
    web_app.router.add_post("/speed", h_speed)
    web_app.router.add_post("/autoplay", h_autoplay)
    web_app.router.add_post("/queue/clear", h_queue_clear)
    web_app.router.add_post("/queue/remove", h_queue_remove)
    web_app.router.add_post("/vc/start", h_vc_start)
    web_app.router.add_post("/vc/stop", h_vc_stop)
    web_app.router.add_post("/userbot/play", h_userbot_play)
    runner = web.AppRunner(web_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", CONTROL_PORT)
    await site.start()
    log.info(f"Control API listening on port {CONTROL_PORT}")


try:
    asyncio.get_event_loop().create_task(_start_server())
except RuntimeError:
    asyncio.ensure_future(_start_server())
