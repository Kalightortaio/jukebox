# Installing and maintaining a Jukebox

This guide covers building a box from scratch, cloning it to more boxes, and looking after them afterwards.

## What it runs on

- **Debian 13, amd64, with no desktop.** The box is headless: no screen, keyboard or mouse once it's set up.
- **Any x86_64 PC with an Ethernet port.** The original boxes are renewed **Lenovo ThinkCentre M700 Tiny** units (i3 6100T, 8GB RAM, 256GB SSD). A Raspberry Pi would need ARM builds of yt-dlp and Deno, which `setup.sh` doesn't download.
- **Ethernet to the home router.** WiFi isn't set up.

You'll need a monitor, keyboard and USB stick only during the first install.

## 1. BIOS settings

On a ThinkCentre, press **F1** repeatedly from the moment you press power. Menu names vary a little between BIOS versions.

| Setting | Value | Why |
|---|---|---|
| Power → After Power Loss | **Power On** | The box turns on by itself when plugged in or after an outage. "Last State" isn't enough. |
| Security → Secure Boot | **Disabled** | Only needed if you boot the installer through Ventoy. |
| Security → Chassis Intrusion Detection | **Disabled** | Otherwise opening the case makes the next boot stop and wait for a key press. |
| Security → Configuration Change Detection | **Disabled** | Same reason, for hardware changes. |
| Startup → Boot Mode / CSM | **Leave as is, but note it** | Every box you clone to must use the same mode. |
| Startup → Boot Priority | **USB first while installing, internal drive first before gifting** | So a USB stick left plugged in can't take over a boot. |

**Check the coin cell battery.** These machines are around ten years old. Set the clock, unplug the box for a few minutes, then check that the time and the After Power Loss setting survived. If not, replace the CR2032 battery, or the box will forget to power on after outages.

## 2. Install Debian

1. Put **Ventoy** on a USB stick and copy the **Debian 13 amd64 netinst** ISO onto it. (You can add the Clonezilla ISO too for later.)
2. Boot from the stick (**F12** on ThinkCentres), choose the Debian ISO, then **Boot in normal mode**. If that misbehaves, try **Boot in grub2 mode**.
3. Pick **Install** or **Graphical install** right away. If nothing is chosen within about 30 seconds, Debian starts its **speech enabled** installer, and the screen reader gets installed onto the box too. If that happens, remove it after installing with `sudo apt purge -y espeakup`.

Installer choices:

