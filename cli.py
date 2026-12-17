"""Komut satırı arayüzü:  python cli.py kullanici_adi --dry-run"""
import argparse
import getpass
import os
import sys
import threading

from cleaner import AUTH_TOKEN_RE, Config, parse_rate, run


def _clipboard() -> str:
    """Panodaki metin (Windows/macOS/Linux, Python'un kendi tkinter'ı ile). Okunamazsa ''."""
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        try:
            return root.clipboard_get()
        finally:
            root.destroy()
    except Exception:
        return ""


def token_problem(token: str) -> str:
    """auth_token neden geçersiz? Değerin kendisini ASLA göstermez. Sorun yoksa ''."""
    t = token.strip().strip('"')
    if not t:
        return "auth_token boş geldi. Sağ tıkla yapıştır ya da kopyalayıp boş Enter'a bas."
    if "\x16" in t:
        return "Ctrl+V bu gizli alanda çalışmıyor. Sağ tıkla yapıştır ya da kopyalayıp boş Enter'a bas."
    if AUTH_TOKEN_RE.match(t):
        return ""
    bad = sum(1 for c in t if not c.isascii() or not c.isalnum())
    return (f"auth_token geçersiz görünüyor (okunan uzunluk: {len(t)}, harf/rakam olmayan karakter: {bad}). "
            "Beklenen: yaklaşık 40 harf ve rakam. Yalnızca Value sütunundaki değeri kopyala.")


