"""V3 P2：LogStore、日志接口、SSE 实时推送、指标分组（用 Crawlo 1.8 统计夹具）与趋势。"""
import asyncio
import gzip
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from conftest import API, auth

FIXTURES = Path(__file__).parent / "fixtures"
STATS_RECORD = json.loads((FIXTURES / "crawlo18_stats_record.json").read_text(encoding="utf-8"))
SUCCESS_LOG = (FIXTURES / "crawlo18_success.log").read_text(encoding="utf-8")
ERRORS_LOG = (FIXTURES / "crawlo18_run_errors.log").read_text(encoding="utf-8")

T0 = datetime(2026, 3, 5, 10, 0, 0)


def _line(i, level="INFO", ts="2026-03-05 10:00:00"):
    return f"{ts},{i % 1000:03d} - [demo] - {level}: message {i}"


def _write_run(db_session, user, spider, *, stats=None, status="success", created_at=T0, **kw):
    from app.models import DeployMode, TaskInstance, TaskStatus
    started_at = kw.pop("started_at", created_at)
    finished_at = kw.pop("finished_at", created_at + timedelta(seconds=10))
    duration = kw.pop("duration", 10)
    run = TaskInstance(
        team_id=spider["team_id"], project_id=spider["project_id"], spider_id=spider["id"],
        spider_name=spider["name"], status=TaskStatus(status), deploy_mode=DeployMode.AGENT,
        created_at=created_at, started_at=started_at, finished_at=finished_at,
        duration=duration, trigger="manual", **kw,
    )
    if stats is not None:
        run.stats = stats
    db_session.add(run)
    db_session.commit()
    return run


# ==================== LogStore ====================

def test_log_store_path_append_overlap_truncate(upload_dir, monkeypatch):
    from app.core.config import settings
    from app.services.log_store import LogOffsetError, LocalLogStore

    store = LocalLogStore()
    created = datetime(2026, 7, 9, 12, 0, 0)
    r = store.append(42, "w0", 0, b"hello\n", created_at=created)
    assert (r.next_offset, r.truncated, r.written) == (6, False, 6)
    assert store.relative_path(42, "w0", created_at=created) == "202607/run_42/w0.log"
    assert (upload_dir / "logs" / "202607" / "run_42" / "w0.log").read_bytes() == b"hello\n"
    # 整块重发 / 部分重叠 / 空洞
    assert store.append(42, "w0", 0, b"hello\n", created_at=created).next_offset == 6
    r = store.append(42, "w0", 3, b"lo world\n", created_at=created)   # 前 3 字节 "lo\n" 重叠
    assert (r.next_offset, r.written) == (12, 6)
    assert store.read(42, "w0", 0, 100, created_at=created) == b"hello\nworld\n"
    with pytest.raises(LogOffsetError) as e:
        store.append(42, "w0", 20, b"x", created_at=created)
    assert e.value.expected == 12
    # 偏移读取 / size / open_stream
    assert store.read(42, "w0", 6, 5, created_at=created) == b"world"
    assert store.size(42, "w0", created_at=created) == 12
    assert b"".join(store.open_stream(42, "w0", 6, chunk_size=2, created_at=created)) == b"world\n"
    # 单运行（所有 worker 合计）上限：超出丢弃并写一次截断标记，逻辑 offset 照常前进（与 v1 一致）
    monkeypatch.setattr(settings, "AGENT_RUN_LOG_MAX_BYTES", 16)
    r = store.append(42, "w0", 12, b"abcdefgh\n", created_at=created)
    assert r.truncated and r.next_offset == 21 and r.written == 4
    r = store.append(42, "w0", 21, b"ijkl\n", created_at=created)
    assert r.truncated and r.next_offset == 26 and r.written == 0
    raw = store.read(42, "w0", 0, 1000, created_at=created)
    assert raw.startswith(b"hello\nworld\nabcd") and raw.count("已丢弃".encode()) == 1
    assert len(raw) < 200 and store.is_truncated(42, "w0", created_at=created)
    # 第二个 worker 也受同一运行上限约束
    assert store.append(42, "w1", 0, b"more\n", created_at=created).truncated


