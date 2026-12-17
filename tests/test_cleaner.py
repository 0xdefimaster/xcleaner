import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import cleaner  # noqa: E402
from cleaner import Config, extract_username, is_delete_label  # noqa: E402


@pytest.mark.parametrize("text", ["Delete", "Gönderiyi sil", "Sil", "Löschen", "Supprimer le post"])
def test_delete_labels_match(text):
    assert is_delete_label(text)


@pytest.mark.parametrize("text", ["", "Sessize al", "Mute @someone", "Follow @someone", "Bu gönderiyi bildir"])
def test_other_menu_items_do_not_match(text):
    assert not is_delete_label(text)


def _cfg(tmp_path, **kw):
    browser = tmp_path / "browser"
    browser.write_text("")
    return Config(username="kullanici", browser_path=str(browser), profile_dir=str(tmp_path / "p"), **kw)


def test_validate_strips_at_sign(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.username = "@kullanici"
    cfg.validate()
    assert cfg.username == "kullanici"


@pytest.mark.parametrize("name", ["", "a b", "way_too_long_username_here", "x/../y", "a;b"])
def test_validate_rejects_bad_usernames(tmp_path, name):
    cfg = _cfg(tmp_path)
    cfg.username = name
    with pytest.raises(ValueError):
        cfg.validate()


def test_validate_rejects_missing_browser(tmp_path):
    cfg = Config(username="kullanici", browser_path=str(tmp_path / "yok"))
    with pytest.raises(ValueError):
        cfg.validate()


def test_validate_delay_bounds(tmp_path):
    with pytest.raises(ValueError):
        _cfg(tmp_path, min_delay=0.2).validate()
    with pytest.raises(ValueError):
        _cfg(tmp_path, min_delay=5, max_delay=3).validate()


def test_validate_attach_format(tmp_path):
    Config(username="kullanici", attach="127.0.0.1:9222").validate()
    with pytest.raises(ValueError):
        Config(username="kullanici", attach="127.0.0.1; rm -rf").validate()


@pytest.mark.parametrize("value,expected", [
    ("https://x.com/gasdaoooaqs", "gasdaoooaqs"),
    ("http://www.twitter.com/Abc_1/with_replies?s=20", "Abc_1"),
    ("x.com/abc/", "abc"),
    ("@abc", "abc"),
    ("abc", "abc"),
    ("https://x.com/home", ""),
    ("https://x.com/i/flow/login", ""),
])
def test_extract_username(value, expected):
    assert extract_username(value) == expected


def test_validate_accepts_profile_url(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.username = "https://x.com/gasdaoooaqs"
    cfg.validate()
    assert cfg.username == "gasdaoooaqs"


def test_browser_name_is_resolved(tmp_path, monkeypatch):
    exe = tmp_path / "brave"
    exe.write_text("")
    monkeypatch.setattr(cleaner, "find_browser", lambda name="": str(exe) if name in ("", "brave") else None)
    cfg = Config(username="kullanici", browser_path="Brave", profile_dir=str(tmp_path / "p"))
    cfg.validate()
    assert cfg.browser_path == str(exe)


def test_browser_name_not_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(cleaner, "find_browser", lambda name="": None)
    with pytest.raises(ValueError):
        Config(username="kullanici", browser_path="edge").validate()


class _FakeDriver:
    def __init__(self, cookies, url="https://x.com/"):
        self._cookies, self.current_url, self.gets = cookies, url, []

    def get_cookies(self):
        return self._cookies

    def find_elements(self, *a, **k):
        return []

    def get(self, url):
        self.gets.append(url)


def test_is_logged_in():
    assert cleaner._is_logged_in(_FakeDriver([{"name": "auth_token"}]))
    assert not cleaner._is_logged_in(_FakeDriver([{"name": "guest_id"}]))


def test_wait_does_not_touch_page_while_logged_out():
    import threading
    drv = _FakeDriver([], url="https://x.com/")
    logs = []
    cfg = Config(username="kullanici")
    ok = cleaner._wait_for_timeline(drv, cfg, "https://x.com/kullanici/with_replies",
                                    lambda m, lvl="info": logs.append(m), threading.Event(), timeout=0.1)
    assert ok is False
    assert drv.gets == []          # sayfa yenilenmedi / yönlendirilmedi
    assert any("Giriş yapılmamış" in m for m in logs)


@pytest.mark.parametrize("ident,expected", [
    ("BraveHTML", "brave"), ("ChromeHTML", "chrome"), ("MSEdgeHTM", "edge"),
    ("com.brave.Browser", "brave"), ("com.google.Chrome", "chrome"),
    ("com.microsoft.edgemac", "edge"), ("org.chromium.Chromium", "chromium"),
    ("brave-browser.desktop", "brave"), ("google-chrome.desktop", "chrome"),
    ("microsoft-edge.desktop", "edge"), ("chromium.desktop", "chromium"),
    ("FirefoxURL-308046B0AF4A39CB", None), ("com.apple.safari", None), ("", None),
])
def test_key_from_id(ident, expected):
    assert cleaner._key_from_id(ident) == expected


def test_find_browser_prefers_default(tmp_path, monkeypatch):
    brave, chrome = tmp_path / "brave", tmp_path / "chrome"
    brave.write_text(""); chrome.write_text("")
    monkeypatch.setattr(cleaner, "_browser_candidates",
                        lambda n: [str(brave)] if n == "brave" else [str(chrome)] if n == "chrome" else [])
    monkeypatch.setattr(cleaner, "_default_browser_id", lambda: "ChromeHTML")
    assert cleaner.find_browser() == str(chrome)          # varsayılan Chrome -> Brave'den önce
    monkeypatch.setattr(cleaner, "_default_browser_id", lambda: "FirefoxURL-1")
    assert cleaner.find_browser() == str(brave)           # desteklenmiyorsa sıradaki kurulu olan
    monkeypatch.setattr(cleaner, "_default_browser_id", lambda: "")
    assert cleaner.find_browser() == str(brave)


@pytest.mark.skipif(sys.platform.startswith("win"), reason="sahte tarayıcı betiği POSIX'e özel")
def test_launch_normal_browser_opens_debug_port(tmp_path):
    fake = tmp_path / "fakebrowser"
    fake.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do case "$a" in --remote-debugging-port=*) P="${a#*=}";; esac; done\n'
        f'exec {sys.executable} -c "import socket,sys,time;s=socket.socket();'
        "s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('127.0.0.1',int(sys.argv[1])));"
        's.listen(5);time.sleep(30)" "$P"\n'
    )
    fake.chmod(0o755)
    cfg = Config(username="kullanici", browser_path=str(fake), profile_dir=str(tmp_path / "prof"))
    cfg.validate()
    proc, addr = cleaner._launch_normal_browser(cfg, wait=10)
    try:
        assert addr.startswith("127.0.0.1:")
        assert (tmp_path / "prof").is_dir()
    finally:
        cleaner._close_launched_browser(None, proc)
    assert proc.poll() is not None


