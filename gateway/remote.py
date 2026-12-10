# SPDX-License-Identifier: GPL-3.0-or-later
"""Turn on remote access: puts the broker on the person's own Cloudflare account.

Cloudflare's own tool (wrangler) does the sign-in and the upload. It needs Node.js: the one on this PC
when it is new enough, else the official zip, checked against a fixed SHA-256. Both stay in the settings
folder. The broker's key goes to wrangler through stdin: never on a command line, in a log or on the screen.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
BROKER = ROOT / "cloudflare"
NODE = "node-v22.24.0-win-x64"
NODE_URL = f"https://nodejs.org/dist/v22.24.0/{NODE}.zip"
NODE_SHA256 = "4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366"
NODE_MIN = (22, 19)
HIDDEN = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
ADDRESS = re.compile(r"https://[a-z0-9.-]+\.workers\.dev")
STEPS = ("Get the tools", "Sign in to Cloudflare", "Put the broker on your account", "Connect this PC")
VERSION = int((re.search(r"^const VERSION = (\d+)", (BROKER / "relay_server_cf.js").read_text(encoding="utf-8"), re.M)
               or [0, 0])[1]) if (BROKER / "relay_server_cf.js").is_file() else 0


class Stopped(Exception):
    pass


# the only web pages the window can open
PAGES = {"signup": "https://dash.cloudflare.com/sign-up",
         "dashboard": "https://dash.cloudflare.com/",
         "name": "https://dash.cloudflare.com/?to=/:account/workers/onboarding",
         "guide": "https://github.com/Dolesh-avkalan/studiohand/blob/main/docs/remote-access.md"}


class NeedsPerson(RuntimeError):
    """Something only the person can do, on this page."""
    def __init__(self, text, page):
        super().__init__(text)
        self.page = page


class Remote:
    def __init__(self, service):
        self.s = service
        self.home = service.settings.home / "remote"
        self.steps, self.running, self.question = None, False, None
        self._proc, self._stop = None, False
        self._answer, self._answered = None, threading.Event()
        self._lock = threading.Lock()

    # ---- what the window uses ----
    def state(self):
        with self._lock:
            return {"running": self.running, "steps": [dict(x) for x in self.steps or []], "question": self.question}

    def start(self):
        with self._lock:
            if self.running:
                return
            self.running, self._stop, self.question = True, False, None
            self.steps = [{"name": n, "state": "todo", "note": ""} for n in STEPS]
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop = True
        self._answered.set()
        p = self._proc
        if p and p.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True, **HIDDEN)
            else:
                p.kill()

    def answer(self, choice):
        if not self.question or choice not in [c["id"] for c in self.question["choices"]]:
            raise ValueError("This question has ended already")
        self._answer = choice
        self._answered.set()

    # ---- the work ----
    def _ask(self, text, choices):
        self._answered.clear()
        self.question = {"text": text, "choices": [{"id": i, "label": t} for i, t in choices]}
        try:
            self._answered.wait(900)
            if self._stop or not self._answered.is_set():
                raise Stopped()
            return self._answer
        finally:
            self.question = None

    def _set(self, i, state, note="", page=""):
        with self._lock:
            self.steps[i].update(state=state, note=note, page=page)

    def _run(self):
        i = 0
        try:
            for i, fn in enumerate((self._tools, self._sign_in, self._deploy, self._connect)):
                self._set(i, "doing")
                self._set(i, "done", fn(i) or "")
                if self._stop:
                    raise Stopped()
        except Stopped:
            self._set(i, "skipped", "Stopped. Nothing else was changed.")
        except Exception as e:      # noqa: BLE001 - a person is looking at this
            self._set(i, "failed", "Stopped." if self._stop else str(e)[:400] or type(e).__name__,
                      "" if self._stop else getattr(e, "page", ""))
        finally:
            with self._lock:
                self.running = False

    def _call(self, argv, cwd, stdin="", timeout=600, env=None):
        """Run one tool without a window: (exit code, stdout, stderr)."""
        if self._stop:
            raise Stopped()
        self._proc = subprocess.Popen(
            list(map(str, argv)), cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", **HIDDEN,
            env={**os.environ, "WRANGLER_SEND_METRICS": "false", "WRANGLER_HIDE_BANNER": "true", "NO_COLOR": "1",
                 "PATH": f"{self._node.parent}{os.pathsep}{os.environ.get('PATH', '')}", **(env or {})})
        try:
            out, err = self._proc.communicate(stdin, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.stop_process()
            raise RuntimeError("This took too long. Try again.") from None
        if self._stop:
            raise Stopped()
        return self._proc.returncode, out, err

    def stop_process(self):
        stop, self._stop = self._stop, False
        self.stop()
        self._stop = stop

    def _wrangler(self, *args, **kw):
        tool = self.home / "tools" / "node_modules" / "wrangler" / "bin" / "wrangler.js"
        return self._call([self._node, tool, *args], self.home / "broker", **kw)

    def _tools(self, i):
        self._node = self._find_node(i)
        for name in ("tools", "broker"):
            (self.home / name).mkdir(parents=True, exist_ok=True)
        if not (BROKER / "public" / "kit.zip").is_file():
            raise RuntimeError("The agent kit is missing. From the source, run first: python scripts/build_exe.py --kit")
        lock, have = BROKER / "tools" / "package-lock.json", self.home / "tools" / "installed"
        mark = hashlib.sha256(lock.read_bytes()).hexdigest()
        if not have.is_file() or have.read_text() != mark:
            self._set(i, "doing", "Getting Cloudflare's tool. This can take a minute, only this once.")
            have.unlink(missing_ok=True)
            for f in ("package.json", "package-lock.json"):
                shutil.copy2(BROKER / "tools" / f, self.home / "tools" / f)
            npm = self._node.parent / "node_modules" / "npm" / "bin" / "npm-cli.js"
            code, out, err = self._call([self._node, npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund",
                                         "--loglevel=error"], self.home / "tools", timeout=900)
            if code:
                raise RuntimeError(f"Cloudflare's tool could not be downloaded: {last_line(err or out)}")
            have.write_text(mark)
        return "Ready"

    def _find_node(self, i):
        mine = self.home / NODE / "node.exe"
        there = shutil.which("node")
        if there and (Path(there).parent / "node_modules" / "npm" / "bin" / "npm-cli.js").is_file():
            v = subprocess.run([there, "--version"], capture_output=True, text=True, **HIDDEN).stdout
            if tuple(map(int, re.findall(r"\d+", v)[:2])) >= NODE_MIN:
                return Path(there)
        if mine.is_file():
            return mine
        if os.name != "nt":
            raise RuntimeError("Install Node.js 22.19 or newer first: https://nodejs.org")
        self._set(i, "doing", "Getting Node.js from nodejs.org (36 MB)")
        self.home.mkdir(parents=True, exist_ok=True)
        part, sha = self.home / "node.zip", hashlib.sha256()
        try:
            with urllib.request.urlopen(NODE_URL, timeout=60) as r, open(part, "wb") as f:
                while data := r.read(1 << 20):
                    if self._stop:
                        raise Stopped()
                    sha.update(data)
                    f.write(data)
            if sha.hexdigest() != NODE_SHA256:
                raise RuntimeError("The Node.js download is not the expected file. Nothing was installed.")
            with zipfile.ZipFile(part) as z:
                z.extractall(self.home)
        except urllib.error.URLError as e:
            raise RuntimeError(f"Node.js could not be downloaded: {e.reason}") from None
        finally:
            part.unlink(missing_ok=True)
        return mine

    def _who(self):
        code, out, _ = self._wrangler("whoami", "--json", timeout=90)
        try:
            return json.loads(out[out.index("{"):]) if not code else {}
        except ValueError:
            return {}

    def _sign_in(self, i):
        for f in ("relay_server_cf.js", "wrangler.toml"):
            shutil.copy2(BROKER / f, self.home / "broker" / f)
        shutil.copytree(BROKER / "public", self.home / "broker" / "public", dirs_exist_ok=True)
        who = self._who()
        if not who.get("loggedIn"):
            self._set(i, "doing", "Your browser opens: sign in or make a free account, then press Allow there.")
            code, out, err = self._wrangler("login", timeout=600)
            who = self._who() if not code else {}
            if not who.get("loggedIn"):
                raise RuntimeError("The sign-in did not finish. Try again and press Allow in the browser.")
        accounts = [(a["id"], a["name"]) for a in who.get("accounts") or []]
        if not accounts:
            raise RuntimeError("This Cloudflare sign-in has no account.")
        known = self.s.settings.data.get("cloudflare_account")
        pick = accounts[0][0] if len(accounts) == 1 else known if known in dict(accounts) else self._ask(
            "Which Cloudflare account should hold the broker?", accounts)
        self.s.settings.data["cloudflare_account"] = pick
        self.s.settings.save()
        self._account = {"CLOUDFLARE_ACCOUNT_ID": pick}
        return dict(accounts)[pick]

    def _deploy(self, i):
        code, out, err = self._wrangler("deploy", env=self._account)
        found = ADDRESS.search(out)
        if code or not found:
            text = out + err
            if "workers.dev subdomain" in text:
                raise NeedsPerson("Cloudflare wants you to pick a name for your addresses, only this once. "
                                  "Open the page, pick any name, then press Try again here.", "name")
            if "verify your email" in text.lower() or "10034" in text:
                raise NeedsPerson("Confirm your email address first: Cloudflare sent you a message with a link. "
                                  "Then press Try again here.", "dashboard")
            raise RuntimeError(f"Cloudflare refused the upload: {last_line(err or out)}")
        self._address = found[0]
        return self._address

    def _health(self):
        req = urllib.request.Request(self._address + "/health", headers={"User-Agent": "studiohand"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read(65536))

    def _connect(self, i):
        d = self.s.settings.data
        h = self._wait(self._health, 60)
        if h is None:
            raise RuntimeError("The new address does not answer yet. Wait a minute, then try again.")
        if h.get("auth_configured") and d["broker_url"] != self._address and self._ask(
                "This Cloudflare account already has a Studiohand broker, maybe from another PC. "
                "Use it for this PC? The other PC and its agents would be cut off.",
                [("yes", "Use it for this PC"), ("no", "Leave it")]) != "yes":
            raise Stopped()
        code, out, err = self._wrangler("secret", "put", "AUTH_TOKEN", stdin=d["relay_auth"], env=self._account)
        if code:
            raise RuntimeError(f"The broker did not take the key: {last_line(err or out)}")
        self.s.set_setting("broker_url", self._address)
        if not self._wait(lambda: self.s.broker["state"] == "online", 90):
            raise RuntimeError("The broker is there, but this PC can't reach it yet. It keeps trying by itself.")
        self.s.pairing.open()
        return "Connected"

    def _wait(self, fn, seconds):
        end = time.time() + seconds
        while time.time() < end:
            if self._stop:
                raise Stopped()
            try:
                got = fn()
                if got:
                    return got
            except (OSError, ValueError):
                pass
            time.sleep(1.5)
        return None


def last_line(text):
    """The line of a tool's output that says what went wrong."""
    text = re.sub(r"\x1b\[[0-9;]*m", "", text)
    lines = [x.strip() for x in text.splitlines() if x.strip() and "Logs were written" not in x]
    errors = [x for x in lines if "ERROR" in x]
    return (errors or lines or ["no reason given"])[-1].replace("✘", "").replace("[ERROR]", "").strip()[:300]
