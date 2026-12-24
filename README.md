# Jukebox

A small box you plug into your home router that turns YouTube links into songs and videos you can keep. Open **jukebox.local** on any phone or computer in the house, paste a link or search for a song, and the file lands in your Downloads folder.

Developed by Kalightortaio, 2026. Licensed under the [GNU AGPLv3](LICENSE).

## Design goals

- **Closed system.** Everything happens inside your home network. There are no accounts, no cloud service and no server run by anyone else. The box talks to YouTube to download, and to GitHub to update itself, and that's it.
- **Built for people who aren't tech savvy.** One box to paste into, two buttons, plain language messages when something goes wrong. Nothing to install on your phone or computer.
- **Plug and play.** No screen, keyboard or login is ever needed. It turns itself on when it gets power, including after a power outage, and is ready about a minute later.
- **Confirm before downloading.** Searching shows the top results with thumbnails, view counts and an in page preview, so you never download the wrong thing by accident.
- **Looks after itself.** It updates yt-dlp every day, and updates its own app only after the new version passes its tests. If an update fails, it keeps running the version it already had.

## Setting it up

1. **Plug the network cable** into the back of the box and into a free port on your router.
2. **Plug in the power.** The box turns on by itself. There is no need to press the power button.
3. **Wait about a minute** while it starts up.

Keep the front and back of the box clear so it can breathe. It's happiest lying flat in the open, not inside a closed cabinet.

## Connecting to it

Your phone or computer has to be on the **same home network** as the box (not the guest WiFi).

- **Scan the QR code** on the magnet with your phone's camera, or
- **Type `jukebox.local`** into your browser's address bar.

Bookmark the page, or on a phone use **Add to Home Screen**, so it's one tap next time.

If `jukebox.local` doesn't open on a particular device, use the box's address instead. It's shown at the bottom of the Jukebox page (for example `http://192.168.0.189`), and you can look it up from any device where the page does open.

## Using it

**If you have a link:**

1. Copy the link from YouTube (the Share button works well).
2. Paste it into **Paste a YouTube link**.
3. Tap **Song (MP3)** or **Video (MP4)**.

**If you don't have a link:**

1. Type the song or video name into **Search for a song or video** and tap **Search**.
2. Look through the results. Tap **Preview** to listen first.
3. Tap **Get song (MP3)** or **Get video (MP4)** on the one you want.

The page then shows what it's doing: finding it on YouTube, downloading, converting, done. When it finishes, the file saves to your **Downloads** folder. If it doesn't save automatically, tap **Download it again**.

**Good to know**

- A link to one video inside a playlist downloads just that video. A link to a whole playlist or a channel will ask you to open one video instead.
- Live streams and videos longer than 3 hours can't be downloaded.
- Shorts are left out of search results.
- If several people use it at once, requests wait in line and the page shows your place.
- Private, members only and region blocked videos show a message explaining why they can't be downloaded.

## The magnet

`docs/magnet/jukebox-magnet.png` is the artwork for the top of the box, with the QR code and address. It's sized for a **6.75 x 6.75 inch** print at 300 DPI. Print it at actual size (not "fit to page"). CVS Photo's magnet printing turned out great.

## Branches

- **`staging`** is where changes are made and tried first.
- **`live`** is what gifted boxes follow. Changes move here once they've run well on `staging`.

Each box checks its branch once a day and updates itself. See [docs/INSTALL.md](docs/INSTALL.md) for building, installing, cloning and maintaining a box.
