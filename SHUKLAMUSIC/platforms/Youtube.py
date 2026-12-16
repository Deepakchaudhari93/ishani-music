import os
import re
import time
import asyncio
import config
import aiohttp
import logging
import yt_dlp
from typing import Union
from pyrogram.enums import MessageEntityType
from pyrogram.types import Message
from py_yt import VideosSearch

log = logging.getLogger("youtube")
# Sirf Ishani ki apni API (2026-12-02: saare third-party API hata diye —
# Yuki/Ritesh/Baby/Aarohi/Aarush sab band; ab har search/details/download
# sirf isi API se hota hai, andar hi saare sources race karte hain).
ISHANI_BASE = getattr(config, "ISHANI_API_BASE", "https://ishani.dpdns.org")
ISHANI_KEY = getattr(config, "ISHANI_API_KEY", "")

# Shared keep-alive session: AWS->API RTT ~200ms hai, har API call par
# naya TLS handshake ~0.4-0.6s kha jata tha (search+details+download
# teen baar). Ek hi session reuse karo, connection garam rahega.
_api_session = None
_api_session_loop = None

def _get_api_session():
    global _api_session, _api_session_loop
    loop = asyncio.get_running_loop()
    if _api_session is None or _api_session.closed or _api_session_loop is not loop:
        connector = aiohttp.TCPConnector(limit=20, keepalive_timeout=120)
        _api_session = aiohttp.ClientSession(connector=connector)
        _api_session_loop = loop
    return _api_session

