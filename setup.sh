#!/bin/bash
set -euo pipefail

cd "$(dirname "$0")"
[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo ./setup.sh [live|staging]"; exit 1; }

BRANCH="${1:-live}"
REPO_URL="${JUKEBOX_REPO:-$(git remote get-url origin 2>/dev/null || true)}"
[ -n "$REPO_URL" ] || { echo "Run this from a git clone of the Jukebox repo, or set JUKEBOX_REPO=https://github.com/<you>/<repo>.git"; exit 1; }

apt-get update
apt-get install -y python3 ffmpeg avahi-daemon libnss-mdns curl unzip ca-certificates openssh-server smartmontools git

hostnamectl set-hostname jukebox
if grep -q '^127\.0\.1\.1' /etc/hosts; then sed -i 's/^127\.0\.1\.1.*/127.0.1.1\tjukebox/' /etc/hosts; else echo -e '127.0.1.1\tjukebox' >> /etc/hosts; fi

id jukebox >/dev/null 2>&1 || useradd --system --home-dir /opt/jukebox --shell /usr/sbin/nologin jukebox
install -d -o root -g root -m 755 /opt/jukebox /opt/jukebox/releases /etc/jukebox
install -d -o jukebox -g jukebox /opt/jukebox/bin
rm -f /opt/jukebox/jukebox.py

echo "$REPO_URL" > /etc/jukebox/repo
echo "$BRANCH" > /etc/jukebox/branch

curl -fL -o /opt/jukebox/bin/yt-dlp https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp_linux
curl -fL -o /tmp/deno.zip https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip
unzip -o /tmp/deno.zip -d /opt/jukebox/bin
rm -f /tmp/deno.zip
chmod 755 /opt/jukebox/bin/yt-dlp /opt/jukebox/bin/deno
chown jukebox:jukebox /opt/jukebox/bin/yt-dlp /opt/jukebox/bin/deno

install -m 755 jukebox-selfupdate /usr/local/sbin/jukebox-selfupdate

cat > /usr/local/bin/jukebox <<'EOF'
#!/bin/bash
[ "$(id -u)" -eq 0 ] || exec sudo "$0" "$@"
case "${1:-}" in
  status) systemctl status jukebox --no-pager ;;
  logs) journalctl -u jukebox -n "${2:-100}" --no-pager ;;
  follow) journalctl -u jukebox -f ;;
  update) sudo -u jukebox /opt/jukebox/bin/yt-dlp --update-to nightly ;;
  version) echo "app: $(basename "$(readlink -f /opt/jukebox/current)" | cut -c1-12) ($(cat /etc/jukebox/branch))"; echo "yt-dlp: $(/opt/jukebox/bin/yt-dlp --version)" ;;
  selfupdate) /usr/local/sbin/jukebox-selfupdate ;;
  testlog) cat /opt/jukebox/last-test.log ;;
  updatelog) journalctl -u jukebox-selfupdate -n "${2:-50}" --no-pager ;;
  branch) [ -n "${2:-}" ] && echo "$2" > /etc/jukebox/branch; echo "branch: $(cat /etc/jukebox/branch)" ;;
  restart) systemctl restart jukebox ;;
  disk) smartctl -H -A "$(findmnt -no SOURCE / | sed -E 's/p?[0-9]+$//')" ;;
  *) echo "usage: jukebox status | logs [lines] | follow | update | version | selfupdate | testlog | updatelog [lines] | branch [name] | restart | disk"; exit 1 ;;
esac
EOF
chmod 755 /usr/local/bin/jukebox

install -m 644 systemd/jukebox.service systemd/jukebox-update.service systemd/jukebox-update.timer systemd/jukebox-selfupdate.service systemd/jukebox-selfupdate.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable avahi-daemon ssh jukebox jukebox-update.timer jukebox-selfupdate.timer

if ! /usr/local/sbin/jukebox-selfupdate --force; then
  echo
  echo "The first install did not pass its tests or could not download from $REPO_URL ($BRANCH)."
  echo "Check that the branch exists on GitHub, then see /opt/jukebox/last-test.log"
  exit 1
fi

systemctl restart avahi-daemon
systemctl start jukebox-update.timer jukebox-selfupdate.timer

echo
echo "Done. Running $(basename "$(readlink -f /opt/jukebox/current)" | cut -c1-12) from the $BRANCH branch."
echo "Open http://jukebox.local or http://$(hostname -I | awk '{print $1}') from another device."
echo "Admin: ssh ${SUDO_USER:-<user>}@jukebox.local, then run: jukebox status"
