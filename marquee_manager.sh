#!/usr/bin/env sh
set -eu

# BitMarquee Manager - Hardware- & resolution-agnostic installer/controller
# Targets: AMD, Intel, NVIDIA, and Raspberry Pi across Linux distros & Batocera

APP_NAME="bitmarquee"
REPO_OWNER="${BITMARQUEE_REPO_OWNER:-Sm0k3d0uT}"
REPO_NAME="${BITMARQUEE_REPO_NAME:-MasterMarquee}"
BRANCH="${BITMARQUEE_BRANCH:-main}"
REPO_RAW_URL="https://raw.githubusercontent.com/${REPO_OWNER}/${REPO_NAME}/${BRANCH}"

GITHUB_TOKEN="${GITHUB_TOKEN:-}"

OS_ID="unknown"
OS_FAMILY="unknown"
PKG_MANAGER="none"
INIT_SYSTEM="standalone"

INSTALL_DIR=""
CONFIG_DIR=""
STATE_DIR=""
RUNTIME_DIR="/dev/shm/bitmarquee"
CONFIG_FILE=""
HOST_CONF_FILE=""
HOST_SERVER_BIN=""
WEB_UI_BIN=""
HOTKEY_BIN=""
STATE_HELPER_BIN=""

DISPLAY_BACKEND="none"
DISPLAY_OUTPUT="auto"
DISPLAY_WIDTH="auto"
DISPLAY_HEIGHT="auto"
HAS_MPV=0
HAS_FFMPEG=0
HAS_FBI=0
HAS_MAGICK=0

log_info() {
    printf '[BitMarquee] %s\n' "$1"
}

log_warn() {
    printf '[BitMarquee][WARN] %s\n' "$1" >&2
}

log_err() {
    printf '[BitMarquee][ERROR] %s\n' "$1" >&2
}

fetch_file() {
    rel_path="$1"
    dest_path="$2"
    script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" 2>/dev/null && pwd || pwd)"
    mkdir -p "$(dirname "$dest_path")"

    if [ -f "${script_dir}/${rel_path}" ]; then
        cp -f "${script_dir}/${rel_path}" "$dest_path"
        return 0
    fi

    if command -v curl >/dev/null 2>&1; then
        if [ -n "$GITHUB_TOKEN" ]; then
            curl -fsSL -H "Authorization: Bearer ${GITHUB_TOKEN}" "${REPO_RAW_URL}/${rel_path}" -o "$dest_path"
        else
            curl -fsSL "${REPO_RAW_URL}/${rel_path}" -o "$dest_path"
        fi
        return $?
    elif command -v wget >/dev/null 2>&1; then
        if [ -n "$GITHUB_TOKEN" ]; then
            wget -q --header="Authorization: Bearer ${GITHUB_TOKEN}" "${REPO_RAW_URL}/${rel_path}" -O "$dest_path"
        else
            wget -q "${REPO_RAW_URL}/${rel_path}" -O "$dest_path"
        fi
        return $?
    fi

    log_err "Neither curl nor wget is available to fetch ${rel_path}"
    return 1
}