def test_log_store_gzip_transparent(upload_dir):
    from app.services.log_store import LocalLogStore

    store = LocalLogStore()
    created = datetime(2026, 8, 1)
    body = b"".join(_line(i).encode() + b"\n" for i in range(500))
    store.append(7, "w0", 0, body, created_at=created)
    assert store.compress(7, created_at=created) == 1
    path = upload_dir / "logs" / "202608" / "run_7" / "w0.log.gz"
    assert path.exists() and not (upload_dir / "logs" / "202608" / "run_7" / "w0.log").exists()
    # 透明读取：size / read / open_stream / read_block 都是未压缩字节
    assert store.size(7, "w0", created_at=created) == len(body)
    assert store.read(7, "w0", 100, 50, created_at=created) == body[100:150]
    assert b"".join(store.open_stream(7, "w0", 0, created_at=created)) == body
    assert store.locate(7, "w0", created_at=created)[1] is True
    # 压缩后再追加：先解压回普通文件
    r = store.append(7, "w0", len(body), b"tail\n", created_at=created)
    assert r.next_offset == len(body) + 5
    assert store.read(7, "w0", len(body), 10, created_at=created) == b"tail\n"
    assert not path.exists()


def test_log_store_legacy_path_readonly_compat(upload_dir):
    from app.services.log_store import LocalLogStore

    store = LocalLogStore()
    created = datetime(2026, 1, 2)
    legacy = upload_dir / "_task_logs" / "task_99.log"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("old line 1\nold line 2\n", encoding="utf-8")
    # 新路径没有文件时回退旧路径（当作 w0，只读）
    assert store.workers(99, created_at=created) == ["w0"]
    assert store.size(99, "w0", created_at=created) == len(legacy.read_bytes())
    assert store.read(99, "w0", 0, 1000, created_at=created) == legacy.read_bytes()
    assert store.locate(99, "w0", created_at=created)[0] == legacy
    # 升级后继续追加（offset 接续旧路径内容）：旧文件迁到新路径，之后只读新路径
    old_size = len(legacy.read_bytes())
    store.append(99, "w0", old_size, b"new line\n", created_at=created)
    assert store.read(99, "w0", 0, 1000, created_at=created) == legacy.read_bytes() + b"new line\n"
    # 新路径已有文件时不再读旧路径（即使旧文件不同）
    legacy.write_bytes(b"stale\n")
    assert store.read(99, "w0", 0, 1000, created_at=created).endswith(b"new line\n")


def test_log_store_migrates_legacy_on_append_and_workers(upload_dir):
    from app.services.log_store import LocalLogStore

    store = LocalLogStore()
    created = datetime(2026, 2, 1)
    legacy = upload_dir / "_task_logs" / "task_55.log"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(b"abc")
    r = store.append(55, "w0", 3, b"def", created_at=created)
    assert r.next_offset == 6
    new_plain = upload_dir / "logs" / "202602" / "run_55" / "w0.log"
    assert new_plain.read_bytes() == b"abcdef"
    store.append(55, "w10", 0, b"x\n", created_at=created)
    store.append(55, "w2", 0, b"y\n", created_at=created)
    assert store.workers(55, created_at=created) == ["w0", "w2", "w10"]


def test_log_store_invalid_worker(upload_dir):
    from app.services.log_store import get_log_store, valid_worker
    with pytest.raises(ValueError):
        valid_worker("../etc")
    assert get_log_store().read(123456, "w0", created_at=T0) == b""


# ==================== 日志查询（服务端流式扫描） ====================

@pytest.fixture
def seeded_store(upload_dir):
    from app.services.log_store import get_log_store
    store = get_log_store()
    created = datetime(2026, 4, 1)
    lines = []
    for i in range(300):
        level = "ERROR" if i % 50 == 0 else ("WARNING" if i % 10 == 0 else "INFO")
        lines.append(_line(i, level))
        if i == 50:
            lines += ["Traceback (most recent call last):", "  File \"x.py\", line 1", "ValueError: boom"]
    store.append(1, "w0", 0, ("\n".join(lines) + "\n").encode(), created_at=created)
    store.append(1, "w1", 0, (_line(999, "WARNING") + "\n").encode(), created_at=created)
    return store, created


