import asyncio
import html
import os
import importlib
import logging
import re
from typing import Union

from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

try:  # kurigram: rich messages (same engine as play.py / start.py)
    from pyrogram.types import InputRichMessage
except Exception:  # pragma: no cover
    InputRichMessage = None

from SHUKLAMUSIC import app
from SHUKLAMUSIC.misc import db
from SHUKLAMUSIC.utils.formatters import check_duration, seconds_to_min
from config import autoclean, time_to_seconds

log = logging.getLogger("queue")

# ─── NOW-PLAYING CARD AUTO-DELETE (14 Dec 2026, Shreya parity) ───────────────
# chat_id -> abhi wala now-playing card message. Jab naya gaana bajna shuru
# ho to purana play card auto-delete ho jata hai — Shreya ke
# ANIYAXMUSIC/utils/stream/queue.py:set_now_card jaisa. Ishani me
# "ADDED TO QUEUE" card ka message store nahi hota (qmsg nahi hai),
# isliye sirf play card delete hota hai.

_last_card = {}


async def set_now_card(chat_id, msg):
    """Naya play card set karo; purana wala card auto-delete ho jayega."""
    try:
        old = _last_card.get(chat_id)
        _last_card[chat_id] = msg
        if old is not None and msg is not None and old.id != msg.id:
            try:
                await old.delete()
            except Exception:
                pass
    except Exception:
        pass

# ─── RICH "ADDED TO QUEUE" CARD ───────────────────────────────────────────────
# stream.py is NOT edited. On the first put_queue() call this file hooks the stream
# module so that its old `queue_4` message (+ aq_markup inline keyboard) is replaced
# by the rich card below. Only that exact message is replaced, so playlist summaries
# and everything else in stream.py behave as before.

HOOK_STREAM = True  # False = leave stream.py's old queue message alone

EMOJI_1 = 5042334757040423886  # Added To Queue
EMOJI_2 = 5409262351532701571  # song title
EMOJI_3 = 5408910121264756249  # duration
EMOJI_4 = 5409132617750555920  # requested by

LBL_RESUME = "𝖱𝖾𝗌𝗎𝗆𝖾"
LBL_PAUSE = "𝖯𝖺𝗎𝗌𝖾"
LBL_STOP = "𝖲𝗍𝗈𝗉"
LBL_CLOSE = "ᑕᒪOՏᗴ"

_STYLE = 1  # 1 = <tg-emoji emoji-id="..">, 0 = <emoji id=..>; auto-detected


def _remoji(emoji_id: int, style: int, fallback: str = "⭐") -> str:
    if style == 0:
        return f"<emoji id={emoji_id}>{fallback}</emoji>"
    return f'<tg-emoji emoji-id="{emoji_id}">{fallback}</tg-emoji>'


def _fmt_duration(d) -> str:
    """4:22 -> '4:22 ᴍιηᴜᴛєs'. Live / unknown values are shown as they are."""
    d = str(d or "").strip()
    if re.fullmatch(r"\d{1,2}(:\d{2}){1,2}", d) and d not in ("0:00", "00:00"):
        return f"{d} ᴍιηᴜᴛєs"
    return d or "00:00"


def _mention(user_id, name) -> str:
    n = html.escape(str(name or "User"), quote=False)
    if user_id:
        try:
            return f'<a href="tg://user?id={int(user_id)}">{n}</a>'
        except Exception:
            pass
    return n


def _rows(chat_id):
    # (text, callback_data, style) - same callbacks as the old aq_markup
    return [
        [
            (LBL_RESUME, f"ADMIN Resume|{chat_id}", "primary"),
            (LBL_PAUSE, f"ADMIN Pause|{chat_id}", "primary"),
            (LBL_STOP, f"ADMIN Stop|{chat_id}", "primary"),
        ],
        [(LBL_CLOSE, "close", "danger")],
    ]


def _rich_buttons(rows) -> str:
    out = ""
    for row in rows:
        out += "<tg-button-row>"
        for text, data, style in row:
            st = f' style="{style}"' if style else ""
            out += (
                f'<tg-button type="callback_data" data="{html.escape(data)}"{st}>'
                f"{html.escape(text, quote=False)}</tg-button>"
            )
        out += "</tg-button-row>"
    return out


