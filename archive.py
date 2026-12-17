"""X veri arşivi (data/tweets.js) okuyucu. Yalnızca standart kütüphane kullanır;
hem cleaner.py hem de arsiv_say.py bunu kullanır."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------- X arşivi
# X'in "verilerinin arşivi" içindeki data/tweets.js (eski arşivlerde tweet.js;
# büyük arşivlerde ek olarak tweets-part1.js ...). Biçim:
#   window.YTD.tweets.part0 = [ { "tweet": { "id_str": ..., "in_reply_to_status_id_str": ..., ... } }, ... ]
_ARCHIVE_FILE_RE = re.compile(r"^tweets?(?:-part\d+)?\.js$", re.IGNORECASE)
PROGRESS_NAME = "xcleaner_ilerleme.txt"


def find_archive_files(path: str) -> list[str]:
    """Bir dosya ya da arşiv klasörü (veya içindeki data/) verilebilir."""
    if not path:
        return []
    p = Path(path).expanduser()
    if p.is_file():
        return [str(p)]
    for d in (p, p / "data"):
        if d.is_dir():
            files = sorted(f for f in d.iterdir() if f.is_file() and _ARCHIVE_FILE_RE.match(f.name))
            if files:
                return [str(f) for f in files]
    return []


def read_archive_items(text: str) -> list:
    """tweets.js içeriğindeki ham kayıt listesi (henüz yorumlanmamış)."""
    text = text.lstrip("\ufeff")
    eq = text.find("=")
    if eq < 0 or not text[:eq].strip().startswith("window.YTD."):
        raise ValueError("Bu bir X arşiv dosyası değil (window.YTD.… = [...] bekleniyordu).")
    data = json.loads(text[eq + 1:].strip().rstrip(";"))
    if not isinstance(data, list):
        raise ValueError("Arşiv dosyasında tweet listesi yok.")
    return data


def parse_archive_js(text: str) -> list[dict]:
    """tweets.js içeriğini [{'id', 'reply_to', 'reply_to_user', 'retweet', 'created_at'}] listesine çevirir."""
    out = []
    for item in read_archive_items(text):
        t = item.get("tweet", item) if isinstance(item, dict) else None
        if not isinstance(t, dict):
            continue
        tid = str(t.get("id_str") or t.get("id") or "")
        if not tid.isdigit():
            continue
        out.append({
            "id": tid,
            "reply_to": str(t.get("in_reply_to_status_id_str") or "") or None,
            "reply_to_user": str(t.get("in_reply_to_screen_name") or ""),
            "retweet": str(t.get("full_text") or "").startswith("RT @"),
            # Yanıt olarak işaretli değil ama "@ad ..." ile başlıyor: ekranda yanıt gibi görünür.
            "mention_start": str(t.get("full_text") or "").lstrip().startswith("@"),
            "created_at": str(t.get("created_at") or ""),   # ör. "Wed Oct 10 20:19:24 +0000 2018"
        })
    return out


def load_archive(path: str) -> list[dict]:
    files = find_archive_files(path)
    if not files:
        raise ValueError("Arşivde tweets.js bulunamadı. Dosyanın kendisini ya da açılmış arşiv klasörünü ver.")
    seen: dict = {}
    for f in files:
        with open(f, encoding="utf-8-sig") as fh:
            for t in parse_archive_js(fh.read()):
                seen[t["id"]] = t
    if not seen:
        raise ValueError("Arşiv dosyasında hiç tweet okunamadı.")
    return list(seen.values())


def parse_day(text: str) -> Optional[date]:
    """'2022-03-15' -> date; boş -> None. Geçersizse ValueError."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"Tarih YYYY-AA-GG biçiminde olmalı (örn. 2022-03-15): {text!r}") from None


def tweet_day(t: dict) -> Optional[date]:
    """Arşivdeki created_at ('Wed Oct 10 20:19:24 +0000 2018') -> UTC günü; okunamazsa None."""
    try:
        return datetime.strptime(t.get("created_at") or "", "%a %b %d %H:%M:%S %z %Y").date()
    except ValueError:
        return None


