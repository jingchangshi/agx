#!/usr/bin/env python3
"""Linux 无头环境 Google RotateCookies 主动 Cookie 续期模块。

安全与工程契约：
- 零第三方 Python 依赖（仅 Python 3.10+ 标准库 + 系统 curl）。
- 所有敏感头与 Cookie 经 curl -K 管道或 0600 临时文件传递，绝不暴露于进程命令行。
- 通过进程内线程锁 + 跨进程 flock 排他锁 + 最小冷却间隔（默认 10s）防并发续期风暴。
- 仅按白名单合并 Set-Cookie 更新，原子写回 0600 cookie.txt，随后刷新 XSRF/SNlM0e。
"""

from __future__ import annotations

import fcntl
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

ROTATE_COOKIES_URL = "https://accounts.google.com/RotateCookies"
ROTATE_COOKIES_BODY = '[658,"-0000000000"]'

_ROTATE_LOCK = threading.Lock()
_LAST_ROTATE_TS = 0.0
_MIN_ROTATE_INTERVAL_SEC = 10.0


@contextmanager
def _rotate_flock(base_dir: Path) -> Iterator[None]:
    """跨进程排他锁，防止多 Worker / 定时器并发触发 RotateCookies 风暴。"""
    lock_path = base_dir / ".headless_rotate.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(lock_path, 0o600)
    except OSError:
        pass
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_last_rotate_epoch(ts_path: Path) -> float:
    try:
        if ts_path.is_file():
            raw = ts_path.read_text(encoding="utf-8").strip()
            return float(raw) if raw else 0.0
    except (OSError, ValueError):
        return 0.0
    return 0.0


def _write_last_rotate_epoch(ts_path: Path, epoch: float) -> None:
    import agx_cli as ga

    ga.write_secret_file(ts_path, f"{epoch:.3f}\n")


def try_headless_rotate_cookies(
    state: dict[str, Any],
    *,
    force: bool = False,
    rotate_url: str | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """通过 accounts.google.com/RotateCookies 主动续期 __Secure-1PSIDTS 并刷新会话态。

    返回 (ok, new_cookie_str, new_state)。
    """
    global _LAST_ROTATE_TS
    import agx_cli as ga

    cookie_str = ga.load_cookie()
    if not cookie_str:
        return False, "", state
    cookies = ga.cookie_to_dict(cookie_str)
    if "__Secure-1PSID" not in cookies:
        return False, "", state

    ts_path = ga.BASE_DIR / ".headless_rotate.ts"
    target_url = (
        str(rotate_url).strip()
        if rotate_url
        else (os.environ.get("AGX_ROTATE_COOKIES_URL", "").strip() or ROTATE_COOKIES_URL)
    )

    with _ROTATE_LOCK:
        with _rotate_flock(ga.BASE_DIR):
            now_mono = time.monotonic()
            now_wall = time.time()
            if not force:
                last_wall = _read_last_rotate_epoch(ts_path)
                in_proc_cool = _LAST_ROTATE_TS > 0.0 and (now_mono - _LAST_ROTATE_TS) < _MIN_ROTATE_INTERVAL_SEC
                cross_proc_cool = last_wall > 0.0 and 0.0 <= (now_wall - last_wall) < _MIN_ROTATE_INTERVAL_SEC
                if in_proc_cool or cross_proc_cool:
                    disk_ck = ga.load_cookie()
                    disk_st = ga.load_state()
                    if disk_ck and disk_st.get("logged_in"):
                        return True, disk_ck, disk_st
                    return False, "", state

            _LAST_ROTATE_TS = now_mono
            _write_last_rotate_epoch(ts_path, now_wall)

            # 读取锁内最新 Cookie，确保使用最新轮换后的会话键
            latest_cookie = ga.load_cookie() or cookie_str
            latest_dict = ga.cookie_to_dict(latest_cookie)
            if "__Secure-1PSID" not in latest_dict:
                return False, "", state

            headers = [
                f"Cookie: {latest_cookie}",
                "Origin: https://gemini.google.com",
                "Referer: https://gemini.google.com/",
                "Content-Type: application/json",
            ]
            try:
                http_status, _, _ = ga.run_curl_request(
                    url=target_url,
                    method="POST",
                    headers=headers,
                    body=ROTATE_COOKIES_BODY,
                    follow_redirects=False,
                    timeout=20,
                    with_meta=True,
                    absorb_cookies=True,
                )
            except Exception:  # noqa: BLE001
                return False, "", state

            if http_status and http_status not in ("200", "204"):
                return False, "", state

            refreshed_cookie = ga.load_cookie()
            if not refreshed_cookie or "__Secure-1PSID" not in ga.cookie_to_dict(refreshed_cookie):
                return False, "", state

            try:
                new_state = ga.perform_sync(
                    allow_unauth=False,
                    quiet=True,
                    authuser_override=str(state.get("authuser") or "0"),
                )
            except Exception:  # noqa: BLE001
                return False, "", state

            if new_state.get("logged_in"):
                with ga._state_flock():
                    disk = ga.load_state() or new_state
                    disk["cookie_source"] = {
                        "mode": "headless_rotate",
                        "refreshed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    ga.save_state(disk)
                    new_state["cookie_source"] = disk["cookie_source"]
                return True, refreshed_cookie, new_state

    return False, "", state
