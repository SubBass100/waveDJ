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
HELPER=/usr/local/lib/wavedj/timectl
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
  install -D -m 0755 "$SRC_DIR/deploy/timectl" "$HELPER"
  local uid; uid="$(id -u wavedj)"
  sed "s/@UID@/$uid/g" "$SRC_DIR/deploy/wavedj.service" > /etc/systemd/system/wavedj.service
  systemctl daemon-reload
}

if [[ $UPDATE_ONLY -eq 1 ]]; then
  id wavedj >/dev/null 2>&1 || die "waveDJ is not installed yet; run without --update"
  install_app
  systemctl restart wavedj
  say "Updated and restarted."
  exit 0
fi

# ---------------------------------------------------------------- packages
say "Installing packages (this can take a few minutes)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q --no-install-recommends \
  python3 python3-venv python3-pip mpv ffmpeg alsa-utils \
  pipewire pipewire-pulse pipewire-alsa wireplumber dbus-user-session \
  samba cifs-utils exfatprogs dosfstools avahi-daemon systemd-timesyncd sudo rsync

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
say "Music storage"
echo "Where should the music and announcements live?"
echo "  1) A USB drive plugged into this box (recommended)"
echo "  2) A network share (SMB/NAS)"
echo "  3) The internal storage (only for small libraries)"
echo "  4) Leave $MEDIA_DIR as it is (already set up)"
choice="$(ask "Choose" 1)"
fstab_add() { # $1 = mount point, $2 = full fstab line
  sed -i "\# $1 #d" /etc/fstab
  echo "$2" >> /etc/fstab
  systemctl daemon-reload
}
case "$choice" in
  1)
    echo
    echo "USB disks found:"
    lsblk -dpno NAME,SIZE,MODEL,TRAN | awk '$NF=="usb"' || true
    echo
    lsblk -pno NAME,SIZE,FSTYPE,LABEL,MOUNTPOINT $(lsblk -dpno NAME,TRAN | awk '$2=="usb"{print $1}') 2>/dev/null || true
    dev="$(ask "Partition to use (e.g. /dev/sdb1), or a whole disk to format (e.g. /dev/sdb)")"
    [[ -b "$dev" ]] || die "$dev is not a block device"
    root_src="$(findmnt -no SOURCE /)"
    [[ "$root_src" == "$dev"* ]] && die "$dev holds the operating system"
    fstype="$(lsblk -no FSTYPE "$dev" | head -1)"
    if [[ "$(lsblk -no TYPE "$dev" | head -1)" == "disk" || -z "$fstype" ]]; then
      warn "This will ERASE everything on $dev ($(lsblk -dno SIZE,MODEL "$dev" | xargs))."
      [[ "$(ask "Type ERASE to format it as ext4")" == "ERASE" ]] || die "cancelled"
      umount "$dev"* 2>/dev/null || true
      if [[ "$(lsblk -no TYPE "$dev" | head -1)" == "disk" ]]; then
        wipefs -a "$dev"
        echo 'type=83' | sfdisk -q "$dev"
        udevadm settle; sleep 1
        part="$(lsblk -lpno NAME,TYPE "$dev" | awk '$2=="part"{print $1; exit}')"
      else
        part="$dev"
      fi
      mkfs.ext4 -F -q -L wavedj-media "$part"
      dev="$part"; fstype=ext4
    fi
    uuid="$(blkid -s UUID -o value "$dev")"
    [[ -n "$uuid" ]] || die "could not read the UUID of $dev"
    case "$fstype" in
      ext4|ext3|ext2|btrfs|xfs) opts="defaults,nofail,noatime,x-systemd.device-timeout=15" ;;
      exfat|vfat|ntfs|ntfs3)
        uid="$(id -u wavedj)"; gid="$(id -g wavedj)"
        opts="defaults,nofail,noatime,uid=$uid,gid=$gid,umask=002,x-systemd.device-timeout=15" ;;
      *) die "unsupported filesystem '$fstype' on $dev" ;;
    esac
    umount "$dev" 2>/dev/null || true
    fstab_add "$MEDIA_DIR" "UUID=$uuid $MEDIA_DIR $fstype $opts 0 2"
    mount "$MEDIA_DIR"
    ;;
  2)
    share="$(ask "Share path, e.g. //nas.local/music")"
    [[ "$share" =~ ^//[^/]+/.+ ]] || die "the share must look like //server/share"
    nuser="$(ask "NAS username")"
    npass="$(ask_secret "NAS password")"
    printf 'username=%s\npassword=%s\n' "$nuser" "$npass" > "$CONF_DIR/nas.cred"
    chmod 600 "$CONF_DIR/nas.cred"
    uid="$(id -u wavedj)"; gid="$(id -g wavedj)"
    opts="credentials=$CONF_DIR/nas.cred,uid=$uid,gid=$gid,file_mode=0664,dir_mode=0775,iocharset=utf8,_netdev,nofail,x-systemd.automount,x-systemd.mount-timeout=30"
    fstab_add "$MEDIA_DIR" "${share// /\\040} $MEDIA_DIR cifs $opts 0 0"
    mount "$MEDIA_DIR" || warn "could not mount the share now; check the details in /etc/fstab"
    ;;
  3|4) ;;
  *) die "unknown choice" ;;
esac
mkdir -p "$MEDIA_DIR/music" "$MEDIA_DIR/announcements" "$MEDIA_DIR/.tmp"
chown wavedj:wavedj "$MEDIA_DIR" "$MEDIA_DIR/music" "$MEDIA_DIR/announcements" "$MEDIA_DIR/.tmp" 2>/dev/null || true

# ---------------------------------------------------------------- the app
install_app

# Root helper for the clock settings page; nothing else is allowed.
echo "wavedj ALL=(root) NOPASSWD: $HELPER" > /etc/sudoers.d/wavedj
chmod 440 /etc/sudoers.d/wavedj
visudo -cf /etc/sudoers.d/wavedj >/dev/null || die "sudoers check failed"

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
systemctl restart wavedj
sleep 3
systemctl --no-pager --lines=5 status wavedj || true

ip4="$(hostname -I | awk '{print $1}')"
cat <<EOF

waveDJ is installed.

  Web page:      http://$(hostname).local   or   http://$ip4
  File shares:   \\\\$(hostname)\\music  and  \\\\$(hostname)\\announcements   (user: wavedj)
  Logs:          journalctl -u wavedj -f
  Update later:  cd $SRC_DIR && git pull && sudo ./deploy/install.sh --update

EOF
