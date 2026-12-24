import http.client
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "jukebox.py"

FAKE_YTDLP = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if "--update-to" in args: sys.exit(0)
target = args[-1]
if "--flat-playlist" in args:
    entries = [
        {"id": "aaaaaaaaaa1", "title": "Cover", "channel": "Someone", "duration": 200, "view_count": 50000},
        {"id": "shortshort1", "title": "A Short", "url": "https://www.youtube.com/shorts/shortshort1", "view_count": 9e9},
        {"id": "UCchannelchannelchannel1", "title": "A channel"},
        {"id": "aaaaaaaaaa2", "title": "Official <Video>", "channel": "Artist", "duration": 213, "view_count": 1650000000},
        {"id": "aaaaaaaaaa3", "title": "Live version", "channel": "Artist", "duration": 240, "view_count": 2300000},
    ]
    if "nothing" in target: entries = []
    print(json.dumps({"entries": entries}))
    sys.exit(0)
if "privatevid1" in target:
    print("ERROR: [youtube] privatevid1: Private video. Sign in if you've been granted access")
    sys.exit(1)
out = args[args.index("-o") + 1]
folder = os.path.dirname(out)
ext = args[args.index("--audio-format") + 1] if "--audio-format" in args else "mp4"
print(f"[download] Destination: {folder}/Artist - Song.f251.webm", flush=True)
print("SBP 500 1000 NA", flush=True)
print("SBP 1000 1000 NA", flush=True)
print(f"[ExtractAudio] Destination: {folder}/Artist - Song.{ext}", flush=True)
with open(f"{folder}/Artist - Song.{ext}", "wb") as f: f.write(b"x" * 1234)
'''


def make_root():
    root = Path(tempfile.mkdtemp(prefix="jukebox-test-"))
    (root / "bin").mkdir()
    fake = root / "bin" / "yt-dlp"
    fake.write_text(FAKE_YTDLP)
    fake.chmod(0o755)
    (root / "bin" / "deno").write_text("#!/bin/sh\nexit 0\n")
    (root / "bin" / "deno").chmod(0o755)
    return root


def load_app(root):
    os.environ["JUKEBOX_ROOT"] = str(root)
    os.environ["JUKEBOX_JOBS"] = str(root / "jobs")
    spec = importlib.util.spec_from_file_location("jukebox_under_test", APP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AppTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = make_root()
        cls.app = load_app(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)


class LinkTests(AppTestCase):
    def check(self, text):
        return self.app.check_link(text)

    def test_video_links_are_accepted(self):
        for text in [
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?v=245fTzwX2UA&list=PLnt0AXJ8Wcq-Cru-LDZZWzkCHn2RJI5C2&index=4",
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ&si=abc",
            "https://m.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?si=xyz",
            "https://www.youtube.com/shorts/abcdefghijk",
            "youtu.be/dQw4w9WgXcQ",
            "dQw4w9WgXcQ",
        ]:
            with self.subTest(text=text): self.assertEqual(self.check(text)[0], "url")

    def test_link_inside_shared_text_is_found(self):
        kind, value = self.check("Check this out!! https://youtu.be/dQw4w9WgXcQ?si=xyz.")
        self.assertEqual((kind, value), ("url", "https://youtu.be/dQw4w9WgXcQ?si=xyz"))
        self.assertEqual(self.check("(https://www.youtube.com/watch?v=dQw4w9WgXcQ)")[1], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_playlists_channels_and_home_are_rejected(self):
        cases = {
            "https://www.youtube.com/playlist?list=PLabc": self.app.PLAYLIST_LINK,
            "https://www.youtube.com/watch?list=PLabc": self.app.PLAYLIST_LINK,
            "https://music.youtube.com/playlist?list=OLAK5uy_abc": self.app.PLAYLIST_LINK,
            "https://music.youtube.com/browse/MPREb_abc": self.app.PLAYLIST_LINK,
            "https://www.youtube.com/@someone": self.app.CHANNEL_LINK,
            "https://www.youtube.com/channel/UCabc": self.app.CHANNEL_LINK,
            "https://www.youtube.com/": self.app.HOME_LINK,
            "https://youtu.be/": self.app.HOME_LINK,
        }
        for text, message in cases.items():
            with self.subTest(text=text): self.assertEqual(self.check(text), ("error", message))

    def test_youtube_search_page_becomes_a_search(self):
        self.assertEqual(self.check("https://www.youtube.com/results?search_query=never+gonna"), ("search", "never gonna"))

    def test_other_sites_are_allowed(self):
        self.assertEqual(self.check("https://soundcloud.com/artist/track")[0], "url")

    def test_plain_words_are_not_links(self):
        for text in ["never gonna give you up", "", "youtube.com"]:
            with self.subTest(text=text): self.assertEqual(self.check(text), (None, None))


class FormattingTests(AppTestCase):
    def test_progress(self):
        self.assertEqual(self.app.progress("SBP 50 100 NA", 1), (40, 50))
        self.assertEqual(self.app.progress("SBP 50 NA 100", 1), (40, 50))
        self.assertEqual(self.app.progress("SBP 100 100 NA", 2), (80, 100))
        self.assertIsNone(self.app.progress("SBP NA NA NA", 1))

    def test_clock(self):
        self.assertEqual(self.app.clock(213), "3:33")
        self.assertEqual(self.app.clock(3725.0), "1:02:05")
        self.assertEqual(self.app.clock(None), "")

    def test_view_text(self):
        self.assertEqual(self.app.view_text(1650000000), "1.6B views")
        self.assertEqual(self.app.view_text(2300000), "2.3M views")
        self.assertEqual(self.app.view_text(1000), "1K views")
        self.assertEqual(self.app.view_text(999), "999 views")
        self.assertEqual(self.app.view_text(None), "")

    def test_download_names(self):
        self.assertIn("filename*=UTF-8''Bj%C3%B8rk%20-%20J%C3%B3ga.mp3", self.app.disposition("Bjørk - Jóga.mp3"))
        self.assertEqual(self.app.display_name("/x/Artist - Song.f251.webm"), "Artist - Song")

    def test_error_messages(self):
        self.assertEqual(self.app.classify("ERROR: Private video. Sign in")[0], "That video is private.")
        self.assertFalse(self.app.classify("ERROR: Private video")[1])
        self.assertTrue(self.app.classify("ERROR: HTTP Error 403: Forbidden")[1])
        self.assertFalse(self.app.classify("something\nJUKEBOX_TIMEOUT")[1])


class SearchTests(AppTestCase):
    def test_results_skip_shorts_and_channels_and_sort_by_views(self):
        results = self.app.search("anything")
        self.assertEqual([r["id"] for r in results], ["aaaaaaaaaa2", "aaaaaaaaaa3", "aaaaaaaaaa1"])

    def test_no_results(self):
        self.assertEqual(self.app.search("nothing here"), [])


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = make_root()
        cls.port = free_port()
        env = dict(os.environ, JUKEBOX_ROOT=str(cls.root), JUKEBOX_JOBS=str(cls.root / "jobs"), JUKEBOX_PORT=str(cls.port), PYTHONDONTWRITEBYTECODE="1")
        cls.server = subprocess.Popen([sys.executable, str(APP)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                socket.create_connection(("127.0.0.1", cls.port), timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.1)
        cls.server.kill()
        raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.server.kill()
        cls.server.wait()
        shutil.rmtree(cls.root, ignore_errors=True)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path, headers={"Host": "jukebox.local"})
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response, body

    def start_job(self, query, fmt):
        response, _ = self.get(f"/go?q={query}&f={fmt}")
        self.assertEqual(response.status, 303)
        location = response.getheader("Location")
        self.assertTrue(location.startswith("/job/"))
        return location[5:]

    def wait_job(self, job_id):
        deadline = time.time() + 15
        while time.time() < deadline:
            _, body = self.get(f"/api/job/{job_id}")
            state = json.loads(body)
            if state["status"] in ("done", "error"): return state
            time.sleep(0.1)
        self.fail("job did not finish")

    def test_home_page(self):
        response, body = self.get("/")
        self.assertEqual(response.status, 200)
        self.assertIn(b"Paste a YouTube link", body)
        self.assertIn(b"Search for a song or video", body)
        self.assertIn(b'name="author" content="Kalightortaio"', body)

    def test_icons(self):
        for path, kind in [("/icon.svg", "image/svg+xml"), ("/favicon.ico", "image/png"), ("/apple-touch-icon.png", "image/png")]:
            with self.subTest(path=path):
                response, body = self.get(path)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), kind)
                self.assertTrue(body)

    def test_song_download(self):
        job_id = self.start_job("https%3A%2F%2Fyoutu.be%2FdQw4w9WgXcQ", "mp3")
        self.assertEqual(self.wait_job(job_id)["status"], "done")
        response, body = self.get(f"/file/{job_id}")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "audio/mpeg")
        self.assertEqual(int(response.getheader("Content-Length")), len(body))
        self.assertIn("attachment", response.getheader("Content-Disposition"))

    def test_video_download(self):
        job_id = self.start_job("https%3A%2F%2Fyoutu.be%2FabcdefghijK", "mp4")
        self.assertEqual(self.wait_job(job_id)["status"], "done")
        response, _ = self.get(f"/file/{job_id}")
        self.assertEqual(response.getheader("Content-Type"), "video/mp4")

    def test_private_video_shows_message(self):
        job_id = self.start_job("https%3A%2F%2Fyoutu.be%2Fprivatevid1", "mp3")
        state = self.wait_job(job_id)
        self.assertEqual((state["status"], state["error"]), ("error", "That video is private."))

    def test_playlist_link_shows_message(self):
        _, body = self.get("/go?q=https%3A%2F%2Fwww.youtube.com%2Fplaylist%3Flist%3DPLabc&f=mp3")
        self.assertIn(b"whole playlist", body)

    def test_search_page(self):
        response, body = self.get("/search?q=never+gonna")
        self.assertEqual(response.status, 200)
        self.assertIn(b"Is it one of these?", body)
        self.assertIn(b"Official &lt;Video&gt;", body)
        self.assertNotIn(b"A Short", body)

    def test_bad_job_ids(self):
        self.assertEqual(self.get("/file/../../etc/passwd")[0].status, 404)
        self.assertEqual(json.loads(self.get("/api/job/zzz")[1])["status"], "error")


if __name__ == "__main__":
    unittest.main()
