import os
import socket
import json
import tempfile
import shutil
import time
import signal


def _spawn_mpv(args):
    """用 fork+exec 启动 mpv，避免 import subprocess（Termux Python 3.14 里坏）。"""
    pid = os.fork()
    if pid == 0:
        try:
            os.execvp("mpv", ["mpv"] + args)
        except Exception:
            os._exit(127)
    return pid


class MpvAudio:
    def __init__(self, path=None, enabled=True, volume=1000, latency=0.15):
        self.ok = False
        self.error = ""
        self.path = path
        self.latency = max(0.0, float(latency))
        self.volume = max(0, min(1000, int(volume)))
        self.muted = False
        self._mode = "stopped"
        self._pid = None
        self._sock = None
        self._req = 0
        self._rbuf = b""
        self._sock_path = None

        if not enabled:
            self.error = "off"
            return
        if not path:
            self.error = "no song file"
            return
        if not shutil.which("mpv"):
            self.error = "mpv not found (pkg install mpv)"
            return

        try:
            self._sock_path = os.path.join(
                tempfile.gettempdir(), "pv-mpv-%d.sock" % os.getpid()
            )
            try:
                os.unlink(self._sock_path)
            except FileNotFoundError:
                pass

            self._pid = _spawn_mpv([
                "--no-video",
                "--no-terminal",
                "--really-quiet",
                "--idle=yes",
                "--pause=yes",
                "--input-ipc-server=" + self._sock_path,
                "--volume=100",
                str(path),
            ])

            t0 = time.monotonic()
            while time.monotonic() - t0 < 5.0:
                if os.path.exists(self._sock_path):
                    try:
                        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        s.connect(self._sock_path)
                        self._sock = s
                        break
                    except OSError:
                        pass
                time.sleep(0.05)

            if self._sock is None:
                raise RuntimeError("mpv IPC socket did not come up")

            self._cmd(["set_property", "pause", True])
            self._mode = "paused"
            self.ok = True
        except Exception as e:
            self.error = "mpv: %s" % e
            self.close()

    def _cmd(self, args, timeout=1.0):
        if self._sock is None:
            return None
        self._req += 1
        rid = self._req
        payload = json.dumps({"command": args, "request_id": rid}) + "\n"
        try:
            self._sock.sendall(payload.encode("utf-8"))
        except OSError:
            return None
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            while b"\n" in self._rbuf:
                line, self._rbuf = self._rbuf.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("request_id") == rid:
                    if obj.get("error") != "success":
                        return None
                    return obj.get("data")
            self._sock.settimeout(max(0.01, end - time.monotonic()))
            try:
                chunk = self._sock.recv(4096)
            except (socket.timeout, OSError):
                return None
            if not chunk:
                return None
            self._rbuf += chunk
        return None

    def length(self):
        if not self.ok:
            return None
        d = self._cmd(["get_property", "duration"])
        try:
            return float(d) if d is not None and d >= 0 else None
        except (TypeError, ValueError):
            return None

    def position(self):
        if not self.ok:
            return None
        d = self._cmd(["get_property", "time-pos"])
        try:
            return float(d) if d is not None and d >= 0 else None
        except (TypeError, ValueError):
            return None

    def play(self, t=0.0):
        if not self.ok:
            return
        self._cmd(["seek", float(t), "absolute"])
        self._cmd(["set_property", "pause", False])
        self._mode = "playing"

    def resume(self):
        if not self.ok:
            return
        self._cmd(["set_property", "pause", False])
        self._mode = "playing"

    def pause(self):
        if not self.ok:
            return
        self._cmd(["set_property", "pause", True])
        self._mode = "paused"

    def seek(self, t):
        if not self.ok:
            return
        self._cmd(["seek", float(t), "absolute"])

    def set_volume(self, v):
        self.volume = max(0, min(1000, int(v)))
        if not self.ok:
            return
        self._cmd(["set_property", "volume", self.volume / 10.0])

    def mute(self, on=None):
        if not self.ok:
            return False
        self.muted = (not self.muted) if on is None else bool(on)
        self._cmd(["set_property", "mute", self.muted])
        return self.muted

    def lock(self, t, tolerance=0.15, max_step=0.12):
        if not self.ok or self._mode != "playing":
            return None
        p = self.position()
        if p is None:
            return None
        target = p - self.latency
        if target < 0:
            return None
        d = target - t
        if abs(d) <= tolerance:
            return None
        if abs(d) > 0.6:
            return target
        return t + max(-max_step, min(max_step, d))

    def status(self):
        if not self.ok:
            return "audio off (%s)" % self.error
        p = self.position() or 0.0
        s = "audio %6.1fs  vol %3d%%" % (p, self.volume // 10)
        if self.muted:
            s += "  MUTED"
        return s

    def close(self):
        if self._sock is not None:
            try:
                self._cmd(["quit"], timeout=0.3)
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        if self._pid is not None:
            try:
                os.kill(self._pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except Exception:
                pass
            try:
                os.waitpid(self._pid, 0)
            except Exception:
                pass
            self._pid = None
        if self._sock_path and os.path.exists(self._sock_path):
            try:
                os.unlink(self._sock_path)
            except Exception:
                pass
        self.ok = False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass