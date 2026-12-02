# waveDJ

**waveDJ** (*Wireless Automated Voice & Entertainment DJ*) is an automatic DJ for a small x86 box such as a **Dell Wyse 3030 LT** thin client. It plays music through the box's own audio jack. Between songs it drops in announcements, ads or jingles on a rotation you set. You control everything from a web page on any phone or PC on your network.

- **Two players.** The Music player runs your playlist. The Announcements player cuts in every *X* songs and plays *Y* announcements in a row (Y defaults to 1). It also has a **Play now** button.
- **Uploads.** Drag and drop files onto the web page, or copy them over the network share (`\\wavedj\music` and `\\wavedj\announcements`).
- **Playlists.** Manual playlists hold tracks you pick and order yourself. An **auto** playlist holds every file in a folder and picks up new files automatically.
- **Sets** save a music playlist and an announcement playlist together, so you can switch both with one click.
- **Crossfades** between songs and announcements. The length is adjustable; 0 gives a hard cut.
- **Listen in** streams what the box is playing to your browser. **Preview** plays any single file in your browser without interrupting the box.
- **Scheduling.** Start and stop, switch sets, change volume (with a fade) and turn announcements on or off at set times. If the box was off when an event was due, it catches up and lands in the state the schedule says it should be in now.
- **Clock settings.** The web page has a time zone setting and an NTP server setting.
- **Resumes after a power cut.** If it was playing when the power went, it starts again when power returns.

---

## 1. Install the operating system on the thin client

The 3030 LT has a 64-bit Celeron N2807, 2 GB of RAM and 4–16 GB of internal eMMC storage. Use **Debian 13 "trixie"** as a minimal server install with no desktop. It uses about 1.5 GB of disk and very little RAM.

What you need:
- the thin client and its power supply
- a keyboard, a monitor (DisplayPort or VGA) and a **wired** network cable (only for the install)
- one USB stick (1 GB or more) for the installer
- a second USB drive for your music. The internal storage is too small for a real library.

Steps:

1. On any PC, download the **Debian 13 netinst ISO for amd64** from debian.org. Write it to the installer stick with [balenaEtcher](https://etcher.balena.io/) or Rufus. On Linux you can use `dd`.
2. Plug the stick into the thin client. Connect the keyboard, monitor and network cable.
3. Power on and open the boot menu:
   - Tap **P** or **F12** repeatedly. If neither opens a boot menu, enter BIOS setup with **Del**.
   - If the BIOS asks for a password, the Wyse default is usually `Fireport`.
   - If the stick is not listed, make sure USB boot is enabled in the BIOS. If it still doesn't appear, switch the boot mode to **Legacy**.
4. In the Debian installer, choose **Install** (the text installer is fine):
   - **Hostname:** `wavedj`. The web page will then be at `http://wavedj.local`.
   - **Users:** set a root password, then create your own user (for example `admin`).
   - **Partitioning:** choose *Guided – use entire disk* and pick the **internal eMMC** (`/dev/mmcblk0`). Do **not** pick the USB stick. Put all files in one partition. On a 4 GB model, a swap partition is not needed.
   - **Software selection:** untick *Debian desktop environment* and *GNOME*. Tick only **SSH server** and **standard system utilities**.
   - Install GRUB to the eMMC.
5. Remove the stick and let the box reboot. Log in at the console and run `ip a` to find its IP address. Then give it a fixed address (a DHCP reservation) in your router.

From here on you can work over SSH from your PC (`ssh admin@wavedj.local`). The monitor and keyboard are no longer needed.

## 2. Install waveDJ

Plug in the music USB drive, then:

```bash
su -c "apt install -y sudo git && /usr/sbin/usermod -aG sudo $USER"
```

Log out and back in so the `sudo` group applies, then:

```bash
git clone https://github.com/SubBass100/waveDJ.git wavedj
```

```bash
cd wavedj && sudo ./deploy/install.sh
```

The installer:
- installs mpv, ffmpeg, PipeWire, Samba, avahi and the time service
- creates a locked-down `wavedj` service user
- asks where the music lives:
  - **USB drive** (the default): it mounts the drive by UUID. It formats the drive only if you type `ERASE`.
  - **SMB/NAS share:** it stores the share's credentials in `/etc/wavedj/nas.cred`, readable only by root.
  - **internal storage**
- asks for your **time zone**, a **web admin password** and a **file-sharing password**. The file-sharing user is `wavedj`.
- installs waveDJ to `/opt/wavedj` as a systemd service that starts at boot

Plug speakers or an amplifier into the **3.5 mm audio jack** and open **http://wavedj.local**. If `.local` names don't work on your network, use the IP address instead.

To update later:

```bash
cd ~/wavedj && git pull && sudo ./deploy/install.sh --update
```

## 3. Using it

1. **Library tab:** create folders such as `Chill`, `Upbeat`, `Ads` and `Jingles`. Drop files onto the page, or copy them into the network shares. Click ▶ to preview a file in your browser.
2. **Make playlists:**
   - Use **Make auto playlist** in a folder. Its contents follow the folder automatically.
   - Or create a manual playlist in **Playlists & Sets**, then add tracks and drag them into order.
3. **Player tab:**
   - Choose a music playlist on the left and an announcement playlist on the right.
   - Set **Every X songs / Y in a row**, then press play.
   - Click any row in a queue to play that track now.
4. **Save current as set…** saves the current pair of playlists. Use **Load set** to switch to a saved set.
5. **Schedule tab:** add rules such as *08:00 every day: Start with set "Daytime"*, *18:30 weekdays: Volume 60% over 30 s* and *22:00: Stop*. The *Coming up* list shows the next 7 days.
6. **Settings:** set the crossfade length, time zone, NTP servers and admin password. This page also shows free disk space.

**Listen in** (top right) plays the box's live output in your browser. It runs a few seconds behind the speakers. Previewing a file pauses Listen in until the preview ends.

## 4. Troubleshooting

| Problem | What to check |
|---|---|
| The page doesn't open | Run `systemctl status wavedj`, then `journalctl -u wavedj -f` |
| The page shows playing but there's no sound | Run `sudo -u wavedj XDG_RUNTIME_DIR=/run/user/$(id -u wavedj) wpctl status`. A "Built-in Audio" sink should be the default (marked `*`). Also run `alsamixer -c 0` and make sure Master and Headphone are unmuted (shown as `00`, not `MM`). |
| Listen in says it is unavailable | Settings → Storage shows the encoder's last error. Make sure `pipewire-pulse` is running for the wavedj user: `systemctl --user -M wavedj@ status pipewire-pulse`. |
| Files copied to the NAS don't show up | Changes made directly on a NAS are picked up by a full rescan every 10 minutes. Set `WAVEDJ_RESCAN_MINUTES` to change this. |
| The schedule fires at the wrong time | Settings → Clock: check the time zone and that the clock shows **synced**. |
| You forgot the web password | Run `sudo -u wavedj WAVEDJ_DATA=/var/lib/wavedj /opt/wavedj/venv/bin/wavedj set-password` |

Optional overrides go in `/etc/wavedj/wavedj.env`, then run `sudo systemctl restart wavedj`:

```
WAVEDJ_PORT=80
WAVEDJ_RESCAN_MINUTES=10
WAVEDJ_STREAM_BITRATE=128k
WAVEDJ_AO=pipewire              # mpv audio output; empty = mpv's choice
WAVEDJ_STREAM_INPUT=-f pulse -i @DEFAULT_MONITOR@
```

## 5. How it works

```
Browser ──HTTP/WebSocket──> FastAPI (one Python process, asyncio)
                              ├─ Engine: two mpv decks (A/B) over JSON IPC → PipeWire → audio jack
                              ├─ Rotation: picks music vs announcement (pure logic, unit tested)
                              ├─ Scheduler: rules → engine actions, with catch-up after downtime
                              ├─ Library: folder scan + inotify watch → SQLite
                              └─ Listen-in: ffmpeg captures the PipeWire monitor → MP3, only while someone listens
```

- **Crossfades:** the next track loads on the idle deck and the volumes cross on an equal-power curve. Each mpv deck is a separate process that restarts automatically if it crashes.
- **Saved state:** the engine saves its state to SQLite on every change. It stores queue positions, the announcement counter and whether it was playing, so a reboot picks up where it left off.
- **Clock changes:** the web app runs unprivileged. It changes the time zone and NTP servers only through `/usr/local/lib/wavedj/timectl`, a small helper that sudo is allowed to run and that strictly validates its arguments.
- **Resources:** about 150 MB of RAM in total, and a few percent of the N2807's CPU while playing.

Code map: `wavedj/engine.py` (playback), `rotation.py`, `scheduler.py`, `library.py`, `store.py` (playlists and sets), `stream.py`, `system_time.py`, `api/` (REST + WebSocket), `web/` (UI, no build step), `deploy/` (installer, systemd, Samba, time helper).

## 6. Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
.venv/bin/pytest
```

To run the app locally without real audio:

```bash
WAVEDJ_DATA=$PWD/dev-data WAVEDJ_MEDIA=$PWD/dev-media WAVEDJ_PORT=8080 WAVEDJ_AO=null WAVEDJ_TIMECTL=fake WAVEDJ_STREAM_INPUT="-re -f lavfi -i sine=frequency=440" .venv/bin/wavedj serve
```

These settings run real mpv with silent output, fake the clock settings, and stream a test tone for Listen in. `WAVEDJ_DECK=fake` simulates playback with no mpv at all.

## License

MIT, see [LICENSE](LICENSE). The Python dependencies are under MIT, BSD or Apache-2.0 licenses. mpv and ffmpeg are separate programs that Debian installs and waveDJ runs as subprocesses, so their GPL/LGPL licenses do not apply to waveDJ's code.
