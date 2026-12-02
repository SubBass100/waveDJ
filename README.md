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

waveDJ is designed around the **Wyse 3030 LT**: its standard sound chip works out of the box. A **Wyse 3040** also works. Its Intel Atom sound needs extra firmware, which the installer adds automatically, and one reboot after installing.

The 3030 LT has a 64-bit Celeron N2807, 2 GB of RAM and 4–16 GB of internal eMMC storage. Use **Debian 13 "trixie"** as a minimal server install with no desktop. It uses about 1.5 GB of disk and very little RAM.

What you need:
- the thin client and its power supply
- a keyboard, a monitor (DisplayPort or VGA) and a **wired** network cable (only for the install)
- one USB stick (1 GB or more) for the installer
- optional: a USB drive or a network share (NAS) for a bigger library. You can add it later from the web page.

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
- creates a small media folder on the internal storage. You can move the library to a USB drive or a network share later in **Settings → Storage**.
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
6. **Settings:**
   - Set the crossfade length, time zone, NTP servers and admin password, and choose where the music is stored (see below).
   - **Sound output** picks what waveDJ plays through:
     - The thin client's **built-in speaker** is handy for testing.
     - The **headphone jack** is for real speakers or an amp.
     - **Automatic** switches to the jack when something is plugged in.
     - A **USB sound card** appears here when you plug it in.
   - **Play test sound** checks the choice without stopping the music.
   - **Network**:
     - Choose **DHCP** or a **Static** address for the wired port (or Wi-Fi). The static fields start out filled with the current address, so one click makes it permanent.
     - A static change has to be confirmed with **Keep these settings** within 30 seconds, or the box goes back to DHCP by itself, so a typo can't lock you out.
     - If the address changes, open the new address (or `http://wavedj.local/`) and press Keep there.
     - If the box has a Wi-Fi adapter, the **Wi-Fi** section can scan for networks, connect (asking for the password), join a hidden network, and forget saved ones.
     - After the first install or update that adds this, reboot once so NetworkManager takes over the network.
   - **Theme** sets the page colour: blue (default), red, cyan, green, yellow or purple. It's saved on the box, so every browser uses it.

### Storage: internal, USB drive or network share

waveDJ starts with a small media folder on the box's internal storage, which is fine for trying it out or a few hundred songs. For a bigger library, go to **Settings → Storage**:

- **Use a USB drive…**
  - Plug the drive in first, then pick it from the list.
  - A drive that is already formatted exFAT, FAT32, NTFS or ext4 can be used as it is.
  - Tick **Erase and format** to wipe a blank or messy drive, or an old installer stick. It always erases the **whole** drive and uses all of its space. You must type `ERASE` to confirm.
  - Choose the format:
    - **exFAT** (the default): works on Windows, Mac and Linux, so you can take the stick to a PC and drag MP3s onto it.
    - **FAT32**: works almost anywhere; each file must be under 4 GB.
    - **NTFS**: Windows; Macs can only read it.
    - **ext4**: Linux only.
  - To add music from a PC: in waveDJ choose **Use internal storage**, unplug the stick, copy files onto it on the PC, plug it back in, then choose **Use a USB drive** again *without* formatting.
- **Use a network share (SMB)…**
  - Enter the share as `//server/share`, plus the username and password.
  - The login is stored on the box in `/etc/wavedj/nas.cred`, readable only by root.
- **Use internal storage…** switches back.

**Copy my current library** (on by default) copies your files to the new location, so your playlists keep working. Playback stops during the switch. A progress bar shows each step.

**If the drive or share goes away**, for example a USB stick unplugged or a NAS turned off, the Player page shows **Storage offline**. Your playlists are kept. waveDJ checks every minute and picks the storage back up when it returns.

**Listen in** (top right) plays the box's live output in your browser. It runs a few seconds behind the speakers. Previewing a file pauses Listen in until the preview ends.

## 4. Troubleshooting

| Problem | What to check |
|---|---|
| The service fails to start right after installing | Run the full installer again, without `--update`: `sudo ./deploy/install.sh`. It finishes any steps an interrupted install skipped. If it still fails, it prints the last log lines; you can also see them with `journalctl -u wavedj -n 40`. |
| The page doesn't open | Run `systemctl status wavedj`, then `journalctl -u wavedj -f` |
| The page shows playing but there's no sound | In Settings → Sound output, try **Speaker** and then **Headphone jack**, pressing **Play test sound** each time. If neither works, run `sudo -u wavedj XDG_RUNTIME_DIR=/run/user/$(id -u wavedj) wpctl status`. A "Built-in Audio" sink should be the default (marked `*`). Also run `alsamixer -c 0` and make sure Master and Headphone are unmuted (shown as `00`, not `MM`). |
| Listen in says it is unavailable | Settings → Storage shows the encoder's last error. Make sure `pipewire-pulse` is running for the wavedj user: `systemctl --user -M wavedj@ status pipewire-pulse`. |
| A USB drive shows much less space than its size | It still has an old partition layout, often from being used as an installer stick. Switch to internal storage, then use the drive again with **Erase and format** ticked. |
| No sound outputs on a Wyse 3040 (or another Intel Atom box) | Run `sudo ./deploy/install.sh --update`, which installs Intel's audio firmware, then `sudo reboot`. If Settings → Sound output is still empty, send the output of `cat /proc/asound/cards`, `sudo dmesg \| grep -iE 'sst\|sof\|rt56\|snd'` and `sudo -u wavedj XDG_RUNTIME_DIR=/run/user/$(id -u wavedj) wpctl status`. |
| Locked out after changing the network | Wait 30 seconds: an unconfirmed static address goes back to DHCP by itself. If you confirmed a wrong address, look the box up in your router's DHCP or client list, or plug in a monitor and keyboard and run `sudo nmcli con modify "Wired connection 1" ipv4.method auto ipv4.addresses "" ipv4.gateway ""` and then `sudo nmcli con up "Wired connection 1"`. |
| Settings → Network says to reboot | NetworkManager takes over from the old network configuration at the next boot: `sudo reboot`. |
| Storage shows offline | Check the USB drive is plugged in, or the NAS is on and reachable. waveDJ retries every minute. For details, run `sudo /usr/local/lib/wavedj/storagectl status`. |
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
- **Clock and storage changes:** the web app runs unprivileged. It changes system settings only through two small root helpers in `/usr/local/lib/wavedj/`, the only programs sudo lets it run. Both strictly validate their arguments.
  - `timectl` sets the time zone and NTP servers.
  - `storagectl` formats and mounts USB drives and SMB shares on `/srv/wavedj/media` and keeps `/etc/fstab` up to date.
  - `netctl` changes IP settings and Wi-Fi through NetworkManager. A static address arms a systemd timer that reverts to DHCP unless it's confirmed, even if waveDJ itself has stopped.
- **Offline protection:** every storage location holds a `.wavedj-media` marker file. When it is missing, the library is never pruned, so an unplugged drive can't wipe your playlists.
- **Resources:** about 150 MB of RAM in total, and a few percent of the N2807's CPU while playing.

Code map: `wavedj/engine.py` (playback), `rotation.py`, `scheduler.py`, `library.py`, `store.py` (playlists and sets), `stream.py`, `system_time.py`, `storage.py`, `api/` (REST + WebSocket), `web/` (UI, no build step), `deploy/` (installer, systemd, Samba, and the `timectl` / `storagectl` / `netctl` root helpers).

## 6. Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
.venv/bin/pytest
```

To run the app locally without real audio:

```bash
WAVEDJ_DATA=$PWD/dev-data WAVEDJ_MEDIA=$PWD/dev-media WAVEDJ_PORT=8080 WAVEDJ_AO=null WAVEDJ_TIMECTL=fake WAVEDJ_AUDIO=fake WAVEDJ_STREAM_INPUT="-re -f lavfi -i sine=frequency=440" .venv/bin/wavedj serve
```

These settings run real mpv with silent output, fake the clock settings, and stream a test tone for Listen in. `WAVEDJ_DECK=fake` simulates playback with no mpv at all.

## License

MIT, see [LICENSE](LICENSE). The Python dependencies are under MIT, BSD or Apache-2.0 licenses. mpv and ffmpeg are separate programs that Debian installs and waveDJ runs as subprocesses, so their GPL/LGPL licenses do not apply to waveDJ's code.
