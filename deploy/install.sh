#!/usr/bin/env bash
# waveDJ installer for Debian 13 (trixie), e.g. on a Dell Wyse 3030 LT.
#
#   sudo ./deploy/install.sh            full interactive install
#   sudo ./deploy/install.sh --update   update the app only (keeps all settings and media)
#
# Safe to run again: each step checks what is already in place.
set -euo pipefail

APP_DIR=/opt/wavedj
DATA_DIR=/var/lib/wavedj
MEDIA_DIR=/srv/wavedj/media
CONF_DIR=/etc/wavedj
HELPER_DIR=/usr/local/lib/wavedj
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UPDATE_ONLY=0
[[ "${1:-}" == "--update" ]] && UPDATE_ONLY=1

say()  { printf '\n\033[1;32m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!! %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mError: %s\033[0m\n' "$*" >&2; exit 1; }
ask()  { local p="$1" d="${2:-}" a; read -r -p "$p${d:+ [$d]}: " a; echo "${a:-$d}"; }
ask_secret() {
  local p="$1" a b
  while true; do
    read -r -s -p "$p: " a; echo >&2
    read -r -s -p "Repeat: " b; echo >&2
    [[ "$a" == "$b" && ${#a} -ge 4 ]] && { echo "$a"; return; }
    warn "Passwords differ or are shorter than 4 characters, try again." >&2
  done
}

[[ $EUID -eq 0 ]] || die "run with sudo"
[[ -f "$SRC_DIR/pyproject.toml" ]] || die "run this from inside the wavedj checkout"

install_app() {
  say "Installing application to $APP_DIR"
  mkdir -p "$APP_DIR"
  # Copy the source (not the dev venv or dev data).
  tar -C "$SRC_DIR" --exclude=.venv --exclude=.git --exclude=dev-data --exclude=dev-media \
      --exclude=__pycache__ --exclude='*.egg-info' -cf - . | tar -C "$APP_DIR" -xf -
  [[ -x "$APP_DIR/venv/bin/python" ]] || python3 -m venv "$APP_DIR/venv"
  "$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
  "$APP_DIR/venv/bin/pip" install --quiet "$APP_DIR"
  # Root helpers for Settings > Clock and Settings > Storage; sudo allows nothing else.
  install -D -m 0755 "$SRC_DIR/deploy/timectl" "$HELPER_DIR/timectl"
  install -D -m 0755 "$SRC_DIR/deploy/storagectl" "$HELPER_DIR/storagectl"
  install -D -m 0755 "$SRC_DIR/deploy/netctl" "$HELPER_DIR/netctl"
  echo "wavedj ALL=(root) NOPASSWD: $HELPER_DIR/timectl, $HELPER_DIR/storagectl, $HELPER_DIR/netctl" > /etc/sudoers.d/wavedj.new
  chmod 440 /etc/sudoers.d/wavedj.new
  visudo -cf /etc/sudoers.d/wavedj.new >/dev/null || die "sudoers check failed"
  mv /etc/sudoers.d/wavedj.new /etc/sudoers.d/wavedj
  local uid; uid="$(id -u wavedj)"
  sed "s/@UID@/$uid/g" "$SRC_DIR/deploy/wavedj.service" > /etc/systemd/system/wavedj.service
  systemctl daemon-reload
}

setup_media_dir() {
  # Media starts in a small folder on the internal storage. A USB drive or a
  # network share can be set up later in the web page (Settings > Storage).
  mkdir -p "$MEDIA_DIR"
  if [[ ! -e "$MEDIA_DIR/.wavedj-media" ]] && { mountpoint -q "$MEDIA_DIR" || ! grep -qE "^[^#]\S*\s+$MEDIA_DIR\s" /etc/fstab; }; then
    echo "waveDJ media storage - do not delete" > "$MEDIA_DIR/.wavedj-media"
  fi
  if [[ -e "$MEDIA_DIR/.wavedj-media" ]]; then
    mkdir -p "$MEDIA_DIR/music" "$MEDIA_DIR/announcements" "$MEDIA_DIR/.tmp"
    # The media folder must belong to the service user. (A mounted drive or
    # share is already set up by Settings > Storage, so only fix the top level.)
    if mountpoint -q "$MEDIA_DIR"; then
      chown wavedj:wavedj "$MEDIA_DIR" "$MEDIA_DIR/music" "$MEDIA_DIR/announcements" "$MEDIA_DIR/.tmp" 2>/dev/null || true
    else
      chown -R wavedj:wavedj "$MEDIA_DIR"
    fi
  else
    warn "The configured USB drive / network share is not mounted; waveDJ will show 'Storage offline'."
  fi
  if mountpoint -q "$MEDIA_DIR"; then
    echo "Media is on $(findmnt -no SOURCE "$MEDIA_DIR"). Change it any time under Settings > Storage."
  else
    echo "Media is in $MEDIA_DIR on the internal storage. Add a USB drive or network share under Settings > Storage."
  fi
}

start_service() {
  systemctl restart wavedj || true
  sleep 4
  if systemctl is-active --quiet wavedj; then
    return 0
  fi
  warn "waveDJ did not start. The last log lines are below - please send them for help."
  journalctl -u wavedj -n 40 --no-pager || true
  return 1
}

PACKAGES=(
  python3 python3-venv python3-pip mpv ffmpeg alsa-utils alsa-ucm-conf alsa-topology-conf
  pipewire pipewire-pulse pipewire-alsa wireplumber pulseaudio-utils dbus-user-session
  samba cifs-utils exfatprogs dosfstools ntfs-3g fdisk avahi-daemon systemd-timesyncd sudo rsync
  network-manager wpasupplicant wireless-regdb
)
NEED_REBOOT=0
REBOOT_REASONS=()
NET_IFACES_FILE="${WAVEDJ_IFACES_FILE:-/etc/network/interfaces}"
ACPI_DIR="${WAVEDJ_ACPI_DIR:-/sys/bus/acpi/devices}"
APT_DIR="${WAVEDJ_APT_DIR:-/etc/apt}"

install_packages() {
  say "Installing packages (this can take a few minutes)"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -y -q --no-install-recommends "${PACKAGES[@]}"
}

# Intel Atom boxes (e.g. Wyse 3040, Cherry Trail) play sound through Intel's
# low-power audio DSP, which needs firmware from Debian's non-free-firmware
# section. Ordinary HD-Audio boxes (e.g. Wyse 3030 LT) need none of this.
has_intel_lpe_audio() {
  grep -qsxE '808622A8|80860F28' "$ACPI_DIR"/*/hid
}

add_nonfree_firmware() {
  local f
  for f in "$APT_DIR/sources.list.d/debian.sources" "$APT_DIR/sources.list"; do
    [[ -f "$f" ]] || continue
    [[ -e "$f.wavedj.bak" ]] || cp "$f" "$f.wavedj.bak"
    if [[ "$f" == *.sources ]]; then
      # deb822: add to each "Components:" line that has main
      sed -i -E '/^Components:/{/non-free-firmware/!{/[[:space:]]main([[:space:]]|$)/ s/[[:space:]]*$/ non-free-firmware/}}' "$f"
    else
      sed -i -E '/^deb(-src)?[[:space:]].*debian/{/non-free-firmware/!{/[[:space:]]main([[:space:]]|$)/ s/[[:space:]]*$/ non-free-firmware/}}' "$f"
    fi
  done
}

setup_audio_hw() {
  has_intel_lpe_audio || return 0
  say "Intel Atom audio detected (e.g. Wyse 3040): installing sound firmware"
  if ! apt-cache policy firmware-sof-signed 2>/dev/null | grep -q 'Candidate: [^(]'; then
    echo "Enabling Debian's non-free-firmware packages for the audio firmware."
    add_nonfree_firmware
    apt-get update -q
  fi
  local fw=(firmware-sof-signed firmware-intel-sound) missing=0 p
  for p in "${fw[@]}"; do
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'install ok installed' || missing=1
  done
  if ! apt-get install -y -q --no-install-recommends "${fw[@]}" alsa-ucm-conf alsa-topology-conf; then
    warn "Could not install the audio firmware; sound may not work on this box."
    return 0
  fi
  if [[ $missing -eq 1 ]]; then NEED_REBOOT=1; REBOOT_REASONS+=("enable sound"); fi
  return 0
}

# Hand the network from ifupdown to NetworkManager (Settings > Network). The
# old stanzas are commented out, not deleted (backup kept); NetworkManager
# takes over with DHCP at the next boot, so an SSH session is never cut.
migrate_to_networkmanager() {
  local f="$NET_IFACES_FILE" tmp
  [[ -f "$f" ]] || return 0
  if grep -qE '^[[:space:]]*wpa-(ssid|psk|conf)' "$f"; then
    # Wi-Fi was set up by the Debian installer here; taking it away would leave
    # the box offline after a reboot. Leave it alone and explain.
    warn "Wi-Fi is configured in $f, so the network is left as it is."
    warn "Settings > Network needs NetworkManager: connect a network cable, comment out the Wi-Fi lines in $f, run this installer again and reboot."
    return 0
  fi
  tmp="$(mktemp)"
  awk '
    /^[[:space:]]*#/ { print; next }
    /^(auto|allow-hotplug|allow-auto)[[:space:]]/ {
      keep = ""; other = 0
      for (i = 2; i <= NF; i++) { if ($i == "lo") keep = "lo"; else other++ }
      if (other) {
        if (keep != "") print $1 " lo"
        print "# waveDJ: managed by NetworkManager now: " $0
        inblock = 0; next
      }
    }
    /^iface[[:space:]]/ {
      if ($2 != "lo") { print "# waveDJ: managed by NetworkManager now: " $0; inblock = 1; next }
      inblock = 0
    }
    /^[[:space:]]+[^[:space:]]/ { if (inblock) { print "# waveDJ: managed by NetworkManager now: " $0; next } }
    /^[^[:space:]]/ { inblock = 0 }
    { print }
  ' "$f" > "$tmp"
  if cmp -s "$f" "$tmp"; then
    rm -f "$tmp"
    return 0
  fi
  [[ -e "$f.wavedj.bak" ]] || cp "$f" "$f.wavedj.bak"
  cat "$tmp" > "$f"
  rm -f "$tmp"
  NEED_REBOOT=1
  REBOOT_REASONS+=("let waveDJ manage the network")
}

# Wi-Fi adapters usually need non-free firmware. Install the common packages
# when the box has a PCI network controller or a wireless device.
has_wifi_hw() {
  grep -qs '^0x0280' /sys/bus/pci/devices/*/class || compgen -G "/sys/class/ieee80211/*" >/dev/null
}

setup_wifi_hw() {
  has_wifi_hw || return 0
  say "Wi-Fi adapter detected: installing Wi-Fi firmware"
  if ! apt-cache policy firmware-iwlwifi 2>/dev/null | grep -q 'Candidate: [^(]'; then
    add_nonfree_firmware
    apt-get update -q
  fi
  apt-get install -y -q --no-install-recommends firmware-iwlwifi firmware-realtek firmware-atheros \
    firmware-brcm80211 firmware-misc-nonfree || warn "Could not install all Wi-Fi firmware packages."
  return 0
}

setup_network() {
  migrate_to_networkmanager
  setup_wifi_hw
  systemctl enable NetworkManager >/dev/null 2>&1 || true
}

reboot_note() {
  if [[ $NEED_REBOOT -eq 1 ]]; then
    local IFS=", "
    warn "Reboot once to ${REBOOT_REASONS[*]}:  sudo reboot"
  fi
}

if [[ $UPDATE_ONLY -eq 1 ]]; then
  id wavedj >/dev/null 2>&1 || die "waveDJ is not installed yet; run without --update"
  if [[ -f "$CONF_DIR/.installed" ]]; then
    install_packages
    setup_audio_hw
    setup_network
    install_app
    say "Media folder"
    setup_media_dir
    say "Restarting waveDJ"
    if start_service; then say "Updated and restarted."; else exit 1; fi
    reboot_note
    exit 0
  fi
  warn "The first install did not finish - running the full install instead."
fi

# ---------------------------------------------------------------- packages
install_packages
setup_audio_hw
setup_network

# -------------------------------------------------------------------- user
say "Creating the wavedj service user"
if ! id wavedj >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "$DATA_DIR" --shell /usr/sbin/nologin wavedj
fi
usermod -aG audio wavedj
mkdir -p "$DATA_DIR" "$CONF_DIR" "$MEDIA_DIR"
chown wavedj:wavedj "$DATA_DIR"
chmod 750 "$DATA_DIR"
# Lingering starts the user's systemd instance (and PipeWire) at boot, without a login.
loginctl enable-linger wavedj

# ------------------------------------------------------------------ storage
say "Media folder"
setup_media_dir

# ---------------------------------------------------------------- the app
install_app

# ------------------------------------------------------------------- audio
say "Audio"
# Unmute the onboard sound card and set sane levels (names differ per card).
for ctl in Master Headphone Speaker PCM "Line Out" Front; do
  amixer -q -c 0 sset "$ctl" 90% unmute 2>/dev/null || true
done
alsactl store 2>/dev/null || true
systemctl start "user@$(id -u wavedj).service"

# --------------------------------------------------------------------- clock
say "Clock"
current_tz="$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)"
tz="$(ask "Time zone (e.g. America/New_York, Europe/London)" "$current_tz")"
timedatectl set-timezone "$tz" || warn "could not set time zone '$tz' (you can change it later in Settings)"
timedatectl set-ntp true || true

# --------------------------------------------------------------- passwords
say "Passwords"
if sudo -u wavedj WAVEDJ_DATA="$DATA_DIR" "$APP_DIR/venv/bin/python" -c \
   "import sys; from wavedj.db import DB; sys.exit(0 if DB('$DATA_DIR/wavedj.db').get_setting('password_hash') else 1)" 2>/dev/null; then
  echo "A web admin password is already set (change it in Settings)."
else
  webpw="$(ask_secret "Choose the web admin password")"
  printf '%s\n' "$webpw" | sudo -u wavedj WAVEDJ_DATA="$DATA_DIR" "$APP_DIR/venv/bin/wavedj" set-password --stdin
fi

if ! grep -q "waveDJ shares" /etc/samba/smb.conf; then
  cat "$SRC_DIR/deploy/smb.conf.snippet" >> /etc/samba/smb.conf
fi
if ! pdbedit -L 2>/dev/null | grep -q '^wavedj:'; then
  echo "File sharing: Windows/Mac users log in to \\\\$(hostname)\\music as user 'wavedj'."
  smbpw="$(ask_secret "Choose the file-sharing (Samba) password")"
  printf '%s\n%s\n' "$smbpw" "$smbpw" | smbpasswd -s -a wavedj >/dev/null
fi
systemctl restart smbd nmbd 2>/dev/null || systemctl restart smbd

# ------------------------------------------------------------------- start
say "Starting waveDJ"
systemctl enable --now avahi-daemon >/dev/null 2>&1 || true
systemctl enable wavedj
start_service || die "installation finished, but the waveDJ service is not running (see the log above)"
date -Is > "$CONF_DIR/.installed"
reboot_note

ip4="$(hostname -I | awk '{print $1}')"
cat <<EOF

waveDJ is installed.

  Web page:      http://$(hostname).local   or   http://$ip4
  File shares:   \\\\$(hostname)\\music  and  \\\\$(hostname)\\announcements   (user: wavedj)
  Logs:          journalctl -u wavedj -f
  Update later:  cd $SRC_DIR && git pull && sudo ./deploy/install.sh --update

EOF
