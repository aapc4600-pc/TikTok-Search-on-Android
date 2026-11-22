# -*- coding: utf-8 -*-
"""نواة بحث تيك توك لتطبيق الأندرويد (تشتغل داخل التطبيق عبر Chaquopy).
يستدعيها كود Java عبر: start(...) ثم poll() كل لحظة ثم stop().
هذا الملف مولَّد من منطق نسخة سطح المكتب نفسها."""
from __future__ import annotations

import bisect
import csv
import importlib
import importlib.util
import os
import queue
import re
import subprocess
import sys
import threading
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Iterator, Optional


APP_TITLE = "باحث فيديوهات تيك توك"

MODE_PHRASE = "phrase"
MODE_ANY = "any"
MODE_ALL = "all"

# =============================================================================
#  1) المنطق (بدون أي اعتماد على الواجهة)
# =============================================================================

_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
_AR_STRIP = re.compile(
    r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06dc\u06df-\u06e8\u06ea-\u06ed\u0640]"
)
_AR_MAP = {
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ی": "ي", "ئ": "ي",
    "ة": "ه", "ؤ": "و", "ک": "ك",
}
_AR_MAP.update({d: str(i) for i, d in enumerate("٠١٢٣٤٥٦٧٨٩")})
_AR_MAP.update({d: str(i) for i, d in enumerate("۰۱۲۳۴۵۶۷۸۹")})
_AR_TABLE = str.maketrans(_AR_MAP)


def normalize(text: str, loose: bool = True) -> str:
    """توحيد النص للمقارنة: حروف صغيرة، وبدون رموز اتجاه خفية، وبشكل اختياري
    بدون تشكيل وبتوحيد الهمزات (أ إ آ ← ا) والياء/الألف المقصورة والتاء المربوطة."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _INVISIBLE.sub("", text).casefold()
    if loose:
        text = _AR_STRIP.sub("", text).translate(_AR_TABLE)
    return " ".join(text.split())


def build_matcher(query: str, mode: str = MODE_PHRASE, loose: bool = True) -> Callable[[str], bool]:
    q = normalize(query, loose)
    if not q:
        raise ValueError("empty query")
    if mode == MODE_PHRASE:
        return lambda text: q in normalize(text, loose)
    words = q.split()
    if mode == MODE_ANY:
        def match_any(text: str) -> bool:
            t = normalize(text, loose)
            return any(w in t for w in words)
        return match_any
    if mode == MODE_ALL:
        def match_all(text: str) -> bool:
            t = normalize(text, loose)
            return all(w in t for w in words)
        return match_all
    raise ValueError(f"unknown mode: {mode}")


_USER_RE = re.compile(r"^[\w.\-]{1,64}$")
_USER_IN_URL = re.compile(r"tiktok\.com/@([\w.\-]+)", re.I)


def parse_username(raw: str) -> Optional[str]:
    """يقبل: user  |  @user  |  https://www.tiktok.com/@user?lang=ar  |  .../@user/video/123"""
    raw = _INVISIBLE.sub("", raw or "").strip()  # الملصوق من تطبيقات عربية غالباً يجي معه رموز اتجاه خفية
    if not raw:
        return None
    m = _USER_IN_URL.search(raw)
    if m:
        return m.group(1)
    raw = raw.lstrip("@").strip()
    return raw if _USER_RE.match(raw) else None


def ts_from_video_id(video_id: str) -> Optional[int]:
    """رقم فيديو تيك توك يحمل وقت الرفع في أعلى 32 بت."""
    try:
        ts = int(video_id) >> 32
    except (TypeError, ValueError):
        return None
    # بين 2016 (إطلاق تيك توك) وبكرة
    if 1_450_000_000 <= ts <= datetime.now().timestamp() + 86_400:
        return ts
    return None


@dataclass(frozen=True)
class Video:
    id: str
    url: str
    ts: Optional[int]
    text: str

    @property
    def date_str(self) -> str:
        if not self.ts:
            return "—"
        return datetime.fromtimestamp(self.ts).strftime("%Y-%m-%d  %H:%M")

    @property
    def sort_key(self):
        """الأصغر = الأحدث (عشان الترتيب من الأحدث إلى الأقدم)."""
        vid = int(self.id) if self.id.isdigit() else 0
        return (-(self.ts or 0), -vid)


@dataclass
class SearchParams:
    username: str
    query: str
    mode: str = MODE_PHRASE
    loose: bool = True
    max_items: int = 0
    cookies_browser: Optional[str] = None
    cookies_file: Optional[str] = None


class TikTokError(Exception):
    """خطأ مفهوم نعرضه للمستخدم كما هو."""