# Detect OS family, specific ID, and package manager
detect_os() {
    OS_ID="unknown"
    OS_FAMILY="unknown"
    PKG_MANAGER="none"

    if [ -f /batocera.conf ] || grep -qiE '^ID="?batocera"?' /etc/os-release 2>/dev/null; then
        OS_ID="batocera"
        OS_FAMILY="batocera"
        PKG_MANAGER="none"
        return 0
    fi

    if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091
        . /etc/os-release
        OS_ID="$(printf '%s' "${ID:-unknown}" | tr '[:upper:]' '[:lower:]')"
        id_like="$(printf '%s' "${ID_LIKE:-}" | tr '[:upper:]' '[:lower:]')"
    else
        id_like=""
    fi

    case "$OS_ID" in
        debian|ubuntu|raspbian|dietpi|linuxmint|pop|mx|antix)
            OS_FAMILY="debian"
            ;;
        arch|manjaro|endeavouros|garuda|steamos)
            OS_FAMILY="arch"
            ;;
        fedora|rhel|centos|rocky|almalinux|nobara)
            OS_FAMILY="fedora"
            ;;
        alpine)
            OS_FAMILY="alpine"
            ;;
        opensuse*|suse*)
            OS_FAMILY="suse"
            ;;
        *)
            case " $id_like " in
                *" debian "*|*" ubuntu "*) OS_FAMILY="debian" ;;
                *" arch "*) OS_FAMILY="arch" ;;
                *" fedora "*|*" rhel "*) OS_FAMILY="fedora" ;;
                *" alpine "*) OS_FAMILY="alpine" ;;
                *" suse "*|*" opensuse "*) OS_FAMILY="suse" ;;
            esac
            ;;
    esac

    case "$OS_FAMILY" in
        debian)
            command -v apt-get >/dev/null 2>&1 && PKG_MANAGER="apt"
            ;;
        arch)
            command -v pacman >/dev/null 2>&1 && PKG_MANAGER="pacman"
            ;;
        fedora)
            command -v dnf >/dev/null 2>&1 && PKG_MANAGER="dnf"
            ;;
        alpine)
            command -v apk >/dev/null 2>&1 && PKG_MANAGER="apk"
            ;;
        suse)
            command -v zypper >/dev/null 2>&1 && PKG_MANAGER="zypper"
            ;;
    esac

    if [ "$PKG_MANAGER" = "none" ]; then
        for mgr in apt-get pacman dnf apk zypper; do
            if command -v "$mgr" >/dev/null 2>&1; then
                case "$mgr" in
                    apt-get) PKG_MANAGER="apt" ;;
                    *) PKG_MANAGER="$mgr" ;;
                esac
                break
            fi
        done
    fi
}

# Detect init / service manager
detect_init() {
    INIT_SYSTEM="standalone"

    if [ "$OS_FAMILY" = "batocera" ]; then
        INIT_SYSTEM="batocera"
        return 0
    fi

    if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
        INIT_SYSTEM="systemd"
        return 0
    fi

    if command -v rc-service >/dev/null 2>&1 && command -v rc-update >/dev/null 2>&1; then
        INIT_SYSTEM="openrc"
        return 0
    fi

    if [ -x /sbin/openrc-init ]; then
        INIT_SYSTEM="openrc"
        return 0
    fi
}

# Resolve persistent paths across Batocera vs. standard Linux
resolve_paths() {
    if [ "$OS_FAMILY" = "batocera" ]; then
        INSTALL_DIR="/userdata/system/bitmarquee"
        CONFIG_DIR="/userdata/system/bitmarquee/config"
        STATE_DIR="/userdata/system/bitmarquee/state"
    elif [ "$(id -u)" -eq 0 ]; then
        INSTALL_DIR="/opt/bitmarquee"
        CONFIG_DIR="/etc/bitmarquee"
        STATE_DIR="/var/lib/bitmarquee"
    else
        base_dir="${XDG_DATA_HOME:-$HOME/.local/share}/bitmarquee"
        cfg_base="${XDG_CONFIG_HOME:-$HOME/.config}/bitmarquee"
        INSTALL_DIR="$base_dir/app"
        CONFIG_DIR="$cfg_base"
        STATE_DIR="$base_dir/state"
    fi

    CONFIG_FILE="$CONFIG_DIR/bitmarquee.conf"
    HOST_CONF_FILE="$CONFIG_DIR/host.conf"
    HOST_SERVER_BIN="$INSTALL_DIR/core/host_server.py"
    WEB_UI_BIN="$INSTALL_DIR/core/web_ui.py"
    HOTKEY_BIN="$INSTALL_DIR/core/hotkey_listener.py"
    STATE_HELPER_BIN="$INSTALL_DIR/core/bitmarquee_state.sh"
}

run_priv() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    elif command -v doas >/dev/null 2>&1; then
        doas "$@"
    else
        log_err "Root privileges or sudo/doas required to run: $*"
        return 1
    fi
}