def _queued_html(style, position, title, duration, mention, with_cite=True) -> str:
    e1, e2, e3, e4 = (_remoji(i, style) for i in (EMOJI_1, EMOJI_2, EMOJI_3, EMOJI_4))
    t = html.escape(str(title or "Unknown")[:40], quote=False)
    head = f"{e1} <b>Aᴅᴅᴇᴅ Tᴏ Qᴜᴇᴜᴇ Aᴛ #{position}</b>"
    if with_cite:
        # quote: heading, author = song title
        quote = f"<blockquote>{head}<cite>{e2} {t}</cite></blockquote>"
    else:
        quote = f"<blockquote>{head}<br>{e2} <i>{t}</i></blockquote>"
    # pullquote: duration + requested by
    aside = (
        "<aside>"
        f"{e3} <b>ᴅᴜʀᴀᴛɪᴏɴ</b>: <i>{html.escape(_fmt_duration(duration), quote=False)}</i><br>"
        f"{e4} <b>ʀᴇǫᴜᴇsᴛᴇᴅ</b>: <i>{mention}</i>"
        "</aside>"
    )
    return quote + aside


async def send_queued(
    chat_id,
    original_chat_id,
    position,
    title,
    duration,
    user,
    user_id=None,
    classic_fallback=True,
):
    """Send the rich 'added to queue' card (rich buttons inside)."""
    global _STYLE
    mention = _mention(user_id, user)
    rows = _rows(chat_id)

    if InputRichMessage is not None and hasattr(app, "send_rich_message"):
        for with_cite in (True, False):  # <cite> author first, plain line as backup
            for style in (_STYLE, 1 - _STYLE):
                try:
                    rich = InputRichMessage(
                        html=_queued_html(
                            style, position, title, duration, mention, with_cite
                        )
                        + _rich_buttons(rows)
                    )
                except Exception as e:
                    log.warning("rich build failed: %r", e)
                    continue
                try:
                    msg = await app.send_rich_message(original_chat_id, rich)
                    _STYLE = style
                    return msg
                except Exception as e:
                    log.warning(
                        "send_rich_message failed (cite=%s style=%s): %r", with_cite, style, e
                    )

    if not classic_fallback:
        return None
    kb = InlineKeyboardMarkup(
        [[InlineKeyboardButton(t, callback_data=d) for t, d, _s in row] for row in rows]
    )
    try:
        return await app.send_message(
            original_chat_id,
            f"⭐ <b>Aᴅᴅᴇᴅ Tᴏ Qᴜᴇᴜᴇ Aᴛ #{position}</b>\n"
            f"⭐ <b>ᴛιᴛʟє</b>: {html.escape(str(title or 'Unknown')[:40], quote=False)}\n"
            f"⭐ <b>ᴅᴜʀᴀᴛɪᴏɴ</b>: {html.escape(_fmt_duration(duration), quote=False)}\n"
            f"⭐ <b>ʀᴇǫᴜᴇsᴛᴇᴅ</b>: {mention}",
            reply_markup=kb,
        )
    except Exception as e:
        log.warning("classic queue card failed: %r", e)
        return None


# ─── STREAM.PY HOOK (replaces the old queue_4 message, no duplicate) ──────────

class _AQList(list):
    """aq_markup() result tagged with its chat_id, so the proxy can recognise it."""

    chat_id = None


class _AppProxy:
    """Wraps `app` inside stream.py: swaps ONLY the old 'added to queue' message
    (recognised by its aq_markup keyboard) for the rich card; all else passes through."""

    def __init__(self, real):
        object.__setattr__(self, "_real", real)

    def __getattr__(self, name):
        return getattr(self._real, name)

    async def send_message(self, chat_id, *args, **kwargs):
        kb = getattr(kwargs.get("reply_markup"), "inline_keyboard", None)
        if isinstance(kb, _AQList):
            try:
                entries = db.get(kb.chat_id) or []
                if entries:
                    e = entries[-1]
                    sent = await send_queued(
                        kb.chat_id,
                        chat_id,
                        len(entries) - 1,
                        e.get("title"),
                        e.get("dur"),
                        e.get("by"),
                        e.get("user_id"),
                        classic_fallback=False,
                    )
                    if sent is not None:
                        return sent
            except Exception as ex:
                log.warning("rich queue card failed, using old message: %r", ex)
        return await self._real.send_message(chat_id, *args, **kwargs)


_hooked = False


def _hook_stream():
    global _hooked
    if _hooked or not HOOK_STREAM:
        return
    _hooked = True
    try:
        mod = importlib.import_module("SHUKLAMUSIC.utils.stream.stream")
        orig_aq = mod.aq_markup

        def aq_markup_tagged(*args, **kwargs):
            lst = _AQList(orig_aq(*args, **kwargs))
            lst.chat_id = args[1] if len(args) > 1 else kwargs.get("chat_id")
            return lst

        mod.aq_markup = aq_markup_tagged
        mod.app = _AppProxy(mod.app)
    except Exception as e:  # pragma: no cover
        log.warning("couldn't hook stream.py queue message: %r", e)


# ─── QUEUE PREFETCH ──────────────────────────────────────────────────────────
# Queue me laga gaana API se pehle hi (background me) download karwa do,
# taaki API ka cache garam ho jaye aur gaane ki baari aane par play turant
# shuru ho. API cache tabhi banta hai jab client poora response padhe
# (beech me disconnect = cache tmp delete ho jata hai), isliye body poora
# padh ke discard karte hain. Koi error kabhi user tak nahi jata.

import time as _time

try:
    import aiohttp as _aiohttp
except Exception:  # pragma: no cover
    _aiohttp = None

_PREFETCH_INFLIGHT = set()
_PREFETCH_DONE = {}


def _prefetch_url(vidid, stream):
    try:
        import config as _cfg

        base = getattr(_cfg, "ISHANI_API_BASE", "https://ishani.dpdns.org")
        key = getattr(_cfg, "ISHANI_API_KEY", "")
    except Exception:
        return None
    if not key or not vidid:
        return None
    dl_type = "video" if str(stream) == "video" else "audio"
    return f"{base}/download?query={vidid}&dl_type={dl_type}&api_key={key}"


def _prefetch_detect_ext(path: str) -> str:
    """Magic bytes se format pehchano (galat ext par ffprobe fail hota hai)."""
    try:
        with open(path, "rb") as f:
            head = f.read(16)
    except OSError:
        return "m4a"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "mp4"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "mp3"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    if head[:4] == b"RIFF":
        return "wav"
    return "m4a"


def _prefetch_probe_ok(path: str, dl_type: str) -> bool:
    import subprocess
    sel = "v:0" if dl_type == "video" else "a:0"
    need = "video" if dl_type == "video" else "audio"
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", sel,
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=10,
        )
        return need in r.stdout
    except Exception:
        return False


def _prefetch_trim(cache_dir: str, cap_bytes: int = 800_000_000):
    """downloads/ cap ke andar rakho — sabse purani files pehle hatao.
    .tmp aur abhi likhi ja rahi (<10 min) files ko chhodo."""
    try:
        files, total = [], 0
        now = _time.time()
        for name in os.listdir(cache_dir):
            if name.endswith(".tmp"):
                continue
            p = os.path.join(cache_dir, name)
            try:
                if now - os.path.getmtime(p) < 600:
                    continue
                sz = os.path.getsize(p)
            except OSError:
                continue
            files.append((os.path.getmtime(p), sz, p))
            total += sz
        if total <= cap_bytes:
            return
        files.sort()
        for _, sz, p in files:
            if total <= cap_bytes:
                break
            try:
                os.remove(p)
                total -= sz
            except OSError:
                pass
    except OSError:
        pass


async def _prefetch_one(vidid, stream):
    dl_type = "video" if str(stream) == "video" else "audio"
    key_id = (str(vidid), dl_type)
    if _aiohttp is None or key_id in _PREFETCH_INFLIGHT:
        return
    if _time.time() - _PREFETCH_DONE.get(key_id, 0) < 600:
        return
    url = _prefetch_url(vidid, stream)
    if not url:
        return
    _PREFETCH_INFLIGHT.add(key_id)
    try:
        # 2026-12-13 smooth fix: prefetch bytes FEKTA tha — agla gaana
        # phir bhi dobara download hota tha, isliye beech mein gap aata
        # tha. Ab file save karo taaki change_stream ko cache hit mile.
        cache_dir = "downloads"
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError:
            return
        if dl_type == "video":
            _final = os.path.join(cache_dir, f"{vidid}.video.mp4")
            if os.path.exists(_final) and os.path.getsize(_final) > 100_000:
                _PREFETCH_DONE[key_id] = _time.time()
                return
        else:
            for _ext in ("mp3", "mp4", "m4a", "ogg", "webm", "opus", "wav"):
                _p = os.path.join(cache_dir, f"{vidid}.{_ext}")
                if os.path.exists(_p) and os.path.getsize(_p) > 100_000:
                    _PREFETCH_DONE[key_id] = _time.time()
                    return
        timeout = _aiohttp.ClientTimeout(
            total=900 if dl_type == "video" else 300, connect=10, sock_read=30
        )
        tmp = os.path.join(cache_dir, f"{vidid}.prefetch.{int(_time.time() * 1000)}.tmp")
        size = 0
        async with _aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as r:
                if r.status != 200:
                    return
                with open(tmp, "wb") as f:
                    async for _chunk in r.content.iter_chunked(256 * 1024):
                        f.write(_chunk)
                        size += len(_chunk)
        if size < 100_000:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        if dl_type == "video":
            final = os.path.join(cache_dir, f"{vidid}.video.mp4")
        else:
            final = os.path.join(cache_dir, f"{vidid}.{_prefetch_detect_ext(tmp)}")
        if not await asyncio.to_thread(_prefetch_probe_ok, tmp, dl_type):
            try:
                os.remove(tmp)
            except OSError:
                pass
            return
        try:
            os.replace(tmp, final)
        except OSError:
            return
        try:
            await asyncio.to_thread(_prefetch_trim, cache_dir)
        except Exception:
            pass
        _PREFETCH_DONE[key_id] = _time.time()
        log.debug("prefetch saved %s (%s) %d bytes", vidid, dl_type, size)
    except Exception:
        pass
    finally:
        _PREFETCH_INFLIGHT.discard(key_id)