def main() -> int:
    p = argparse.ArgumentParser(description="X (Twitter) üzerindeki kendi gönderi ve yanıtlarını sil.")
    p.add_argument("username", help="X kullanıcı adın ya da profil linkin (@ad, ad veya https://x.com/ad)")
    p.add_argument("--browser", default=os.environ.get("XCLEANER_BROWSER", ""),
                   help="Tarayıcı: brave | chrome | edge | chromium ya da .exe yolu (boşsa otomatik aranır; XCLEANER_BROWSER de olur)")
    p.add_argument("--profile", default="browser_profile",
                   help="Tarayıcı profil klasörü (varsayılan: ./browser_profile)")
    p.add_argument("--attach", default="",
                   help="Uzaktan hata ayıklama portu açık bir tarayıcıya bağlan, örn. 127.0.0.1:9222")
    p.add_argument("--dry-run", action="store_true", help="Silmeden yalnızca say")
    p.add_argument("--cookie-login", action="store_true",
                   help="Giriş ekranı çalışmıyorsa: normal tarayıcındaki X 'auth_token' çerezini kullanır. "
                        "XCLEANER_AUTH_TOKEN ortam değişkeninden okur (PowerShell: "
                        "$env:XCLEANER_AUTH_TOKEN = (Get-Clipboard).Trim()); yoksa sorar. Hiçbir yere kaydedilmez.")
    p.add_argument("--only-replies", action="store_true",
                   help="Yalnızca yanıtlarını sil; normal gönderilere dokunma")
    p.add_argument("--only-posts", action="store_true",
                   help="Yalnızca normal gönderilerini sil; yanıtlara dokunma")
    p.add_argument("--mentions-are-posts", action="store_true",
                   help="'@ad ...' ile başlayan ama X'in yanıt saymadığı tweet'leri normal gönderi say "
                        "(varsayılan: yanıt sayılır, çünkü ekranda yanıt gibi görünürler)")
    p.add_argument("--retry-missing", action="store_true",
                   help="Arşiv modu: daha önce 'bulunamadı' diye geçilen tweet'leri yeniden dene")
    p.add_argument("--archive", default="",
                   help="X arşivindeki tweets.js ya da açılmış arşiv klasörü: listeyi arşivden alıp "
                        "her tweet'in sayfasına tek tek gider (profilde görünmeyen eski tweet'ler için)")
    p.add_argument("--since", default="",
                   help="Başlangıç tarihi YYYY-AA-GG (dahil). --archive yoksa X aramasıyla ay ay bu aralıktaki "
                        "tweet'leri bulur (arama modu); --archive ile arşivi bu aralığa süzer")
    p.add_argument("--until", default="",
                   help="Bitiş tarihi YYYY-AA-GG (dahil; boşsa bugün)")
    p.add_argument("--progress", default="",
                   help="Arşiv modunda ilerleme dosyası (varsayılan: arşivin yanında xcleaner_ilerleme.txt)")
    p.add_argument("--max", type=int, default=0, dest="max_delete", help="En fazla bu kadar sil (0 = sınırsız)")
    p.add_argument("--delay-min", type=float, default=2.5, help="Silmeler arası en az bekleme (sn)")
    p.add_argument("--delay-max", type=float, default=4.5, help="Silmeler arası en çok bekleme (sn)")
    p.add_argument("--rate", default="50/20",
                   help="Hız sınırı 'silme/dakika': X'in sınırına takılmamak için herhangi bir 20 dakikada "
                        "en fazla 50 silme (varsayılan 50/20; kapatmak için 0)")
    p.add_argument("--yes", action="store_true", help="Onay sorusunu atla")
    args = p.parse_args()

    token = ""
    if args.cookie_login:
        token = os.environ.get("XCLEANER_AUTH_TOKEN", "")
        if token.strip():
            print("auth_token, XCLEANER_AUTH_TOKEN ortam değişkeninden okundu.")
    if args.cookie_login and not token.strip():
        print("Normal tarayıcında x.com açıkken: F12 > Application (Uygulama) > Cookies (Çerezler) > "
              "https://x.com > auth_token satırının Value değerini kopyala.")
        print("Bu değer hesabının anahtarıdır: kimseyle, hiçbir sohbette paylaşma.")
        token = getpass.getpass("auth_token'ı SAĞ TIKLA yapıştırıp Enter'a bas (ekranda görünmez). "
                                "Ya da kopyaladıktan sonra hiçbir şey yazmadan Enter'a bas, panodan okunur: ")
        if not token.strip():
            token = _clipboard()
            print("Panodan okundu." if token.strip() else "Pano boş ya da okunamadı.")

    if args.cookie_login:
        problem = token_problem(token)
        if problem:
            print(f"Hata: {problem}", file=sys.stderr)
            return 2

    try:
        window_max, window_min = parse_rate(args.rate)
    except ValueError as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2

    cfg = Config(
        username=args.username, browser_path=args.browser, profile_dir=args.profile,
        attach=args.attach, dry_run=args.dry_run, only_replies=args.only_replies,
        only_posts=args.only_posts, retry_missing=args.retry_missing,
        mentions_as_replies=not args.mentions_are_posts, since=args.since, until=args.until, archive=args.archive, progress_file=args.progress, auth_token=token, max_delete=args.max_delete,
        min_delay=args.delay_min, max_delay=args.delay_max,
        window_max=window_max, window_min=window_min,
    )
    try:
        cfg.validate()
    except ValueError as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 2

    if not cfg.dry_run and not args.yes:
        what = {"replies": "yanıtlar", "posts": "normal gönderiler (yanıtlar hariç)"}.get(
            cfg.kind, "gönderi ve yanıtlar")
        span = f" ({cfg.since or 'en baştan'} – {cfg.until or 'bugüne'} arası)" if (cfg.since or cfg.until) else ""
        print(f"@{cfg.username} hesabındaki {what}{span} KALICI olarak silinecek. Bu geri alınamaz.")
        if input("Devam etmek için 'evet' yaz: ").strip().lower() not in {"evet", "yes", "e", "y"}:
            print("İptal edildi.")
            return 1

    stop = threading.Event()
    try:
        run(cfg, lambda msg, status="info": print(f"[{status}] {msg}", flush=True), stop=stop)
    except KeyboardInterrupt:
        stop.set()
        print("\nDurduruldu.")
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