def in_range(t: dict, since: Optional[date] = None, until: Optional[date] = None) -> bool:
    """Tarih aralığında mı (iki uç dahil). Aralık verilmemişse hep True; verilmişse
    tarihi okunamayan tweet aralık dışı sayılır (emin olmadan silinmez)."""
    if since is None and until is None:
        return True
    d = tweet_day(t)
    if d is None:
        return False
    return (since is None or d >= since) and (until is None or d <= until)


def is_reply(t: dict, mentions_as_replies: bool = False) -> bool:
    """X'e göre yanıt mı; mentions_as_replies ise '@ad ...' ile başlayan gönderiler de yanıt sayılır."""
    return bool(t["reply_to"]) or (mentions_as_replies and bool(t.get("mention_start")))


def archive_targets(tweets: list[dict], only_replies: bool, only_posts: bool = False,
                    mentions_as_replies: bool = False, since: Optional[date] = None,
                    until: Optional[date] = None) -> tuple[list[str], dict]:
    """Silinecek tweet ID'leri (en eskiden yeniye) ve özet sayılar."""
    stats = {"toplam": len(tweets), "yanıt": 0, "repost": 0, "gönderi": 0, "@": 0, "tarih dışı": 0}
    ids = []
    for t in tweets:
        if t["retweet"]:
            stats["repost"] += 1             # repost'lar "Sil" ile değil geri alma ile kalkar: atla
            continue
        if t["reply_to"]:
            stats["yanıt"] += 1
        else:
            stats["gönderi"] += 1
            stats["@"] += bool(t.get("mention_start"))
        reply = is_reply(t, mentions_as_replies)
        if (only_replies and not reply) or (only_posts and reply):
            continue
        if not in_range(t, since, until):
            stats["tarih dışı"] += 1
            continue
        ids.append(t["id"])
    ids.sort(key=int)                         # tweet ID'leri zamanla artar: en eski önce
    return ids, stats


def default_progress_path(archive: str) -> str:
    p = Path(archive).expanduser()
    return str((p.parent if p.is_file() else p) / PROGRESS_NAME)


def load_progress(path: str, retry_missing: bool = False) -> set:
    """Daha önce işlenmiş (silinmiş ya da sayfası olmayan) tweet ID'leri.
    retry_missing: "yok" (sayfası bulunamadı) kayıtları sayılmaz, yeniden denenir."""
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [ln.split() for ln in fh if ln.strip()]
        return {r[0] for r in rows if r[0].isdigit()
                and not (retry_missing and len(r) > 1 and r[1] == "yok")}
    except FileNotFoundError:
        return set()


def _record(path: str, ids, status: str) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        for i in ids:
            fh.write(f"{i} {status}\n")


def archive_summary(path: str, progress_file: str = "", mentions_as_replies: bool = True,
                    since: Optional[date] = None, until: Optional[date] = None) -> dict:
    """Arayüz için yalnızca sayılar: türlere göre toplam ve kalan (metin/ID/kullanıcı adı yok)."""
    tweets = [t for t in load_archive(path) if in_range(t, since, until)]
    prog = progress_file or default_progress_path(path)
    try:
        with open(prog, encoding="utf-8") as fh:
            state: dict = {}
            for ln in fh:
                parts = ln.split()
                if len(parts) > 1 and parts[0].isdigit() and state.get(parts[0]) != "silindi":
                    state[parts[0]] = parts[1]
    except FileNotFoundError:
        state = {}
    out = {"toplam": len(tweets), "repost": 0,
           "@": sum(1 for t in tweets if not t["reply_to"] and not t["retweet"] and t.get("mention_start"))}
    for key in ("yanıt", "gönderi"):
        out[key] = {"toplam": 0, "silindi": 0, "yok": 0, "kalan": 0}
    for t in tweets:
        if t["retweet"]:
            out["repost"] += 1
            continue
        b = out["yanıt" if is_reply(t, mentions_as_replies) else "gönderi"]
        b["toplam"] += 1
        st = state.get(t["id"])
        if st in ("silindi", "yok"):
            b[st] += 1
        else:
            b["kalan"] += 1
    return out