class YouTubeAPI:
    def __init__(self):
        self.base = "https://www.youtube.com/watch?v="
        self.regex = r"(?:youtube\.com|youtu\.be)"
        self.listbase = "https://youtube.com/playlist?list="

    async def exists(self, link: str, videoid: Union[bool, str] = None):
        if videoid: link = self.base + link
        return bool(re.search(self.regex, link))

    async def url(self, message_1: Message) -> Union[str, None]:
        messages = [message_1]
        if message_1.reply_to_message: messages.append(message_1.reply_to_message)
        text, offset = "", None
        for message in messages:
            if offset is not None: break
            if message.entities:
                for entity in message.entities:
                    if entity.type == MessageEntityType.URL:
                        text, offset, length = message.text or message.caption, entity.offset, entity.length
                        break
            elif message.caption_entities:
                for entity in message.caption_entities:
                    if entity.type == MessageEntityType.TEXT_LINK: return entity.url
        if offset is not None: return text[offset : offset + length]
        return None

    def extract_vidid(self, link: str) -> str:
        if "youtu.be/" in link: return link.split("youtu.be/")[1].split("?")[0].split("&")[0]
        elif "v=" in link: return link.split("v=")[1].split("&")[0].split("?")[0]
        elif "shorts/" in link: return link.split("shorts/")[1].split("?")[0].split("&")[0]
        return link.split("/")[-1].split("?")[0]

    # ─── SEARCH ───────────────────────────────────────────────────────────────
    # query_lower -> (ts, details, vidid); repeat gaane search skip
    _track_cache = {}

    @staticmethod
    def _dur_secs(dur) -> int:
        try:
            secs = 0
            for p in str(dur or "0").split(":"):
                secs = secs * 60 + int(float(p))
            return secs
        except Exception:
            return 0

    @classmethod
    def _pick_result(cls, results):
        """Search results me se gaana chuno: pehla chhota (<=10 min)
        result; na mile to sabse chhota. Lambi compilations (40+ min)
        download/decode me bot ko latka deti hain — dusre bots stream
        URL se turant baja dete hain, hum peeche reh jate hain."""
        if not results:
            return None
        for r in results:
            s = cls._dur_secs(r.get("duration"))
            if 0 < s <= 600:
                return r
        return min(results,
                   key=lambda r: cls._dur_secs(r.get("duration")) or 10 ** 9)


    async def _api_details(self, vid_id: str):
        """Ek video ki asli details (duration ke saath) Ishani API se."""
        try:
            url = f"{ISHANI_BASE}/details?link={vid_id}&api_key={ISHANI_KEY}"
            session = _get_api_session()
            if True:
                async with session.get(url, timeout=10) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        if "title" in data:
                            return data
        except Exception:
            pass
        return None

    async def _api_track(self, link: str):
        """Ishani API se details/search. Fail ho to None."""
        if "youtu" in link:
            vid_id = self.extract_vidid(link)
            url = f"{ISHANI_BASE}/details?link={vid_id}&api_key={ISHANI_KEY}"
        else:
            url = f"{ISHANI_BASE}/search?q={link.replace(' ', '+')}&limit=5&api_key={ISHANI_KEY}"
        try:
            session = _get_api_session()
            if True:
                async with session.get(url, timeout=10) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        if "youtu" in link and "title" in data:
                            return {"title": data["title"], "link": data["link"], "vidid": data["vidid"], "duration_min": data["duration_min"], "thumb": data["thumbnail"]}, data["vidid"]
                        elif not "youtu" in link and data.get("result"):
                            results = data["result"]
                            r = self._pick_result(results)
                            if not r:
                                return None
                            # Search duration "0:00" mile to asli
                            # duration /details se lao; 10 min se
                            # lamba nikle to agla result try karo.
                            if self._dur_secs(r.get("duration")) == 0:
                                chosen = None
                                dets = await asyncio.gather(
                                    *[self._api_details(c["id"]) for c in results[:3]],
                                    return_exceptions=True)
                                for cand, det in zip(results[:3], dets):
                                    if not det or isinstance(det, Exception):
                                        continue
                                    if int(det.get("duration_sec") or 0) <= 600:
                                        chosen = (cand, det)
                                        break
                                    if chosen is None:
                                        chosen = (cand, det)
                                if chosen:
                                    cand, det = chosen
                                    return {"title": det["title"], "link": det["link"], "vidid": det["vidid"], "duration_min": det["duration_min"], "thumb": det["thumbnail"]}, det["vidid"]
                            return {"title": r["title"], "link": r["link"], "vidid": r["id"], "duration_min": r["duration"], "thumb": r.get("thumbnail") or (r.get("thumbnails") or [{}])[0].get("url", "")}, r["id"]
        except Exception as e:
            log.warning(f"API Search failed: {type(e).__name__}: {e}")
        return None

    async def track(self, link: str, videoid: Union[bool, str] = None):
        if videoid: link = self.base + link

        # 0) Memory cache — wahi gaana dobara maanga jaye to search hi
        # skip (30 min tak). Speed ke liye (2026-11-27).
        cache_key = link.strip().lower()
        hit = self._track_cache.get(cache_key)
        if hit and time.monotonic() - hit[0] < 1800:
            return hit[1], hit[2]

        # 1) Ishani API search/details (2026-12-02: sirf apni API).
        _ts = time.monotonic()
        result = await self._api_track(link)
        log.info(f"track resolve {time.monotonic()-_ts:.2f}s for {link[:60]!r}")
        if result:
            # Duration khaali ho to API details se bhar do — warna play.py
            # isey live stream samajh kar confirmation maangta hai
            if not result[0].get("duration_min") or result[0].get("duration_min") in ("0:00", "00:00"):
                det = await self._api_details(result[1])
                if det and det.get("duration_min") and det["duration_min"] not in ("0:00", "00:00"):
                    result[0]["duration_min"] = det["duration_min"]
            if len(self._track_cache) > 300:
                self._track_cache.clear()
            self._track_cache[cache_key] = (time.monotonic(), result[0], result[1])
            return result

        try:
            results = VideosSearch(link, limit=5)
            result = self._pick_result(
                (await asyncio.wait_for(results.next(), timeout=10))["result"])
            if result:
                dur = result["duration"]
                if not dur or dur in ("0:00", "00:00"):
                    det = await self._api_details(result["id"])
                    if det and det.get("duration_min") and det["duration_min"] not in ("0:00", "00:00"):
                        dur = det["duration_min"]
                return {"title": result["title"], "link": result["link"], "vidid": result["id"], "duration_min": dur, "thumb": result["thumbnails"][0]["url"].split("?")[0]}, result["id"]
        except: pass

        vid_id = self.extract_vidid(link) if "youtu" in link else link
        return {"title": "Unknown Song", "link": f"https://youtu.be/{vid_id}", "vidid": vid_id, "duration_min": "00:00", "thumb": f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg"}, vid_id

    async def details(self, link: str, videoid: Union[bool, str] = None):
        det, _ = await self.track(link, videoid)
        return det["title"], det["duration_min"], int(config.time_to_seconds(det["duration_min"])), det["thumb"], det["vidid"]

    async def title(self, link: str, videoid: Union[bool, str] = None): return (await self.track(link, videoid))[0]["title"]
    async def duration(self, link: str, videoid: Union[bool, str] = None): return (await self.track(link, videoid))[0]["duration_min"]
    async def thumbnail(self, link: str, videoid: Union[bool, str] = None): return (await self.track(link, videoid))[0]["thumb"]

    # ─── STREAMING (WARP + POT + yt-dlp) ──────────────────────────────────────
    # --- STREAMING (Yuki-first, Ritesh second, Aarush third, Baby, yt-dlp) ---
    async def _url_ok(self, url: str) -> bool:
        """Fast check that a stream URL is really fetchable from this VPS.
        Range GET for 1 byte; 200/206 means playable. Catches dead,
        expired or YouTube-blocked URLs that would otherwise join the VC
        and play silence ('no sound') even though the card shows.

        2026-12-13 speed wins #1+#3: shared keep-alive session use karo
        (har call par naya TLS handshake ~0.4-0.6s khata tha) aur timeout
        4s -> 10s — fresh song par API abhi resolve kar raha hota hai to
        pehla byte aane me der hoti thi, verify fail hokar poori file
        download ho jati thi (+2.5-3s). download() ab isko hot path par
        call nahi karta (win #2); ye utility ke taur par rakha hai."""
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        try:
            session = _get_api_session()
            async with session.get(url, headers={"Range": "bytes=0-0"}, timeout=timeout) as r:
                if r.status not in (200, 206):
                    return False
                # HTML bot-check page / error JSON media nahi hai
                # (3 Dec: API ne Invidious ka HTML page audio ban
                # kar bhej diya — VC me awaaz gayab ho gayi thi).
                ct = (r.headers.get("Content-Type") or "").lower()
                if ct.startswith("text/") or "application/json" in ct:
                    return False
                return True
        except Exception:
            return False

    @staticmethod

    @staticmethod
    def _detect_ext(path: str) -> str:
        """File ke magic bytes se asal format pehchano.

        Yuki kabhi-kabhi MP3 bhejta hai; use .m4a naam se save karne par
        ffprobe MOV demuxer lagata hai -> 'moov atom not found' -> player
        ko audio nahi milta (Shreya par 2026-11-30 ko yahi hua tha).
        """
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

    @staticmethod
    def _probe_file_ok(path: str, need: str = "audio") -> bool:
        """ffprobe se check: file me chahiye wala stream (audio/video) hai?"""
        import subprocess
        sel = "v:0" if need == "video" else "a:0"
        try:
            r = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", sel,
                 "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
                capture_output=True, text=True, timeout=10,
            )
            return need in r.stdout
        except Exception:
            return False

    _CACHE_EXTS = ("mp3", "mp4", "m4a", "ogg", "webm", "opus", "wav")

    def _cache_hit(self, vid_id: str) -> str | None:
        """downloads/ me sahi extension wali verified file dhundo.

        Kharab file mile to delete karke aage badho (self-healing cache).
        """
        for ext in self._CACHE_EXTS:
            p = os.path.join("downloads", f"{vid_id}.{ext}")
            try:
                if os.path.exists(p) and os.path.getsize(p) > 100_000:
                    if self._probe_file_ok(p):
                        return p
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            except OSError:
                continue
        return None

    def _expected_from_cache(self, vid_id: str) -> int:
        """track cache me is vid ki duration pehle se hai to wahi use karo
        (bina network call ke)."""
        try:
            for _ts, det, vid in list(self._track_cache.values()):
                if vid == vid_id and det:
                    return int(config.time_to_seconds(
                        str(det.get("duration_min") or "00:00")))
        except Exception:
            pass
        return 0

    @staticmethod
    def _decode_check(path: str, expected: int = 0):
        """(clean, seconds). Chhoti file: poora PCM decode gin kar.
        Lambi file (expected > 900s): sirf shuru ke 15s + aakhir ke
        15s decode — truncated file aakhir me khaali milegi; poora
        decode karne me minute lag jate the (bot slow padta tha)."""
        import subprocess
        rate, ch = 44100, 2
        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "a:0",
                 "-show_entries", "stream=sample_rate,channels",
                 "-of", "csv=p=0", path],
                capture_output=True, text=True, timeout=30,
            )
            parts = probe.stdout.strip().split(",")
            rate, ch = int(parts[0]), int(parts[1])
        except Exception:
            pass

        def _pcm_bytes(args):
            p = subprocess.Popen(
                ["ffmpeg", "-v", "error", *args, "-f", "s16le",
                 "-ac", str(ch), "-ar", str(rate), "-"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            total = 0
            while True:
                chunk = p.stdout.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
            err = p.stderr.read().decode("utf-8", "ignore") if p.stderr else ""
            p.wait(timeout=300)
            bad = ("Invalid data" in err or "partial file" in err
                   or "Input buffer exhausted" in err)
            return total, (p.returncode == 0 and not bad)

        try:
            if expected and expected > 900:
                head, ok1 = _pcm_bytes(["-i", path, "-t", "15"])
                want = 15 * rate * ch * 2 * 0.4
                if ok1 and head > want:
                    tail, ok2 = _pcm_bytes(
                        ["-ss", str(expected - 15), "-i", path, "-t", "15"])
                    if ok2 and tail > want:
                        return True, float(expected)
                    # Tail seek fail (fragmented/WebM me hota hai) — ffprobe
                    # duration confirm karo; head sahi decode hua hai to
                    # file chalegi, reject mat karo
                    try:
                        probe = subprocess.run(
                            ["ffprobe", "-v", "error", "-show_entries",
                             "format=duration", "-of", "csv=p=0", path],
                            capture_output=True, text=True, timeout=30)
                        dur = float(probe.stdout.strip() or 0)
                        if dur >= expected * 0.9:
                            return True, dur
                    except Exception:
                        pass
                    return True, float(expected)
                return False, 0.0
            total, clean = _pcm_bytes(["-i", path])
            secs = total / float(rate * ch * 2) if rate and ch else 0.0
            return clean, secs
        except Exception:
            return False, 0.0

    @staticmethod
    def _trim_cache(cache_dir: str, cap_bytes: int = 800_000_000):
        """downloads/ cache cap ke andar rakho — sabse purani files pehle hatao."""
        try:
            files, total = [], 0
            for name in os.listdir(cache_dir):
                p = os.path.join(cache_dir, name)
                if os.path.isfile(p) and not name.endswith(".tmp"):
                    sz = os.path.getsize(p)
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

    async def _api_local(self, vid_id: str, expected: int = 0) -> str | None:
        """Ishani API audio local file mein download + verify karke path do.

        Verified-local flow: size sahi ho to probe skip-decode, warna
        poora decode check. File downloads/ cache mein rehti hai —
        repeat play instant.
        """
        if not ISHANI_KEY or not vid_id:
            return None
        cache_dir = "downloads"
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError:
            return None
        hit = await asyncio.to_thread(self._cache_hit, vid_id)
        if hit:
            return hit

        if not expected:
            expected = self._expected_from_cache(vid_id)
        if not expected:
            try:
                det, _ = await asyncio.wait_for(
                    self.track(vid_id, videoid=True), timeout=5)
                expected = int(config.time_to_seconds(
                    str((det or {}).get("duration_min") or "00:00")))
            except Exception:
                expected = 0

        _t0 = time.monotonic()
        url = f"{ISHANI_BASE}/download?query={vid_id}&dl_type=audio&api_key={ISHANI_KEY}"
        # Budget gaane ki lambai ke hisaab se:
        # lamba gaana = badi file = zyada time, max 300s.
        # Koi max limit nahi (Ishani ki pasand 2026-12-02).
        budget = max(15, expected // 6) if expected else 15
        timeout = aiohttp.ClientTimeout(
            total=budget, connect=5, sock_read=max(8, budget // 2))
        tmp = os.path.join(
            cache_dir, f"{vid_id}.api.{int(time.time() * 1000)}.tmp")
        size = 0
        try:
            session = _get_api_session()
            if True:
                async with session.get(url, timeout=timeout) as r:
                    if r.status != 200:
                        log.warning(f"IshaniAPI download {vid_id} status {r.status}")
                        return None
                    with open(tmp, "wb") as f:
                        async for chunk in r.content.iter_chunked(1024 * 1024):
                            f.write(chunk)
                            size += len(chunk)
        except Exception as e:
            log.warning(f"IshaniAPI download failed {vid_id}: {type(e).__name__}: {e}")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        if size < 100_000:
            log.warning(f"IshaniAPI file too small for {vid_id}: {size} bytes")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None

        ext = self._detect_ext(tmp)
        path = os.path.join(cache_dir, f"{vid_id}.{ext}")

        if expected and size >= expected * 4500 and await asyncio.to_thread(self._probe_file_ok, tmp):
            try:
                os.replace(tmp, path)
            except OSError:
                return tmp if os.path.exists(tmp) else None
            log.info(f"IshaniAPI file OK (size-check) for {vid_id}: {size} bytes, expected {expected}s, dl={time.monotonic()-_t0:.2f}s")
            asyncio.get_running_loop().run_in_executor(None, self._trim_cache, cache_dir)
            return path

        # 2026-12-13 smooth fix: full-decode fallback BAND — 908MB box
        # par poora decode RAM/swap stall deta tha. ffprobe + plausible
        # size kaafi hai (size-check upar pass na hua ho to file reject).
        if expected and size < expected * 3000:
            log.warning(
                f"IshaniAPI file too small for {vid_id}: {size} bytes, "
                f"expected {expected}s")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        if not await asyncio.to_thread(self._probe_file_ok, tmp):
            log.warning(f"IshaniAPI file probe-fail for {vid_id}: {size} bytes")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        try:
            os.replace(tmp, path)
        except OSError:
            return tmp if os.path.exists(tmp) else None
        log.info(f"IshaniAPI file OK (local) for {vid_id}: {size} bytes")
        asyncio.get_running_loop().run_in_executor(None, self._trim_cache, cache_dir)
        return path

    async def _api_video_local(self, vid_id: str, expected: int = 0):
        """Ishani API video local file me download + video-stream verify.
        API ka /download URL seedha PyTgCalls ko dene par uska ffprobe
        extension-less URL par NoVideoSourceFound deta hai (2 Dec ko
        Shreya par hua) — local .mp4 file hamesha probe ho jati hai."""
        if not ISHANI_KEY or not vid_id:
            return None
        cache_dir = "downloads"
        try:
            os.makedirs(cache_dir, exist_ok=True)
        except OSError:
            return None
        path = os.path.join(cache_dir, f"{vid_id}.video.mp4")
        try:
            if os.path.exists(path) and os.path.getsize(path) > 100_000:
                if await asyncio.to_thread(self._probe_file_ok, path, "video"):
                    return path
                os.remove(path)
        except OSError:
            pass
        url = f"{ISHANI_BASE}/download?query={vid_id}&dl_type=video&api_key={ISHANI_KEY}"
        budget = max(30, expected // 3) if expected else 60  # koi max limit nahi
        timeout = aiohttp.ClientTimeout(total=budget, connect=5, sock_read=15)
        tmp = os.path.join(cache_dir, f"{vid_id}.video.{int(time.time() * 1000)}.tmp")
        size = 0
        try:
            session = _get_api_session()
            if True:
                async with session.get(url, timeout=timeout) as r:
                    if r.status != 200:
                        log.warning(f"IshaniAPI video download {vid_id} status {r.status}")
                        return None
                    with open(tmp, "wb") as f:
                        async for chunk in r.content.iter_chunked(1024 * 1024):
                            f.write(chunk)
                            size += len(chunk)
        except Exception as e:
            log.warning(f"IshaniAPI video download failed {vid_id}: {type(e).__name__}: {e}")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        if size < 100_000:
            log.warning(f"IshaniAPI video file too small for {vid_id}: {size} bytes")
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        try:
            os.replace(tmp, path)
        except OSError:
            return None
        if not await asyncio.to_thread(self._probe_file_ok, path, "video"):
            log.warning(f"IshaniAPI video file probe-fail for {vid_id}: {size} bytes")
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        log.info(f"IshaniAPI video file OK for {vid_id}: {size} bytes")
        asyncio.get_running_loop().run_in_executor(None, self._trim_cache, cache_dir)
        return path

    async def _api_direct(self, vid_id: str, video: bool = True) -> str | None:
        """Ishani API stream URL: video par /download 302 redirect deta
        hai /files/{id}.mp4 par (muxed) ya 200 proxied stream — final
        URL return karo. Audio par bhi wahi download URL stream ki tarah
        kaam karta hai. 2026-12-13 speed win #2: download() is URL ko
        seedha trust karta hai (verify round trip hata di) — URL fresh
        hoti hai (API ne abhi resolve ki hai); dead URL par play() fail
        hokar force_local retry chalta hai (stream.py / change_stream)."""
        if not ISHANI_KEY or not vid_id:
            return None
        dl_type = "video" if video else "audio"
        url = f"{ISHANI_BASE}/download?query={vid_id}&dl_type={dl_type}&api_key={ISHANI_KEY}"
        try:
            timeout = aiohttp.ClientTimeout(total=30 if video else 15, connect=5)
            session = _get_api_session()
            if True:
                async with session.get(url, timeout=timeout, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308):
                        loc = r.headers.get("Location", "")
                        if loc.startswith("/"):
                            loc = ISHANI_BASE + loc
                        return loc or None
                    if r.status == 200:
                        return url
        except Exception as e:
            log.warning(f"IshaniAPI direct failed {vid_id}: {type(e).__name__}: {e}")
        return None

    async def download(self, link: str, mystic, video: Union[bool, str] = None, **kwargs) -> str:
        vid_arg = kwargs.get("videoid")
        if vid_arg:
            # videoid is a flag (True) meaning `link` is a bare video ID,
            # or the ID string itself; either way build the URL from the ID.
            # (Was: self.base + videoid, which raised TypeError when the
            # caller passed videoid=True, breaking every autoplay/queue
            # track — the sibling functions use self.base + link.)
            link = self.base + (vid_arg if isinstance(vid_arg, str) else link)

        vid_id = self.extract_vidid(link) if "youtu" in link else link

        # 0) Sirf Ishani API (2026-12-02: saare third-party API band).
        # AUDIO: verified local cache pehle (repeat instant); phir API ka
        # direct stream URL (2026-12-13 win #2: verify round trip hata
        # di — fresh URL trust karo, dead URL par force_local retry hai).
        # VIDEO: API ka direct URL, phir local download. Uske baad sirf
        # yt-dlp local fallback hai (koi API nahi).
        # 2026-12-13 smooth fix: direct stream URL FIRST — pehle poori
        # file download karne mein 1-5s lagte the; URL seedha VC mein
        # bajta hai. Verified local cache usse bhi pehle (instant).
        # force_local=True (join-fail retry) par seedha local download.
        force_local = bool(kwargs.get("force_local"))
        if not video:
            _expected = int(kwargs.get("duration") or 0)
            if not force_local:
                hit = await asyncio.to_thread(self._cache_hit, vid_id)
                if hit:
                    return hit, False
                direct = await self._api_direct(vid_id, video=False)
                if direct:
                    # 2026-12-13 speed win #2: _url_ok round trip hata di.
                    # _api_direct ki URL fresh hoti hai (API ne abhi
                    # resolve ki hai) — verify ka 4s timeout hi 24%
                    # plays ko poori-file download par dhakel raha tha.
                    # Dead URL par play() fail hoga aur force_local
                    # retry (stream.py) local file bajayega.
                    log.info(f"IshaniAPI stream OK for {vid_id} audio")
                    return direct, True
            local = await self._api_local(vid_id, expected=_expected)
            if local:
                return local, False
        else:
            # VIDEO: cached .mp4 pehle (probe ke saath), phir direct URL,
            # phir local download. /download URL par ffprobe fail hota tha
            # (2 Dec) — _api_direct redirect ke baad /files/*.mp4 deta hai,
            # isliye extension wali URL probe ho jati hai.
            _expected = int(kwargs.get("duration") or 0)
            if not force_local:
                vpath = os.path.join("downloads", f"{vid_id}.video.mp4")
                try:
                    if (os.path.exists(vpath) and os.path.getsize(vpath) > 100_000
                            and await asyncio.to_thread(self._probe_file_ok, vpath, "video")):
                        return vpath, True
                except OSError:
                    pass
                direct = await self._api_direct(vid_id, video=True)
                if direct:
                    # 2026-12-13 speed win #2: _url_ok round trip hata di
                    # (audio branch wali wajah — fresh URL, force_local
                    # retry safety net).
                    log.info(f"IshaniAPI stream OK for {vid_id} video=True")
                    return direct, True
            local = await self._api_video_local(vid_id, expected=_expected)
            if local:
                return local, True

        # 2) yt-dlp (now AFTER the APIs): new POT arg name, JS runtime enabled, multiple formats/clients
        cookie_file = None
        if os.path.exists("cookies.txt"):
            cookie_file = "cookies.txt"
        elif os.path.exists("SHUKLAMUSIC/cookies.txt"):
            cookie_file = "SHUKLAMUSIC/cookies.txt"

        # 2026-12-13 smooth fix: yt-dlp ONE fast attempt only (20s cap).
        # yt-dlp is almost always bot-blocked on this IP, so retries only
        # hang the song; API paths above are the real source.
        audio_formats = [
            "bestaudio[ext=m4a]/bestaudio/best",
            "bestaudio/best",
        ]
        video_formats = [
            "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720]/best",
            "best[height<=720]/best",
        ]
        formats = (video_formats if video else audio_formats)[:1]
        clients = [["web"]]

        for fmt in formats:
            for clients_list in clients:
                for use_proxy in (True,):
                    ydl_opts = {
                        "quiet": True,
                        "no_warnings": True,
                        "nocheckcertificate": True,
                        "format": fmt,
                        "extractor_args": {
                            "youtubepot-bgutilhttp": {"base_url": "http://127.0.0.1:4416"},
                            "youtube": {"player_client": clients_list},
                        },
                        "js_runtimes": {"node": {}},
                        "remote_components": "ejs:github",
                    }
                    if use_proxy:
                        ydl_opts["proxy"] = "http://127.0.0.1:40000"
                    if cookie_file:
                        ydl_opts["cookiefile"] = cookie_file
                    try:
                        def _extract(opts=ydl_opts):
                            with yt_dlp.YoutubeDL(opts) as ydl:
                                info = ydl.extract_info(link, download=False)
                                if info.get("url"):
                                    return info["url"]
                                fmts = info.get("formats") or []
                                if fmts:
                                    return fmts[-1].get("url")
                                return None
                        stream_url = await asyncio.wait_for(
                            asyncio.to_thread(_extract), timeout=20)
                        if stream_url:
                            return stream_url, True
                    except Exception as e:
                        log.warning(f"yt-dlp failed fmt={fmt} clients={clients_list} proxy={use_proxy}: {e}")
                        continue

        # 3) Last resort (13 Dec 2026 /vplay silent-play fix): API ka
        # /download URL andha return mat karo — 11:50 UTC 'Kali mai badi
        # hmara gao' (CIWARC7_io0) par API 502 de raha tha, yt-dlp bhi
        # bot-blocked tha, aur ye dead URL VC me chupchaap baj gaya
        # (ffprobe 5XX khol nahi pata, pytgcalls AUTO_DETECT silent).
        # API ka 15s negative cache nikalne ke liye 6s ruk kar _api_direct
        # dobara try karo (max 2 baar); URL mile to wahi do, warna
        # imaandaari se haar mano — stream.py user ko error dikhayega,
        # assistant VC me khamosh nahi baithega.
        for _attempt in range(2):
            await asyncio.sleep(6)
            _direct = await self._api_direct(vid_id, video=bool(video))
            if _direct:
                log.info(f"IshaniAPI last-resort retry OK for {vid_id} {'video' if video else 'audio'}")
                return _direct, True
        raise Exception(f"Ishani API {'video' if video else 'audio'} nahi de paya ({vid_id}) — dobara try karo")

    async def video(self, link: str, videoid: Union[bool, str] = None, force_local: bool = False):
        if videoid: link = self.base + videoid
        try:
            url, _ = await self.download(link, None, video=True, force_local=force_local)
            return 1, url
        except Exception as e:
            raise Exception(f"Video play error: {e}")

    async def playlist(self, link, limit, user_id, videoid: Union[bool, str] = None):
        if videoid: link = self.listbase + link
        if "&" in link: link = link.split("&")[0]
        try:
            def _fetch():
                opts = {"quiet": True, "no_warnings": True, "skip_download": True,
                        "extract_flat": True, "playlistend": int(limit or 20),
                        "nocheckcertificate": True,
                        "extractor_args": {"youtubepot-bgutilhttp": {"base_url": "http://127.0.0.1:4416"}},
                        "js_runtimes": {"node": {}}, "remote_components": "ejs:github",
                        "proxy": "http://127.0.0.1:40000"}
                with yt_dlp.YoutubeDL(opts) as ydl:
                    return ydl.extract_info(link, download=False) or {}
            info = await asyncio.to_thread(_fetch)
            return [e["id"] for e in (info.get("entries") or []) if e and e.get("id")]
        except Exception:
            return []

    async def formats(self, link: str, videoid: Union[bool, str] = None): return [], link

    async def slider(self, link: str, query_type: int, videoid: Union[bool, str] = None):
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(f"{ISHANI_BASE}/search?q={link.replace(' ', '+')}&limit=10&api_key={ISHANI_KEY}") as resp:
                    data = await resp.json()
            r = data["result"][query_type]
            return r["title"], r["duration"], r.get("thumbnail") or (r.get("thumbnails") or [{}])[0].get("url", ""), r["id"]
        except:
            return "Unknown", "00:00", config.YOUTUBE_IMG_URL, self.extract_vidid(link)

    async def related(self, vidid: str, exclude: list = None):
        """Autoplay ke liye (Mahi_X_Music wala system): diye gaye vidid ki
        YouTube 'Radio/Mix' playlist (RD<vidid>) se ek similar/related
        video dhoondta hai. `exclude` me jo vidid already play ho chuke
        hain wo diye jayein, taaki wahi gaana repeat na ho.
        Returns: (related_vidid, related_title) ya None agar kuch na mile."""
        exclude_set = set(exclude or [])
        exclude_set.add(vidid)

        cookie_file = None
        if os.path.exists("cookies.txt"):
            cookie_file = "cookies.txt"
        elif os.path.exists("SHUKLAMUSIC/cookies.txt"):
            cookie_file = "SHUKLAMUSIC/cookies.txt"

        loop = asyncio.get_event_loop()

        def _fetch(url):
            # VPS par direct yt-dlp bot-blocked hai — wahi WARP proxy +
            # POT + cookies setup jo download() ke yt-dlp path me hai.
            opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": True,
                "playlistend": 20,
                "nocheckcertificate": True,
                "extractor_args": {
                    "youtubepot-bgutilhttp": {"base_url": "http://127.0.0.1:4416"},
                },
                "js_runtimes": {"node": {}},
                "remote_components": "ejs:github",
                "proxy": "http://127.0.0.1:40000",
            }
            if cookie_file:
                opts["cookiefile"] = cookie_file
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=False) or {}

        # 1) YouTube Radio/Mix (RD<vidid>) — asli related gaane
        try:
            info = await loop.run_in_executor(
                None, _fetch, f"{self.base}{vidid}&list=RD{vidid}"
            )
        except Exception:
            info = {}
        for entry in info.get("entries") or []:
            if not entry:
                continue
            vid = entry.get("id")
            if not vid or vid in exclude_set:
                continue
            return vid, entry.get("title") or "Unknown Title"

        # 2) Fallback: Mix na mile to seed ke title se search karke
        # koi aur gaana try karo, taaki autoplay khaali haath na aaye.
        try:
            det_title = await self.title(vidid, videoid=True)
        except Exception:
            det_title = ""
        if det_title:
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        f"{ISHANI_BASE}/search?q={det_title.replace(' ', '+')}&limit=10&api_key={ISHANI_KEY}",
                        timeout=aiohttp.ClientTimeout(total=10),
                    ) as resp:
                        data = await resp.json(content_type=None)
                for item in (data or {}).get("result") or []:
                    vid = item.get("id")
                    if not vid or vid in exclude_set:
                        continue
                    return vid, item.get("title") or "Unknown Title"
            except Exception:
                pass
        return None