def prefetch_track(vidid, stream, file=None):
    """Fire-and-forget prefetch — sirf YouTube vid_ tracks ke liye."""
    try:
        if str(stream) not in ("audio", "video"):
            return
        if not vidid or str(vidid) in ("telegram", "soundcloud"):
            return
        if file is not None and not str(file).startswith("vid_"):
            return
        asyncio.get_running_loop().create_task(_prefetch_one(vidid, stream))
    except Exception:
        pass


def prefetch_next(chat_id):
    """Abhi chal rahe gaane ke baad wala track (queue[1]) prefetch karo."""
    try:
        q = db.get(chat_id) or []
        if len(q) > 1:
            nxt = q[1]
            prefetch_track(nxt.get("vidid"), nxt.get("streamtype"), nxt.get("file"))
    except Exception:
        pass


# ─── QUEUE STORAGE ────────────────────────────────────────────────────────────

async def put_queue(
    chat_id,
    original_chat_id,
    file,
    title,
    duration,
    user,
    vidid,
    user_id,
    stream,
    forceplay: Union[bool, str] = None,
):
    _hook_stream()
    title = title.title()
    try:
        duration_in_seconds = time_to_seconds(duration) - 3
    except:
        duration_in_seconds = 0
    put = {
        "title": title,
        "dur": duration,
        "streamtype": stream,
        "by": user,
        "user_id": user_id,
        "chat_id": original_chat_id,
        "file": file,
        "vidid": vidid,
        "seconds": duration_in_seconds,
        "played": 0,
    }
    _landed = None
    if forceplay:
        check = db.get(chat_id)
        if check:
            check.insert(0, put)
            _landed = 0
        else:
            db[chat_id] = []
            db[chat_id].append(put)
            _landed = 0
    else:
        db[chat_id].append(put)
        _landed = len(db[chat_id]) - 1
    autoclean.append(file)
    # Queue prefetch: agle 2 gaane (position 1-2) pehle se garam karo.
    # Position 0 = abhi baj raha hai / turant bajega — prefetch nahi.
    try:
        if _landed in (1, 2):
            prefetch_track(vidid, stream, file)
    except Exception:
        pass


async def put_queue_index(
    chat_id,
    original_chat_id,
    file,
    title,
    duration,
    user,
    vidid,
    stream,
    forceplay: Union[bool, str] = None,
):
    if "20.212.146.162" in vidid:
        try:
            dur = await asyncio.get_event_loop().run_in_executor(
                None, check_duration, vidid
            )
            duration = seconds_to_min(dur)
        except:
            duration = "ᴜʀʟ sᴛʀᴇᴀᴍ"
            dur = 0
    else:
        dur = 0
    put = {
        "title": title,
        "dur": duration,
        "streamtype": stream,
        "by": user,
        "chat_id": original_chat_id,
        "file": file,
        "vidid": vidid,
        "seconds": dur,
        "played": 0,
    }
    if forceplay:
        check = db.get(chat_id)
        if check:
            check.insert(0, put)
        else:
            db[chat_id] = []
            db[chat_id].append(put)
    else:
        db[chat_id].append(put)