def test_query_paging_filter_before_limit(seeded_store):
    from app.services.log_query import query_logs

    store, created = seeded_store
    # 从尾部读 5 条：最后一行来自合并视图
    page = query_logs(store, 1, created_at=created, worker="w0", limit=5)
    assert [ln["text"] for ln in page["lines"]][-1].endswith("message 299")
    assert page["eof"] is True and page["bof"] is False
    # 向前翻页无重无漏
    seen = [ln["text"] for ln in page["lines"]]
    offset = page["start_offset"]
    while not page["bof"]:
        page = query_logs(store, 1, created_at=created, worker="w0", offset=offset, direction="backward", limit=7)
        seen = [ln["text"] for ln in page["lines"]] + seen
        offset = page["start_offset"]
    assert len(seen) == 303 and len(set(seen)) == 303
    assert seen[0].endswith("message 0")
    # 级别过滤先于截取：limit=3 每次只取 ERROR，能拿到最早一页里全部 6 条 ERROR
    got = []
    offset = None
    for _ in range(50):
        p = query_logs(store, 1, created_at=created, worker="w0", offset=offset, direction="backward",
                       limit=3, level="ERROR")
        got = [ln["text"] for ln in p["lines"]] + got
        if p["bof"]:
            break
        offset = p["start_offset"]
    errs = [t for t in got if " - ERROR: " in t]
    assert len(errs) == 6 and all("ERROR" in t for t in errs)
    # 续行继承上一条带级别行的级别（Traceback 属于前面的 ERROR 行）
    assert any("ValueError: boom" in t for t in got)
    # 关键词 + 级别（不区分大小写）
    p = query_logs(store, 1, created_at=created, worker="w0", limit=100, q=_line(29).upper(), level="INFO")
    assert [ln["text"] for ln in p["lines"]] == [_line(29)]
    # 向前读
    p = query_logs(store, 1, created_at=created, worker="w0", offset=0, direction="forward", limit=2, level="ERROR")
    assert [ln["text"] for ln in p["lines"]] == [_line(0, "ERROR"), _line(50, "ERROR")] and p["eof"] is False
    p2 = query_logs(store, 1, created_at=created, worker="w0", offset=p["next_offset"], direction="forward",
                    limit=1, level="ERROR")
    # message 50 之后的 Traceback 续行继承 ERROR 级别
    assert [ln["text"] for ln in p2["lines"]] == ["Traceback (most recent call last):"]
    with pytest.raises(ValueError):
        query_logs(store, 1, created_at=created, level="LOUD")
    with pytest.raises(ValueError):
        query_logs(store, 1, created_at=created, worker="w0", offset="abc")


def test_query_does_not_return_partial_line_when_not_final(seeded_store):
    from app.services.log_query import query_logs

    store, created = seeded_store
    size = store.size(1, "w0", created_at=created)
    store.append(1, "w0", size, b"2026-03-05 10:09:00,000 - [demo] - INFO: partial", created_at=created)
    p = query_logs(store, 1, created_at=created, worker="w0", limit=1, final=False)
    assert p["lines"][-1]["text"].endswith("message 299")
    p = query_logs(store, 1, created_at=created, worker="w0", limit=1, final=True)
    assert p["lines"][-1]["text"].endswith("partial")


def test_query_merged_view_pages_by_timestamp(seeded_store):
    from app.services.log_query import query_logs

    store, created = seeded_store
    all_lines = []
    offset = None
    bof = False
    while not bof:
        p = query_logs(store, 1, created_at=created, worker="all", offset=offset, direction="backward", limit=7)
        all_lines = p["lines"] + all_lines
        offset = p["start_offset"]
        bof = p["bof"]
    assert len(all_lines) == 304
    keys = [(ln["ts"], ln["worker"], ln["offset"]) for ln in all_lines]
    assert keys == sorted(keys)
    assert {ln["worker"] for ln in all_lines} == {"w0", "w1"}
    # 游标是不透明字符串，行上的 offset 也可作倒读游标
    mid = all_lines[100]
    p = query_logs(store, 1, created_at=created, worker="all", offset=mid["offset"], direction="backward", limit=3)
    assert [ln["offset"] for ln in p["lines"]] == [ln["offset"] for ln in all_lines[97:100]]


