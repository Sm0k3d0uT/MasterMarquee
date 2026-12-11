import json, os, re, socket, subprocess, tempfile, threading, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONF_PATH = os.path.join(BASE_DIR, "host.conf")
SCORES_PATH = os.path.join(BASE_DIR, "highscores.json")
RA_CACHE_PATH = os.path.join(BASE_DIR, "ra_cache.json")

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

def read_host_conf():
    cfg = {
        "BASE_DIR": BASE_DIR, "ROMS_DIR": "", "THEMES_DIR": "",
        "BIND_ADDR": "0.0.0.0", "PIXELCADE_HW_IP": "",
        "RA_USER": "", "RA_API_KEY": "", "RA_LOG_DIRS": ""
    }
    if os.path.exists(CONF_PATH):
        with open(CONF_PATH, encoding="utf-8") as f:
            for line in f:
                if "=" in line and not line.strip().startswith("#"):
                    k, v = line.strip().split("=", 1)
                    cfg[k] = v.strip('"')
    if not cfg.get("BASE_DIR"):
        cfg["BASE_DIR"] = BASE_DIR
    return cfg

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

def safe_join(root_dir, rel_path):
    if not root_dir:
        return None
    root_abs = os.path.abspath(root_dir)
    target_abs = os.path.abspath(os.path.join(root_abs, rel_path.lstrip("/")))
    return target_abs if (target_abs == root_abs or target_abs.startswith(root_abs + os.sep)) else None

def load_json(path):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_json(path, data):
    try:
        atomic_write_text(path, json.dumps(data, indent=2))
    except Exception:
        pass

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
    for bin_path in ("/usr/bin/hitotext", "/usr/local/bin/hitotext", os.path.join(BASE_DIR, "hitotext")):
        if os.path.isfile(bin_path) and os.access(bin_path, os.X_OK):
            try:
                out = subprocess.check_output([bin_path, "-r", hi_file], timeout=2, stderr=subprocess.DEVNULL).decode("utf-8", errors="ignore")
                lines = [line.strip() for line in out.splitlines() if line.strip() and not line.startswith("RANK")]
                if lines:
                    parts = re.split(r"\s+|\|", lines[0])
                    if len(parts) >= 2:
                        return f"1ST: {parts[1]} ({parts[2]})" if len(parts) >= 3 else f"1ST: {parts[1]}"
            except Exception:
                pass
    return ""

def get_ra_score(sys_name, rom_name, cfg):
    ra_user = cfg.get("RA_USER", "").strip()
    ra_key = cfg.get("RA_API_KEY", "").strip()
    if not ra_user or not ra_key:
        return ""
    cache = load_json(RA_CACHE_PATH)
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
            url = f"https://retroachievements.org/API/API_GetGameInfoAndUserProgress.php?z={urllib.parse.quote(ra_user)}&y={urllib.parse.quote(ra_key)}&u={urllib.parse.quote(ra_user)}&g={game_id}"
            req = urllib.request.urlopen(url, timeout=2.5)
            data = json.loads(req.read().decode("utf-8"))
            earned = data.get("NumAwardedToUser", 0)
            total = data.get("NumAchievements", 0)
            if total > 0:
                score_str = f"RA: {earned}/{total} Achievements ({ra_user})"
        except Exception:
            pass
    cache[cache_key] = {"ts": now, "score": score_str}
    save_json(RA_CACHE_PATH, cache)
    return score_str

def resolve_highscore(sys_name, rom_name, cfg):
    scores = load_json(SCORES_PATH)
    key = f"{sys_name}/{rom_name}"
    if key in scores and scores[key]:
        return str(scores[key])
    mame_sc = get_mame_hiscore(sys_name, rom_name, cfg.get("ROMS_DIR", ""))
    if mame_sc:
        return mame_sc
    ra_sc = get_ra