@pytest.mark.skipif(sys.platform.startswith("win"), reason="sahte tarayıcı betiği POSIX'e özel")
def test_launch_normal_browser_reports_immediate_exit(tmp_path):
    fake = tmp_path / "fakebrowser"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o755)
    cfg = Config(username="kullanici", browser_path=str(fake), profile_dir=str(tmp_path / "prof"))
    cfg.validate()
    with pytest.raises(cleaner.WebDriverException):
        cleaner._launch_normal_browser(cfg, wait=5)


# --- --only-replies -------------------------------------------------------
# MOCK veri: X GraphQL yanıtının yalnızca sınıflandırmanın baktığı alanlarını
# taklit eden elle yazılmış örnek. Gerçek X verisi değildir.

def _tweet(rid, reply_to=None, **extra):
    legacy = {"full_text": "x", "conversation_id_str": rid, **extra}
    if reply_to is not None:
        legacy["in_reply_to_status_id_str"] = reply_to
    return {"__typename": "Tweet", "rest_id": rid, "legacy": legacy}


MOCK_TIMELINE = {"data": {"user": {"result": {"timeline": {"instructions": [{"entries": [
    {"content": {"itemContent": {"tweet_results": {"result": _tweet("100")}}}},
    {"content": {"items": [
        {"item": {"itemContent": {"tweet_results": {"result": _tweet("200")}}}},
        {"item": {"itemContent": {"tweet_results": {"result": {
            **_tweet("201", reply_to="200"),
            "core": {"user_results": {"result": {"rest_id": "42", "legacy": {"screen_name": "kullanici"}}}},
        }}}}},
    ]}},
    {"content": {"itemContent": {"tweet_results": {"result": {
        **_tweet("300", reply_to=None),
        "quoted_status_result": {"result": _tweet("301", reply_to="9")},
    }}}}},
    {"content": {"itemContent": {"tweet_results": {"result": _tweet("400", reply_to=None, in_reply_to_status_id_str=None)}}}},
]}]}}}}}


def test_classify_tweets_marks_replies():
    known = cleaner.classify_tweets(MOCK_TIMELINE)
    assert known == {"100": False, "200": False, "201": True, "300": False, "301": True, "400": False}


def test_classify_tweets_ignores_user_objects():
    assert "42" not in cleaner.classify_tweets(MOCK_TIMELINE)


def test_classify_tweets_accumulates():
    known = {"1": True}
    cleaner.classify_tweets({"x": [_tweet("2", reply_to="1")]}, known)
    assert known == {"1": True, "2": True}


@pytest.mark.parametrize("href,expected", [
    ("/kullanici/status/1234567890", "1234567890"),
    ("/kullanici/status/123?s=20", "123"),
    ("https://x.com/kullanici/status/55/photo/1", "55"),
    ("/kullanici", None),
    ("", None),
    (None, None),
])
def test_status_id_from_href(href, expected):
    assert cleaner.status_id_from_href(href) == expected


class _ReplyFakeDriver:
    """MOCK sürücü: yalnızca _handle_article'ın yanıt kontrolü için."""

    def __init__(self, author, href, buf):
        self.author, self.href, self.buf, self.calls = author, href, buf, []

    def execute_script(self, js, *args):
        self.calls.append(js)
        if js == cleaner._AUTHOR_JS:
            return self.author
        if js == cleaner._STATUS_HREF_JS:
            return self.href
        if js == cleaner._DRAIN_JS:
            out, self.buf = self.buf, []
            return out
        return None

    def find_element(self, *a, **k):  # menüye ulaşılırsa test başarısız olmalı
        raise AssertionError("normal gönderi / bilinmeyen gönderi için menü açılmamalı")


def _only_replies_cfg():
    return Config(username="kullanici", only_replies=True)


def test_only_replies_leaves_normal_posts():
    import json
    import threading
    drv = _ReplyFakeDriver("/kullanici", "/kullanici/status/100", [json.dumps(MOCK_TIMELINE)])
    assert cleaner._handle_article(drv, object(), _only_replies_cfg(), threading.Event(), {}) == "not_reply"


def test_only_replies_leaves_unknown_posts():
    import threading
    drv = _ReplyFakeDriver("/kullanici", "/kullanici/status/999", [])
    assert cleaner._handle_article(drv, object(), _only_replies_cfg(), threading.Event(), {}) == "unknown"


def test_only_replies_skips_when_author_unreadable():
    import threading
    drv = _ReplyFakeDriver(None, "/kullanici/status/201", [])
    assert cleaner._handle_article(drv, object(), _only_replies_cfg(), threading.Event(), {"201": True}) == "unknown"