| Question | Answer |
|---|---|
| Hostname | `jukebox` |
| Domain name | leave blank |
| Root password | **leave blank** (this gives your user sudo, which `setup.sh` needs) |
| Username | `user` (don't use `jukebox`, which is reserved for the service) |
| Password | see [Default credentials](#default-credentials) |
| Partitioning | Guided, use entire disk → the internal SSD → All files in one partition |
| Software selection | **only** SSH server and standard system utilities. Uncheck every desktop and the web server. In the text installer, type the numbers of the items you want, separated by spaces. |
| GRUB | install to the internal SSD |

Remove the USB stick when it says **Installation complete**, then let it reboot. Log in at the box and run `ip -4 addr` to find its address. From here on, everything can happen over SSH.

## Default credentials

| | |
|---|---|
| Username | `user` |
| Password | `root` |

These are published on purpose so the owner of a box can always log into it. Keep in mind what that means: **anyone on the same home network can log in over SSH with them** and get sudo. The Tailscale policy below keeps that from reaching anyone else's devices, but the box itself, and its home network, are only as private as the household's WiFi.

To change the password on a box:

```bash
sudo passwd user
```

## 3. Optional conveniences

**Passwordless sudo**, so `sudo` and the `jukebox` command stop asking:

```bash
echo 'user ALL=(ALL) NOPASSWD:ALL' | sudo tee /etc/sudoers.d/user
sudo chmod 440 /etc/sudoers.d/user
```

**SSH key login from a Windows PC**, so you don't type the password to connect. In PowerShell on the PC:

```powershell
ssh-keygen
type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh user@<box-ip> "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
```

Password logins keep working alongside the key. Both of these are files on the box, so they're carried over when you clone it.

## 4. Install the Jukebox

Over SSH on the box:

```bash
sudo apt install -y git
git clone https://github.com/Kalightortaio/jukebox.git
cd jukebox && sudo ./setup.sh live
```

Use `staging` instead of `live` for a box that should get changes first. If `./setup.sh` says permission denied, run `sudo bash setup.sh live`.

`setup.sh`:

- installs Python, ffmpeg, Avahi, SSH, Git and smartmontools
- names the machine `jukebox`, so it answers to `jukebox.local`
- creates the `jukebox` service account, which has no login
- downloads yt-dlp and Deno into `/opt/jukebox/bin`
- installs the services, the daily timers and the `jukebox` admin command
- installs the app through the self updater, so even the first install has to pass the tests

Then open `http://jukebox.local` from another device and try a song.

### Layout on the box

```
/opt/jukebox/
  repo/                 local copy of the GitHub repo
  releases/<commit>/    the last few versions that passed their tests
  current -> releases/<commit>   what the service runs
  incoming/             only exists while an update is being tested
  bin/                  yt-dlp and Deno
  last-test.log         output of the most recent test run
/etc/jukebox/repo       the repo URL
/etc/jukebox/branch     live or staging
```

## 5. Updates

**yt-dlp** updates itself to the nightly build every day, and again whenever a download fails in a way an update might fix. Nightly is the channel yt-dlp's maintainers recommend for regular use.

**The app** updates itself every day around 3 AM (and 15 minutes after boot if it missed that):

1. Fetch the box's branch. If nothing changed, stop.
2. Unpack the new version into `incoming/`. If the download was incomplete or there's no `tests/` folder, delete it and stop.
3. Run the test suite as the restricted `jukebox` user. Code from GitHub never runs as root.
4. If any test fails, delete `incoming/`, keep the current version, and try again tomorrow.
5. If everything passes, store it in `releases/`, switch `current` to it in one step, and restart.

The self updater only updates the app. Changes to `setup.sh` or the files in `systemd/` need `setup.sh` to be run again on each box.

**Workflow:** push to `staging`, let a staging box run it for a day, then:

```bash
git push origin staging:live
```

Run the tests on your own computer before pushing:

```bash
python3 -m unittest discover -s tests -t .
```

### Admin commands

| Command | What it does |
|---|---|
| `jukebox status` | Is the service running |
| `jukebox logs [lines]` | Recent output, including full yt-dlp errors |
| `jukebox follow` | Live log, handy while someone tries a download |
| `jukebox version` | App commit, branch and yt-dlp version |
| `jukebox update` | Update yt-dlp now |
| `jukebox selfupdate` | Check for an app update now |
| `jukebox updatelog [lines]` | History of app update checks |
| `jukebox testlog` | Output of the last test run |
| `jukebox branch [name]` | Show or change the branch this box follows |
| `jukebox restart` | Restart the service |
| `jukebox disk` | SSD health (SMART) |

Optional weekly restart, Mondays at 4:30 AM:

```bash
echo '30 4 * * 1 root /sbin/shutdown -r now' | sudo tee /etc/cron.d/weekly-reboot
```

## 6. Cloning to more boxes

Set up one box completely, then copy its whole drive to the others with **Clonezilla**. Everything on the drive comes along: Debian, the app, the services, your SSH key and the sudo setting. BIOS settings don't, since they live on the motherboard.

You'll need a boot stick (Ventoy with the Clonezilla ISO on it) and somewhere to keep the image: a second USB drive, or a shared folder on your PC (`samba_server` in Clonezilla).

1. **Finish and test the first box.** Install Tailscale if you want it, but **don't sign it in yet** (see below).
2. **Save the image:** boot the first box from Clonezilla → `device-image` → choose where to save → `Beginner` → `savedisk` → pick the internal SSD.
3. **Restore it** to each other box: boot Clonezilla → `device-image` → the same location → `Beginner` → `restoredisk` → pick the image and the internal SSD, and confirm.
4. **Give each clone its own identity.** After it boots, over SSH:
   ```bash
   sudo rm /etc/machine-id && sudo systemd-machine-id-setup
   sudo rm /etc/ssh/ssh_host_* && sudo dpkg-reconfigure openssh-server
   ```
5. **Set the BIOS** on each box (section 1).
6. **Test each box on its own.** Two boxes on the same network both claim `jukebox.local`, and the second one gets quietly renamed to `jukebox-2.local`.

Renewed machines sometimes have slightly different SSDs. Beginner mode won't restore onto a smaller disk. If one is smaller, use `Expert` mode with the options that resize partitions to fit (`-icds` and `-k1`).

Keep a copy of the image. If a drive ever dies, restoring it onto a new SSD gets that box back in a few minutes.

## 7. Tailscale: the front door for IT

[Tailscale](https://tailscale.com) gives the person who maintains the boxes a private, encrypted way in from anywhere, without anyone opening a port on their router. The box connects out to Tailscale, and only devices signed into the maintainer's account can reach it. The free Personal plan covers this.

**Be open about it.** Tell each household their box is connected so you can help fix it, and that they can switch it off at any time with:

```bash
sudo tailscale logout
```

or remove it completely with `sudo apt purge -y tailscale`.

### Lock it down before adding any boxes

By default, every device on a Tailscale network can connect to every other device. That would let a box reach the maintainer's own computers. Tag the boxes and allow connections in one direction only.

In the Tailscale admin console, go to **Access controls** and use this policy:

```json
{
  "tagOwners": { "tag:jukebox": ["autogroup:admin"] },
  "grants": [
    { "src": ["autogroup:member"], "dst": ["autogroup:self"], "ip": ["*"] },
    { "src": ["autogroup:member"], "dst": ["tag:jukebox"], "ip": ["tcp:22", "tcp:80"] }
  ]
}
```

- Your own devices can still reach each other.
- Your devices can reach the boxes, but only SSH and the web page.
- Nothing lets a box start a connection to anything, including other boxes.

### Add each box

Install on the first box before imaging, without signing in:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
```

After cloning, sign each box in with the tag:

```bash
sudo tailscale up --advertise-tags=tag:jukebox
```

Open the link it prints and approve it. Tagged devices don't expire, so they stay connected indefinitely. Tailscale names them automatically (`jukebox`, `jukebox-1`, and so on), and you can rename them in the admin console. Then, from any of your devices running Tailscale:

```bash
ssh user@<tailscale-name>
```

## Troubleshooting

**`jukebox.local` doesn't open**

- The device must be on the main WiFi, not a guest network.
- Android needs a fairly recent system update for `.local` names, and they don't work while a VPN app is on (some ad blockers count).
- Some mesh routers drop the announcements between nodes.
- Use the IP shown at the bottom of the Jukebox page instead.

**The box doesn't come back after an outage.** Check **After Power Loss → Power On** in the BIOS, and the coin cell battery.

**Downloads fail with "YouTube is blocking downloads right now"**

- This is usually temporary. It's also common when testing from a datacenter (EC2, Codespaces) instead of a home connection.
- Run `jukebox update`, then try again.

**Something else.** Run `jukebox logs 100` for the full yt-dlp output, and `jukebox testlog` if an app update didn't apply.