def test_query_gzip_backward(seeded_store):
    from app.services.log_query import query_logs

    store, created = seeded_store
    store.compress(1, created_at=created)
    assert store.is_gzip(1, "w0", created_at=created)
    p = query_logs(store, 1, created_at=created, worker="w0", limit=3, level="ERROR")
    assert [ln["text"] for ln in p["lines"]].pop().endswith("message 250")
    assert p["size"] == len(store.read(1, "w0", 0, 1 << 24, created_at=created))


def test_download_stream_merged_labels_and_gzip(seeded_store):
    from app.services.log_query import download_stream, gzip_stream

    store, created = seeded_store
    stream, name = download_stream(store, 1, "all", created_at=created)
    body = gzip.decompress(b"".join(stream)).decode()
    assert name == "run_1.log.gz"
    rows = body.splitlines()
    assert len(rows) == 304
    assert rows[-1] == "[w1] " + _line(999, "WARNING")
    assert any(r.startswith("[w0] ") for r in rows)
    stream, name = download_stream(store, 1, "w0", created_at=created)
    assert name == "run_1_w0.log.gz"
    assert len(gzip.decompress(b"".join(stream)).decode().splitlines()) == 303
    assert b"".join(gzip_stream([b"a" * 10] * 10)) and gzip.decompress(b"".join(gzip_stream([b"a" * 10] * 10))) == b"a" * 100


# ==================== 日志接口 ====================

def test_logs_api_paging_filters_download(client, admin_token, db_session, make_spider, upload_dir):
    from app.services.log_store import get_log_store
    store = get_log_store()
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0)
    created = T0
    lines = "\n".join(_line(i, "ERROR" if i % 100 == 0 else "INFO") for i in range(1000)) + "\n"
    store.append(run.id, "w0", 0, lines.encode(), created_at=created)
    store.append(run.id, "w1", 0, _line(5000, "WARNING", "2026-03-05 10:00:01").encode() + b"\n", created_at=created)
    h = auth(admin_token)

    # 从尾部读（唯一 worker 默认）
    data = client.get(f"{API}/runs/{run.id}/logs", params={"worker": "w0", "limit": 3}, headers=h).json()
    assert [ln["text"] for ln in data["lines"]] == [_line(997), _line(998), _line(999)]
    assert data["worker"] == "w0" and data["workers"] == ["w0", "w1"] and data["eof"] is True

    # 级别过滤先于截取
    data = client.get(f"{API}/runs/{run.id}/logs", params={"worker": "w0", "limit": 2, "level": "ERROR"}, headers=h).json()
    assert [ln["text"] for ln in data["lines"]] == [_line(800, "ERROR"), _line(900, "ERROR")]
    data = client.get(f"{API}/runs/{run.id}/logs",
                      params={"worker": "w0", "limit": 2, "level": "ERROR", "offset": data["start_offset"],
                              "direction": "backward"}, headers=h).json()
    assert [ln["text"] for ln in data["lines"]] == [_line(600, "ERROR"), _line(700, "ERROR")]

    # 关键词
    data = client.get(f"{API}/runs/{run.id}/logs", params={"worker": "w0", "q": "MESSAGE 123", "limit": 10}, headers=h).json()
    assert [ln["text"] for ln in data["lines"]] == [_line(123)]

    # 合并视图：多路归并，行带 worker 归属
    data = client.get(f"{API}/runs/{run.id}/logs", params={"worker": "all", "limit": 3}, headers=h).json()
    assert data["worker"] == "all" and len(data["lines"]) == 3
    assert {ln["worker"] for ln in data["lines"]} == {"w0", "w1"}
    # 继续往前翻不重不漏
    seen = [ln["text"] for ln in data["lines"]]
    off = data["start_offset"]
    for _ in range(200):
        p = client.get(f"{API}/runs/{run.id}/logs",
                       params={"worker": "all", "limit": 500, "offset": off, "direction": "backward"}, headers=h).json()
        seen = [ln["text"] for ln in p["lines"]] + seen
        off = p["start_offset"]
        if p["bof"]:
            break
    assert len(seen) == 1001 and len(set(seen)) == 1001

    # 422：未知级别 / 坏游标
    assert client.get(f"{API}/runs/{run.id}/logs", params={"level": "LOUD"}, headers=h).status_code == 422
    assert client.get(f"{API}/runs/{run.id}/logs", params={"worker": "w0", "offset": "x"}, headers=h).status_code == 422

    # 下载：流式 gzip；合并视图带 worker 标签
    r = client.get(f"{API}/runs/{run.id}/logs/download", params={"worker": "w0"}, headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/gzip"
    assert 'filename="run_%d_w0.log.gz"' % run.id in r.headers["content-disposition"]
    assert lines.encode() == gzip.decompress(r.content)
    r = client.get(f"{API}/runs/{run.id}/logs/download", params={"worker": "all"}, headers=h)
    body = gzip.decompress(r.content).decode()
    assert body.splitlines()[-2:] == ["[w0] " + _line(999), "[w1] " + _line(5000, "WARNING", "2026-03-05 10:00:01")]

    # 权限：未登录取 401；别的团队 404（见 test_access_control）
    assert client.get(f"{API}/runs/{run.id}/logs").status_code == 401
    assert client.get(f"{API}/runs/{run.id}/logs/download").status_code == 401
    assert client.get(f"{API}/runs/999999/logs", headers=h).status_code == 404


def test_logs_api_legacy_path_still_served(client, admin_token, db_session, make_spider, upload_dir):
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0)
    legacy = upload_dir / "_task_logs" / f"task_{run.id}.log"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(_line(1) + "\n" + _line(2, "ERROR") + "\n", encoding="utf-8")
    h = auth(admin_token)
    data = client.get(f"{API}/runs/{run.id}/logs", headers=h).json()
    assert [ln["text"] for ln in data["lines"]] == [_line(1), _line(2, "ERROR")]
    assert data["size"] == len(legacy.read_bytes())
    # 旧接口转调 LogStore
    old = client.get(f"{API}/execution/tasks/{run.id}/logs", params={"tail": 10, "level": "ERROR"}, headers=h).json()
    assert old["logs"] == _line(2, "ERROR")