# --- --archive ------------------------------------------------------------
# MOCK arşiv: X arşivindeki data/tweets.js biçimini taklit eden elle yazılmış
# örnek. Gerçek bir hesabın verisi değildir.
import json as _json  # noqa: E402
import threading as _threading  # noqa: E402

MOCK_ARCHIVE = [
    {"tweet": {"id_str": "300", "full_text": "normal gönderi", "in_reply_to_status_id_str": None}},
    {"tweet": {"id_str": "120", "full_text": "@a yanıt", "in_reply_to_status_id_str": "5",
               "in_reply_to_screen_name": "a"}},
    {"tweet": {"id_str": "250", "full_text": "RT @b: repost", "in_reply_to_status_id_str": None}},
    {"tweet": {"id_str": "1000", "full_text": "thread devamı", "in_reply_to_status_id_str": "300",
               "in_reply_to_screen_name": "kullanici"}},
    {"tweet": {"id_str": "99", "full_text": "eski yanıt", "in_reply_to_status_id_str": "1"}},
]


def _archive_text(items, part="part0"):
    return f"window.YTD.tweets.{part} = " + _json.dumps(items, ensure_ascii=False)


def test_parse_archive_js():
    tweets = cleaner.parse_archive_js("\ufeff" + _archive_text(MOCK_ARCHIVE))
    by_id = {t["id"]: t for t in tweets}
    assert set(by_id) == {"300", "120", "250", "1000", "99"}
    assert by_id["120"]["reply_to"] == "5" and by_id["120"]["reply_to_user"] == "a"
    assert by_id["300"]["reply_to"] is None
    assert by_id["250"]["retweet"] is True


def test_parse_archive_js_accepts_unwrapped_items():
    tweets = cleaner.parse_archive_js(_archive_text([{"id_str": "7", "in_reply_to_status_id_str": "1"}]))
    assert tweets == [{"id": "7", "reply_to": "1", "reply_to_user": "", "retweet": False, "mention_start": False, "created_at": ""}]


@pytest.mark.parametrize("text", ["", "{}", "var x = 1", "window.YTD.tweets.part0 = {}"])
def test_parse_archive_js_rejects_other_files(text):
    with pytest.raises(ValueError):
        cleaner.parse_archive_js(text)


def test_archive_targets_only_replies_oldest_first():
    ids, stats = cleaner.archive_targets(cleaner.parse_archive_js(_archive_text(MOCK_ARCHIVE)), True)
    assert ids == ["99", "120", "1000"]          # sayısal sıra (metin sırası değil), repost yok
    assert stats == {"toplam": 5, "yanıt": 3, "repost": 1, "gönderi": 1, "@": 0, "tarih dışı": 0}


def test_archive_targets_all_skips_reposts():
    ids, _ = cleaner.archive_targets(cleaner.parse_archive_js(_archive_text(MOCK_ARCHIVE)), False)
    assert ids == ["99", "120", "300", "1000"]


def test_find_and_load_archive_folder_with_parts(tmp_path):
    data = tmp_path / "arsiv" / "data"
    data.mkdir(parents=True)
    (data / "tweets.js").write_text(_archive_text(MOCK_ARCHIVE[:3]), encoding="utf-8")
    (data / "tweets-part1.js").write_text(_archive_text(MOCK_ARCHIVE[3:], "part1"), encoding="utf-8")
    (data / "like.js").write_text("window.YTD.like.part0 = []", encoding="utf-8")
    files = cleaner.find_archive_files(str(tmp_path / "arsiv"))
    assert [os.path.basename(f) for f in files] == ["tweets-part1.js", "tweets.js"]
    assert len(cleaner.load_archive(str(tmp_path / "arsiv"))) == 5
    assert cleaner.find_archive_files(str(data / "tweets.js")) == [str(data / "tweets.js")]
    assert cleaner.find_archive_files(str(tmp_path / "yok")) == []


def test_validate_archive(tmp_path):
    f = tmp_path / "tweets.js"
    f.write_text(_archive_text(MOCK_ARCHIVE), encoding="utf-8")
    cfg = _cfg(tmp_path, archive=str(f))
    cfg.validate()
    assert cfg.progress_file == str(tmp_path / cleaner.PROGRESS_NAME)
    with pytest.raises(ValueError):
        _cfg(tmp_path, archive=str(tmp_path / "yok.js")).validate()


def test_progress_roundtrip(tmp_path):
    p = str(tmp_path / "ilerleme.txt")
    assert cleaner.load_progress(p) == set()
    cleaner._record(p, ["1", "2"], "yok")
    cleaner._record(p, ["3"], "silindi")
    assert cleaner.load_progress(p) == {"1", "2", "3"}


def _archive_run(tmp_path, monkeypatch, present, targets, dry=False, max_delete=0, progress=None,
                 handle=None, logs=None, retry_missing=False):
    """MOCK sürücüyle _run_archive: `present` sayfada bulunan ID'ler."""
    opened, handled = [], []
    monkeypatch.setattr(cleaner, "_open_status",
                        lambda d, c, tid, s, timeout=12.0: (opened.append(tid), tid if tid in present else None)[1])
    monkeypatch.setattr(cleaner, "_handle_article", handle or (
                        lambda d, art, c, s, known=None, why=None, tid=None: (handled.append(art), "dry" if c.dry_run else "deleted")[1]))
    monkeypatch.setattr(cleaner, "_wait_for_timeline", lambda *a, **k: True)
    monkeypatch.setattr(cleaner.random, "uniform", lambda a, b: 0)

    monkeypatch.setattr(cleaner, "_settle", lambda *a, **k: None)

    class D:
        def get(self, url):
            pass

        def execute_script(self, *a):
            return None

    cfg = Config(username="kullanici", only_replies=True, dry_run=dry, max_delete=max_delete,
                 progress_file=progress or str(tmp_path / "ilerleme.txt"), retry_missing=retry_missing)
    result = {"deleted": 0, "would_delete": 0, "reason": "", "not_reply": 0, "not_post": 0, "unknown": 0,
              "not_found": 0, "skipped": 0}
    cleaner._run_archive(D(), cfg, targets, {},
                         (lambda m, s="info": logs.append(m)) if logs is not None else (lambda m, s="info": None),
                         lambda n: None, _threading.Event(), result)
    return result, opened, handled, cfg.progress_file