# Install logical packages across supported package managers
install_pkgs() {
    if [ "$PKG_MANAGER" = "none" ]; then
        log_warn "No system package manager available on $OS_ID; skipping package install."
        return 0
    fi

    case "$PKG_MANAGER" in
        apt)
            run_priv apt-get update -qq
            for logical in "$@"; do
                case "$logical" in
                    python) pkg="python3" ;;
                    curl) pkg="curl" ;;
                    mpv) pkg="mpv" ;;
                    ffmpeg) pkg="ffmpeg" ;;
                    fbi) pkg="fbi" ;;
                    imagemagick) pkg="imagemagick" ;;
                    *) pkg="$logical" ;;
                esac
                run_priv env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$pkg" || \
                    log_warn "Optional package '$pkg' could not be installed via apt."
            done
            ;;
        pacman)
            for logical in "$@"; do
                case "$logical" in
                    python) pkg="python" ;;
                    curl) pkg="curl" ;;
                    mpv) pkg="mpv" ;;
                    ffmpeg) pkg="ffmpeg" ;;
                    fbi) pkg="fbi" ;;
                    imagemagick) pkg="imagemagick" ;;
                    *) pkg="$logical" ;;
                esac
                run_priv pacman -Sy --noconfirm --needed "$pkg" || \
                    log_warn "Optional package '$pkg' could not be installed via pacman."
            done
            ;;
        dnf)
            for logical in "$@"; do
                case "$logical" in
                    python) pkg="python3" ;;
                    curl) pkg="curl" ;;
                    mpv) pkg="mpv" ;;
                    ffmpeg) pkg="ffmpeg" ;;
                    fbi) pkg="fbi" ;;
                    imagemagick) pkg="ImageMagick" ;;
                    *) pkg="$logical" ;;
                esac
                run_priv dnf install -y "$pkg" || \
                    log_warn "Optional package '$pkg' could not be installed via dnf."
            done
            ;;
        apk)
            for logical in "$@"; do
                case "$logical" in
                    python) pkg="python3" ;;
                    curl) pkg="curl" ;;
                    mpv) pkg="mpv" ;;
                    ffmpeg) pkg="ffmpeg" ;;
                    fbi) pkg="" ;;
                    imagemagick) pkg="imagemagick" ;;
                    *) pkg="$logical" ;;
                esac
                [ -n "$pkg" ] && {
                    run_priv apk add --no-cache "$pkg" || \
                        log_warn "Optional package '$pkg' could not be installed via apk."
                }
            done
            ;;
        zypper)
            for logical in "$@"; do
                case "$logical" in
                    python) pkg="python3" ;;
                    curl) pkg="curl" ;;
                    mpv) pkg="mpv" ;;
                    ffmpeg) pkg="ffmpeg" ;;
                    fbi) pkg="fbida" ;;
                    imagemagick) pkg="ImageMagick" ;;
                    *) pkg="$logical" ;;
                esac
                run_priv zypper --non-interactive install "$pkg" || \
                    log_warn "Optional package '$pkg' could not be installed via zypper."
            done
            ;;
    esac
}

# Probe available tools and dynamically detect display backend & native resolution
detect_display() {
    HAS_MPV=0
    HAS_FFMPEG=0
    HAS_FBI=0
    HAS_MAGICK=0

    command -v mpv >/dev/null 2>&1 && HAS_MPV=1
    command -v ffmpeg >/dev/null 2>&1 && HAS_FFMPEG=1
    command -v fbi >/dev/null 2>&1 && HAS_FBI=1
    command -v convert >/dev/null 2>&1 && HAS_MAGICK=1

    DISPLAY_BACKEND="none"
    DISPLAY_OUTPUT="auto"
    DISPLAY_WIDTH="auto"
    DISPLAY_HEIGHT="auto"

    if [ -n "${WAYLAND_DISPLAY:-}" ]; then
        DISPLAY_BACKEND="wayland"
    elif [ -n "${DISPLAY:-}" ]; then
        DISPLAY_BACKEND="x11"
    elif ls /dev/dri/card* >/dev/null 2>&1; then
        DISPLAY_BACKEND="drm"
    elif [ -e /dev/fb0 ]; then
        DISPLAY_BACKEND="fbdev"
    fi

    for mode_file in /sys/class/drm/card*-*/modes; do
        [ -r "$mode_file" ] || continue
        mode_line="$(head -n 1 "$mode_file" 2>/dev/null || true)"
        case "$mode_line" in
            *x*)
                conn_dir="$(dirname "$mode_file")"
                status_file="$conn_dir/status"
                if [ -r "$status_file" ] && grep -qi '^connected$' "$status_file" 2>/dev/null; then
                    DISPLAY_OUTPUT="$(basename "$conn_dir" | sed -E 's/^card[0-9]+-//')"
                    DISPLAY_WIDTH="${mode_line%x*}"
                    DISPLAY_HEIGHT="${mode_line#*x}"
                    break
                fi
                ;;
        esac
    done

    if [ "$DISPLAY_WIDTH" = "auto" ] && [ -r /sys/class/graphics/fb0/virtual_size ]; then
        fb_size="$(cat /sys/class/graphics/fb0/virtual_size 2>/dev/null || true)"
        case "$fb_size" in
            *,*)
                DISPLAY_WIDTH="${fb_size%,*}"
                DISPLAY_HEIGHT="${fb_size#*,}"
                [ "$DISPLAY_OUTPUT" = "auto" ] && DISPLAY_OUTPUT="fb0"
                ;;
        esac
    fi
}

write_default_configs() {
    mkdir -p "$CONFIG_DIR" "$STATE_DIR" "$RUNTIME_DIR" "$INSTALL_DIR/marquees/custom/startup" "$INSTALL_DIR/marquees/custom/systems" "$INSTALL_DIR/marquees/custom/controls" "$INSTALL_DIR/marquees/custom/effects" "$INSTALL_DIR/marquees/systems"

    if [ ! -f "$CONFIG_FILE" ]; then
        cat > "$CONFIG_FILE" <<EOF
CLIENT_MODE=local
MARQUEE_MODE=native
HOST_IP=127.0.0.1
HOST_PORT_BASE=8123
WEB_UI_PORT=8080
BASE_DIR=$INSTALL_DIR
CONFIG_DIR=$CONFIG_DIR
STATE_DIR=$STATE_DIR
RUNTIME_DIR=$RUNTIME_DIR
MEDIA_DIR=$INSTALL_DIR/marquees
DISPLAY_BACKEND=$DISPLAY_BACKEND
DISPLAY_OUTPUT=$DISPLAY_OUTPUT
DISPLAY_WIDTH=$DISPLAY_WIDTH
DISPLAY_HEIGHT=$DISPLAY_HEIGHT
FIT_MODE=cover
TRANSITION_MODE=none
OVERLAY_EFFECT=none
ENABLE_HIGHSCORES=true
ENABLE_CONTROLS=true
ENABLE_VIDEO=true
EOF
    fi

    if [ ! -f "$HOST_CONF_FILE" ]; then
        cat > "$HOST_CONF_FILE" <<EOF
BASE_DIR=$INSTALL_DIR
CONFIG_DIR=$CONFIG_DIR
STATE_DIR=$STATE_DIR
RUNTIME_DIR=$RUNTIME_DIR
ROMS_DIR=
THEMES_DIR=
BIND_ADDR=0.0.0.0
HOST_PORT_BASE=8123
PIXELCADE_HW_IP=
RA_USER=
RA_API_KEY=
RA_LOG_DIRS=
EOF
    fi
}

setup_service() {
    case "$INIT_SYSTEM" in
        systemd)
            unit_path="/etc/systemd/system/bitmarquee-host.service"
            run_priv tee "$unit_path" >/dev/null <<EOF
[Unit]
Description=BitMarquee Host Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/env python3 $HOST_SERVER_BIN --config $HOST_CONF_FILE
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
            run_priv systemctl daemon-reload
            run_priv systemctl enable --now bitmarquee-host.service
            ;;
        openrc)
            init_script="/etc/init.d/bitmarquee-host"
            run_priv tee "$init_script" >/dev/null <<EOF
#!/sbin/openrc-run

name="BitMarquee Host Server"
command="/usr/bin/env"
command_args="python3 $HOST_SERVER_BIN --config $HOST_CONF_FILE"
command_background=true
pidfile="/run/bitmarquee-host.pid"

depend() {
    need net
}
EOF
            run_priv chmod +x "$init_script"
            run_priv rc-update add bitmarquee-host default
            run_priv rc-service bitmarquee-host start
            ;;
        batocera)
            custom_sh="/userdata/system/custom.sh"
            touch "$custom_sh"
            chmod +x "$custom_sh"
            hook_line="python3 $HOST_SERVER_BIN --config $HOST_CONF_FILE &"
            if ! grep -Fq "$HOST_SERVER_BIN" "$custom_sh" 2>/dev/null; then
                printf '\n%s\n' "$hook_line" >> "$custom_sh"
            fi
            ;;
        standalone)
            log_info "Standalone init detected; start host server with: python3 $HOST_SERVER_BIN --config $HOST_CONF_FILE"
            ;;
    esac
}

