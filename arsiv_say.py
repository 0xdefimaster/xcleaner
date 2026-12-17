"""X arşivindeki tweet'leri sayar; hiçbir şey silmez, internete bağlanmaz.

Kullanım:  python arsiv_say.py "C:\\Users\\sen\\twitter-arsiv"
           (açılmış arşiv klasörü ya da data/tweets.js dosyası)

Yalnızca SAYILARI yazdırır: tweet metni, kullanıcı adı ya da ID gösterilmez.
Çıktıyı gönül rahatlığıyla paylaşabilirsin. Yalnızca Python'un standart
kütüphanesini kullanır (Selenium vb. gerekmez).
"""
from __future__ import annotations

import os
import sys
from collections import Counter

from archive import archive_targets, find_archive_files, parse_archive_js, read_archive_items


def _year(created_at: str) -> str:
    last = created_at.split()[-1] if created_at.split() else ""
    return last if len(last) == 4 and last.isdigit() else "bilinmiyor"


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return 2
    files = find_archive_files(argv[1])
    if not files:
        print("tweets.js bulunamadı. Açılmış arşiv klasörünü ya da data/tweets.js dosyasını ver.")
        return 1

    raw_total = 0
    tweets: dict = {}
    for f in files:
        try:
            with open(f, encoding="utf-8-sig") as fh:
                text = fh.read()
            raw_total += len(read_archive_items(text))
            for t in parse_archive_js(text):
                tweets[t["id"]] = t
        except (OSError, ValueError) as exc:
            print(f"{os.path.basename(f)} okunamadı: {exc}")
            return 1

    items = list(tweets.values())
    targets, stats = archive_targets(items, only_replies=True)
    own_ids = set(tweets)
    replies = [t for t in items if t["reply_to"] and not t["retweet"]]
    to_self = sum(1 for t in replies if t["reply_to"] in own_ids)
    years_all = Counter(_year(t["created_at"]) for t in items)
    years_rep = Counter(_year(t["created_at"]) for t in replies)

    print("XCleaner arşiv sayımı (yalnızca sayılar)")
    print("=" * 44)
    print(f"Okunan dosya        : {len(files)} ({', '.join(os.path.basename(f) for f in files)})")
    print(f"Dosyadaki kayıt     : {raw_total}")
    print(f"Okunabilen tweet    : {len(items)}")
    if raw_total != len(items):
        print(f"  ! Okunamayan / tekrar eden kayıt: {raw_total - len(items)}")
    print()
    print(f"Yanıt               : {stats['yanıt']}")
    print(f"  kendi tweet'ine (thread devamı, arşivde duran): {to_self}")
    print(f"  diğer (başkalarına ya da silinmiş tweet'lere): {stats['yanıt'] - to_self}")
    mention = sum(1 for t in items if not t["reply_to"] and not t["retweet"] and t.get("mention_start"))
    print(f"Normal gönderi      : {stats['gönderi']}")
    print(f"  bunlardan @ ile başlayan (X'e göre yanıt değil, ekranda yanıt gibi): {mention}")
    print(f"Repost              : {stats['repost']}")
    print()
    print(f"--only-replies --archive ile hedef: {len(targets)} yanıt")
    print()
    print("Yıl    tweet   yanıt")
    for y in sorted(years_all):
        print(f"{y:<6} {years_all[y]:>5}   {years_rep.get(y, 0):>5}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
