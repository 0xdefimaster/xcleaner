"""XCleaner çekirdeği.

Giriş yapılmış gerçek bir Chromium tabanlı tarayıcıyı (Chrome, Brave, Edge...)
sürer ve X profilindeki *kendi* gönderi/yanıtlarını, elle yapacağın gibi tek
tek siler. Hem CLI (cli.py) hem web arayüzü (server.py) bu modülü kullanır.
"""
from __future__ import annotations

import json
import os
import random
import re
import plistlib
import shutil
import socket
import subprocess
import sys
import threading
from collections import deque
from datetime import date, timedelta
from urllib.parse import quote, urlparse
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from selenium import webdriver

from archive import (  # noqa: F401  (testler ve geriye uyumluluk için cleaner.* olarak da erişilir)
    PROGRESS_NAME,
    _record,
    archive_targets,
    in_range,
    is_reply,
    parse_day,
    default_progress_path,
    find_archive_files,
    load_archive,
    load_progress,
    parse_archive_js,
    read_archive_items,
)
from selenium.common.exceptions import (
    InvalidSessionIdException,
    NoSuchElementException,
    NoSuchWindowException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

LogFn = Callable[[str, str], None]  # (mesaj, "info" | "success" | "error")
CountFn = Callable[[int], None]

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
AUTH_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{20,200}$")
ATTACH_RE = re.compile(r"^[A-Za-z0-9.\-]+:\d{2,5}$")

# Menüdeki "sil" seçeneğini dil bağımsız yakalamak için. X yalnızca kendi
# gönderilerinde bu seçeneği gösterir; asıl güvence budur.
DELETE_WORDS = {
    "delete", "sil", "löschen", "supprimer", "eliminar", "elimina",
    "excluir", "удалить", "削除", "삭제", "حذف",
}

_AUTHOR_JS = r"""
const a = arguments[0];
const n = a.querySelector('[data-testid="User-Name"] a[href]');
if (n) return n.getAttribute('href');
// X data-testid'leri kaldırdıysa: gönderinin kendi bağlantısı (zaman damgası) /<yazar>/status/<id>
for (const l of a.querySelectorAll('a[href*="/status/"]')) {
  if (l.querySelector('time') && l.closest('article') === a) {   // alıntının değil, kendi bağlantısı
    const m = (l.getAttribute('href') || '').match(/^(?:https?:\/\/[^\/]+)?\/([^\/?#]+)\/status\//);
    return m ? '/' + m[1] : null;
  }
}
// son çare: gönderideki ilk profil bağlantısı (avatar / ad) -> /<kullanıcı>
for (const l of a.querySelectorAll('a[href^="/"]')) {
  const h = l.getAttribute('href') || '';
  if (/^\/[A-Za-z0-9_]{1,15}$/.test(h) && l.closest('article') === a) return h;
}
return null;
"""

# Gönderilerin durduğu ana sütun: önce eski data-testid, yoksa <main>, o da yoksa sayfa.
# İç içe (alıntı) gönderiler sayılmaz.
_ROOT_JS = """
const __root = document.querySelector('[data-testid="primaryColumn"]') || document.querySelector('main') || document.body;
const __top = (sel) => [...__root.querySelectorAll(sel)].filter(a => !a.parentElement || !a.parentElement.closest('article'));
"""
_ARTICLES_JS = _ROOT_JS + "return __top('article:not([data-xc-skip])');"
_COUNT_ARTICLES_JS = _ROOT_JS + "return __top('article').length;"

# Üç nokta düğmesi adayları: eski data-testid, yoksa gönderinin kendi menü açan düğmeleri
# (sırayla denenir; içinde "Sil" olan menü aranır).
_CARET_JS = """
const a = arguments[0];
const t = a.querySelector('[data-testid="caret"]');
if (t) return [t];
// "⋯" düğmesi: gönderinin SAĞ ÜST köşesindeki düğme (alıntı içindekiler hariç).
const ar = a.getBoundingClientRect();
const rect = (b) => b.getBoundingClientRect();
const own = [...a.querySelectorAll('button, [role="button"]')]
  .filter(b => b.closest('article') === a && rect(b).width > 0 && rect(b).height > 0);
const header = own.filter(b => rect(b).top - ar.top < 90).sort((x, y) => rect(y).right - rect(x).right);
const isMenu = (b) => b.getAttribute('aria-haspopup') === 'menu';
const out = [];
const add = (b) => { if (b && !out.includes(b)) out.push(b); };
add(header.find(isMenu));             // 1) sağ üstteki menü düğmesi (⋯)
add(header[0]);                       // 2) sağ üstteki düğme (menü işareti olmasa bile)
own.filter(isMenu).forEach(add);      // 3) son çare: gönderideki diğer menü düğmeleri
return out;
"""

_MENU_ITEMS_JS = """
let it = [...document.querySelectorAll('[role="menuitem"]')];
if (!it.length) { const m = document.querySelector('[role="menu"]'); if (m) it = [...m.querySelectorAll('[tabindex]')]; }
return it;
"""

# Silme onayı: eski data-testid, yoksa açık penceredeki düğmeler (metni Python'da kontrol edilir).
_CONFIRM_JS = """
const t = document.querySelector('[data-testid="confirmationSheetConfirm"]');
if (t) return [t];
const out = [];
for (const d of document.querySelectorAll('[role="alertdialog"], [role="dialog"]'))
  out.push(...d.querySelectorAll('button, [role="button"]'));
return out;
"""

# Gönderinin kendi bağlantısı: zaman damgası (<time>) bir /status/<id> linkinin içindedir.
# İlk eşleşme gönderinin kendisidir (alıntılanan gönderi gövdede, sonra gelir).
_STATUS_HREF_JS = """
const a = arguments[0];
for (const l of a.querySelectorAll('a[href*="/status/"]')) {
  if (l.querySelector('time') && l.closest('article') === a) return l.getAttribute('href');
}
return null;
"""

# --only-replies: X'in akışı doldurmak için indirdiği GraphQL yanıtlarını, sayfa
# betiklerinden ÖNCE çalışan bu kanca kopyalar. Python tarafı (classify_tweets)
# bu metinlerden hangi gönderinin yanıt olduğunu çıkarır. Yalnızca okur, isteklere
# dokunmaz.
_CAPTURE_JS = r"""
(() => {
  if (window.__xcHooked) return;
  window.__xcHooked = true;
  window.__xcBuf = [];
  const keep = (url, text) => {
    try {
      if (typeof url === 'string' && url.includes('/graphql/') && typeof text === 'string'
          && window.__xcBuf.length < 200) window.__xcBuf.push(text);
    } catch (e) {}
  };
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__xcUrl = String(url);
    return open.apply(this, arguments);
  };
  const send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function () {
    this.addEventListener('load', () => {
      try {
        if (this.responseType === '' || this.responseType === 'text') keep(this.__xcUrl, this.responseText);
      } catch (e) {}
    });
    return send.apply(this, arguments);
  };
  const f = window.fetch;
  if (f) {
    window.fetch = function () {
      const p = f.apply(this, arguments);
      p.then((r) => { if (r && r.url && r.url.includes('/graphql/')) r.clone().text().then((t) => keep(r.url, t)).catch(() => {}); })
       .catch(() => {});
      return p;
    };
  }
})();
"""

# Arşiv modu: tweet sayfasında, kendi bağlantısı (zaman damgası linki) bu ID olan
# gönderiyi bulur. Sayfadaki diğer gönderilere (üstteki ana gönderi, alttaki
# yanıtlar) asla dokunulmaz.
_FIND_STATUS_JS = _ROOT_JS + r"""
const id = arguments[0];
const re = new RegExp('/status/' + id + '(?:[/?#]|$)');
const links = [...document.querySelectorAll('a[href*="/status/' + id + '"]')]
  .filter(l => __root.contains(l) && re.test(l.getAttribute('href') || ''));
const outer = (arts) => arts.find(a => !a.parentElement || !a.parentElement.closest('article')) || arts[0] || null;
// 1) zaman damgası bu ID'ye bağlanan gönderi (alıntı içindeki değil, en dıştaki)
const timed = links.filter(l => l.querySelector('time')).map(l => l.closest('article')).filter(Boolean);
if (timed.length) return outer(timed);
// 2) X zaman damgasını bağlantı yapmıyorsa: bu ID'ye bağlantı içeren TEK gönderi varsa o
const arts = [...new Set(links.map(l => l.closest('article')).filter(Boolean))];
if (arts.length === 1) return arts[0];
if (arts.length > 1) return null;
// 3) Tweet sayfasındayız (/<kullanıcı>/status/<id>) ve ana tweet kendi ID'sine hiç bağlanmıyor:
//    üstteki/alttaki gönderilerin hepsinin kendi zaman damgalı bağlantısı vardır; ana tweet,
//    zaman damgalı bağlantısı OLMAYAN, kullanıcının profiline bağlanan ve menü düğmesi olan
//    TEK gönderidir. Birden fazla aday varsa hiçbirine dokunulmaz.
const user = (arguments[1] || '').toLowerCase();
if (!user || !re.test(location.pathname) ||
    !location.pathname.toLowerCase().startsWith('/' + user + '/status/')) return null;
const cands = __top('article').filter(a =>
  ![...a.querySelectorAll('a[href*="/status/"]')].some(l => l.querySelector('time') && l.closest('article') === a) &&
  [...a.querySelectorAll('a[href]')].some(l => (l.getAttribute('href') || '').toLowerCase() === '/' + user) &&
  a.querySelector('[aria-haspopup="menu"], [data-testid="caret"]'));
return cands.length === 1 ? cands[0] : null;
"""

# Tweet sayfasında hedef bulunamadığında teşhis: yalnızca sayılar ve sayfa yolu.
_NOTFOUND_DIAG_JS = _ROOT_JS + r"""
const id = arguments[0];
const links = [...document.querySelectorAll('a[href*="/status/' + id + '"]')];
return [location.pathname.replace(/\/status\/\d+/, '/status/<id>'), __top('article').length,
        document.querySelectorAll('article').length, links.length,
        links.filter(l => l.querySelector('time')).length, document.querySelectorAll('time').length,
        !!document.querySelector('main')];
"""

_DRAIN_JS = "const b = window.__xcBuf || []; window.__xcBuf = []; return b;"
_HOOKED_JS = "return !!window.__xcHooked;"
_STATUS_RE = re.compile(r"/status/(\d+)")


_RESERVED = {"home", "i", "explore", "search", "settings", "notifications",
             "messages", "compose", "login", "logout", "intent", "share", "hashtag"}
_URL_RE = re.compile(r"^(?:https?://)?(?:www\.|mobile\.)?(?:x|twitter)\.com/([^/?#\s]+)", re.IGNORECASE)


def extract_username(value: str) -> str:
    """'@ad', 'ad' veya profil linki (x.com/ad, twitter.com/ad/with_replies?...) -> 'ad'.
    Tanınmazsa girdiyi olduğu gibi (kırpılmış) döndürür; doğrulamayı validate() yapar."""
    v = (value or "").strip()
    m = _URL_RE.match(v)
    if m:
        name = m.group(1)
        return "" if name.lower() in _RESERVED else name
    return v.lstrip("@")


def is_delete_label(text: str) -> bool:
    tokens = re.findall(r"\w+", (text or "").casefold())
    return any(t in DELETE_WORDS for t in tokens)


BROWSER_NAMES = ("brave", "chrome", "edge", "chromium")   # otomatik aramada bu sırayla denenir


def status_id_from_href(href: Optional[str]) -> Optional[str]:
    """'/ad/status/123?s=20' -> '123'. Bulunamazsa None."""
    if not href:
        return None
    m = _STATUS_RE.search(href)
    return m.group(1) if m else None


def classify_tweets(payload, out: Optional[dict] = None, mentions_as_replies: bool = False) -> dict:
    """X GraphQL yanıtından {gönderi_id: yanıt_mı} sözlüğü çıkarır.

    Gönderi nesnesi: 'rest_id' ve içinde 'full_text' ya da 'conversation_id_str'
    bulunan bir 'legacy' alanı olan nesne. 'legacy.in_reply_to_status_id_str'
    doluysa gönderi bir yanıttır. Kullanıcı nesneleri de 'rest_id'/'legacy' taşır
    ama bu iki alanı taşımadığı için karışmaz. Sözlükte olmayan gönderi
    "bilinmiyor" demektir ve silinmez.
    """
    out = {} if out is None else out
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            rid, legacy = node.get("rest_id"), node.get("legacy")
            if (isinstance(rid, str) and rid.isdigit() and isinstance(legacy, dict)
                    and ("full_text" in legacy or "conversation_id_str" in legacy)):
                out[rid] = bool(legacy.get("in_reply_to_status_id_str")) or (
                    mentions_as_replies and str(legacy.get("full_text") or "").lstrip().startswith("@"))
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return out


MISSING_STREAK = 20     # üst üste bu kadar tweet sayfada bulunamazsa sayfa sağlığı kontrol edilir


def _absorb(driver, known: dict, mentions_as_replies: bool = False) -> None:
    """Kancanın biriktirdiği GraphQL yanıtlarını alıp sınıflandırır."""
    for text in driver.execute_script(_DRAIN_JS) or []:
        try:
            classify_tweets(json.loads(text), known, mentions_as_replies)
        except (ValueError, TypeError):
            continue


def _browser_candidates(name: str) -> list[str]:
    if sys.platform.startswith("win"):
        roots = [os.environ.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        rel = {
            "brave": r"BraveSoftware\Brave-Browser\Application\brave.exe",
            "chrome": r"Google\Chrome\Application\chrome.exe",
            "edge": r"Microsoft\Edge\Application\msedge.exe",
            "chromium": r"Chromium\Application\chrome.exe",
        }[name]
        return [os.path.join(r, rel) for r in roots if r]
    if sys.platform == "darwin":
        return [{
            "brave": "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "edge": "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "chromium": "/Applications/Chromium.app/Contents/MacOS/Chromium",
        }[name]]
    cmds = {
        "brave": ("brave-browser", "brave"),
        "chrome": ("google-chrome", "google-chrome-stable"),
        "edge": ("microsoft-edge", "microsoft-edge-stable"),
        "chromium": ("chromium", "chromium-browser"),
    }[name]
    return [p for p in (shutil.which(c) for c in cmds) if p]


def _resolve_profile_dir(value: str) -> str:
    """Varsayılan profil klasörü: kaynak koddan çalışırken ./browser_profile;
    paketlenmiş uygulamada (.exe/.app) kullanıcının uygulama verisi klasörü."""
    v = (value or "").strip() or "browser_profile"
    if v == "browser_profile" and getattr(sys, "frozen", False):
        if sys.platform.startswith("win"):
            base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
        elif sys.platform == "darwin":
            base = Path.home() / "Library/Application Support"
        else:
            base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
        return str(base / "XCleaner" / "browser_profile")
    return os.path.abspath(v)


def _key_from_id(ident: str) -> Optional[str]:
    """ProgId / bundle id / .desktop adından tarayıcı anahtarı: 'BraveHTML' -> 'brave'.
    Chromium tabanlı olmayanlar (Firefox, Safari...) için None döner."""
    v = (ident or "").lower()
    if "brave" in v:
        return "brave"
    if "edge" in v:
        return "edge"
    if "chromium" in v:
        return "chromium"
    if "chrome" in v:
        return "chrome"
    return None


def _default_browser_id() -> str:
    """İşletim sisteminin varsayılan web tarayıcısının tanımlayıcısını döndürür ('' = bulunamadı)."""
    try:
        if sys.platform.startswith("win"):
            import winreg  # type: ignore
            key = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                return str(winreg.QueryValueEx(k, "ProgId")[0])
        if sys.platform == "darwin":
            plist = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
            with open(plist, "rb") as fh:
                for h in plistlib.load(fh).get("LSHandlers", []):
                    if h.get("LSHandlerURLScheme") == "https":
                        return str(h.get("LSHandlerRoleAll", ""))
            return ""
        for cmd in (["xdg-settings", "get", "default-web-browser"],
                    ["xdg-mime", "query", "default", "x-scheme-handler/https"]):
            if shutil.which(cmd[0]):
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.strip()
                if out:
                    return out
    except Exception:
        pass
    return ""


def find_browser(name: str = "") -> Optional[str]:
    """Kurulu tarayıcının yolunu bulur.
    name: brave|chrome|edge|chromium. Boşsa önce bilgisayarın VARSAYILAN tarayıcısı
    (Chromium tabanlıysa), değilse kurulu olanlar sırayla denenir."""
    if name:
        names = [name.lower()]
    else:
        names = list(BROWSER_NAMES)
        default_key = _key_from_id(_default_browser_id())
        if default_key:
            names.remove(default_key)
            names.insert(0, default_key)
    for n in names:
        for c in _browser_candidates(n):
            if os.path.isfile(c):
                return c
    return None


@dataclass
class Config:
    username: str
    browser_path: str = ""          # boşsa otomatik aranır
    profile_dir: str = "browser_profile"
    attach: str = ""                # "127.0.0.1:9222" -> açık tarayıcıya bağlan
    dry_run: bool = False           # True: hiçbir şey silmeden say
    only_replies: bool = False      # True: yalnızca yanıtları sil, normal gönderilere dokunma
    only_posts: bool = False        # True: yalnızca normal gönderileri sil, yanıtlara dokunma
    # "@ad ..." ile başlayan ama X'in yanıt olarak işaretlemediği tweet'ler ekranda yanıt gibi
    # görünür. True: bunlar yanıt sayılır (yanıtlarla silinir, "yalnızca gönderiler"de atlanır).
    mentions_as_replies: bool = True
    archive: str = ""               # X arşivi (tweets.js ya da klasör): listeyi arşivden al
    # Tarih aralığı (YYYY-AA-GG, iki uç dahil). Arşivle: arşivdeki tarihe göre süzer.
    # Arşivsiz: X araması ay ay bu aralıkta tweet'leri bulur (arama modu).
    since: str = ""
    until: str = ""
    progress_file: str = ""         # arşiv modunda işlenenlerin kaydı (boşsa arşivin yanında)
    retry_missing: bool = False     # arşiv modu: daha önce "bulunamadı" diye geçilenleri yeniden dene
    # Giriş ekranı çalışmazsa: normal tarayıcıdaki X oturum çerezi. Yalnızca bellekte
    # tutulur; günlüğe, ekrana ya da dosyaya yazılmaz (repr=False).
    auth_token: str = field(default="", repr=False)
    max_delete: int = 0             # 0 = sınırsız
    min_delay: float = 2.5          # iki silme arası bekleme (sn)
    max_delay: float = 4.5
    stagnant_limit: int = 5         # sayfa sonu sayılması için hareketsiz kaydırma sayısı
    # Hız sınırı: herhangi bir `window_min` dakikada en fazla `window_max` silme (0 = kapalı).
    # X'in silme sınırına çarpıp ceza beklemesi yememek için. Kullanıcı gözlemi: ~50 / 20 dk.
    window_max: int = 50
    window_min: float = 20.0

    @property
    def kind(self) -> str:
        """Silinecek tür: 'replies' | 'posts' | 'all'."""
        return "replies" if self.only_replies else ("posts" if self.only_posts else "all")

    @property
    def search_mode(self) -> bool:
        """Arşiv yok ama tarih aralığı var: X aramasıyla ay ay ilerle."""
        return bool(not self.archive and (self.since or self.until))

    @property
    def since_day(self) -> Optional[date]:
        return parse_day(self.since)

    @property
    def until_day(self) -> Optional[date]:
        return parse_day(self.until)

    @property
    def profile_url(self) -> str:
        """Yalnızca gönderilerde profilin Gönderiler sekmesi; diğerlerinde Yanıtlar sekmesi
        (orada hem gönderiler hem yanıtlar görünür)."""
        tab = "" if self.only_posts else "/with_replies"
        return f"https://x.com/{self.username}{tab}"

    @property
    def kind_word(self) -> str:
        return {"replies": "yanıt", "posts": "gönderi"}.get(self.kind, "tweet")

    def validate(self) -> None:
        self.username = extract_username(self.username)
        if not USERNAME_RE.match(self.username):
            raise ValueError("Geçersiz kullanıcı adı ya da profil linki (harf, rakam, alt çizgi; en fazla 15 karakter).")
        if self.attach:
            if not ATTACH_RE.match(self.attach):
                raise ValueError("Attach adresi 'host:port' biçiminde olmalı (örn. 127.0.0.1:9222).")
        else:
            bp = self.browser_path.strip()
            if bp.lower() in BROWSER_NAMES:
                found = find_browser(bp.lower())
                if not found:
                    raise ValueError(f"{bp} kurulu görünmüyor. Başka bir tarayıcı seç ya da yolunu elle gir.")
                bp = found
            self.browser_path = bp or find_browser() or ""
            if not os.path.isfile(self.browser_path):
                raise ValueError("Uygun tarayıcı bulunamadı. Brave, Chrome veya Edge kurulu olmalı (Firefox ve Safari desteklenmiyor). İstersen tarayıcı yolunu elle gir.")
            self.profile_dir = _resolve_profile_dir(self.profile_dir)
        if self.archive:
            self.archive = str(Path(self.archive.strip().strip('"')).expanduser())
            if not find_archive_files(self.archive):
                raise ValueError("Arşivde tweets.js bulunamadı. Dosyanın kendisini ya da açılmış arşiv klasörünü ver.")
            self.progress_file = self.progress_file or default_progress_path(self.archive)
        self.auth_token = self.auth_token.strip().strip('"')
        if self.auth_token and not AUTH_TOKEN_RE.match(self.auth_token):
            raise ValueError("auth_token geçersiz görünüyor: yalnızca harf ve rakamlardan oluşan değeri "
                             "(Value sütunu) kopyala, başına/sonuna bir şey ekleme.")
        self.since, self.until = (self.since or "").strip(), (self.until or "").strip()
        since, until = parse_day(self.since), parse_day(self.until)
        if since and until and since > until:
            raise ValueError("Başlangıç tarihi bitiş tarihinden sonra olamaz.")
        if self.search_mode:
            if not since:
                raise ValueError("Arşivsiz tarih aralığında başlangıç tarihi gerekli (örn. 2022-01-01).")
            if since > date.today() + timedelta(days=1):
                raise ValueError("Başlangıç tarihi gelecekte olamaz.")
            if not until:
                self.until = date.today().isoformat()
        if self.only_replies and self.only_posts:
            raise ValueError("'Yalnızca yanıtlar' ve 'yalnızca gönderiler' birlikte seçilemez (ikisi de silinsin "
                             "istiyorsan hiçbirini seçme).")
        if self.max_delete < 0:
            raise ValueError("max_delete negatif olamaz.")
        if self.window_max < 0 or (self.window_max and not 0 < self.window_min <= 24 * 60):
            raise ValueError("Hız sınırı geçersiz: örn. 20 dakikada 50 silme (kapatmak için 0).")
        if self.min_delay < 1.0 or self.max_delay < self.min_delay:
            raise ValueError("Bekleme süresi en az 1 sn olmalı ve max >= min olmalı.")


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


def _launch_normal_browser(cfg: Config, wait: float = 25.0):
    """Tarayıcıyı Selenium'un otomasyon bayrakları OLMADAN, normal bir pencere olarak açar
    (hata ayıklama portuyla). Böylece 'test yazılımı kontrol ediyor' uyarısı ve Google girişinin
    engellenmesi olmaz. (Popen, adres) döndürür."""
    Path(cfg.profile_dir).mkdir(parents=True, exist_ok=True)
    port = _free_local_port()
    proc = subprocess.Popen(
        [cfg.browser_path, f"--remote-debugging-port={port}", f"--user-data-dir={cfg.profile_dir}",
         "--no-first-run", "--no-default-browser-check", "--window-size=1280,1000", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + wait
    while time.time() < deadline:
        if proc.poll() is not None:
            raise WebDriverException("Tarayıcı hemen kapandı (aynı profili kullanan bir pencere zaten açık olabilir).")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
            return proc, f"127.0.0.1:{port}"
        except OSError:
            time.sleep(0.3)
    proc.terminate()
    raise WebDriverException("Tarayıcının hata ayıklama portu zamanında açılmadı.")


def _close_launched_browser(driver, proc) -> None:
    """Kendi açtığımız tarayıcıyı düzgünce kapatır (çerezler diske yazılsın diye önce nazikçe)."""
    if driver is not None:
        try:
            driver.execute_cdp_cmd("Browser.close", {})
        except Exception:
            pass
    if proc is not None:
        try:
            proc.wait(timeout=8)
        except Exception:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()


def _make_driver(cfg: Config, address: str) -> webdriver.Chrome:
    """Çalışan bir tarayıcıya bağlanır (otomasyon bayrağı eklemez)."""
    opts = Options()
    opts.debugger_address = address
    if cfg.browser_path and not cfg.attach:
        # Selenium Manager doğru sürücü sürümünü bu tarayıcıdan (ör. Brave) anlasın diye
        opts.binary_location = cfg.browser_path
    # Sürücüyü Selenium Manager (selenium >= 4.11) kendisi bulur/indirir.
    return webdriver.Chrome(options=opts)


def _mark_skip(driver, article) -> None:
    try:
        driver.execute_script("arguments[0].setAttribute('data-xc-skip','1');", article)
    except WebDriverException:
        pass


def _close_menu(driver) -> None:
    try:
        ActionChains(driver).send_keys(Keys.ESCAPE).perform()
    except WebDriverException:
        pass


def _next_article(driver):
    arts = driver.execute_script(_ARTICLES_JS) or []
    return arts[0] if arts else None


def _scroll(driver, stop: threading.Event) -> bool:
    """Aşağı kaydırır; sayfa gerçekten ilerlediyse/uzadıysa True döner."""
    probe = "return [Math.round(window.scrollY), document.documentElement.scrollHeight];"
    before = driver.execute_script(probe)
    driver.execute_script("window.scrollBy(0, Math.max(400, window.innerHeight * 0.8));")
    stop.wait(1.8)
    return driver.execute_script(probe) != before


def _is_logged_in(driver) -> bool:
    """X oturum çerezi (auth_token) varsa giriş yapılmıştır."""
    try:
        return any(c.get("name") == "auth_token" for c in driver.get_cookies())
    except WebDriverException:
        return False



# Bekleme teşhisi: yalnızca sayılar ve sekmenin görünür olup olmadığı (içerik yok).
_DIAG_JS = """
const q = (s) => document.querySelectorAll(s).length;
return [document.visibilityState, q('[data-testid="primaryColumn"]'), q('article'),
        q('[data-testid="tweet"]'), q('[data-testid="cellInnerDiv"]'), q('[data-testid="caret"]'),
        q('main'), q('article [aria-haspopup="menu"]')];
"""


def _bring_to_front(driver) -> None:
    """Sekmeyi öne getirir: tarayıcılar arka plandaki sekmelerde sayfayı çizmeyebilir."""
    try:
        driver.execute_cdp_cmd("Page.bringToFront", {})
    except Exception:
        pass


def _count_articles(driver) -> int:
    try:
        return int(driver.execute_script(_COUNT_ARTICLES_JS) or 0)
    except (TypeError, ValueError):
        return 0


def _find_timeline_tab(driver) -> bool:
    """Gönderilerin göründüğü sekmeyi bulur ve ona geçer. Tarayıcı açılışta birden
    fazla sekme açabilir (ör. Brave önceki oturumu geri yükler); araç bağlandığı
    sekme boşsa diğerlerine de bakar."""
    if _count_articles(driver):
        return True
    try:
        current = driver.current_window_handle
        handles = list(driver.window_handles)
    except Exception:
        return False
    for h in handles:
        if h == current:
            continue
        try:
            driver.switch_to.window(h)
            if urlparse(driver.current_url).netloc.endswith("x.com") and _count_articles(driver):
                _bring_to_front(driver)
                return True
        except WebDriverException:
            continue
    try:
        driver.switch_to.window(current)
    except WebDriverException:
        pass
    return False


def _describe_tabs(driver) -> str:
    """Bekleme sırasında ne görüldüğünü anlatır (yalnızca adres ve sayılar)."""
    try:
        u = urlparse(driver.current_url)
        n_tabs = len(driver.window_handles)
        where = f"{u.netloc}{u.path or '/'}" if u.netloc else f"{u.scheme}:{u.path}"
        out = f"sekme sayısı: {n_tabs}, baktığım sekme: {where}, gördüğüm gönderi: {_count_articles(driver)}"
        try:
            vis, col, art, tw, cell, caret, main, menus = driver.execute_script(_DIAG_JS)
            out += (f"; teşhis: sekme {'görünür' if vis == 'visible' else 'arka planda'}, "
                    f"primaryColumn={col}, article={art}, tweet={tw}, cellInnerDiv={cell}, caret={caret}, "
                    f"main={main}, menü düğmesi={menus}")
        except Exception:
            pass
        return out
    except Exception as exc:
        return f"sekme bilgisi alınamadı ({type(exc).__name__})"


def _wait_for_timeline(driver, cfg: Config, url: str, log: LogFn,
                       stop: threading.Event, timeout: float = 300) -> bool:
    """Giriş yapılmasını ve profil akışının görünmesini bekler.
    Giriş yapılana kadar sayfaya HİÇ dokunmaz (yenileme/yönlendirme yok)."""
    deadline = time.time() + timeout
    told_login = told_wait = False
    last_nav = 0.0
    last_report = time.time()
    user_path = "/" + cfg.username.lower()
    _bring_to_front(driver)
    while time.time() < deadline and not stop.is_set():
        if not _is_logged_in(driver):
            if not told_login:
                log("Giriş yapılmamış görünüyor. Açılan tarayıcıda X'e giriş yap; "
                    "bu sürede sayfayı yenilemeyeceğim. (En fazla 5 dk beklerim.) "
                    "İpucu: 'Google ile giriş' engellenirse X'in kendi e-posta/kullanıcı adı + şifre girişini kullan.", "info")
                told_login = True
            stop.wait(2)
            continue
        if not told_wait:
            log("Giriş algılandı, profil akışı bekleniyor...", "info")
            told_wait = True
        if _find_timeline_tab(driver):
            return True
        if time.time() - last_report > 15:
            log(f"Hâlâ bekleniyor ({_describe_tabs(driver)}).", "info")
            last_report = time.time()
        path = urlparse(driver.current_url).path.lower()
        if not path.startswith(user_path) and time.time() - last_nav > 8:
            driver.get(url)  # giriş sonrası /home'a düştüyse profile dön (en fazla 8 sn'de bir)
            last_nav = time.time()
        stop.wait(2)
    return False


def _reply_status(driver, art, known: dict, stop: threading.Event,
                  tid: Optional[str] = None, mentions_as_replies: bool = False) -> Optional[bool]:
    """True: yanıt, False: normal gönderi, None: bilinmiyor. tid verilirse (arşiv
    modu: gönderi zaten o ID ile bulundu) sayfadan okunmaz."""
    tid = tid or status_id_from_href(driver.execute_script(_STATUS_HREF_JS, art))
    if tid is None:
        return None
    for _ in range(3):                   # veri gönderiden biraz sonra gelmiş olabilir
        _absorb(driver, known, mentions_as_replies)
        if tid in known:
            return known[tid]
        stop.wait(0.5)
    return None


SKIP_NO_CARET = "üç nokta (menü) düğmesi bulunamadı"
SKIP_NO_DELETE = "açılan menülerde 'Sil' seçeneği yok"
SKIP_NO_CONFIRM = "silme onay penceresi bulunamadı"
_RETRYABLE = (SKIP_NO_CARET, SKIP_NO_DELETE, SKIP_NO_CONFIRM)

_PAGE_SIG_JS = "return [document.querySelectorAll('article').length, document.documentElement.scrollHeight];"


def _settle(driver, stop: threading.Event, quiet: float = 1.5, max_wait: float = 8.0) -> None:
    """X tweet sayfası önce yalnızca tweet'i, 1-2 sn sonra üstüne yanıtlanan gönderiyi
    çizer ve sayfa kayar. Gönderi sayısı ve sayfa yüksekliği `quiet` sn değişmeyene
    kadar (en fazla `max_wait`) bekler."""
    last, since = None, time.time()
    deadline = time.time() + max_wait
    while time.time() < deadline and not stop.is_set():
        try:
            sig = driver.execute_script(_PAGE_SIG_JS)
        except WebDriverException:
            return
        if sig != last:
            last, since = sig, time.time()
        elif time.time() - since >= quiet:
            return
        stop.wait(0.3)


def _safe_text(el) -> str:
    try:
        return el.text or ""
    except WebDriverException:
        return ""


def _find_confirm(driver):
    """Silme onay düğmesi ('Sil' / 'Delete' yazan), yoksa None."""
    for b in driver.execute_script(_CONFIRM_JS) or []:
        if is_delete_label(_safe_text(b)):
            return b
    return None


# X'in kısa bildirimleri (toast). Silme reddedilince "Bir sorun oluştu. ... bir dakika sonra
# tekrar dene" gibi bir uyarı çıkar; başarılı silmede çıkan "Gönderin silindi" eşleşmez.
_TOAST_JS = """
const out = [];
for (const e of document.querySelectorAll('[data-testid="toast"], [role="alert"], [aria-live="assertive"], [aria-live="polite"]')) {
  const t = (e.innerText || e.textContent || '').trim();
  if (t) out.push(t.slice(0, 200));
}
return out;
"""
LIMIT_WORDS = ("sorun oluştu", "went wrong", "tekrar dene", "try again", "rate limit", "sınır", "too many")


def is_limit_text(text: str) -> bool:
    low = (text or "").casefold()
    return any(w in low for w in LIMIT_WORDS)


def _limit_toast(driver) -> str:
    """Ekranda X'in hata/sınır bildirimi varsa metni (kısaltılmış), yoksa ''."""
    try:
        for t in driver.execute_script(_TOAST_JS) or []:
            if is_limit_text(t):
                return " ".join(t.split())[:120]
    except WebDriverException:
        pass
    return ""


def _is_stale(el) -> bool:
    try:
        el.is_enabled()
        return False
    except StaleElementReferenceException:
        return True
    except WebDriverException:
        return False


def _handle_article(driver, art, cfg: Config, stop: threading.Event,
                    known: Optional[dict] = None, why: Optional[list] = None,
                    tid: Optional[str] = None) -> str:
    """Tek bir gönderiyi işler. 'deleted' | 'dry' | 'skipped' | 'unsure' | 'limited' |
    'not_reply' | 'not_post' | 'unknown' döner. 'limited': X silmeyi reddetti (sınır)."""
    author = driver.execute_script(_AUTHOR_JS, art)
    if author is not None and author.strip("/").lower() != cfg.username.lower():
        _mark_skip(driver, art)          # başkasının gönderisi: menüyü hiç açma
        if why is not None:
            why.append("yazarı sen değilsin")
        return "skipped"

    if cfg.kind != "all":
        if author is None:               # yazarı okunamadıysa seçmeli modda risk alma
            _mark_skip(driver, art)
            return "unknown"
        status = _reply_status(driver, art, known if known is not None else {}, stop, tid,
                               cfg.mentions_as_replies)
        if status is None:
            _mark_skip(driver, art)      # yanıt mı gönderi mi emin değiliz: dokunma
            return "unknown"
        if cfg.only_replies and status is False:
            _mark_skip(driver, art)
            return "not_reply"
        if cfg.only_posts and status is True:
            _mark_skip(driver, art)
            return "not_post"

    def skip(reason: str) -> str:
        if why is not None:
            why.append(reason)
        _close_menu(driver)
        _mark_skip(driver, art)
        return "skipped"

    carets = driver.execute_script(_CARET_JS, art) or []
    if not carets:
        return skip(SKIP_NO_CARET)

    target = None
    seen: list = []                      # teşhis: açılan menülerin ilk seçenekleri (arayüz metni)
    for idx in range(min(len(carets), 3)):   # önce sağ üstteki ⋯; "Sil" yoksa sıradaki
        carets = driver.execute_script(_CARET_JS, art) or []   # sayfa yeniden çizildiyse taze al
        if idx >= len(carets):
            break
        caret = carets[idx]
        driver.execute_script("arguments[0].scrollIntoView({block:'center'});", caret)
        stop.wait(0.6)
        driver.execute_script("arguments[0].click();", caret)
        try:
            WebDriverWait(driver, 4).until(lambda d: d.execute_script(_MENU_ITEMS_JS) or False)
        except TimeoutException:
            seen.append("(menü açılmadı)")
            _close_menu(driver)
            continue
        stop.wait(0.4)                   # menü seçenekleri tam yüklensin
        items = driver.execute_script(_MENU_ITEMS_JS) or []
        texts = [_safe_text(i).strip() for i in items]
        target = next((i for i, t in zip(items, texts) if t and is_delete_label(t)), None)
        if target is not None:
            break
        seen.append("/".join(t.splitlines()[0][:25] for t in texts[:3] if t) or "(boş menü)")
        _close_menu(driver)
        stop.wait(0.5)
    if target is None:
        return skip(f"{SKIP_NO_DELETE} (görülen menüler: {'; '.join(seen) or '-'})")
    if cfg.dry_run:
        _close_menu(driver)
        _mark_skip(driver, art)
        return "dry"

    driver.execute_script("arguments[0].click();", target)
    try:
        confirm = WebDriverWait(driver, 6).until(lambda d: _find_confirm(d) or False)
    except TimeoutException:
        return skip(SKIP_NO_CONFIRM)
    try:
        confirm.click()
    except WebDriverException:
        driver.execute_script("arguments[0].click();", confirm)
    # Silindi mi? Gönderinin sayfadan kalkmasını bekle; X reddederse hata bildirimi çıkar
    # ve gönderi yerinde kalır (ya da yeniden çizilir). İkisini de kontrol et.
    deadline = time.time() + 8
    gone = False
    while time.time() < deadline and not stop.is_set():
        if _limit_toast(driver):
            break
        if _is_stale(art):
            gone = True
            break
        stop.wait(0.3)
    stop.wait(1.5)                       # geç gelen hata bildirimi / yeniden çizim için
    toast = _limit_toast(driver)
    if toast:
        if why is not None:
            why.append(toast)
        _close_menu(driver)
        return "limited"                 # işaretleme yok: bekledikten sonra yeniden denenecek
    if gone and tid:
        try:
            still = driver.execute_script(_FIND_STATUS_JS, tid, cfg.username)
        except WebDriverException:
            still = None
        gone = still is None
    if not gone:
        if not _is_stale(art):
            _mark_skip(driver, art)      # yerinde kaldıysa sonsuza dek denemesin
        return "unsure"
    return "deleted"


def _set_session_cookie(driver, token: str) -> None:
    """Normal tarayıcıdan kopyalanan X oturum çerezini bu tarayıcı profiline ekler.
    Profil kalıcı olduğu için sonraki çalıştırmalarda tekrar gerekmez."""
    driver.execute_cdp_cmd("Network.setCookie", {
        "name": "auth_token", "value": token, "domain": ".x.com", "path": "/",
        "secure": True, "httpOnly": True, "sameSite": "None",
        "expires": int(time.time()) + 180 * 24 * 3600,
    })


def _fmt_dur(sec: float) -> str:
    sec = int(sec)
    h, m = divmod(sec // 60, 60)
    return f"{h} sa {m} dk" if h else (f"{m} dk {sec % 60} sn" if m else f"{sec} sn")


def _notfound_diag(driver, tid: str) -> str:
    try:
        path, top, allart, links, timed, times, main = driver.execute_script(_NOTFOUND_DIAG_JS, tid)
        return (f"(teşhis: adres {path}, ana gönderi {top}, tüm article {allart}, main {'var' if main else 'yok'}, "
                f"bu tweet'e bağlantı {links}, zaman damgalı {timed}, time {times})")
    except Exception as exc:
        return f"(teşhis alınamadı: {type(exc).__name__})"


def _open_status(driver, cfg: Config, tid: str, stop: threading.Event, timeout: float = 12.0):
    """Tweet sayfasını açar; ID'si tutan gönderiyi döner, bulunamazsa None."""
    driver.get(f"https://x.com/{cfg.username}/status/{tid}")
    _bring_to_front(driver)
    deadline = time.time() + timeout
    while time.time() < deadline and not stop.is_set():
        art = driver.execute_script(_FIND_STATUS_JS, tid, cfg.username)
        if art is not None:
            return art
        stop.wait(0.5)
    return None


# X silmeyi reddedince (sınır) beklenecek süreler (dk); her yeni retle bir sonrakine geçilir.
LIMIT_WAITS_MIN = (1, 3, 5, 10, 15, 15, 15, 15)
UNSURE_STREAK = 3          # üst üste bu kadar "silindi görünmedi" de sınır sayılır


def parse_rate(text: str) -> tuple[int, float]:
    """'50/20' -> (50, 20.0): 20 dakikada en fazla 50 silme. '0' ya da 'kapalı' -> (0, 20.0)."""
    t = (text or "").strip().lower()
    if t in ("0", "off", "kapalı", "kapali", "yok"):
        return 0, 20.0
    m = re.fullmatch(r"(\d+)\s*/\s*(\d+(?:[.,]\d+)?)", t)
    if not m:
        raise ValueError("Hız sınırı 'silme/dakika' biçiminde olmalı, örn. 50/20 (kapatmak için 0).")
    return int(m.group(1)), float(m.group(2).replace(",", "."))


class _Pacer:
    """Son `window_min` dakikadaki silmeleri sayar; sınır doluysa ne kadar beklenmeli söyler."""

    def __init__(self, cfg: "Config"):
        self.max = 0 if cfg.dry_run else cfg.window_max
        self.sec = cfg.window_min * 60
        self.times: deque = deque()

    def note(self) -> None:
        if self.max:
            self.times.append(time.time())

    def wait_needed(self) -> float:
        if not self.max:
            return 0.0
        now = time.time()
        while self.times and now - self.times[0] >= self.sec:
            self.times.popleft()
        if len(self.times) < self.max:
            return 0.0
        return self.times[0] + self.sec - now

    def per_item(self) -> float:
        """Uzun vadede silme başına düşen en kısa süre (sn); tahmin için."""
        return self.sec / self.max if self.max else 0.0


def _pace(pacer: _Pacer, cfg: "Config", log: LogFn, stop: threading.Event) -> tuple[bool, float]:
    """Hız sınırı doluysa bekler (her dakika kalan süreyi yazar). (devam_mı, beklenen_sn) döner."""
    wait = pacer.wait_needed()
    if wait <= 0:
        return True, 0.0
    t0 = time.time()
    log(f"Hız sınırı: son {cfg.window_min:g} dakikada {cfg.window_max} silme yapıldı. X'in sınırına "
        f"takılmamak için {_fmt_dur(wait)} bekleniyor.", "info")
    while not stop.is_set():
        left = pacer.wait_needed()
        if left <= 0:
            break
        if stop.wait(min(60.0, left)):
            break
        left = pacer.wait_needed()
        if left > 0:
            log(f"Bekleniyor... kalan {_fmt_dur(left)}.", "info")
    return not stop.is_set(), time.time() - t0


def _wait_limit(minutes: int, log: LogFn, stop: threading.Event) -> bool:
    """Sınır beklemesi: her dakika kalan süreyi yazar (donmadığı belli olsun).
    Durdurulursa False döner."""
    for left in range(minutes, 0, -1):
        if left != minutes:
            log(f"Bekleniyor... kalan {left} dk.", "info")
        if stop.wait(60):
            return False
    return not stop.is_set()


def _attempt_status(driver, cfg: Config, tid: str, stop: threading.Event, known: dict):
    """Tweet sayfasını açıp bir kez silmeyi dener. (sonuç, neden_listesi) döner;
    sayfada yoksa sonuç 'missing' (X hata bildirimi gösteriyorsa 'limited')."""
    art = _open_status(driver, cfg, tid, stop)
    if art is None:
        toast = _limit_toast(driver)
        return ("limited", [toast]) if toast else ("missing", [])
    _settle(driver, stop)
    art = driver.execute_script(_FIND_STATUS_JS, tid, cfg.username) or art
    outcome, why = "skipped", []
    for attempt in range(2):
        why = []
        try:
            outcome = _handle_article(driver, art, cfg, stop, known, why, tid)
        except StaleElementReferenceException:
            if attempt:
                raise
            outcome, why = "skipped", ["sayfa yeniden çizildi"]
        if outcome != "skipped" or attempt or not why or not (
                why[0] == "sayfa yeniden çizildi" or why[0].startswith(_RETRYABLE)):
            break
        _close_menu(driver)      # sayfa değişmiş olabilir: otursun, tweet'i yeniden bul, bir kez daha
        _settle(driver, stop)
        fresh = driver.execute_script(_FIND_STATUS_JS, tid, cfg.username)
        if fresh is None:
            break
        art = fresh
    return outcome, why


def _run_archive(driver, cfg: Config, targets: list, known: dict, log: LogFn,
                 on_count: CountFn, stop: threading.Event, result: dict,
                 on_progress: Optional[Callable[[int, int], None]] = None) -> None:
    """Arşivden gelen listedeki her tweet'in sayfasına gidip yalnızca o tweet'i siler."""
    done_before = load_progress(cfg.progress_file, cfg.retry_missing)
    todo = [t for t in targets if t not in done_before]
    log(f"İşlenecek: {len(todo)} tweet (daha önce işlenmiş, atlanan: {len(targets) - len(todo)}). "
        f"İlerleme kaydı: {cfg.progress_file}", "info")
    if todo and not cfg.dry_run:
        per = max(5 + (cfg.min_delay + cfg.max_delay) / 2, _Pacer(cfg).per_item())
        hours = len(todo) * per / 3600
        rate = (f" Hız sınırı: {cfg.window_min:g} dakikada en fazla {cfg.window_max} silme."
                if cfg.window_max else "")
        log(f"Tahmini süre: yaklaşık {hours:.1f} saat.{rate} "
            "İstediğin an durdurabilirsin; tekrar başlatınca kaldığı yerden devam eder.", "info")

    streak: list = []          # üst üste sayfada bulunamayan ID'ler
    started = time.time()
    found_any = False
    errors = 0
    limits = 0                 # üst üste sınır sayısı (başarılı silmede sıfırlanır)
    unsure = 0                 # üst üste "silindi görünmedi"
    waited = 0.0               # sınır beklemelerinde geçen süre (tahminden düşülür)
    pacer = _Pacer(cfg)
    profile_url = cfg.profile_url

    def flush_missing():
        nonlocal streak
        result["not_found"] += len(streak)
        if not cfg.dry_run:
            _record(cfg.progress_file, streak, "yok")
        streak = []

    progress = on_progress or (lambda done, total: None)
    progress(0, len(todo))
    halt = False
    for n, tid in enumerate(todo, 1):
        if stop.is_set() or halt:
            break
        if n > 1:
            progress(n - 1, len(todo))
        done = result["would_delete"] if cfg.dry_run else result["deleted"]
        if cfg.max_delete and done >= cfg.max_delete:
            result["reason"] = "max_reached"
            log(f"Üst sınıra ulaşıldı ({cfg.max_delete}).", "info")
            break
        tag = f"[{n}/{len(todo)}]"
        try:
            ok, w = _pace(pacer, cfg, log, stop)
        except (NoSuchWindowException, InvalidSessionIdException):
            ok, w = False, 0.0
        waited += w
        if not ok:
            break
        if n > 1 and (n - 1) % 10 == 0:
            elapsed = time.time() - started
            left = max(max(elapsed - waited, 0) / (n - 1), pacer.per_item()) * (len(todo) - n + 1)
            log(f"İlerleme: {n - 1}/{len(todo)} bakıldı, geçen {_fmt_dur(elapsed)}, "
                f"kalan tahmini {_fmt_dur(left)}.", "info")
        try:
            while True:
                log(f"{tag} Açılıyor...", "info")
                outcome, why = _attempt_status(driver, cfg, tid, stop, known)
                if stop.is_set():
                    break
                unsure = unsure + 1 if outcome == "unsure" else 0
                if outcome != "limited" and not (outcome == "unsure" and unsure >= UNSURE_STREAK):
                    break
                limits += 1
                if limits > len(LIMIT_WAITS_MIN):
                    result["reason"] = "rate_limited"
                    log("X uzun süredir silmeye izin vermiyor. Durduruldu; birkaç saat sonra aynı komutla "
                        "başlat, kaldığı yerden devam eder.", "error")
                    halt = True
                    break
                wait = LIMIT_WAITS_MIN[limits - 1]
                if outcome == "limited":
                    log(f"{tag} X silmeyi reddetti (\"{why[0] if why else 'sınır'}\"). Geçici silme sınırı: "
                        f"{wait} dk bekleniyor, sonra bu tweet yeniden denenecek.", "error")
                else:
                    log(f"{tag} {unsure} tweet üst üste silinmiş görünmedi; X sınır koymuş olabilir. "
                        f"{wait} dk bekleniyor, sonra yeniden denenecek.", "error")
                t0 = time.time()
                ok = _wait_limit(wait, log, stop)
                waited += time.time() - t0
                if not ok:
                    halt = True          # bekleme sırasında durduruldu
                    break
                unsure = 0
                log(f"{tag} Bekleme bitti, yeniden deneniyor.", "info")
            if halt or (stop.is_set() and outcome in ("missing", "limited")):
                break
            errors = 0
        except StaleElementReferenceException:
            log(f"{tag} Sayfa değişti, bu tweet atlandı (sonraki çalıştırmada yeniden denenir).", "error")
            continue
        except (NoSuchWindowException, InvalidSessionIdException):
            result["reason"] = "browser_closed"
            log("Tarayıcı kapatıldı, işlem durduruldu.", "error")
            break
        except WebDriverException as exc:
            errors += 1
            log(f"{tag} Bir tweet atlandı: {type(exc).__name__}", "error")
            _close_menu(driver)
            if errors >= 5:
                result["reason"] = "too_many_errors"
                log("Üst üste 5 hata: X arayüzü değişmiş olabilir. Durduruluyor.", "error")
                break
            continue

        if outcome == "missing":
            streak.append(tid)
            log(f"{tag} Sayfada bulunamadı (büyük ihtimalle zaten silinmiş), geçiliyor. "
                f"{_notfound_diag(driver, tid)}", "info")
            if len(streak) >= MISSING_STREAK:
                if not found_any:
                    result["reason"] = "archive_not_found"
                    log(f"İlk {MISSING_STREAK} tweet'in hiçbiri sayfasında bulunamadı. Giriş yapılan hesap "
                        "arşivdeki hesap mı? X geçici sınır koymuş ya da arayüzü değişmiş olabilir. "
                        "Hiçbir şey silinmedi ve kaydedilmedi.", "error")
                    streak = []
                    break
                log(f"{MISSING_STREAK} tweet üst üste bulunamadı; X sayfaları yüklüyor mu kontrol ediliyor...", "info")
                try:
                    driver.get(profile_url)
                    loading = _wait_for_timeline(driver, cfg, profile_url, log, stop, timeout=30)
                except (NoSuchWindowException, InvalidSessionIdException):
                    result["reason"] = "browser_closed"
                    log("Tarayıcı kapatıldı, işlem durduruldu.", "error")
                    break
                if not loading:
                    result["reason"] = "page_not_loading"
                    log("Profil sayfası da yüklenmiyor: X geçici sınır koymuş ya da oturum kapanmış olabilir. "
                        "Bir süre sonra tekrar başlat; kaldığı yerden devam eder.", "error")
                    streak = []
                    break
                log(f"Sayfalar yükleniyor; bu {MISSING_STREAK} tweet zaten silinmiş sayıldı.", "info")
                flush_missing()
            continue
        found_any = True
        if streak:
            flush_missing()

        if outcome == "deleted":
            limits = 0
            pacer.note()
            result["deleted"] += 1
            _record(cfg.progress_file, [tid], "silindi")
            on_count(result["deleted"])
            log(f"{tag} Silindi. Toplam: {result['deleted']}", "success")
            stop.wait(random.uniform(cfg.min_delay, cfg.max_delay))
            continue
        if outcome == "dry":
            result["would_delete"] += 1
            on_count(result["would_delete"])
            log(f"{tag} [deneme] Silinebilir: {tid}", "success")
        elif outcome == "unsure":
            log(f"{tag} Silme onaylandı ama tweet yerinde kaldı; sonraki çalıştırmada yeniden denenir.", "error")
        elif outcome in ("not_reply", "not_post", "unknown"):
            result[outcome] += 1
            label = {"not_reply": "normal gönderi", "not_post": "yanıt"}.get(outcome, "emin olunamadı")
            log(f"{tag} Dokunulmadı ({label}): {tid}", "info")
        else:
            result["skipped"] += 1
            log(f"{tag} Atlandı ({why[0] if why else 'yazarı sen değilsin'}): {tid}", "info")
        stop.wait(random.uniform(1.0, 2.0))   # sayfa açışları arasında da nazik ol

    if streak:
        if found_any and not result["reason"] and not stop.is_set():
            flush_missing()
        else:
            result["not_found"] += len(streak)
    if not result["reason"]:
        result["reason"] = "stopped" if stop.is_set() else "finished"
    if result["reason"] == "finished":
        progress(len(todo), len(todo))


def _run_feed(driver, cfg: Config, known: dict, log: LogFn, on_count: CountFn,
              stop: threading.Event, result: dict, pacer: "_Pacer",
              reload: Callable[[], object]) -> str:
    """Açık sayfadaki akışı (profil sekmesi ya da arama sonucu) yukarıdan aşağı işler.
    'end': akışta işlenecek gönderi kalmadı; 'halt': durdu (neden result['reason']'da
    ya da kullanıcı durdurdu)."""
    stagnant = refreshes = errors = limits = 0
    while not stop.is_set():
        done = result["would_delete"] if cfg.dry_run else result["deleted"]
        if cfg.max_delete and done >= cfg.max_delete:
            result["reason"] = "max_reached"
            log(f"Üst sınıra ulaşıldı ({cfg.max_delete}).", "info")
            return "halt"

        art = _next_article(driver)
        if art is None:
            stagnant = 0 if _scroll(driver, stop) else stagnant + 1
            if stagnant >= cfg.stagnant_limit:
                if cfg.dry_run or refreshes >= 2:
                    return "end"
                refreshes += 1
                log(f"Akışın sonu göründü, kalan var mı diye sayfa yenileniyor ({refreshes}/2)...", "info")
                driver.refresh()
                reload()
                stagnant = 0
            continue

        if not _pace(pacer, cfg, log, stop)[0]:
            return "halt"
        try:
            outcome = _handle_article(driver, art, cfg, stop, known)
            errors = 0
        except StaleElementReferenceException:
            continue
        except (NoSuchWindowException, InvalidSessionIdException):
            result["reason"] = "browser_closed"
            log("Tarayıcı kapatıldı, işlem durduruldu.", "error")
            return "halt"
        except WebDriverException as exc:
            errors += 1
            log(f"Bir gönderi atlandı: {type(exc).__name__}", "error")
            _close_menu(driver)
            _mark_skip(driver, art)
            if errors >= 5:
                result["reason"] = "too_many_errors"
                log("Üst üste 5 hata: X arayüzü değişmiş olabilir. Durduruluyor.", "error")
                return "halt"
            continue

        if outcome == "deleted":
            result["deleted"] += 1
            pacer.note()
            stagnant = refreshes = limits = 0
            on_count(result["deleted"])
            log(f"Silindi. Toplam: {result['deleted']}", "success")
            stop.wait(random.uniform(cfg.min_delay, cfg.max_delay))
        elif outcome == "dry":
            result["would_delete"] += 1
            on_count(result["would_delete"])
            log(f"[deneme] Silinebilir {cfg.kind_word} #{result['would_delete']}", "success")
        elif outcome == "unsure":
            log("Silme onaylandı ama gönderi yerinde kaldı; atlanıyor.", "error")
        elif outcome == "limited":
            limits += 1
            if limits > len(LIMIT_WAITS_MIN):
                result["reason"] = "rate_limited"
                log("X uzun süredir silmeye izin vermiyor. Durduruldu; birkaç saat sonra tekrar başlat.", "error")
                return "halt"
            wait = LIMIT_WAITS_MIN[limits - 1]
            log(f"X silmeyi reddetti (geçici silme sınırı). {wait} dk bekleniyor, sonra devam edilecek.", "error")
            if not _wait_limit(wait, log, stop):
                return "halt"
            driver.refresh()
            reload()
        elif outcome in ("not_reply", "not_post", "unknown"):
            result[outcome] += 1
        else:
            result["skipped"] += 1
    return "halt"


# --- Arama modu: arşivsiz, tarih aralığında ay ay X araması -----------------------

_NO_RESULTS_WORDS = ("sonuç yok", "no results")
_MAIN_TEXT_JS = "const m = document.querySelector('main') || document.body; return (m.innerText || '').slice(0, 4000);"


def month_windows(since: date, until: date) -> list:
    """[since, until] aralığını aylara böler: [(başlangıç, bitiş_hariç), ...] (eskiden yeniye)."""
    out, start = [], since
    while start <= until:
        nxt = (start.replace(day=1) + timedelta(days=32)).replace(day=1)
        out.append((start, min(nxt, until + timedelta(days=1))))
        start = nxt
    return out


def search_query(cfg: Config, start: date, end_excl: date) -> str:
    """X gelişmiş arama sorgusu. until: hariçtir. Tür süzgeci yalnızca aday listesini
    daraltır; asıl karar yine X'in verisiyle (_handle_article) verilir."""
    parts = [f"from:{cfg.username}"]
    if cfg.only_posts:
        parts.append("-filter:replies")
    elif cfg.only_replies and not cfg.mentions_as_replies:
        parts.append("filter:replies")   # @ ile başlayan gönderiler de istenirse süzgeç yok
    parts += [f"since:{start.isoformat()}", f"until:{end_excl.isoformat()}"]
    return " ".join(parts)


def search_url(query: str) -> str:
    return f"https://x.com/search?q={quote(query)}&src=typed_query&f=live"   # f=live: "Son" sekmesi


def _wait_search(driver, stop: threading.Event, timeout: float = 15.0) -> str:
    """Arama sonucunu bekler: 'posts' (gönderi var), 'empty' (X 'sonuç yok' dedi),
    'timeout' (ikisi de görünmedi: yavaş yükleme ya da X sınırı olabilir)."""
    deadline = time.time() + timeout
    while time.time() < deadline and not stop.is_set():
        if _count_articles(driver):
            return "posts"
        try:
            text = (driver.execute_script(_MAIN_TEXT_JS) or "").casefold()
        except WebDriverException:
            text = ""
        if any(w in text for w in _NO_RESULTS_WORDS):
            return "empty"
        stop.wait(0.7)
    return "timeout"


def _run_search(driver, cfg: Config, known: dict, log: LogFn, on_count: CountFn,
                stop: threading.Event, result: dict,
                on_progress: Optional[Callable[[int, int], None]] = None) -> None:
    """Arşivsiz: seçilen tarih aralığını aylara bölüp her ayın X aramasındaki
    tweet'lerini siler."""
    windows = month_windows(cfg.since_day, cfg.until_day)
    progress = on_progress or (lambda done, total: None)
    log(f"Arama modu: {cfg.since} – {cfg.until} (iki gün de dahil), {len(windows)} ay, eskiden yeniye. "
        f"Ör. sorgu: {search_query(cfg, *windows[0])}", "info")
    log("Not: X araması her tweet'i göstermeyebilir; eksiksiz liste için arşiv modu daha güvenilir.", "info")
    pacer = _Pacer(cfg)
    empty: list = []
    for i, (a, b) in enumerate(windows):
        if stop.is_set():
            break
        progress(i, len(windows))
        last = b - timedelta(days=1)
        label = a.strftime("%Y-%m") if a.day == 1 and b.day == 1 else f"{a.isoformat()} – {last.isoformat()}"
        tag = f"[{i + 1}/{len(windows)}] {label}"
        log(f"{tag}: aranıyor...", "info")
        before = {k: result[k] for k in ("deleted", "would_delete", "skipped", "not_reply", "not_post", "unknown")}
        try:
            driver.get(search_url(search_query(cfg, a, b)))
            _bring_to_front(driver)
            state = _wait_search(driver, stop)
            if state == "timeout" and not stop.is_set():
                driver.refresh()          # yavaş yüklendiyse bir kez daha
                state = _wait_search(driver, stop)
        except (NoSuchWindowException, InvalidSessionIdException):
            result["reason"] = "browser_closed"
            log("Tarayıcı kapatıldı, işlem durduruldu.", "error")
            break
        if stop.is_set():
            break
        if state != "posts":
            if state == "timeout":
                empty.append(label)
                toast = _limit_toast(driver)
                log(f"{tag}: arama sonucu yüklenmedi{f' (X: {toast})' if toast else ''}; bu ay atlandı.", "error")
            else:
                log(f"{tag}: tweet yok.", "info")
            continue
        outcome = _run_feed(driver, cfg, known, log, on_count, stop, result, pacer,
                            lambda: _wait_search(driver, stop))
        got = (result["would_delete"] - before["would_delete"]) if cfg.dry_run else (result["deleted"] - before["deleted"])
        left = sum(result[k] - before[k] for k in ("skipped", "not_reply", "not_post", "unknown"))
        log(f"{tag}: {got} {'silinebilir' if cfg.dry_run else 'silindi'}"
            + (f", {left} tanesine dokunulmadı" if left else "") + ".", "success" if got else "info")
        if outcome == "halt":
            break
    else:
        progress(len(windows), len(windows))
        if not result["reason"]:
            result["reason"] = "finished"
    if empty:
        log(f"Sonucu yüklenmeyen aylar: {', '.join(empty)}. Bunları sonra aynı tarihlerle yeniden çalıştırabilirsin.", "info")


def run(cfg: Config, log: LogFn, on_count: Optional[CountFn] = None,
        stop: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[int, int], None]] = None) -> dict:
    """Temizliği çalıştırır. {'deleted', 'would_delete', 'reason'} döner."""
    cfg.validate()
    stop = stop or threading.Event()
    on_count = on_count or (lambda n: None)
    result = {"deleted": 0, "would_delete": 0, "reason": "", "not_reply": 0, "not_post": 0,
              "unknown": 0, "not_found": 0, "skipped": 0}
    url = cfg.profile_url
    driver = None
    proc = None
    known: dict = {}                     # gönderi_id -> yanıt mı (yalnızca --only-replies)
    targets: list = []

    if cfg.archive:
        try:
            tweets = load_archive(cfg.archive)
        except (OSError, ValueError) as exc:
            result["reason"] = "archive_invalid"
            log(f"Arşiv okunamadı: {exc}", "error")
            return result
        known = {t["id"]: is_reply(t, cfg.mentions_as_replies) for t in tweets}   # arşiv: X'in kendi kaydı
        targets, stats = archive_targets(tweets, cfg.only_replies, cfg.only_posts, cfg.mentions_as_replies,
                                         cfg.since_day, cfg.until_day)
        log(f"Arşiv okundu: {stats['toplam']} tweet = {stats['yanıt']} yanıt, {stats['gönderi']} normal gönderi, "
            f"{stats['repost']} repost (repost'lara dokunulmaz). Hedef: {len(targets)} "
            f"{cfg.kind_word}.", "info")
        if cfg.since or cfg.until:
            log(f"Tarih aralığı: {cfg.since or 'en baştan'} – {cfg.until or 'bugüne'} (iki gün de dahil). "
                f"Aralık dışında kalan {stats['tarih dışı']} {cfg.kind_word} atlanıyor.", "info")
        if stats["@"] and cfg.kind != "all":
            if cfg.mentions_as_replies:
                what = "yanıtlarla birlikte silinecek" if cfg.only_replies else "atlanacak"
                log(f"@ ile başlayan {stats['@']} gönderi (X'e göre yanıt değil, ekranda yanıt gibi) yanıt "
                    f"sayılıyor: {what}.", "info")
            else:
                what = "atlanacak" if cfg.only_replies else "silinecek"
                log(f"@ ile başlayan {stats['@']} gönderi normal gönderi sayılıyor: {what}.", "info")
        if not targets:
            result["reason"] = "finished"
            log("Arşivde silinecek tweet yok.", "info")
            return result

    try:
        log(f"Tarayıcı başlatılıyor: {cfg.browser_path or cfg.attach}", "info")
        try:
            if cfg.attach:
                address = cfg.attach
            else:
                proc, address = _launch_normal_browser(cfg)
            driver = _make_driver(cfg, address)
        except WebDriverException as exc:
            result["reason"] = "browser_start_failed"
            _close_launched_browser(None, proc)
            detail = (getattr(exc, "msg", "") or str(exc)).strip().splitlines()[0][:200] if str(exc).strip() else type(exc).__name__
            log(f"Tarayıcı başlatılamadı: {detail}. Bu programın açtığı eski bir tarayıcı penceresi kaldıysa "
                "kapat ve tekrar dene. Tarayıcının kendi günlük profilini (User Data) profil olarak verme: "
                "yeni Chrome/Edge/Brave sürümleri otomasyonu varsayılan profilde engelliyor.", "error")
            return result
        if cfg.kind != "all" and not cfg.archive:
            try:
                driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": _CAPTURE_JS})
            except WebDriverException as exc:
                result["reason"] = "hook_failed"
                log(f"Yanıt tespiti kurulamadı ({type(exc).__name__}); hiçbir şey silinmedi.", "error")
                return result
        if cfg.auth_token:
            try:
                _set_session_cookie(driver, cfg.auth_token)
            except WebDriverException as exc:
                result["reason"] = "cookie_failed"
                log(f"Oturum çerezi tarayıcıya eklenemedi ({type(exc).__name__}).", "error")
                return result
            log("Oturum çerezi tarayıcıya eklendi; giriş ekranı atlanıyor.", "info")
        driver.get(url)
        if not _wait_for_timeline(driver, cfg, url, log, stop):
            result["reason"] = "stopped" if stop.is_set() else "timeline_not_found"
            if not stop.is_set():
                log("Zaman çizelgesi bulunamadı (giriş yapılmamış ya da profil boş olabilir).", "error")
                if cfg.auth_token:
                    log("Verdiğin auth_token geçersiz ya da süresi dolmuş olabilir: normal tarayıcında "
                        "X'e girişli olduğundan emin olup değeri yeniden kopyala.", "error")
            return result
        if cfg.kind != "all" and not cfg.archive and not driver.execute_script(_HOOKED_JS):
            result["reason"] = "hook_failed"
            log("Yanıt tespiti sayfada çalışmıyor; güvenlik için hiçbir şey silinmedi.", "error")
            return result
        log("Zaman çizelgesi hazır."
            + (" YALNIZCA YANITLAR: normal gönderilere dokunulmayacak." if cfg.only_replies else "")
            + (" YALNIZCA GÖNDERİLER: yanıtlara dokunulmayacak." if cfg.only_posts else "")
            + (" DENEME MODU: hiçbir şey silinmeyecek." if cfg.dry_run else ""), "success")

        if cfg.archive:
            _run_archive(driver, cfg, targets, known, log, on_count, stop, result, on_progress)
        elif cfg.search_mode:
            _run_search(driver, cfg, known, log, on_count, stop, result, on_progress)
        else:
            if _run_feed(driver, cfg, known, log, on_count, stop, result, _Pacer(cfg),
                         lambda: _wait_for_timeline(driver, cfg, url, log, stop, timeout=60)) == "end":
                result["reason"] = "finished"
                log("Akışın sonuna ulaşıldı.", "info")

        if stop.is_set() and not result["reason"]:
            result["reason"] = "stopped"

        total = result["would_delete"] if cfg.dry_run else result["deleted"]
        verb = "silinebilir" if cfg.dry_run else "silindi"
        log(f"Bitti: {total} {cfg.kind_word} {verb}.", "success" if total else "info")
        if cfg.archive:
            log(f"Sayfası bulunamayan (büyük ihtimalle zaten silinmiş): {result['not_found']}, "
                f"atlanan: {result['skipped']}.", "info")
        elif cfg.kind != "all":
            other = (f"{result['not_reply']} normal gönderi" if cfg.only_replies
                     else f"{result['not_post']} yanıt")
            log(f"Dokunulmadı: {other}, "
                f"{result['unknown']} yanıt olup olmadığı anlaşılamayan gönderi.", "info")
            if result["unknown"] and not total:
                log("Hiçbir gönderinin yanıt olup olmadığı anlaşılamadı: X arayüzü/verisi "
                    "değişmiş olabilir.", "error")
        if total == 0 and result["reason"] == "finished":
            log("Hiçbir şey bulunamadı. Doğru hesapla giriş yaptığından emin ol.", "info")
        return result

    finally:
        if driver is not None:
            try:
                if cfg.attach:
                    driver.service.stop()   # kullanıcının tarayıcısını kapatma
                else:
                    _close_launched_browser(driver, proc)   # kendi açtığımız pencereyi kapat
                    driver.service.stop()
            except Exception:
                pass
        elif proc is not None:
            _close_launched_browser(None, proc)