def test_logs_api_backward_pagination_from_old_endpoint(client, admin_token, db_session, make_spider, upload_dir):
    from app.services.log_store import get_log_store
    store = get_log_store()
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0)
    store.append(run.id, "w0", 0, ("\n".join(_line(i) for i in range(50)) + "\n").encode(), created_at=T0)
    h = auth(admin_token)
    old = client.get(f"{API}/execution/tasks/{run.id}/logs", params={"tail": 3}, headers=h).json()
    assert old["total_lines"] == 3 and old["logs"].split("\n") == [_line(47), _line(48), _line(49)]


# ==================== SSE ====================

def _events(text):
    """把 SSE 文本解析成 [(event, data)]；忽略注释行"""
    out = []
    for block in text.split("\n\n"):
        ev, data = None, None
        for row in block.splitlines():
            if row.startswith("event: "):
                ev = row[7:]
            elif row.startswith("data: "):
                data = json.loads(row[6:])
        if ev:
            out.append((ev, data))
    return out


def test_sse_terminal_emits_status_logs_end(client, admin_token, db_session, make_spider, upload_dir):
    from app.services.log_store import get_log_store
    store = get_log_store()
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0, items=3, requests=5, responses=4, errors=0)
    store.append(run.id, "w0", 0, (_line(1) + "\n" + _line(2) + "\n").encode(), created_at=T0)
    store.append(run.id, "w1", 0, (_line(3) + "\n").encode(), created_at=T0)
    with client.stream("GET", f"{API}/runs/{run.id}/events", params={"offset": "0"}, headers=auth(admin_token)) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        text = "".join(resp.iter_text())
    events = _events(text)
    kinds = [e for e, _ in events]
    assert kinds[0] == "status" and kinds[-1] == "end"
    assert "stats" in kinds and kinds.count("log") == 2
    logs = [d for e, d in events if e == "log"]
    assert {d["worker"] for d in logs} == {"w0", "w1"}
    assert events[-1][1] == {"status": "success"}
    assert ": connected" in text


