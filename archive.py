"""X veri arşivi (data/tweets.js) okuyucu. Yalnızca standart kütüphane kullanır;
hem cleaner.py hem de arsiv_say.py bunu kullanır."""
from __future__ import annotations

import json
import re
from pathlib import Path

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


def archive_targets(tweets: list[dict], only_replies: bool) -> tuple[list[str], dict]:
    """Silinecek tweet ID'leri (en eskiden yeniye) ve özet sayılar."""
    stats = {"toplam": len(tweets), "yanıt": 0, "repost": 0, "gönderi": 0}
    ids = []
    for t in tweets:
        if t["retweet"]:
            stats["repost"] += 1             # repost'lar "Sil" ile değil geri alma ile kalkar: atla
            continue
        if t["reply_to"]:
            stats["yanıt"] += 1
        else:
            stats["gönderi"] += 1
        if t["reply_to"] or not only_replies:
            ids.append(t["id"])
    ids.sort(key=int)                         # tweet ID'leri zamanla artar: en eski önce
    return ids, stats


def default_progress_path(archive: str) -> str:
    p = Path(archive).expanduser()
    return str((p.parent if p.is_file() else p) / PROGRESS_NAME)


def load_progress(path: str) -> set:
    """Daha önce işlenmiş (silinmiş ya da sayfası olmayan) tweet ID'leri."""
    try:
        with open(path, encoding="utf-8") as fh:
            return {ln.split()[0] for ln in fh if ln.strip() and ln.split()[0].isdigit()}
    except FileNotFoundError:
        return set()


def _record(path: str, ids, status: str) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        for i in ids:
            fh.write(f"{i} {status}\n")
