"""重接口不阻塞事件循环：上传代码包（解压 / 打包 / 静态发现）期间，其他请求照常响应。

直接按 ASGI 协议驱动应用（同一个事件循环里并发两个请求），不依赖 HTTP 客户端库：
把打包函数 monkeypatch 成先 sleep 1 秒，上传处理到打包时并发请求 /livez 与一个读库的接口，
二者都应远小于 1 秒返回。改造前上传接口是 async def、打包在事件循环里同步执行，/livez 要等约 1 秒。
"""
import asyncio
import io
import threading
import time
import zipfile

from conftest import API
from app.main import app as fastapi_app
from app.services import code_revision as revisions

PACK_DELAY = 1.0


def _zip_project() -> bytes:
    files = {
        "crawlo.cfg": "[settings]\ndefault = hello.settings\n",
        "hello/__init__.py": "",
        "hello/settings.py": "SPIDER_MODULES = ['hello.spiders']\n",
        "hello/spiders/__init__.py": "",
        "hello/spiders/news.py": ("from crawlo import Spider\n\n"
                                  "class NewsSpider(Spider):\n    name = 'news'\n"),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    return buf.getvalue()


async def _asgi(method: str, path: str, headers=None, body: bytes = b""):
    """发一个 HTTP 请求给 ASGI 应用，返回 (状态码, 响应体, 耗时秒)"""
    path, _, query = path.partition("?")
    hdrs = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]
    hdrs.append((b"content-length", str(len(body)).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
        "root_path": "", "headers": hdrs, "client": ("127.0.0.1", 50000), "server": ("testserver", 80),
    }
    done = asyncio.Event()
    sent = {"body": False}
    out = {"status": None, "chunks": []}

    async def receive():
        if not sent["body"]:
            sent["body"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
        elif message["type"] == "http.response.body":
            out["chunks"].append(message.get("body", b""))
            if not message.get("more_body"):
                done.set()

    started = time.monotonic()
    await fastapi_app(scope, receive, send)
    done.set()
    return out["status"], b"".join(out["chunks"]), time.monotonic() - started


def test_upload_does_not_block_event_loop(client, admin_token, make_project, monkeypatch, upload_dir):
    project = make_project()
    in_pack = threading.Event()
    pack_started = {}
    real_pack = revisions.pack_directory

    def slow_pack(*args, **kwargs):
        pack_started["at"] = time.monotonic()
        in_pack.set()
        time.sleep(PACK_DELAY)
        return real_pack(*args, **kwargs)
    monkeypatch.setattr(revisions, "pack_directory", slow_pack)

    boundary = "cpnonblockingboundary"
    data = _zip_project()
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"code.zip\"\r\n"
            f"Content-Type: application/zip\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    auth = {"Authorization": f"Bearer {admin_token}"}
    upload_headers = {**auth, "Content-Type": f"multipart/form-data; boundary={boundary}"}

    async def ticker(stop, gaps):
        """事件循环卡顿探测：每 10ms 醒一次，记录最大间隔"""
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    async def scenario():
        stop, gaps = asyncio.Event(), []
        tick = asyncio.create_task(ticker(stop, gaps))
        upload = asyncio.create_task(
            _asgi("POST", f"{API}/projects/{project['id']}/revisions", upload_headers, body))
        deadline = time.monotonic() + 10
        while not in_pack.is_set():
            assert time.monotonic() < deadline, "上传请求没有走到打包步骤"
            assert not upload.done(), (await upload)[:2]
            await asyncio.sleep(0.01)
        livez = await _asgi("GET", "/livez")
        livez_done = time.monotonic()
        listing = await _asgi("GET", f"{API}/projects/{project['id']}/revisions", auth)
        listing_done = time.monotonic()
        up = await upload
        stop.set()
        await tick
        return livez, livez_done, listing, listing_done, up, max(gaps)

    livez, livez_done, listing, listing_done, up, max_gap = asyncio.run(scenario())
    assert up[0] == 201, up[1][:500]
    assert up[2] >= PACK_DELAY
    # 以打包开始时刻为起点：事件循环没被占住时，/livez 与读库接口都在打包结束前就返回
    assert livez[0] == 200, livez
    assert livez_done - pack_started["at"] < PACK_DELAY / 2, \
        f"/livez 在打包开始 {livez_done - pack_started['at']:.3f}s 后才返回，被上传阻塞"
    assert listing[0] == 200, listing
    assert listing_done - pack_started["at"] < PACK_DELAY / 2, \
        f"版本列表在打包开始 {listing_done - pack_started['at']:.3f}s 后才返回，被上传阻塞"
    assert max_gap < PACK_DELAY / 2, f"事件循环最长卡顿 {max_gap:.3f}s"
