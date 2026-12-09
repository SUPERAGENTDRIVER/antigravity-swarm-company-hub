"""OAuth login and logout flows for Codex account slots."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

from .codex_cli import discover_codex_binary, _kill_process_tree


class OAuthFlowMixin:

    def cancel_slot_login(self, slot_id: str = "") -> Dict[str, Any]:
        """Stop pending OAuth login app-server(s) to free callback port 1455."""
        procs_to_kill: List[subprocess.Popen] = []
        with self._mutex:
            targets = [slot_id] if slot_id else list(self._pending_logins.keys())
            for sid in targets:
                info = self._pending_logins.pop(sid, None)
                if info and info.get("proc"):
                    procs_to_kill.append(info["proc"])
        for proc in procs_to_kill:
            _kill_process_tree(proc)
        return {"ok": True, "message": "已取消等待中的 OAuth 登录并释放本地回调端口"}

    def start_slot_login_link(self, slot_id: str, open_browser: bool = False) -> Dict[str, Any]:
        """Start ChatGPT OAuth via `codex app-server` and return authUrl without opening system browser."""
        with self._mutex:
            slot = self.slots.get(slot_id)
        if not slot:
            return {"ok": False, "error": f"槽位不存在: {slot_id}"}
        codex_bin = discover_codex_binary()
        if not codex_bin:
            return {"ok": False, "error": "未找到本机 Codex CLI，请先安装 ChatGPT 桌面版或 npm i -g @openai/codex"}

        # Cancel any prior pending login so callback port 1455 is free
        self.cancel_slot_login()

        Path(slot.codex_home).mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.Popen(
                [codex_bin, "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self._slot_env(slot),
            )
        except Exception as exc:
            return {"ok": False, "error": f"无法启动 codex app-server: {exc}"}

        responses: Dict[int, Any] = {}
        done_event = threading.Event()
        completed_state: Dict[str, Any] = {}

        def _send(obj: Dict[str, Any]) -> None:
            if proc.stdin and proc.poll() is None:
                proc.stdin.write(json.dumps(obj) + "\n")
                proc.stdin.flush()

        def _reader() -> None:
            assert proc.stdout is not None
            try:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if "id" in msg and msg["id"] is not None:
                        try:
                            responses[int(msg["id"])] = msg
                        except Exception:
                            pass
                    method = msg.get("method")
                    if method == "account/login/completed":
                        completed_state["params"] = msg.get("params") or {}
                        done_event.set()
                        break
            except Exception:
                pass
            finally:
                # If login finished, clean up and refresh slot automatically
                if done_event.is_set():
                    with self._mutex:
                        cur = self._pending_logins.get(slot_id)
                        if cur and cur.get("proc") is proc:
                            self._pending_logins.pop(slot_id, None)
                    _kill_process_tree(proc)
                    try:
                        self.refresh_slot(slot_id)
                    except Exception:
                        pass

        reader_thread = threading.Thread(target=_reader, daemon=True)
        reader_thread.start()

        try:
            _send(
                {
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "clientInfo": {"name": "swarm-company-hub", "version": "1.2.0"},
                        "capabilities": {},
                    },
                }
            )
            deadline = time.time() + 6.0
            while 1 not in responses and time.time() < deadline:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)

            if 1 not in responses:
                _kill_process_tree(proc)
                return {"ok": False, "error": "codex app-server 初始化超时"}

            _send({"method": "initialized", "params": {}})
            _send({"id": 2, "method": "account/login/start", "params": {"type": "chatgpt"}})

            deadline2 = time.time() + 8.0
            while 2 not in responses and time.time() < deadline2:
                if proc.poll() is not None:
                    break
                time.sleep(0.05)

            resp2 = responses.get(2)
            if not isinstance(resp2, dict):
                _kill_process_tree(proc)
                return {"ok": False, "error": "获取 OAuth 登录链接超时，请重试"}
            if resp2.get("error"):
                _kill_process_tree(proc)
                err_msg = resp2["error"].get("message") if isinstance(resp2["error"], dict) else str(resp2["error"])
                return {"ok": False, "error": f"发起 OAuth 登录失败: {err_msg}"}

            res_obj = resp2.get("result") or {}
            auth_url = str(res_obj.get("authUrl") or "").strip()
            login_id = str(res_obj.get("loginId") or "").strip()
            if not auth_url:
                _kill_process_tree(proc)
                return {"ok": False, "error": "Codex 未返回有效的 OAuth 授权链接"}

            created_ts = time.time()
            with self._mutex:
                self._pending_logins[slot_id] = {
                    "proc": proc,
                    "auth_url": auth_url,
                    "login_id": login_id,
                    "created_at": created_ts,
                }

            # Auto-expire after 10 minutes so no orphaned listener remains
            def _auto_expire() -> None:
                time.sleep(600)
                should_kill = False
                with self._mutex:
                    cur = self._pending_logins.get(slot_id)
                    if cur and cur.get("proc") is proc:
                        self._pending_logins.pop(slot_id, None)
                        should_kill = True
                if should_kill:
                    _kill_process_tree(proc)

            threading.Thread(target=_auto_expire, daemon=True).start()

            if open_browser:
                try:
                    import webbrowser

                    webbrowser.open(auth_url)
                except Exception:
                    pass
                msg = (
                    f"已为槽位 '{slot.display_name}' 拉起本机浏览器登录，并同步生成了可复制的 OAuth 链接"
                    "（若需在指纹浏览器中打开，直接点『复制链接』即可）。"
                )
            else:
                msg = (
                    f"已为槽位 '{slot.display_name}' 生成 OAuth 授权链接（未弹出本机浏览器），"
                    "请复制到你的指纹浏览器打开完成授权。"
                )

            return {
                "ok": True,
                "slot_id": slot_id,
                "login_id": login_id,
                "auth_url": auth_url,
                "message": msg,
            }
        except Exception as exc:
            _kill_process_tree(proc)
            return {"ok": False, "error": f"启动 OAuth 登录失败: {exc}"}

    def trigger_slot_login(self, slot_id: str) -> Dict[str, Any]:
        return self.start_slot_login_link(slot_id, open_browser=True)

    def logout_slot(self, slot_id: str) -> Dict[str, Any]:
        self.cancel_slot_login(slot_id)
        with self._mutex:
            slot = self.slots.get(slot_id)
        if not slot:
            return {"ok": False, "error": f"槽位不存在: {slot_id}"}
        codex_bin = discover_codex_binary()
        if codex_bin:
            try:
                subprocess.run(
                    [codex_bin, "logout"],
                    env=self._slot_env(slot),
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
            except Exception:
                pass
        auth_file = Path(slot.codex_home) / "auth.json"
        if auth_file.exists():
            try:
                auth_file.unlink()
            except OSError:
                pass
        return self.refresh_slot(slot_id)

