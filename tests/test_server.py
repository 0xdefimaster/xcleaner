import os
import sys

from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import server  # noqa: E402

client = TestClient(server.app)


def test_index_is_served():
    assert client.get("/").status_code == 200


def test_start_rejects_foreign_origin():
    r = client.post("/start", data={"username": "abc"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_start_validates_input():
    r = client.post("/start", data={"username": "bad name!", "browser_path": sys.executable})
    assert r.status_code == 400


def test_start_accepts_valid_config():
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable, "dry_run": "true"})
    assert r.status_code == 200 and "job_id" in r.json()


def test_no_cors_headers():
    r = client.get("/", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in r.headers


def test_start_accepts_only_replies():
    server.jobs.clear()
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable,
                                    "dry_run": "true", "only_replies": "true"})
    assert r.status_code == 200
    assert server.jobs[r.json()["job_id"]].cfg.only_replies is True


def test_start_archive_path(tmp_path):
    server.jobs.clear()
    f = tmp_path / "tweets.js"
    f.write_text('window.YTD.tweets.part0 = [{"tweet": {"id_str": "1", "in_reply_to_status_id_str": "2"}}]')  # MOCK
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable, "dry_run": "true",
                                    "only_replies": "true", "archive": str(f)})
    assert r.status_code == 200
    assert server.jobs[r.json()["job_id"]].cfg.archive == str(f)
    server.jobs.clear()
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable,
                                    "archive": str(tmp_path / "yok.js")})
    assert r.status_code == 400


def test_start_kind_posts():
    server.jobs.clear()
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable,
                                    "dry_run": "true", "kind": "posts"})
    assert r.status_code == 200
    cfg = server.jobs[r.json()["job_id"]].cfg
    assert cfg.only_posts is True and cfg.only_replies is False
    server.jobs.clear()
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable, "kind": "hepsi!"})
    assert r.status_code == 400


def test_archive_info_returns_counts(tmp_path):
    f = tmp_path / "tweets.js"
    f.write_text('window.YTD.tweets.part0 = [{"tweet": {"id_str": "1", "full_text": "MOCK gizli metin", '
                 '"in_reply_to_status_id_str": "2"}}, {"tweet": {"id_str": "3", "full_text": "MOCK"}}]')
    r = client.post("/archive-info", data={"archive": str(f)})
    assert r.status_code == 200
    d = r.json()
    assert d["yanıt"]["kalan"] == 1 and d["gönderi"]["kalan"] == 1
    assert "gizli" not in r.text and '"1"' not in r.text
    assert client.post("/archive-info", data={"archive": str(tmp_path / "yok.js")}).status_code == 400
    assert client.post("/archive-info", data={"archive": str(f)},
                       headers={"Origin": "https://evil.example"}).status_code == 403


def test_start_dates_and_archive_info_range(tmp_path):
    server.jobs.clear()
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable, "dry_run": "true",
                                    "kind": "posts", "since": "2022-01-01", "until": "2022-06-30"})
    assert r.status_code == 200
    cfg = server.jobs[r.json()["job_id"]].cfg
    assert cfg.search_mode and cfg.since == "2022-01-01"
    server.jobs.clear()
    r = client.post("/start", data={"username": "abc", "browser_path": sys.executable,
                                    "since": "2023-01-01", "until": "2022-01-01"})
    assert r.status_code == 400
    f = tmp_path / "tweets.js"
    f.write_text('window.YTD.tweets.part0 = [{"tweet": {"id_str": "1", "full_text": "MOCK", '
                 '"created_at": "Mon Jan 10 10:00:00 +0000 2022"}}, {"tweet": {"id_str": "2", "full_text": "MOCK", '
                 '"created_at": "Mon Jan 10 10:00:00 +0000 2023"}}]')
    d = client.post("/archive-info", data={"archive": str(f), "since": "2022-01-01", "until": "2022-12-31"}).json()
    assert d["toplam"] == 1
    assert client.post("/archive-info", data={"archive": str(f), "since": "bozuk"}).status_code == 400
