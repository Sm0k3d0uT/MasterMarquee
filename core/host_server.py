#!/usr/bin/env python3
import argparse
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONF_CANDIDATES = [
    os.path.join(SCRIPT_DIR, "host.conf"),
    os.path.join(os.path.dirname(SCRIPT_DIR), "config", "host.conf"),
    "/etc/bitmarquee/host.conf",
    "/userdata/system/bitmarquee/config/host.conf",
]

ROM_EXTS = {
    ".zip", ".7z", ".nes", ".sfc", ".smc", ".md", ".bin", ".gen", ".gba",
    ".gb", ".gbc", ".n64", ".z64", ".v64", ".iso", ".cue", ".chd", ".pbp",
    ".cso", ".nds", ".3ds", ".gcm", ".rvz", ".wbfs", ".xci", ".nsp", ".dsk", ".tap"
}


def atomic_write_text(path, text, mode=None):
    parent = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except Exception:
            pass
        raise


def resolve_conf_path(explicit_path=None):
    if explicit_path:
        return explicit_path
    for cand in DEFAULT_CONF_CANDIDATES:
        if os.path.isfile(cand):
            return cand
    return DEFAULT_CONF_CANDIDATES[0]


def read_host_conf(conf_path):
    cfg = {
        "BASE_DIR": os.path.dirname(SCRIPT_DIR) if os.path.basename(SCRIPT_DIR) == "core" else SCRIPT_DIR,
        "CONFIG_DIR": os.path.dirname(os.path.abspath(conf_path)),
        "STATE_DIR": "",
        "RUNTIME_DIR": "/dev/shm/bitmarquee",
        "ROMS_DIR": "",
        "THEMES_DIR": "",
        "BIND_ADDR": "0.0.0.0",
        "HOST_PORT_BASE": "8123",
        "PIXELCADE_HW_IP": "",
        "RA_USER": "",
        "RA_API_KEY": "",
        "RA_LOG_DIRS": "",
    }
    if conf_path and os.path.exists(conf_path):
        with open(conf_path, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if "=" in s and not s.startswith("#"):
                    k, v = s.split("=", 1)
                    cfg[k.strip()] = v.strip().strip('"').strip("'")
    if not cfg.get("STATE_DIR"):
        cfg["STATE_DIR"] = os.path.join(cfg["BASE_DIR"], "state")
    return cfg


def safe_join(root_dir, rel_path):
    if not root_dir:
        return None
    root_abs = os.path.abspath(root_dir)
    target_abs = os.path.abspath(os.path.join(root_abs, rel_path.lstrip("/")))
    return target_abs if (target_abs == root_abs or target_abs.startswith(root_abs + os.sep)) else None


def load_json(path):
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            pass
    return {}


def save_json(path, data):
    try:
        atomic_write_text(path, json.dumps(data, indent=2))
    except Exception:
        pass


def build_rom_catalog(roms_dir):
    catalog = {}
    if not roms_dir or not os.path.isdir(roms_dir):
        return catalog
    for sys_name in sorted(os.listdir(roms_dir)):
        sys_path = os.path.join(roms_dir, sys_name)
        if not os.path.isdir(sys_path) or sys_name.startswith("."):
            continue
        names_map = {}
        gamelist_path = os.path.join(sys_path, "gamelist.xml")
        if os.path.isfile(gamelist_path):
            try:
                tree = ET.parse(gamelist_path)
                for game in tree.getroot().findall("game"):
                    p_el = game.find("path")
                    n_el = game.find("name")
                    if p_el is not None and p_el.text:
                        rom_base = os.path.splitext(os.path.basename(p_el.text.strip()))[0]
                        title = n_el.text.strip() if (n_el is not None and n_el.text) else rom_base
                        names_map[rom_base] = title
            except Exception:
                pass
        games = []
        seen = set()
        try:
            for entry in sorted(os.listdir(sys_path)):
                full_entry = os.path.join(sys_path, entry)
                if os.path.isdir(full_entry):
                    continue
                base, ext = os.path.splitext(entry)
                if ext.lower() in ROM_EXTS and base not in seen:
                    seen.add(base)
                    games.append({"rom": base, "name": names_map.get(base, base)})
        except Exception:
            pass
        if games or names_map:
            if not games:
                games = [{"rom": k, "name": v} for k, v in sorted(names_map.items(), key=lambda x: x[1].lower())]
            else:
                games.sort(key=lambda x: x["name"].lower())
            catalog[sys_name] = games
    return catalog


def get_mame_hiscore(sys_name, rom_name, roms_dir):
    if not roms_dir or sys_name.lower() not in ("mame", "fbneo", "neogeo", "arcade"):
        return ""
    saves_root = os.path.join(os.path.dirname(roms_dir.rstrip("/")), "saves")
    hi_candidates = [
        os.path.join(saves_root, "mame", "hi", f"{rom_name}.hi"),
        os.path.join(saves_root, "fbneo", f"{rom_name}.hi"),
        os.path.join(saves_root, sys_name, "hi", f"{rom_name}.hi"),
    ]
    hi_file = next((p for p in hi_candidates if os.path.isfile(p)), None)
    if not hi_file:
        return ""
    for bin_path in ("/usr/bin/hitotext", "/usr/local/bin/hitotext", os.path.join(SCRIPT_DIR, "hitotext")):
        if os.path.isfile(bin_path) and os.access(bin_path, os.X_OK):
            try:
                out = subprocess.check_output(
                    [bin_path, "-r", hi_file], timeout=2, stderr=subprocess.DEVNULL
                ).decode("utf-8", errors="ignore")
                lines = [line.strip() for line in out.splitlines() if line.strip() and not line.startswith("RANK")]
                if lines:
                    parts = re.split(r"\s+|\|", lines[0])
                    if len(parts) >= 2:
                        return f"1ST: {parts[1]} ({parts[2]})" if len(parts) >= 3 else f"1ST: {parts[1]}"
            except Exception:
                pass
    return ""


def get_ra_score(sys_name, rom_name, cfg, ra_cache_path):
    ra_user = cfg.get("RA_USER", "").strip()
    ra_key = cfg.get("RA_API_KEY", "").strip()
    if not ra_user or not ra_key:
        return ""
    cache = load_json(ra_cache_path)
    cache_key = f"{sys_name}:{rom_name}"
    now = time.time()
    if cache_key in cache and (now - cache[cache_key].get("ts", 0)) < 3600:
        return cache[cache_key].get("score", "")
    ra_log_dirs = [
        "/userdata/system/configs/retroarch/logs",
        "/opt/retropie/configs/all/retroarch/logs",
        "/recalbox/share/system/configs/retroarch/logs",
        "/storage/.config/retroarch/logs",
    ]
    custom_dirs = [d.strip() for d in cfg.get("RA_LOG_DIRS", "").split(":") if d.strip()]
    ra_log_dirs = custom_dirs + ra_log_dirs
    game_id = ""
    for d in ra_log_dirs:
        log_f = os.path.join(d, "retroarch.log")
        if os.path.isfile(log_f):
            try:
                with open(log_f, "r", errors="ignore") as f:
                    txt = f.read()
                m = re.findall(r"[Cheevos].*?Game ID:\s*(\d+)", txt)
                if m:
                    game_id = m[-1]
                    break
            except Exception:
                pass
    score_str = ""
    if game_id:
        try:
            url = (
                f"https://retroachievements.org/API/API_GetGameInfoAndUserProgress.php"
                f"?z={urllib.parse.quote(ra_user)}&y={urllib.parse.quote(ra_key)}"
                f"&u={urllib.parse.quote(ra_user)}&g={game_id}"
            )
            req = urllib.request.urlopen(url, timeout=2.5)
            data = json.loads(req.read().decode("utf-8"))
            earned = data.get("NumAwardedToUser", 0)
            total = data.get("NumAchievements", 0)
            if total > 0:
                score_str = f"RA: {earned}/{total} Achievements ({ra_user})"
        except Exception:
            pass
    cache[cache_key] = {"ts": now, "score": score_str}
    save_json(ra_cache_path, cache)
    return score_str


def resolve_highscore(sys_name, rom_name, cfg, scores_path, ra_cache_path):
    scores = load_json(scores_path)
    key = f"{sys_name}/{rom_name}"
    if key in scores and scores[key]:
        return str(scores[key])
    mame_sc = get_mame_hiscore(sys_name, rom_name, cfg.get("ROMS_DIR", ""))
    if mame_sc:
        return mame_sc
    ra_sc = get_ra_score(sys_name, rom_name, cfg, ra_cache_path)
    if ra_sc:
        return ra_sc
    return ""


def read_current_state(cfg):
    candidates = [
        os.path.join(cfg.get("STATE_DIR", ""), "current_game.txt"),
        os.path.join(cfg.get("BASE_DIR", ""), "current_game.txt"),
        os.path.join(cfg.get("RUNTIME_DIR", ""), "current_game.txt"),
    ]
    for p in candidates:
        if p and os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    line = f.read().strip()
                parts = line.split("|")
                mode = parts[0] if len(parts) > 0 and parts[0] else "idle"
                system = parts[1] if len(parts) > 1 else ""
                rom = parts[2] if len(parts) > 2 else ""
                return {"mode": mode, "system": system, "rom": rom, "raw": line}
            except Exception:
                pass
    return {"mode": "idle", "system": "", "rom": "", "raw": ""}


def make_handler(conf_path):
    class BitMarqueeHostHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _send_json(self, code, payload):
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(self, code, content_type, data):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            cfg = read_host_conf(conf_path)
            state_dir = cfg["STATE_DIR"]
            scores_path = os.path.join(state_dir, "highscores.json")
            ra_cache_path = os.path.join(state_dir, "ra_cache.json")

            parsed = urllib.parse.urlparse(self.path)
            path_clean = urllib.parse.unquote(parsed.path)
            qp = urllib.parse.parse_qs(parsed.query)

            if path_clean == "/health":
                self._send_json(200, {"status": "ok", "service": "bitmarquee-host"})
                return

            if path_clean == "/catalog":
                self._send_json(200, build_rom_catalog(cfg.get("ROMS_DIR", "")))
                return

            if path_clean == "/state":
                st = read_current_state(cfg)
                st["highscore"] = resolve_highscore(st["system"], st["rom"], cfg, scores_path, ra_cache_path) if (st["system"] and st["rom"]) else ""
                self._send_json(200, st)
                return

            if path_clean == "/highscore":
                sys_n = qp.get("system", [""])[0]
                rom_n = qp.get("rom", [""])[0]
                hs = resolve_highscore(sys_n, rom_n, cfg, scores_path, ra_cache_path) if (sys_n and rom_n) else ""
                self._send_json(200, {"system": sys_n, "rom": rom_n, "highscore": hs})
                return

            if path_clean.startswith("/state/"):
                rel = path_clean[len("/state/"):]
                allowed_roots = [state_dir, cfg.get("BASE_DIR", ""), cfg.get("RUNTIME_DIR", "")]
                for root in allowed_roots:
                    target = safe_join(root, rel)
                    if target and os.path.isfile(target):
                        with open(target, "rb") as f:
                            ctype = "application/gzip" if target.endswith(".tar.gz") else "text/plain; charset=utf-8"
                            self._send_bytes(200, ctype, f.read())
                            return
                self.send_response(404)
                self.end_headers()
                return

            self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            cfg = read_host_conf(conf_path)
            parsed = urllib.parse.urlparse(self.path)
            path_clean = urllib.parse.unquote(parsed.path)
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length) if length > 0 else b""

            if path_clean == "/state":
                try:
                    payload = json.loads(body.decode("utf-8")) if body else {}
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return
                mode = str(payload.get("mode", "browse")).strip()
                system = str(payload.get("system", "")).strip()
                rom = str(payload.get("rom", "")).strip()
                line = f"{mode}|{system}|{rom}\n"
                for target in {
                    os.path.join(cfg["STATE_DIR"], "current_game.txt"),
                    os.path.join(cfg["BASE_DIR"], "current_game.txt"),
                }:
                    atomic_write_text(target, line)
                self._send_json(200, {"status": "ok", "mode": mode, "system": system, "rom": rom})
                return

            self._send_json(404, {"error": "not_found"})

    return BitMarqueeHostHandler