def test_sse_requires_auth(client, db_session, make_spider):
    spider = make_spider()
    run = _write_run(db_session, None, spider)
    assert client.get(f"{API}/runs/{run.id}/events").status_code == 401
    assert client.get(f"{API}/runs/{run.id}/events", headers=auth("bad")).status_code == 401


def test_sse_streams_increments_and_status_changes(client, admin_token, db_session, make_spider, upload_dir, monkeypatch):
    import threading
    import time as _time

    from app.core.config import settings
    from app.services.log_store import get_log_store
    monkeypatch.setattr(settings, "RUN_EVENTS_POLL_SECONDS", 0.02)
    monkeypatch.setattr(settings, "RUN_EVENTS_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(settings, "RUN_EVENTS_MAX_SECONDS", 10)
    store = get_log_store()
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0, status="pending")

    def writer():
        _time.sleep(0.15)
        from app.core.database import SessionLocal
        from app.models import TaskInstance, TaskStatus
        db = SessionLocal()
        try:
            store.append(run.id, "w0", 0, (_line(1) + "\n").encode(), created_at=T0)
            r = db.get(TaskInstance, run.id)
            r.status = TaskStatus.RUNNING
            r.started_at = T0
            db.commit()
            _time.sleep(0.15)
            store.append(run.id, "w0", store.size(run.id, "w0", created_at=T0), (_line(2) + "\n").encode(), created_at=T0)
            r = db.get(TaskInstance, run.id)
            r.status = TaskStatus.SUCCESS
            r.finished_at = T0 + timedelta(seconds=5)
            r.items = 1
            db.commit()
        finally:
            db.close()


    t = threading.Thread(target=writer, daemon=True)
    t.start()
    with client.stream("GET", f"{API}/runs/{run.id}/events", headers=auth(admin_token)) as resp:
        text = "".join(resp.iter_text())
    t.join(timeout=3)
    events = _events(text)
    kinds = [e for e, _ in events]
    assert "log" in kinds and "end" in kinds
    log_texts = [ln["text"] for e, d in events if e == "log" for ln in d["lines"]]
    assert log_texts == [_line(1), _line(2)]
    statuses = [d["status"] for e, d in events if e == "status"]
    assert statuses[0] == "pending" and statuses[-1] == "success" and "running" in statuses
    assert any(d.get("items") == 1 for e, d in events if e == "stats")
    assert events[-1] == ("end", {"status": "success"})
    assert ": ping" in text


def test_sse_stops_when_client_disconnects(db_session, make_spider, upload_dir, monkeypatch):
    """客户端断开即停止：is_disconnected 为真后生成器退出，不再读取"""
    from app.api.v1.run_logs import _event_stream
    from app.core.config import settings
    from app.services.log_store import get_log_store
    monkeypatch.setattr(settings, "RUN_EVENTS_POLL_SECONDS", 0.01)
    monkeypatch.setattr(settings, "RUN_EVENTS_MAX_SECONDS", 30)
    store = get_log_store()
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0, status="running")
    store.append(run.id, "w0", 0, (_line(1) + "\n").encode(), created_at=T0)

    class FakeRequest:
        def __init__(self):
            self.calls = 0

        async def is_disconnected(self):
            self.calls += 1
            return self.calls >= 2

    req = FakeRequest()

    async def collect():
        out = []
        async for chunk in _event_stream(req, run.id, None, "0"):
            out.append(chunk)
        return out

    chunks = asyncio.run(collect())
    text = "".join(chunks)
    assert "event: status" in text and "event: log" in text and "event: end" not in text
    assert req.calls >= 2


def test_sse_ws_route_removed(client):
    assert client.get("/ws/tasks/1").status_code == 404
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/tasks/1"):
            pass


# ==================== 指标 ====================

