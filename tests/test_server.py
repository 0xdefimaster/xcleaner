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
