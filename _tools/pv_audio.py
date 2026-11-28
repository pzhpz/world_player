"""Music for the two players.

Windows: MCI ("mpegvideo" device), via `winmm.mciSendStringW` - nothing to install.
Termux/Linux: mpv, via its JSON IPC socket - `pkg install mpv`.

Both implementations expose the same interface; every method is a no-op
once `ok` is False, so callers never have to check.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 两份默认名都接受：原包是 song.mp3，Termux 里那套用的是 audio.mp3
_DEFAULT_CANDIDATES = (
    ROOT / "input" / "song.mp3",
    ROOT / "input" / "audio.mp3",
)
DEFAULT_SONG = _DEFAULT_CANDIDATES[0]

LATENCY = 0.25


def find_song(explicit=None):
    """`--audio-file`, else $PV_AUDIO, else the film's own input/{song,audio}.mp3."""
    for cand in (explicit, os.environ.get("PV_AUDIO"), *_DEFAULT_CANDIDATES):
        if not cand:
            continue
        p = Path(cand)
        if p.exists():
            return p
    return None


# ============================================================================
# Windows implementation - MCI
# ============================================================================

if os.name == "nt":
    import ctypes

    class Audio:
        """One mp3, played by Windows MCI. No-op once `ok` is False."""

        def __init__(self, path=None, enabled=True, volume=1000, latency=LATENCY):
            self.ok = False
            self.error = ""
            self.path = find_song(path)
            self.latency = max(0.0, float(latency))
            self.volume = max(0, min(1000, int(volume)))
            self.muted = False
            self._mode = "stopped"
            self._base = 0.0
            self._alias = "pv%d" % os.getpid()
            if not enabled:
                self.error = "off"
                return
            if self.path is None:
                self.error = "no audio file"
                return
            self._winmm = ctypes.windll.winmm
            self._buf = ctypes.create_unicode_buffer(512)
            r, _ = self._send('open "%s" type mpegvideo alias %s'
                              % (self.path.as_posix(), self._alias))
            if r:
                self.error = self._why(r)
                return
            self.ok = True
            self.set_volume(self.volume)

        def _send(self, cmd):
            r = self._winmm.mciSendStringW(cmd, self._buf, 511, None)
            return r, self._buf.value

        def _why(self, code):
            err = ctypes.create_unicode_buffer(512)
            if self._winmm.mciGetErrorStringW(code, err, 511):
                return err.value or ("MCI error %d" % code)
            return "MCI error %d" % code

        def length(self):
            if not self.ok:
                return None
            _, v = self._send("status %s length" % self._alias)
            try:
                return int(v) / 1000.0
            except ValueError:
                return None

        def position(self):
            if not self.ok:
                return None
            _, v = self._send("status %s position" % self._alias)
            try:
                return int(v) / 1000.0
            except ValueError:
                return None

        def play(self, t=0.0):
            if not self.ok:
                return
            self._send("seek %s to %d" % (self._alias, int(float(t) * 1000)))
            self._send("play %s" % self._alias)
            self._mode = "playing"

        def resume(self, t=None):
            if not self.ok:
                return
            self._send("resume %s" % self._alias)
            self._mode = "playing"

        def pause(self, t=None):
            if not self.ok:
                return
            self._send("pause %s" % self._alias)
            self._mode = "paused"

        def seek(self, t):
            if not self.ok:
                return
            self._send("seek %s to %d" % (self._alias, int(float(t) * 1000)))

        def set_volume(self, v):
            self.volume = max(0, min(1000, int(v)))
            if not self.ok:
                return
            self._send("setaudio %s volume to %d" % (self._alias, self.volume))

        def mute(self, on=None):
            if not self.ok:
                return False
            self.muted = (not self.muted) if on is None else bool(on)
            self._send("setaudio %s %s" % (self._alias,
                                           "off" if self.muted else "on"))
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
            s = "audio %6.1fs  lat %3dms  vol %3d%%" % (
                p, int(self.latency * 1000), self.volume // 10)
            if self.muted:
                s += "  MUTED"
            return s

        def close(self):
            if self.ok:
                try:
                    self._send("close %s" % self._alias)
                except Exception:
                    pass
            self.ok = False

        def __del__(self):
            try:
                self.close()
            except Exception:
                pass


# ============================================================================
# Termux / Linux implementation - mpv over IPC
# ============================================================================

else:
    import socket
    import json
    import tempfile
    import shutil
    import signal

    def _spawn_mpv(args):
        pid = os.fork()
        if pid == 0:
            try:
                os.execvp("mpv", ["mpv"] + args)
            except Exception:
                os._exit(127)
        return pid

    class Audio:
        """One mp3, played by mpv over its JSON IPC socket."""

        def __init__(self, path=None, enabled=True, volume=1000, latency=LATENCY):
            self.ok = False
            self.error = ""
            self.path = find_song(path)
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
            if not self.path:
                self.error = "no song file"
                return
            if not shutil.which("mpv"):
                self.error = "mpv not found (pkg install mpv)"
                return

            try:
                self._sock_path = os.path.join(
                    tempfile.gettempdir(), "pv-mpv-%d.sock" % os.getpid())
                try:
                    os.unlink(self._sock_path)
                except FileNotFoundError:
                    pass

                self._pid = _spawn_mpv([
                    "--no-video", "--no-terminal", "--really-quiet",
                    "--idle=yes", "--pause=yes",
                    "--input-ipc-server=" + self._sock_path,
                    "--volume=100", str(self.path),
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

        def resume(self, t=None):
            if not self.ok:
                return
            self._cmd(["set_property", "pause", False])
            self._mode = "playing"

        def pause(self, t=None):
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
            s = "audio %6.1fs  lat %3dms  vol %3d%%" % (
                p, int(self.latency * 1000), self.volume // 10)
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