HINT_UPDATE = "• تيك توك يغيّر طريقته كثير؛ لو استمر الخطأ حدّث التطبيق بنسخة أحدث."
HINT_COOKIES = "• ممكن تيك توك حظر الطلبات مؤقتاً؛ انتظر شوي أو غيّر الشبكة (واي فاي / بيانات الجوال) وجرّب مرة ثانية."
HINT_PRIVATE = "• الحساب يبدو خاص؛ التطبيق يبحث في الحسابات العامة فقط."
HINT_NOTFOUND = "• تأكد من كتابة اسم الحساب صح (بدون مسافات)."
HINT_NET = "• تأكد من اتصال الإنترنت (وإذا عندك VPN جرّب تقفله أو تفتحه)."

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def explain_error(exc: BaseException) -> str:
    raw = _ANSI.sub("", str(exc)).strip()
    raw = re.sub(r"^ERROR:\s*", "", raw)
    low = raw.lower()
    hints = []
    if any(k in low for k in ("secondary user id", "secuid", "sec_uid", "unable to extract", "unsupported url")):
        hints.append(HINT_UPDATE)
    if any(k in low for k in ("403", "429", "captcha", "blocked", "forbidden", "too many requests", "rate limit", "log in", "login", "sign in")):
        hints.append(HINT_COOKIES)
    if "private" in low:
        hints.append(HINT_PRIVATE)
    if any(k in low for k in ("404", "not found", "couldn't find", "could not find", "does not exist", "doesn't exist")):
        hints.append(HINT_NOTFOUND)
    if any(k in low for k in ("getaddrinfo", "timed out", "connection", "unreachable", "name resolution")):
        hints.append(HINT_NET)
    if not hints:
        hints += [HINT_UPDATE, HINT_COOKIES]
    if len(raw) > 600:
        raw = raw[:600] + "…"
    return raw + "\n\n" + "\n".join(hints)


_VIDEO_URL = re.compile(r"^https?://(?:www\.|m\.)?tiktok\.com/@[^/]+/video/(\d+)", re.I)
_PLACEHOLDER_TITLE = re.compile(r"^TikTok video #\d+$", re.I)


def _looks_truncated(title: str) -> bool:
    return len(title) >= 70 or title.endswith(("…", "..."))


def _entry_to_video(ydl, entry: dict, username: str, stop: Optional[threading.Event]) -> Optional[Video]:
    """يحوّل عنصر من قائمة yt-dlp إلى Video. لو الوصف ناقص في القائمة نجيبه من صفحة الفيديو."""
    url = entry.get("webpage_url") or entry.get("url") or ""
    m = _VIDEO_URL.match(url)
    vid = str(entry.get("id") or (m.group(1) if m else ""))
    if not vid:
        return None
    if not m:
        url = f"https://www.tiktok.com/@{username}/video/{vid}"

    desc = entry.get("description")
    title = entry.get("title")
    if title is not None and _PLACEHOLDER_TITLE.match(str(title)):
        title = None

    ts = entry.get("timestamp")
    if ts is None and entry.get("upload_date"):
        try:
            ts = int(datetime.strptime(str(entry["upload_date"]), "%Y%m%d").timestamp())
        except ValueError:
            ts = None

    # الوصف الكامل: من description، وإلا من title لو مو مقصوص، وإلا نجيبه من الفيديو نفسه
    if desc is None and (title is None or _looks_truncated(str(title))):
        if not (stop and stop.wait(0.3)):  # مهلة بسيطة عشان ما يحظرنا تيك توك
            try:
                full = ydl.extract_info(url, download=False, process=False) or {}
                desc = full.get("description") or full.get("title") or title or ""
                ts = ts or full.get("timestamp")
            except Exception:
                desc = title or ""
    text = desc if desc is not None else (title or "")

    try:
        ts = int(ts) if ts is not None else None
    except (TypeError, ValueError):
        ts = None
    ts = ts or ts_from_video_id(vid)
    return Video(id=vid, url=url, ts=ts, text=str(text))


def iter_account_videos(
    username: str,
    *,
    max_items: int = 0,
    cookies_browser: Optional[str] = None,
    cookies_file: Optional[str] = None,
    stop: Optional[threading.Event] = None,
    yt_dlp_module=None,
) -> Iterator[Video]:
    """يمرّ على فيديوهات الحساب واحد واحد (الأحدث غالباً أول، مع المثبّتة أول القائمة)."""
    yt_dlp = yt_dlp_module
    if yt_dlp is None:
        try:
            yt_dlp = importlib.import_module("yt_dlp")
        except ImportError as e:
            raise TikTokError("مكتبة yt-dlp ما تحمّلت داخل التطبيق. أعد تثبيت التطبيق.") from e

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 30,
        "extractor_retries": 3,
        "cachedir": False,
    }
    if cookies_file:
        opts["cookiefile"] = cookies_file
    elif cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)

    profile = f"https://www.tiktok.com/@{username}"
    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(profile, download=False, process=False)
        except Exception as e:
            raise TikTokError(explain_error(e)) from e
        entries = (info or {}).get("entries")
        if entries is None:
            raise TikTokError("ما قدرت أجيب قائمة فيديوهات هذا الحساب.\n\n" + HINT_UPDATE + "\n" + HINT_COOKIES)

        count = 0
        try:
            for entry in entries:
                if stop is not None and stop.is_set():
                    return
                if not entry:
                    continue
                video = _entry_to_video(ydl, entry, username, stop)
                if video is None:
                    continue
                yield video
                count += 1
                if max_items and count >= max_items:
                    return
        except TikTokError:
            raise
        except Exception as e:
            raise TikTokError(explain_error(e)) from e


def run_search(params: SearchParams, q: "queue.Queue", stop: threading.Event, fetch=None) -> None:
    """تشتغل في خيط منفصل وترسل رسائل للواجهة عبر الطابور:
    ("progress", فُحص, تطابق, Video|None) | ("done", فُحص, تطابق, أُوقف) | ("error", نص, فُحص, تطابق)"""
    fetch = fetch or iter_account_videos
    scanned = matched = 0
    try:
        matcher = build_matcher(params.query, params.mode, params.loose)
        for video in fetch(
            params.username,
            max_items=params.max_items,
            cookies_browser=params.cookies_browser,
            cookies_file=params.cookies_file,
            stop=stop,
        ):
            scanned += 1
            hit = matcher(video.text)
            if hit:
                matched += 1
            q.put(("progress", scanned, matched, video if hit else None))
            if stop.is_set():
                break
    except TikTokError as e:
        q.put(("error", str(e), scanned, matched))
        return
    except Exception as e:  # أي خطأ غير متوقع
        q.put(("error", explain_error(e), scanned, matched))
        return
    q.put(("done", scanned, matched, stop.is_set()))


def one_line(text: str, limit: int = 220) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def export_results(videos: "list[Video]", path: str) -> None:
    """يحفظ النتائج (بنفس ترتيبها) كـ CSV أو TXT حسب امتداد الملف."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig عشان يفتح العربي صح في إكسل
            w = csv.writer(f)
            w.writerow(["#", "التاريخ", "الرابط", "الوصف"])
            for i, v in enumerate(videos, 1):
                w.writerow([i, v.date_str.replace("  ", " "), v.url, " ".join(v.text.split())])
    else:
        with open(path, "w", encoding="utf-8-sig") as f:
            for i, v in enumerate(videos, 1):
                f.write(f"{i}) {v.date_str}\n{v.url}\n{v.text.strip()}\n\n")




# =============================================================================
#  واجهة التطبيق: Java يستدعي start / poll / stop (النتائج تتجمع داخل بايثون)
# =============================================================================
import json


class _Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.new = []
        self.scanned = 0
        self.matched = 0
        self.running = False
        self.done = False
        self.stopped = False
        self.error = None


_job = _Job()


def _fail(msg: str) -> str:
    return json.dumps({"ok": False, "error": msg}, ensure_ascii=False)


def _video_dict(v: Video) -> dict:
    # التاريخ يُرسل كرقم (ثواني) والتنسيق يتم في الواجهة بتوقيت الجوال
    return {"id": v.id, "url": v.url, "ts": v.ts, "text": v.text}


def _work(job: _Job, params: SearchParams) -> None:
    try:
        matcher = build_matcher(params.query, params.mode, params.loose)
        for video in iter_account_videos(params.username, max_items=params.max_items, stop=job.stop):
            hit = matcher(video.text)
            with job.lock:
                job.scanned += 1
                if hit:
                    job.matched += 1
                    job.new.append(_video_dict(video))
            if job.stop.is_set():
                break
    except TikTokError as e:
        job.error = str(e)
    except Exception as e:  # أي خطأ غير متوقع
        job.error = explain_error(e)
    finally:
        with job.lock:
            job.stopped = job.stop.is_set()
            job.running = False
            job.done = True


def start(username, query, mode, loose, max_items) -> str:
    global _job
    if _job.running:
        return _fail("فيه بحث شغّال الحين.")
    user = parse_username(str(username))
    if not user:
        return _fail("اكتب اسم الحساب (مثل @username) أو الصق رابط الحساب.")
    if not normalize(str(query)):
        return _fail("اكتب الكلمة اللي تبغى تبحث عنها.")
    mode = str(mode)
    if mode not in (MODE_PHRASE, MODE_ANY, MODE_ALL):
        mode = MODE_PHRASE
    try:
        max_items = max(0, int(max_items))
    except (TypeError, ValueError):
        max_items = 0
    params = SearchParams(username=user, query=str(query).strip(), mode=mode, loose=bool(loose), max_items=max_items)
    job = _Job()
    job.running = True
    _job = job
    threading.Thread(target=_work, args=(job, params), daemon=True).start()
    return json.dumps({"ok": True, "username": user}, ensure_ascii=False)


def poll() -> str:
    job = _job
    with job.lock:
        payload = {
            "running": job.running,
            "done": job.done,
            "stopped": job.stopped,
            "error": job.error,
            "scanned": job.scanned,
            "matched": job.matched,
            "new": job.new,
        }
        job.new = []
    return json.dumps(payload, ensure_ascii=False)


def stop() -> None:
    _job.stop.set()