service_action() {
    action="${1:-status}"
    case "$INIT_SYSTEM" in
        systemd)
            run_priv systemctl "$action" bitmarquee-host.service
            ;;
        openrc)
            run_priv rc-service bitmarquee-host "$action"
            ;;
        batocera)
            case "$action" in
                start)
                    python3 "$HOST_SERVER_BIN" --config "$HOST_CONF_FILE" >/dev/null 2>&1 &
                    ;;
                stop)
                    pkill -f "$HOST_SERVER_BIN" 2>/dev/null || true
                    ;;
                restart)
                    pkill -f "$HOST_SERVER_BIN" 2>/dev/null || true
                    sleep 1
                    python3 "$HOST_SERVER_BIN" --config "$HOST_CONF_FILE" >/dev/null 2>&1 &
                    ;;
                status)
                    pgrep -f "$HOST_SERVER_BIN" >/dev/null 2>&1 && log_info "Running" || log_info "Stopped"
                    ;;
            esac
            ;;
        *)
            log_warn "No managed service registered for init system '$INIT_SYSTEM'."
            ;;
    esac
}

install_bitmarquee() {
    detect_os
    detect_init
    resolve_paths
    detect_display

    log_info "OS: $OS_ID (family: $OS_FAMILY, pkg: $PKG_MANAGER, init: $INIT_SYSTEM)"
    log_info "Display probe: backend=$DISPLAY_BACKEND output=$DISPLAY_OUTPUT res=${DISPLAY_WIDTH}x${DISPLAY_HEIGHT}"

    install_pkgs python curl mpv ffmpeg fbi imagemagick
    write_default_configs

    fetch_file "core/host_server.py" "$HOST_SERVER_BIN" || log_warn "Could not stage host_server.py yet."
    fetch_file "core/web_ui.py" "$WEB_UI_BIN" || log_warn "Could not stage web_ui.py yet."
    fetch_file "core/hotkey_listener.py" "$HOTKEY_BIN" || log_warn "Could not stage hotkey_listener.py yet."
    if fetch_file "core/bitmarquee_state.sh" "$STATE_HELPER_BIN"; then
        chmod +x "$STATE_HELPER_BIN" || true
    else
        log_warn "Could not stage bitmarquee_state.sh yet."
    fi

    setup_service
    log_info "BitMarquee setup complete. Config: $CONFIG_FILE | Host Config: $HOST_CONF_FILE"
}

print_status() {
    detect_os
    detect_init
    resolve_paths
    detect_display
    printf 'OS_ID=%s\nOS_FAMILY=%s\nPKG_MANAGER=%s\nINIT_SYSTEM=%s\nINSTALL_DIR=%s\nCONFIG_FILE=%s\nHOST_CONF_FILE=%s\nSTATE_HELPER_BIN=%s\nDISPLAY_BACKEND=%s\nDISPLAY_OUTPUT=%s\nDISPLAY_RES=%sx%s\nTOOLS=mpv:%s,ffmpeg:%s,fbi:%s,magick:%s\n' \
        "$OS_ID" "$OS_FAMILY" "$PKG_MANAGER" "$INIT_SYSTEM" "$INSTALL_DIR" "$CONFIG_FILE" "$HOST_CONF_FILE" "$STATE_HELPER_BIN" \
        "$DISPLAY_BACKEND" "$DISPLAY_OUTPUT" "$DISPLAY_WIDTH" "$DISPLAY_HEIGHT" \
        "$HAS_MPV" "$HAS_FFMPEG" "$HAS_FBI" "$HAS_MAGICK"
}

usage() {
    cat <<EOF
Usage: $0 <command> [args]
Commands:
  install             Detect OS/init/display, install dependencies, write config, enable service
  status              Print detected OS, init, paths, display backend/resolution, and tool availability
  start|stop|restart  Control bitmarquee-host service across systemd, openrc, or batocera
EOF
}

main() {
    cmd="${1:-install}"
    case "$cmd" in
        install)
            install_bitmarquee
            ;;
        status)
            print_status
            ;;
        start|stop|restart)
            detect_os
            detect_init
            resolve_paths
            service_action "$cmd"
            ;;
        -h|--help|help)
            usage
            ;;
        *)
            usage
            exit 1
            ;;
    esac
}

main "$@"