def test_metrics_from_crawlo18_stats_fixture():
    from app.services.run_metrics import metrics_from_stats

    m = metrics_from_stats(STATS_RECORD)
    assert m["source"] == "crawlo_stats"
    assert m["result"]["reason"] == "finished"
    assert m["result"]["items"] == 11 and m["result"]["elapsed_seconds"] == 10.11
    assert m["result"]["items_per_minute"] == 65.3
    assert m["requests"] == {"scheduled": 12, "responses": 11, "bytes": 2505, "retries": 3,
                             "max_concurrency": 4, "concurrency_limit": 8, "concurrency_utilization": 50.0}
    assert m["status_codes"]["codes"] == {"200": 5, "404": 6}
    assert m["status_codes"]["classes"] == {"2xx": 5, "4xx": 6}
    assert (m["status_codes"]["success"], m["status_codes"]["error"]) == (5, 6)
    assert m["download_errors"]["total"] == 1 and m["download_errors"]["failed_urls"] == 1
    assert m["download_errors"]["by_type"] == {"DownloadError": 1}
    assert m["download_errors"]["retries_by_error"] == {"DownloadError": 4}
    assert m["dedup_filter"]["new"] == 11 and m["dedup_filter"]["filtered"] == 1
    assert m["dedup_filter"]["ignored"] == 6 and m["dedup_filter"]["ignored_by_status"] == {"404": 6}
    assert list(m["dedup_filter"]["ignored_by_reason"]) == ["response filtered: 状态码 404 不在允许列表中 - 404"]
    assert m["queue"] == {"size": 0, "backlog": 0, "pending": 0, "enqueue_dropped": None, "ack_failures": None}
    assert m["spider_exceptions"] == {"total": 1, "by_type": {"ValueError": 1}}
    assert m["health"]["eventloop_lag_ms"]["p50"] == pytest.approx(0.0804997980594635)
    assert m["health"]["error_rate"] == round(6 / 11, 6)
    assert m["storage"]["total_written"] == 11
    assert m["storage"]["pipelines"] == {"json": {"items_written": 11}}
    # 1.7 的 crawlo: 前缀兼容；空统计返回 None
    assert metrics_from_stats({}) is None and metrics_from_stats(None) is None
    assert metrics_from_stats({"crawlo:item_successful_count": 4})["result"]["items"] == 4


def test_run_detail_metrics_compare_timeline_and_trend(client, admin_token, db_session, make_spider, upload_dir):
    spider = make_spider()
    prev_stats = dict(STATS_RECORD["stats"])
    prev = _write_run(db_session, None, spider, stats=prev_stats, status="success", created_at=T0,
                      requests=12, responses=11, items=11, errors=1, duration=10.11)
    cur_stats = dict(STATS_RECORD["stats"])
    cur_stats.update({"item_successful_count": 22, "response_status_code/200": 16})
    cur = _write_run(db_session, None, spider, stats=cur_stats, status="success", created_at=T0 + timedelta(hours=1),
                     requests=12, responses=22, items=22, errors=6, duration=20.22,
                     queued_at=T0, claimed_at=T0 + timedelta(seconds=1), started_at=T0 + timedelta(seconds=2))
    # 中间一次失败运行不参与"上次成功运行"的对比
    _write_run(db_session, None, spider, status="failed", created_at=T0 + timedelta(minutes=30))
    h = auth(admin_token)

    detail = client.get(f"{API}/runs/{cur.id}", headers=h).json()
    assert detail["metrics"]["source"] == "crawlo_stats"
    assert detail["metrics"]["result"]["items"] == 22 and detail["metrics"]["status_codes"]["codes"]["200"] == 16
    cmp = detail["compare"]
    assert cmp["previous_run_id"] == prev.id
    assert cmp["items"] == {"current": 22, "previous": 11, "delta": 11, "ratio": 1.0}
    assert cmp["duration"]["delta"] == pytest.approx(10.11) and cmp["duration"]["ratio"] == 1.0
    assert cmp["error_rate"]["current"] == round(6 / 12, 6)
    assert cmp["error_rate"]["previous"] == round(1 / 12, 6)
    assert [t["key"] for t in detail["timeline"]] == ["queued", "claimed", "running", "finished"]
    assert detail["timeline"][1]["at"] and detail["timeline"][3]["at"]
    # 第一次成功运行没有对比
    first = client.get(f"{API}/runs/{prev.id}", headers=h).json()
    assert first["compare"] is None

    trend = client.get(f"{API}/spiders/{spider['id']}/runs/trend", params={"limit": 30}, headers=h).json()
    assert [t["run_id"] for t in trend["items"]] == sorted(t["run_id"] for t in trend["items"])
    by_id = {t["run_id"]: t for t in trend["items"]}
    assert by_id[cur.id]["items"] == 22 and by_id[cur.id]["duration"] == 20.22
    assert by_id[prev.id]["status"] == "success"
    limited = client.get(f"{API}/spiders/{spider['id']}/runs/trend", params={"limit": 1}, headers=h).json()
    assert [t["run_id"] for t in limited["items"]] == [max(by_id)]  # 最近一次（中间那次失败运行）