def start_discovery_thread(bind_addr, api_port):
    def _loop():
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.settimeout(2.0)
            msg = json.dumps({"service": "ARCADE_MARQUEE_HOST", "port": api_port}).encode("utf-8")
            while True:
                try:
                    sock.sendto(msg, ("255.255.255.255", 8126))
                except Exception:
                    pass
                time.sleep(3.0)
        except Exception:
            pass

    t = threading.Thread(target=_loop, daemon=True)
    t.start()


def main():
    parser = argparse.ArgumentParser(description="BitMarquee Host Server")
    parser.add_argument("--config", dest="config_path", default="", help="Path to host.conf")
    args = parser.parse_args()

    conf_path = resolve_conf_path(args.config_path or None)
    cfg = read_host_conf(conf_path)
    os.makedirs(cfg["STATE_DIR"], exist_ok=True)
    os.makedirs(cfg["RUNTIME_DIR"], exist_ok=True)

    try:
        port = int(cfg.get("HOST_PORT_BASE", "8123"))
    except ValueError:
        port = 8123

    bind_addr = cfg.get("BIND_ADDR") or "0.0.0.0"
    start_discovery_thread(bind_addr, port)
    server = ThreadingHTTPServer((bind_addr, port), make_handler(conf_path))
    server.serve_forever()


if __name__ == "__main__":
    main()