def test_archive_run_deletes_and_records(tmp_path, monkeypatch):
    res, opened, handled, prog = _archive_run(tmp_path, monkeypatch, {"1", "3"}, ["1", "2", "3"])
    assert handled == ["1", "3"] and res["deleted"] == 2 and res["not_found"] == 1
    assert res["reason"] == "finished"
    assert open(prog).read().splitlines() == ["1 silindi", "2 yok", "3 silindi"]


def test_archive_run_resumes_from_progress(tmp_path, monkeypatch):
    prog = tmp_path / "ilerleme.txt"
    prog.write_text("1 silindi\n2 yok\n")
    res, opened, _, _ = _archive_run(tmp_path, monkeypatch, {"3"}, ["1", "2", "3"], progress=str(prog))
    assert opened == ["3"] and res["deleted"] == 1


def test_archive_run_stops_if_nothing_is_ever_found(tmp_path, monkeypatch):
    targets = [str(i) for i in range(1, 50)]
    res, opened, handled, prog = _archive_run(tmp_path, monkeypatch, set(), targets)
    assert res["reason"] == "archive_not_found"
    assert len(opened) == cleaner.MISSING_STREAK and handled == []
    assert not os.path.exists(prog)              # hiçbir şey "yok" diye kaydedilmedi


def test_archive_run_dry_run_writes_no_progress(tmp_path, monkeypatch):
    res, _, handled, prog = _archive_run(tmp_path, monkeypatch, {"1", "2"}, ["1", "2"], dry=True)
    assert res["would_delete"] == 2 and res["deleted"] == 0
    assert not os.path.exists(prog)


def test_archive_run_respects_max(tmp_path, monkeypatch):
    res, _, handled, _ = _archive_run(tmp_path, monkeypatch, {"1", "2", "3"}, ["1", "2", "3"], max_delete=2)
    assert res["deleted"] == 2 and res["reason"] == "max_reached"