def test_run_detail_legacy_metrics_from_log_parse_and_columns(client, admin_token, db_session, make_spider, upload_dir):
    spider = make_spider()
    legacy = _write_run(db_session, None, spider, status="success", created_at=T0, items=0, pages_crawled=0,
                        duration=2.5, requests=4, responses=4, errors=0, finish_reason="finished")
    # 旧执行器写入旧路径的日志（含 Crawlo 1.8 的 stats 字典）
    p = upload_dir / "_task_logs" / f"task_{legacy.id}.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(SUCCESS_LOG, encoding="utf-8")
    h = auth(admin_token)
    m = client.get(f"{API}/runs/{legacy.id}", headers=h).json()["metrics"]
    assert m["source"] == "log_parse" and m["result"]["items"] == 3 and m["requests"]["responses"] == 4
    assert m["result"]["reason"] == "finished"
    # 没有任何日志 / 统计：退回冗余列
    bare = _write_run(db_session, None, spider, status="failed", created_at=T0, items_scraped=7, pages_crawled=9,
                      errors_count=2, duration=5, requests=10, responses=9, failure_class="exit_code")
    m2 = client.get(f"{API}/runs/{bare.id}", headers=h).json()["metrics"]
    assert m2["source"] == "columns" and m2["result"]["items"] == 7
    assert m2["requests"]["responses"] == 9 and m2["health"]["error_rate"] == 0.2
    # 日志里有 ERROR 行但没有 stats 字典：errors 来自 crawlo_metrics
    errored = _write_run(db_session, None, spider, status="failed", created_at=T0, requests=0, responses=0,
                         items=0, errors=0, pages_crawled=0)
    p2 = upload_dir / "_task_logs" / f"task_{errored.id}.log"
    p2.parent.mkdir(parents=True, exist_ok=True)
    p2.write_text(ERRORS_LOG.replace("2026-12-15", "2026-03-05"), encoding="utf-8")
    m3 = client.get(f"{API}/runs/{errored.id}", headers=h).json()["metrics"]
    assert m3["source"] == "log_parse" and m3["result"]["reason"] == "finished"
    # 旧接口（/execution/tasks/{id}/logs）也读同一份 LogStore（旧路径兼容）
    old = client.get(f"{API}/execution/tasks/{legacy.id}/logs", params={"tail": 5}, headers=h).json()
    assert old["total_lines"] == 5


def test_delete_task_removes_events_workers_and_logs(client, admin_token, db_session, make_spider, upload_dir):
    """删除任务时一并删除 run_event / run_worker 与日志目录（SQLite 不检查外键；删除最新运行后 ID 会被复用，
    新运行不能继承旧事件 / 旧日志——E2E 发现：复用 ID 的新运行被 Agent 忽略并判失联）"""
    from app.models import RunEvent, RunWorker, TaskInstance
    from app.services.log_store import get_log_store
    store = get_log_store()
    spider = make_spider()
    run = _write_run(db_session, None, spider, created_at=T0)
    rid = run.id
    db_session.add(RunWorker(run_id=rid, worker_id="w0", status="success"))
    db_session.add(RunEvent(run_id=rid, attempt=1, worker_id="w0", seq=1, type="accepted"))
    db_session.commit()
    store.append(rid, "w0", 0, b"old log\n", created_at=T0)
    log_dir = store.run_dir(rid, T0)
    assert log_dir.is_dir()

    r = client.delete(f"{API}/execution/tasks/{rid}", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    db_session.expire_all()
    assert db_session.get(TaskInstance, rid) is None
    assert db_session.query(RunEvent).filter(RunEvent.run_id == rid).count() == 0
    assert db_session.query(RunWorker).filter(RunWorker.run_id == rid).count() == 0
    assert not log_dir.exists()