def test_arsiv_say_prints_only_counts(tmp_path, capsys):
    import arsiv_say
    items = [dict(i) for i in MOCK_ARCHIVE]
    items[1] = {"tweet": {**MOCK_ARCHIVE[1]["tweet"], "created_at": "Wed Oct 10 20:19:24 +0000 2018"}}
    (tmp_path / "tweets.js").write_text(_archive_text(items), encoding="utf-8")
    assert arsiv_say.main(["arsiv_say.py", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Yanıt               : 3" in out and "Repost              : 1" in out
    assert "kendi tweet'ine (thread devamı, arşivde duran): 1" in out
    assert "hedef: 3 yanıt" in out and "2018" in out
    for secret in ("normal gönderi", "eski yanıt", "@a", "kullanici", "1000"):
        assert secret not in out                 # metin, kullanıcı adı, ID yazılmaz


# --- --cookie-login -------------------------------------------------------
FAKE_TOKEN = "0123456789abcdef0123456789abcdef01234567"   # MOCK, gerçek bir çerez değil


def test_auth_token_validated_and_hidden(tmp_path):
    cfg = _cfg(tmp_path, auth_token=f'  "{FAKE_TOKEN}" ')
    cfg.validate()
    assert cfg.auth_token == FAKE_TOKEN
    assert FAKE_TOKEN not in repr(cfg)           # günlüğe/ekrana sızmasın


@pytest.mark.parametrize("bad", ["auth_token=abc", "kısa", "abc def 0123456789abcdef", "a" * 300])
def test_auth_token_rejects_garbage(tmp_path, bad):
    with pytest.raises(ValueError):
        _cfg(tmp_path, auth_token=bad).validate()


def test_set_session_cookie_uses_cdp():
    calls = []

    class D:
        def execute_cdp_cmd(self, cmd, params):
            calls.append((cmd, params))

    cleaner._set_session_cookie(D(), FAKE_TOKEN)
    (cmd, params), = calls
    assert cmd == "Network.setCookie"
    assert params["name"] == "auth_token" and params["value"] == FAKE_TOKEN
    assert params["domain"] == ".x.com" and params["secure"] and params["httpOnly"]


def test_cli_token_problem_never_echoes_token():
    import cli
    assert cli.token_problem(FAKE_TOKEN) == ""
    assert "Ctrl+V" in cli.token_problem("\x16")
    assert "boş" in cli.token_problem("   ")
    msg = cli.token_problem("auth_token=" + FAKE_TOKEN)
    assert "uzunluk: 51" in msg and "karakter: 2" in msg and FAKE_TOKEN not in msg


def test_archive_run_logs_every_tweet(tmp_path, monkeypatch):
    logs = []
    monkeypatch.setattr(cleaner, "_open_status", lambda d, c, tid, s, timeout=12.0: tid if tid != "2" else None)
    monkeypatch.setattr(cleaner, "_handle_article", lambda d, art, c, s, known=None, why=None, tid=None: "dry")
    monkeypatch.setattr(cleaner.random, "uniform", lambda a, b: 0)
    cfg = Config(username="kullanici", only_replies=True, dry_run=True, progress_file=str(tmp_path / "p.txt"))
    result = {"deleted": 0, "would_delete": 0, "reason": "", "not_reply": 0, "unknown": 0,
              "not_found": 0, "skipped": 0}
    targets = [str(i) for i in range(1, 13)]
    monkeypatch.setattr(cleaner, "_settle", lambda *a, **k: None)

    class D:
        def execute_script(self, *a):
            return None

    cleaner._run_archive(D(), cfg, targets, {}, lambda m, s="info": logs.append(m), lambda n: None,
                         _threading.Event(), result)
    assert sum("Açılıyor" in m for m in logs) == 12
    assert any(m.startswith("[2/12] Sayfada bulunamadı") for m in logs)
    assert any(m.startswith("İlerleme: 10/12 bakıldı") for m in logs)


@pytest.mark.parametrize("sec,expected", [(5, "5 sn"), (125, "2 dk 5 sn"), (3 * 3600 + 7 * 60, "3 sa 7 dk")])
def test_fmt_dur(sec, expected):
    assert cleaner._fmt_dur(sec) == expected


class _TabsDriver:
    """MOCK: iki sekmeli tarayıcı; gönderiler yalnızca ikinci sekmede."""

    def __init__(self, articles_by_tab, urls):
        self.articles, self.urls, self.cur = articles_by_tab, urls, "A"
        outer = self

        class _S:
            def window(self, h):
                outer.cur = h
        self.switch_to = _S()

    window_handles = property(lambda self: list(self.articles))
    current_window_handle = property(lambda self: self.cur)
    current_url = property(lambda self: self.urls[self.cur])

    def find_elements(self, *a, **k):
        return [object()] * self.articles[self.cur]

    def execute_script(self, js, *a):
        if js == cleaner._COUNT_ARTICLES_JS:
            return self.articles[self.cur]
        return None

    def get_cookies(self):
        return [{"name": "auth_token"}]


def test_find_timeline_tab_switches_to_tab_with_posts():
    d = _TabsDriver({"A": 0, "B": 3}, {"A": "about:blank", "B": "https://x.com/kullanici/with_replies"})
    assert cleaner._find_timeline_tab(d) is True and d.cur == "B"


def test_find_timeline_tab_stays_when_nothing_found():
    d = _TabsDriver({"A": 0, "B": 0}, {"A": "https://x.com/kullanici", "B": "about:blank"})
    assert cleaner._find_timeline_tab(d) is False and d.cur == "A"


def test_wait_for_timeline_finds_other_tab():
    d = _TabsDriver({"A": 0, "B": 2}, {"A": "https://x.com/kullanici/with_replies", "B": "https://x.com/kullanici"})
    ok = cleaner._wait_for_timeline(d, Config(username="kullanici"), "https://x.com/kullanici/with_replies",
                                    lambda m, lvl="info": None, _threading.Event(), timeout=1)
    assert ok is True and d.cur == "B"


def test_describe_tabs_has_no_secrets():
    d = _TabsDriver({"A": 0, "B": 0}, {"A": "https://x.com/kullanici/with_replies?x=1", "B": "about:blank"})
    assert cleaner._describe_tabs(d) == ("sekme sayısı: 2, baktığım sekme: x.com/kullanici/with_replies, "
                                         "gördüğüm gönderi: 0")


def test_describe_tabs_about_blank():
    d = _TabsDriver({"A": 0}, {"A": "about:blank"})
    assert "baktığım sekme: about:blank" in cleaner._describe_tabs(d)


# --- data-testid'siz X (Aralık 2026) ---------------------------------------
# Kullanıcının tarayıcısında X sayfasında data-testid kalmadığı görüldü
# (primaryColumn=0, tweet=0, caret=0, article=15). Aşağıdaki JS seçicileri
# tests/mock_x_status_page.html (MOCK, gerçek X HTML'i değil) ile gerçek
# Chromium'da uçtan uca denendi; burada yalnızca yapısal kontroller var.

def test_selectors_have_testid_free_fallbacks():
    assert "main" in cleaner._ROOT_JS
    assert "aria-haspopup" in cleaner._CARET_JS and "right" in cleaner._CARET_JS   # sağ üstteki ⋯ önce
    assert "alertdialog" in cleaner._CONFIRM_JS
    assert "/status/" in cleaner._AUTHOR_JS


def test_find_confirm_picks_delete_button():
    class B:
        def __init__(self, t):
            self.text = t

    class D:
        def execute_script(self, js, *a):
            assert js == cleaner._CONFIRM_JS
            return [B("İptal"), B("Sil")]

    assert cleaner._find_confirm(D()).text == "Sil"


def test_archive_run_retries_after_redraw(tmp_path, monkeypatch):
    """Sayfa yeniden çizilince (ilk denemede menü kaybolur) bir kez daha denenir."""
    calls = []

    def handle(d, art, c, s, known=None, why=None, tid=None):
        calls.append(art)
        if len(calls) == 1:
            why.append(cleaner.SKIP_NO_DELETE + " (görülen menüler: Bağlantıyı kopyala)")
            return "skipped"
        return "dry"

    monkeypatch.setattr(cleaner, "_open_status", lambda d, c, tid, s, timeout=12.0: "eski")
    monkeypatch.setattr(cleaner, "_handle_article", handle)
    monkeypatch.setattr(cleaner, "_settle", lambda *a, **k: None)
    monkeypatch.setattr(cleaner, "_close_menu", lambda d: None)
    monkeypatch.setattr(cleaner.random, "uniform", lambda a, b: 0)

    class D:
        def execute_script(self, js, *a):
            return "taze" if js == cleaner._FIND_STATUS_JS else None

    cfg = Config(username="kullanici", only_replies=True, dry_run=True, progress_file=str(tmp_path / "p.txt"))
    result = {"deleted": 0, "would_delete": 0, "reason": "", "not_reply": 0, "unknown": 0,
              "not_found": 0, "skipped": 0}
    cleaner._run_archive(D(), cfg, ["1"], {}, lambda m, s="info": None, lambda n: None,
                         _threading.Event(), result)
    assert calls == ["taze", "taze"] and result["would_delete"] == 1 and result["skipped"] == 0


def test_archive_run_does_not_retry_foreign_author(tmp_path, monkeypatch):
    calls = []

    def handle(d, art, c, s, known=None, why=None, tid=None):
        calls.append(art)
        why.append("yazarı sen değilsin")
        return "skipped"

    monkeypatch.setattr(cleaner, "_open_status", lambda d, c, tid, s, timeout=12.0: "a")
    monkeypatch.setattr(cleaner, "_handle_article", handle)
    monkeypatch.setattr(cleaner, "_settle", lambda *a, **k: None)
    monkeypatch.setattr(cleaner.random, "uniform", lambda a, b: 0)

    class D:
        def execute_script(self, *a):
            return None

    cfg = Config(username="kullanici", only_replies=True, dry_run=True, progress_file=str(tmp_path / "p.txt"))
    result = {"deleted": 0, "would_delete": 0, "reason": "", "not_reply": 0, "unknown": 0,
              "not_found": 0, "skipped": 0}
    cleaner._run_archive(D(), cfg, ["1"], {}, lambda m, s="info": None, lambda n: None,
                         _threading.Event(), result)
    assert len(calls) == 1 and result["skipped"] == 1


# --- X silme sınırı, yalnızca gönderiler, arayüz özeti (hepsi MOCK veri) ---------

@pytest.mark.parametrize("text", [
    "Bir sorun oluştu. Gönderinizi bir dakika sonra tekrar deneyin.",
    "Something went wrong, but don't fret — let's give it another shot.",
    "You are over the daily limit for sending posts. Try again later.",
])
def test_limit_text_matches_x_errors(text):
    assert cleaner.is_limit_text(text)


@pytest.mark.parametrize("text", ["Gönderin silindi", "Your post was deleted", "Bağlantı kopyalandı", ""])
def test_limit_text_ignores_normal_toasts(text):
    assert not cleaner.is_limit_text(text)


def _limited_then(outcomes):
    seq = list(outcomes)

    def handle(d, art, c, s, known=None, why=None, tid=None):
        out = seq.pop(0) if seq else "deleted"
        if out == "limited" and why is not None:
            why.append("Bir sorun oluştu. Bir dakika sonra tekrar deneyin.")
        return out
    return handle


def test_archive_run_waits_and_retries_same_tweet_on_limit(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(cleaner, "_wait_limit", lambda m, log, stop: (waits.append(m), True)[1])
    logs = []
    res, opened, _, prog = _archive_run(tmp_path, monkeypatch, {"1", "2"}, ["1", "2"],
                                        handle=_limited_then(["deleted", "limited", "limited", "deleted"]), logs=logs)
    assert opened == ["1", "2", "2", "2"]            # aynı tweet bekledikten sonra yeniden denendi
    assert waits == [1, 3]                           # artan bekleme
    assert res["deleted"] == 2 and res["reason"] == "finished"
    assert open(prog).read().splitlines() == ["1 silindi", "2 silindi"]
    assert any("sınır" in m for m in logs)


def test_archive_run_limit_resets_after_success(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(cleaner, "_wait_limit", lambda m, log, stop: (waits.append(m), True)[1])
    _archive_run(tmp_path, monkeypatch, {"1", "2"}, ["1", "2"],
                 handle=_limited_then(["limited", "deleted", "limited", "deleted"]))
    assert waits == [1, 1]


def test_archive_run_gives_up_after_long_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(cleaner, "_wait_limit", lambda m, log, stop: True)
    res, opened, _, prog = _archive_run(tmp_path, monkeypatch, {"1", "2"}, ["1", "2"],
                                        handle=_limited_then(["limited"] * 50))
    assert res["reason"] == "rate_limited" and res["deleted"] == 0
    assert opened == ["1"] * (len(cleaner.LIMIT_WAITS_MIN) + 1)
    assert not os.path.exists(prog)                  # silinmeyen hiçbir şey kaydedilmedi


def test_archive_run_unsure_streak_counts_as_limit(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(cleaner, "_wait_limit", lambda m, log, stop: (waits.append(m), True)[1])
    ids = ["1", "2", "3", "4"]
    res, opened, _, prog = _archive_run(tmp_path, monkeypatch, set(ids), ids,
                                        handle=_limited_then(["unsure"] * cleaner.UNSURE_STREAK + ["deleted"] * 5))
    assert waits == [1]
    assert opened == ["1", "2", "3", "3", "4"]
    assert open(prog).read().splitlines() == ["3 silindi", "4 silindi"]   # "unsure" olanlar kaydedilmez


def test_archive_run_stop_during_limit_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(cleaner, "_wait_limit", lambda m, log, stop: False)
    res, opened, _, prog = _archive_run(tmp_path, monkeypatch, {"1", "2"}, ["1", "2"],
                                        handle=_limited_then(["limited"]))
    assert opened == ["1"] and res["deleted"] == 0 and not os.path.exists(prog)


def test_wait_limit_logs_every_minute(monkeypatch):
    logs = []

    class Ev:
        def wait(self, t):
            return False

        def is_set(self):
            return False
    assert cleaner._wait_limit(3, lambda m, s="info": logs.append(m), Ev()) is True
    assert logs == ["Bekleniyor... kalan 2 dk.", "Bekleniyor... kalan 1 dk."]


def test_archive_run_retry_missing(tmp_path, monkeypatch):
    prog = tmp_path / "ilerleme.txt"
    prog.write_text("1 silindi\n2 yok\n")
    _, opened, _, _ = _archive_run(tmp_path, monkeypatch, {"2", "3"}, ["1", "2", "3"], progress=str(prog))
    assert opened == ["3"]
    prog.write_text("1 silindi\n2 yok\n")
    _, opened, _, _ = _archive_run(tmp_path, monkeypatch, {"2", "3"}, ["1", "2", "3"], progress=str(prog),
                                   retry_missing=True)
    assert opened == ["2", "3"]


def test_load_progress_retry_missing_keeps_later_deleted(tmp_path):
    p = str(tmp_path / "ilerleme.txt")
    cleaner._record(p, ["1"], "yok")
    cleaner._record(p, ["1", "2"], "silindi")
    cleaner._record(p, ["3"], "yok")
    assert cleaner.load_progress(p, retry_missing=True) == {"1", "2"}


def test_archive_targets_only_posts():
    tweets = cleaner.parse_archive_js("window.YTD.tweets.part0 = " + _json.dumps(MOCK_ARCHIVE))
    ids, _ = cleaner.archive_targets(tweets, only_replies=False, only_posts=True)
    assert ids == ["300"]                            # yanıtlar ve repost hariç


def test_config_rejects_both_kinds(tmp_path):
    import sys as _sys
    cfg = Config(username="kullanici", browser_path=_sys.executable, only_replies=True, only_posts=True)
    with pytest.raises(ValueError):
        cfg.validate()
    assert Config(username="a", only_posts=True).kind == "posts"
    assert Config(username="a").kind == "all"


def test_only_posts_leaves_replies():
    drv = _ReplyFakeDriver("/kullanici", "/kullanici/status/201", [])
    cfg = Config(username="kullanici", only_posts=True)
    assert cleaner._handle_article(drv, object(), cfg, _threading.Event(), {"201": True}) == "not_post"


def test_archive_summary_counts_only(tmp_path):
    from archive import archive_summary
    f = tmp_path / "tweets.js"
    f.write_text("window.YTD.tweets.part0 = " + _json.dumps(MOCK_ARCHIVE), encoding="utf-8")
    (tmp_path / "xcleaner_ilerleme.txt").write_text("99 yok\n99 silindi\n120 yok\n")
    d = archive_summary(str(f))
    assert d["toplam"] == 5 and d["repost"] == 1
    assert d["yanıt"] == {"toplam": 3, "silindi": 1, "yok": 1, "kalan": 1}
    assert d["gönderi"] == {"toplam": 1, "silindi": 0, "yok": 0, "kalan": 1}
    assert "eski yanıt" not in _json.dumps(d, ensure_ascii=False)


# --- hız sınırı (MOCK zaman) ---------------------------------------------------

@pytest.mark.parametrize("text,expected", [("50/20", (50, 20.0)), (" 30 / 15 ", (30, 15.0)),
                                           ("0", (0, 20.0)), ("kapalı", (0, 20.0)), ("10/2,5", (10, 2.5))])
def test_parse_rate(text, expected):
    assert cleaner.parse_rate(text) == expected


@pytest.mark.parametrize("text", ["50", "abc", "50/", "-1/20"])
def test_parse_rate_rejects(text):
    with pytest.raises(ValueError):
        cleaner.parse_rate(text)


def test_pacer_sliding_window(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cleaner.time, "time", lambda: now[0])
    p = cleaner._Pacer(Config(username="a", window_max=3, window_min=10))
    for _ in range(3):
        assert p.wait_needed() == 0
        p.note()
        now[0] += 60
    assert p.wait_needed() == pytest.approx(10 * 60 - 180)   # ilk silme 10 dk dolunca açılır
    now[0] = 1000.0 + 600
    assert p.wait_needed() == 0
    assert cleaner._Pacer(Config(username="a", dry_run=True)).wait_needed() == 0
    assert cleaner._Pacer(Config(username="a", window_max=0)).per_item() == 0


def test_archive_run_paces_deletes(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(cleaner, "_pace", lambda pacer, cfg, log, stop: (waits.append(len(pacer.times)), (True, 0.0))[1])
    res, _, _, _ = _archive_run(tmp_path, monkeypatch, {"1", "2", "3"}, ["1", "2", "3"])
    assert res["deleted"] == 3 and waits == [0, 1, 2]       # her tweet'ten önce sınır kontrol edildi


def test_pace_waits_and_logs(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(cleaner.time, "time", lambda: now[0])

    class Ev:
        def wait(self, t):
            now[0] += t
            return False

        def is_set(self):
            return False
    cfg = Config(username="a", window_max=1, window_min=3)
    p = cleaner._Pacer(cfg)
    p.note()
    logs = []
    ok, waited = cleaner._pace(p, cfg, lambda m, s="info": logs.append(m), Ev())
    assert ok and waited == pytest.approx(180)
    assert "Hız sınırı" in logs[0] and logs[1:] == ["Bekleniyor... kalan 2 dk 0 sn.", "Bekleniyor... kalan 1 dk 0 sn."]


def test_profile_url_matches_kind():
    assert Config(username="ad", only_posts=True).profile_url == "https://x.com/ad"
    assert Config(username="ad", only_replies=True).profile_url == "https://x.com/ad/with_replies"
    assert Config(username="ad").profile_url == "https://x.com/ad/with_replies"


def test_parse_archive_marks_mention_start():
    tweets = cleaner.parse_archive_js('window.YTD.tweets.part0 = [{"tweet": {"id_str": "1", "full_text": " @a MOCK"}},'
                                      ' {"tweet": {"id_str": "2", "full_text": "MOCK @a"}}]')
    assert [t["mention_start"] for t in tweets] == [True, False]


# --- "@ad ..." ile başlayan gönderiler (MOCK) -------------------------------------
MOCK_MENTIONS = [
    {"tweet": {"id_str": "1", "full_text": "normal MOCK"}},
    {"tweet": {"id_str": "2", "full_text": "@biri MOCK anma"}},                     # X'e göre gönderi
    {"tweet": {"id_str": "3", "full_text": "@biri MOCK yanıt", "in_reply_to_status_id_str": "9"}},
]


def test_mentions_as_replies_in_archive_targets():
    tw = cleaner.parse_archive_js(_archive_text(MOCK_MENTIONS))
    assert cleaner.archive_targets(tw, False, True, mentions_as_replies=True)[0] == ["1"]
    assert cleaner.archive_targets(tw, True, False, mentions_as_replies=True)[0] == ["2", "3"]
    assert cleaner.archive_targets(tw, False, True, mentions_as_replies=False)[0] == ["1", "2"]
    assert cleaner.archive_targets(tw, True, False, mentions_as_replies=False)[0] == ["3"]
    assert cleaner.archive_targets(tw, True, False)[1]["@"] == 1


def test_classify_tweets_mentions_as_replies():
    payload = {"a": [{"rest_id": "5", "legacy": {"full_text": "@x MOCK", "in_reply_to_status_id_str": None}},
                     {"rest_id": "6", "legacy": {"full_text": "MOCK", "in_reply_to_status_id_str": None}}]}
    assert cleaner.classify_tweets(payload) == {"5": False, "6": False}
    assert cleaner.classify_tweets(payload, mentions_as_replies=True) == {"5": True, "6": False}


def test_archive_summary_mentions(tmp_path):
    from archive import archive_summary
    f = tmp_path / "tweets.js"
    f.write_text(_archive_text(MOCK_MENTIONS), encoding="utf-8")
    d = archive_summary(str(f))
    assert d["@"] == 1 and d["yanıt"]["toplam"] == 2 and d["gönderi"]["toplam"] == 1
    d = archive_summary(str(f), mentions_as_replies=False)
    assert d["yanıt"]["toplam"] == 1 and d["gönderi"]["toplam"] == 2


# --- tarih aralığı ve arama modu (MOCK) -------------------------------------------
from datetime import date as _date  # noqa: E402


def test_month_windows_clips_to_range():
    w = cleaner.month_windows(_date(2022, 1, 15), _date(2022, 3, 10))
    assert w == [(_date(2022, 1, 15), _date(2022, 2, 1)), (_date(2022, 2, 1), _date(2022, 3, 1)),
                 (_date(2022, 3, 1), _date(2022, 3, 11))]       # until: hariç, son gün dahil
    assert cleaner.month_windows(_date(2022, 12, 1), _date(2022, 12, 31)) == [(_date(2022, 12, 1), _date(2023, 1, 1))]


def test_search_query_by_kind():
    a, b = _date(2022, 1, 1), _date(2022, 2, 1)
    q = lambda **k: cleaner.search_query(Config(username="ad", **k), a, b)
    assert q(only_posts=True) == "from:ad -filter:replies since:2022-01-01 until:2022-02-01"
    assert q(only_replies=True, mentions_as_replies=False) == "from:ad filter:replies since:2022-01-01 until:2022-02-01"
    assert q(only_replies=True) == "from:ad since:2022-01-01 until:2022-02-01"    # @ ile başlayanlar için süzgeç yok
    assert "f=live" in cleaner.search_url(q()) and "from%3Aad" in cleaner.search_url(q())


def test_config_dates(tmp_path):
    import sys as _sys
    c = Config(username="ad", browser_path=_sys.executable, since="2022-01-01")
    c.validate()
    assert c.search_mode and c.until == _date.today().isoformat()
    for bad in (dict(since="2022-13-01"), dict(since="2023-01-01", until="2022-01-01"), dict(until="2022-01-01")):
        with pytest.raises(ValueError):
            Config(username="ad", browser_path=_sys.executable, **bad).validate()


def test_archive_targets_date_range():
    tw = cleaner.parse_archive_js(_archive_text([
        {"tweet": {"id_str": "1", "full_text": "MOCK", "created_at": "Mon Jan 10 10:00:00 +0000 2022"}},
        {"tweet": {"id_str": "2", "full_text": "MOCK", "created_at": "Tue Mar 01 10:00:00 +0000 2022"}},
        {"tweet": {"id_str": "3", "full_text": "MOCK"}},                       # tarihsiz
    ]))
    ids, st = cleaner.archive_targets(tw, False, True, since=_date(2022, 1, 1), until=_date(2022, 1, 31))
    assert ids == ["1"] and st["tarih dışı"] == 2
    assert cleaner.archive_targets(tw, False, True)[0] == ["1", "2", "3"]   # aralık yoksa hepsi


def test_run_search_walks_months(monkeypatch):
    opened, feeds = [], []

    class D:
        def get(self, url):
            opened.append(url)

        def refresh(self):
            opened.append("refresh")

        def execute_script(self, *a):
            return None

        def execute_cdp_cmd(self, *a):
            return None
    states = {"2022-01": "posts", "2022-02": "empty", "2022-03": "timeout"}

    def wait_search(d, stop, timeout=15.0):
        from urllib.parse import unquote
        m = unquote([u for u in opened if u != "refresh"][-1]).split("since:")[1][:7]
        return states[m]

    def feed(d, cfg, known, log, on_count, stop, result, pacer, reload):
        feeds.append(1)
        result["deleted"] += 2
        return "end"
    monkeypatch.setattr(cleaner, "_wait_search", wait_search)
    monkeypatch.setattr(cleaner, "_run_feed", feed)
    logs = []
    cfg = Config(username="ad", only_posts=True, since="2022-01-01", until="2022-03-31")
    result = {"deleted": 0, "would_delete": 0, "reason": "", "not_reply": 0, "not_post": 0, "unknown": 0,
              "not_found": 0, "skipped": 0}
    cleaner._run_search(D(), cfg, {}, lambda m, s="info": logs.append(m), lambda n: None, _threading.Event(), result)
    assert len(feeds) == 1 and result["deleted"] == 2 and result["reason"] == "finished"
    assert opened.count("refresh") == 1                      # yüklenmeyen ay bir kez yenilendi
    assert any("2022-02: tweet yok" in m for m in logs)
    assert any("Sonucu yüklenmeyen aylar: 2022-03" in m for m in logs)
