import base64
import html
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from urllib.parse import parse_qs, quote, urlsplit

ROOT = os.environ.get("JUKEBOX_ROOT", "/opt/jukebox")
BIN = os.path.join(ROOT, "bin")
YTDLP = os.path.join(BIN, "yt-dlp")
DENO = os.path.join(BIN, "deno")
JOBS_DIR = os.environ.get("JUKEBOX_JOBS", "/var/lib/jukebox/jobs")
PORT = int(os.environ.get("JUKEBOX_PORT", "80"))
WORKERS = int(os.environ.get("JUKEBOX_WORKERS", "2"))
JOB_TIMEOUT = 1800
MAX_SECONDS = 3 * 3600
KEEP_SECONDS = 3600
UPDATE_COOLDOWN = 3600
SEARCH_RESULTS = 5
SEARCH_FETCH = 12
SEARCH_POOL = 8

AUDIO_NAME = "%(artist,uploader)s - %(track,title)s.%(ext)s"
VIDEO_NAME = "%(title)s.%(ext)s"

FORMATS = {
    "mp3": {"label": "Song (MP3)", "type": "audio/mpeg", "name": AUDIO_NAME, "args": ["-f", "bestaudio/best", "-x", "--audio-format", "mp3", "--audio-quality", "0", "--embed-thumbnail", "--convert-thumbnails", "jpg"]},
    "mp4": {"label": "Video (MP4)", "type": "video/mp4", "name": VIDEO_NAME, "args": ["-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b", "--merge-output-format", "mp4", "--embed-thumbnail"]},
}

COMMON = ["--no-playlist", "--match-filter", f"!is_live & duration <? {MAX_SECONDS}", "--newline", "--no-colors", "--windows-filenames", "--embed-metadata", "--js-runtimes", f"deno:{DENO}", "--progress-template", "download:SBP %(progress.downloaded_bytes)s %(progress.total_bytes)s %(progress.total_bytes_estimate)s"]

USER_ERRORS = [
    ("jukebox_timeout", "That one took too long. Try a shorter video.", False),
    ("not made this video available", "That video isn't available in this country.", False),
    ("will begin in", "That video hasn't come out yet. Try again once it's live.", False),
    ("premieres in", "That video hasn't come out yet. Try again once it's live.", False),
    ("members-only", "That video is only for the channel's paying members.", False),
    ("requested format is not available", "That one doesn't have a video version. Try Song (MP3) instead.", False),
    ("private video", "That video is private.", False),
    ("video unavailable", "That video isn't available anymore.", False),
    ("confirm your age", "That video is age restricted, so it can't be downloaded.", False),
    ("unsupported url", "That link isn't something this box can download.", False),
    ("is not a valid url", "That doesn't look like a working link.", False),
    ("not a bot", "YouTube is blocking downloads right now. Try again later.", True),
]

ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YT_RE = re.compile(r"^(?:[a-z0-9-]+\.)?(?:youtube\.com|youtu\.be)/", re.I)
SCHEME_RE = re.compile(r"^(https?):/+", re.I)
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
URL_IN_TEXT = re.compile(r"(?:https?://|(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/)\S+", re.I)
YT_HOST_RE = re.compile(r"(^|\.)(youtube\.com|youtu\.be|youtube-nocookie\.com)$")

NOT_A_LINK = "That doesn't look like a YouTube link. To find something by name, use the search box instead."
PLAYLIST_LINK = "That's a link to a whole playlist. Open the song you want and use that link instead."
CHANNEL_LINK = "That's a link to a channel. Open one of its videos and use that link instead."
HOME_LINK = "That's a link to YouTube itself. Open a video and use that link instead."
SEARCH_BOX_LINK = "That's a link. Paste it in the top box instead, then pick Song or Video."

lock = threading.Lock()
jobs = {}
waiting = []
recent = {}
pending = Queue()
update_lock = threading.Lock()
update_state = {"last": 0.0}


def resolve(text):
    text = text.strip()
    if not text: return None
    if SCHEME_RE.match(text): return SCHEME_RE.sub(r"\1://", text)
    if YT_RE.match(text): return "https://" + text
    if ID_RE.match(text): return f"https://www.youtube.com/watch?v={text}"
    return None


def check_link(text):
    found = URL_IN_TEXT.search(text)
    candidate = found.group(0).rstrip(".,;:!?)]}>'\"") if found else text.strip()
    target = resolve(candidate)
    if not target: return None, None

    parts = urlsplit(target)
    host = parts.hostname or ""
    if not YT_HOST_RE.search(host): return "url", target
    params = parse_qs(parts.query)
    path = parts.path.rstrip("/")
    if host.endswith("youtu.be"): return ("url", target) if ID_RE.match(path.lstrip("/")) else ("error", HOME_LINK)
    if path == "/results": return "search", (params.get("search_query") or [""])[0].strip()
    if "v" in params or path.startswith(("/shorts/", "/live/", "/embed/", "/v/")): return "url", target
    if path == "/playlist" or path.startswith("/browse") or "list" in params: return "error", PLAYLIST_LINK
    if path.startswith(("/@", "/channel/", "/c/", "/user/")): return "error", CHANNEL_LINK
    return "error", HOME_LINK


def from_path(rest, query):
    rest = rest.lstrip("/")
    full = rest + (f"?{query}" if query else "")
    if SCHEME_RE.match(rest) or YT_RE.match(rest): return resolve(full)
    if rest == "watch" and query: return f"https://www.youtube.com/{full}"
    if rest.startswith(("shorts/", "live/")): return f"https://www.youtube.com/{rest}"
    if ID_RE.match(rest): return f"https://www.youtube.com/watch?v={rest}"
    return None


def submit(target, fmt):
    key = (target, fmt)
    with lock:
        existing = jobs.get(recent.get(key))
        if existing and existing["status"] != "error": return existing["id"]
        job_id = uuid.uuid4().hex
        jobs[job_id] = {"id": job_id, "target": target, "fmt": fmt, "status": "queued", "percent": 0, "download": 0, "name": None, "path": None, "error": None, "finished": None}
        recent[key] = job_id
        waiting.append(job_id)
    pending.put(job_id)
    return job_id


def snapshot(job_id):
    with lock:
        job = jobs.get(job_id)
        if not job: return None
        ahead = waiting.index(job_id) if job_id in waiting else 0
        return {"status": job["status"], "percent": job["percent"], "download": job["download"], "fmt": job["fmt"], "name": job["name"], "error": job["error"], "ahead": ahead}


def update(job, **fields):
    with lock: job.update(fields)


def progress(line, part):
    _, done, total, estimate = (line.split() + ["NA"] * 4)[:4]
    total = total if total not in ("NA", "None") else estimate
    try: ratio = float(done) / float(total)
    except (ValueError, ZeroDivisionError): return None
    ratio = min(max(ratio, 0.0), 1.0)
    overall = int(10 + ratio * 60) if part <= 1 else int(70 + ratio * 10)
    return overall, int(ratio * 100)


def display_name(path):
    stem = os.path.splitext(os.path.basename(path))[0]
    return re.sub(r"\.f\d+$", "", stem)


def find_file(job_dir, fmt):
    matches = [n for n in os.listdir(job_dir) if n.lower().endswith(f".{fmt}")]
    if not matches: return None
    return os.path.join(job_dir, max(matches, key=lambda n: os.path.getsize(os.path.join(job_dir, n))))


def run(job):
    job_dir = os.path.join(JOBS_DIR, job["id"])
    shutil.rmtree(job_dir, ignore_errors=True)
    os.makedirs(job_dir)
    spec = FORMATS[job["fmt"]]
    cmd = [YTDLP, *COMMON, *spec["args"], "-o", os.path.join(job_dir, spec["name"]), "--", job["target"]]
    update(job, status="finding", percent=5, download=0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    timed_out = threading.Event()
    timer = threading.Timer(JOB_TIMEOUT, lambda: (timed_out.set(), proc.kill()))
    timer.start()
    tail = []
    part = 0

    for line in proc.stdout:
        line = line.rstrip()
        if line.startswith("SBP "):
            result = progress(line, part)
            if result: update(job, status="downloading", percent=max(job["percent"], result[0]), download=result[1])
            continue
        tail = (tail + [line])[-40:]
        if line.startswith("[download] Destination:"):
            part += 1
            update(job, status="downloading", percent=max(job["percent"], 10), download=0, name=display_name(line.split(":", 1)[1].strip()))
        elif line.startswith(("[ExtractAudio]", "[Merger]", "[EmbedThumbnail]", "[Metadata]")):
            update(job, status="converting", percent=max(job["percent"], 85))

    code = proc.wait()
    timer.cancel()
    output = "\n".join(tail) + ("\nJUKEBOX_TIMEOUT" if timed_out.is_set() else "")
    if code != 0 or timed_out.is_set(): return None, output, code or 1
    return find_file(job_dir, job["fmt"]), output, code


def classify(output):
    lowered = output.lower()
    for needle, message, retry in USER_ERRORS:
        if needle in lowered: return message, retry
    return "Something went wrong getting that one. Try again in a minute.", True


def update_ytdlp():
    with update_lock:
        if time.time() - update_state["last"] < UPDATE_COOLDOWN: return False
        update_state["last"] = time.time()
        try: result = subprocess.run([YTDLP, "--update-to", "nightly"], capture_output=True, text=True, timeout=180)
        except (subprocess.TimeoutExpired, OSError): return False
        return result.returncode == 0


def search(query):
    cmd = [YTDLP, "--flat-playlist", "-J", "--no-warnings", "--", f"ytsearch{SEARCH_FETCH}:{query}"]
    try: result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=45)
    except (subprocess.TimeoutExpired, OSError): return None
    if result.returncode != 0: return None
    try: entries = json.loads(result.stdout).get("entries") or []
    except (ValueError, AttributeError): return None
    videos = [e for e in entries if isinstance(e, dict) and ID_RE.match(str(e.get("id", ""))) and "/shorts/" not in str(e.get("url", ""))]
    pool = sorted(videos[:SEARCH_POOL], key=lambda e: e.get("view_count") or 0, reverse=True)
    return [{"id": e["id"], "title": e.get("title") or "Untitled", "channel": e.get("channel") or e.get("uploader") or "", "duration": e.get("duration"), "views": e.get("view_count")} for e in pool[:SEARCH_RESULTS]]


def clock(seconds):
    if not isinstance(seconds, (int, float)): return ""
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def view_text(count):
    if not isinstance(count, (int, float)) or count <= 0: return ""
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if count >= size: return f"{count / size:.1f}".rstrip("0").rstrip(".") + f"{suffix} views"
    return f"{int(count)} views"


def finish(job, path, output, code):
    if path: return update(job, status="done", percent=100, path=path, name=display_name(path), finished=time.time())
    if code != 0: message = classify(output)[0]
    elif "does not pass filter" in output: message = "That one can't be downloaded here. It's either a live stream or longer than 3 hours."
    else: message = "Couldn't get anything from that link. Check that it's a YouTube video link."
    print(f"job {job['id']} failed for {job['target']}:\n{output}", flush=True)
    update(job, status="error", error=message, finished=time.time())


def worker():
    while True:
        job_id = pending.get()
        with lock:
            if job_id in waiting: waiting.remove(job_id)
            job = jobs.get(job_id)
        if not job: continue
        path, output, code = run(job)
        if not path and code != 0 and classify(output)[1] and update_ytdlp(): path, output, code = run(job)
        finish(job, path, output, code)


def cleanup():
    while True:
        time.sleep(300)
        cutoff = time.time() - KEEP_SECONDS
        with lock:
            stale = [job for job in jobs.values() if job["finished"] and job["finished"] < cutoff]
            for job in stale:
                jobs.pop(job["id"], None)
                if recent.get((job["target"], job["fmt"])) == job["id"]: recent.pop((job["target"], job["fmt"]))
        for job in stale: shutil.rmtree(os.path.join(JOBS_DIR, job["id"]), ignore_errors=True)


def local_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("10.255.255.255", 1))
            return probe.getsockname()[0]
        except OSError:
            return None


def disposition(name):
    fallback = name.encode("ascii", "ignore").decode().replace('"', "").strip() or "download"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name)}"


def render(template, **values):
    for key, value in values.items(): template = template.replace("{{" + key + "}}", value)
    return template


ICON_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 20 20" shape-rendering="crispEdges" role="img" aria-label="Pixel art vinyl record">\n  <path fill="#000001" d="M7 0h6v1h-6zM5 1h2v1h-2zM13 1h2v1h-2zM4 2h1v1h-1zM15 2h1v1h-1zM3 3h1v1h-1zM16 3h1v1h-1zM2 4h1v1h-1zM17 4h1v1h-1zM1 5h1v1h-1zM18 5h1v1h-1zM1 6h1v1h-1zM8 6h4v1h-4zM18 6h1v1h-1zM0 7h1v1h-1zM7 7h1v1h-1zM12 7h1v1h-1zM19 7h1v1h-1zM0 8h1v1h-1zM6 8h1v1h-1zM13 8h1v1h-1zM19 8h1v1h-1zM0 9h1v1h-1zM6 9h1v1h-1zM9 9h2v1h-2zM13 9h1v1h-1zM19 9h1v1h-1zM0 10h1v1h-1zM6 10h1v1h-1zM9 10h2v1h-2zM13 10h1v1h-1zM19 10h1v1h-1zM0 11h1v1h-1zM6 11h1v1h-1zM13 11h1v1h-1zM19 11h1v1h-1zM0 12h1v1h-1zM7 12h1v1h-1zM12 12h1v1h-1zM19 12h1v1h-1zM1 13h1v1h-1zM8 13h4v1h-4zM18 13h1v1h-1zM1 14h1v1h-1zM18 14h1v1h-1zM2 15h1v1h-1zM17 15h1v1h-1zM3 16h1v1h-1zM16 16h1v1h-1zM4 17h1v1h-1zM15 17h1v1h-1zM5 18h2v1h-2zM13 18h2v1h-2zM7 19h6v1h-6z"/>\n  <path fill="#e9bbbd" d="M7 1h6v1h-6zM5 2h2v1h-2zM13 2h2v1h-2zM15 3h1v1h-1zM17 5h1v1h-1zM17 6h1v1h-1zM8 7h4v1h-4zM18 7h1v1h-1zM7 8h1v1h-1zM12 8h1v1h-1zM12 9h1v1h-1zM12 10h1v1h-1z"/>\n  <path fill="#5e5a60" d="M7 2h1v1h-1zM6 3h2v1h-2zM6 4h2v1h-2zM7 5h1v1h-1zM2 6h3v1h-3zM7 6h1v1h-1zM1 7h6v1h-6zM13 12h6v1h-6zM12 13h1v1h-1zM15 13h3v1h-3zM12 14h1v1h-1zM12 15h2v1h-2zM12 16h2v1h-2zM12 17h2v1h-2zM12 18h1v1h-1z"/>\n  <path fill="#3c3d41" d="M8 2h5v1h-5zM8 3h6v1h-6zM8 4h7v1h-7zM16 4h1v1h-1zM8 5h9v1h-9zM12 6h5v1h-5zM13 7h5v1h-5zM1 8h4v1h-4zM14 8h5v1h-5zM1 9h5v1h-5zM14 9h5v1h-5zM1 10h5v1h-5zM14 10h5v1h-5zM1 11h5v1h-5zM14 11h5v1h-5zM1 12h6v1h-6zM2 13h6v1h-6zM2 14h10v1h-10zM3 15h9v1h-9zM4 16h8v1h-8zM5 17h7v1h-7zM7 18h5v1h-5z"/>\n  <path fill="#bba5a7" d="M4 3h2v1h-2zM3 4h3v1h-3zM2 5h5v1h-5zM5 6h2v1h-2zM13 13h2v1h-2zM13 14h5v1h-5zM14 15h3v1h-3zM14 16h2v1h-2zM14 17h1v1h-1z"/>\n  <path fill="#3b3f3e" d="M14 3h1v1h-1zM15 4h1v1h-1z"/>\n  <path fill="#3d4144" d="M5 8h1v1h-1z"/>\n  <path fill="#da4649" d="M8 8h4v1h-4zM7 9h2v1h-2zM11 9h1v1h-1zM7 10h2v1h-2zM11 10h1v1h-1zM7 11h6v1h-6zM8 12h4v1h-4z"/>\n</svg>'.encode()
ICON_TOUCH = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAALQAAAC0CAIAAACyr5FlAAAGdklEQVR4Aeydz4pdRRDGb8YncCuI4MKNr5BANhohO91Fok/hAyjZ6TuIGcwbBIyThaBPIOjChSIJCclmyD7/mpDFDEwV59Sp011d9QtFZqb7dHXV9/24i+LO3KPTR3/PG4fDpeAxr7at8qMD/1BAUAA4BGFYPhyAAwpEBYBDlIYN4IABUQHgEKVhAzgMDFQ5AhxVnDb0GQWOd9/72BBPTu4HD0NT7YjByD2ORIFjj97IuVEB4NgoYObjwJHZ3Y29AcdGATMfB47M7m7szRWOjbVwPJgCwBHMkEjlAEckN4LV0hWONt6RwjbL+ubHYym++O5WhLD1JanU1nvy0xWOno1x13YFgGO7hmkzAEdaa7c3BhzbNdyWIfBp4AhszujSgGO0A4HvB47A5owuDThGOxD4fn842qBGipOf70jx59OnUkhjrrYeWNi3pSmDuM9vfSuFMjqTtG3rb6/0++IPh19tZBqsAHAMNiDy9XHhiKxakdqAo4jRljaBw6JakTPAUcRoS5vAYVGtyBngKGK0pU0jHG3kIoU05mrrlgLznrn08h0ppOFYW7985aoUkiNt3aaiEQ7bZZzaWwHf/MDhq2eqbMCRyk7fZoDDV89U2YAjlZ2+zQCHr56psgFHKjt9mwEOXz1TZdPgaMMTKdpESwp3eW5evybF4rsme1AajrV1pRP3949pcCh1sFVBAeCo4LKxR+AwClfhGHBUcNnYI3AYhatwDDgquGzsETiMwhU4xic1VTDZ2qPxleP47j3fsNYvnvvj99+6hVjE5BtGOCbvmvIXKQAci2Sq+RBw1PR9UdfAsUimmg8BR03fF3UNHItkOvdQmR+Ao4zV6xsFjvWalTlxJL3Xq61/deNrKdz1sY3Ubt/5SQrlbVHuW8q0zV0oJaHy98eUlpvRUvDKoahdfQs4qhOg9A8cijjVt4CjOgFK/55wKNewNaMCwDGja51qBo5OQs94DXDM6FqnmjU4/n3wf7f47/FDKaQxV1tXZjvPvv+hWzw5uS9F/PmYApoGh3KMrQoKAEcFl409AodROK9jkfMAR2R3BtcGHIMNiHw9cER2Z3BtwDHYgMjXA0dkdwbXFgWOV89fSKEo9EyedCmnPvr1F0MoCbNuRYEjq75T9xUWjqlVTVI8cCQxco82gGMPVZPkBI4kRu7RBnDsoWqSnMCRxMg92gCOPVRNkhM4khj5pg3n/4DDWdBM6YAjk5vOvQCHs6CZ0gFHJjedewEOZ0EzpQOOTG469wIczoJmSlcDjkyOdeylIhz/fPqZIRRTbG9IUxIG2aoIRxDp45cBHPE9GlYhcAyTPv7FwBHfo2EVAscw6eNfDBzxPRpU4YEPABym/AQX88oxgUmjSpwAjstXrkqh/FZjT0GVMqRPFmjrH77/QYRQhJoADqV6tnZVADh2lXfu5MAxt3+7Vg8cu8o7d3LgWO1fnQPAUcfr1Z0Cx2rJ6hwAjjper+706PTRX1IE+aPuSk/ScKytK4Mp96020ZLi5vVrhlBatm3dlj9GU3K/rfPKYVO7xCngKGGzrUngsOlW4pQjHCX0KtUkcJSye12zwLFOr1JPA0cpu9c1Cxzr9Cr1dFo42hysW7gTY5ib6UdsFaaFwyYHp84qABxn1ej/fegbgSO0PWOLA46x+oe+HThC2zO2OOAYq3/o24EjtD1jiwOOsfqHvl2D43TmN4kFUf347j0p3Cv85MsbUihWKmVocCjHdt/iggAKAEcAE6KWABxRnQlQF3AEMCFqCcAR1ZkAdQFHABOilgAcUZ0JUBdwBDDBqwTvPEY4lKFK/F+i9Nawaz5pzNXWFVNsJRrhsF3GqbkUAI65/OpaLXB0lXuuy4BjLr+6VgscXeWe6zLgmMuvrtWWgKOrookuA45EZnq34g+HMophPrbQvjbRkkKRd2Hy5Y/5w7H8bp4MrgBwBDdoZHnAMVL94HcDR3CDRpYHHCPVj3x3qw04mgjExQoAx8W6sNoUAI4mAnGxAl3hUAY4ynxM2bq4p0iryl+kl8ZcbV0RqmdzXeHo2Rh3bVcAOLZrmDYDcKS1dntjwLFWw0LPA0chs9e2ChxrFSv0PHAUMnttq8CxVrFCz0eBQxn7KFvKfKznljLpUopXtoIAGAWOIHJQxlkFgOOsGnx/TgE/OM6l5YcMCgBHBhd36gE4dhI2Q1rgyODiTj0Ax07CZkgLHBlc3KmH1wAAAP//gKak7AAAAAZJREFUAwCr97lQwu/UOgAAAABJRU5ErkJggg==")
ICON_FAVICON = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAADwAAAA8CAYAAAA6/NlyAAACkklEQVR4AexYS04cMRB9k5wjipRFTpFI2eQjZZfsiJKcIgdIxC65QwQIboDEb4EEJ2DJAoRAQrBjDwxTGj1cILvHdttMd9sWT1X02NV+9d5Y0/0MWcZoDKQAko9MhJPvM1nBSjislXbbXmzvIAXg/FogelSFo1vXk4URChsbu2z76/8KiK9/FhELV308sDqCRgThoPqdm1wJ2yUxNt5eXQNxcHkJghaWaK8RflV/Fb4s/gahrY5Ae1eFMfDRoLDdxvPqx+j2OQhaW+Kbt+9AAGbPcIwGwo4VPb9cOmFjCZ7EEn1E/f75Iwif+W3m0NoSdR2f07s0hVEJ0yIr65uYBc5tivt7uwhBU60Un1WFU3SxyzUmCpuT+cfCTxA+m3ZZfnltCYQ+OX1ybX+fPeg5+re3vhfUD5IJYRQ1yiZ8dHqCEByfn4GghSVqO139/YcQXKgXgKnsrS1ctsK6E0PNWyk8vr4BoRt0pWysr7/e2oANek7uvBXh3JvLUb8SztHVLtWsCndJjRx7eVKFDz98gg2amOuE13Pic9QXAG2a14u1ySzNd8MS9Y+L0C7otXxUlfjqxUvEQu8hGWFdtMt5iYTHI2CKNo9jWlWxNaEt6pOLfQm+534c9b1cuTymEuQnsUSFXT0a5vXsCtPavtGnzY8tbvvfVSc7YdeN53W9dMLT01pOs1Qndhsl9Xtvnzrvvy2AEA4GZnXpCptODDVrULhb9nYJQAtLNBaWvdtXNBC2L+j71bIIT9TyJCwWmaILp7fYl/Cx8YTn/Z8n4fv5vU8q4dkSTq0tVtL21vnsGn4z+HgnkRaWKPc28KvFWVVhdmKosaXCxt7GYuORtndoLvYldM2HebwcLQnH33heK4sjfAcAAP//b2kE4AAAAAZJREFUAwDyfrWXM7usAgAAAABJRU5ErkJggg==")

STYLE = """<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#efe6d6">
<style>
:root{--paper:#efe6d6;--card:#fbf7ef;--ink:#2e2219;--muted:#6a5444;--rust:#9c4a2b;--mustard:#c69a3c;--line:#cbbca4}
*{box-sizing:border-box}
html{background:var(--paper)}
body{margin:0;min-height:100vh;font:1.3rem/1.55 "Iowan Old Style","Palatino Linotype",Palatino,"Book Antiqua",Georgia,serif;color:var(--ink);background:var(--paper);text-align:center}
.wrap{max-width:36rem;margin:0 auto;padding:2.25rem 1rem 3rem}
.brand{margin:0 0 1.75rem}
.rule{display:flex;align-items:center;justify-content:center;gap:.8rem;color:var(--rust);font-size:1.05rem;letter-spacing:.3em;text-transform:uppercase}
.rule::before,.rule::after{content:"";width:3.5rem;height:1px;background:currentColor}
.brand h1{margin:.35rem 0 .25rem;font-size:3.1rem;font-weight:700;letter-spacing:.16em;text-transform:uppercase;line-height:1.05}
.brand .tag{font-style:italic;color:var(--muted);font-size:1.25rem}
.card{background:var(--card);border:1px solid var(--ink);outline:1px solid var(--ink);outline-offset:-8px;border-radius:.25rem;padding:2rem 1.6rem}
h2{margin:0 0 .6rem;font-size:1.9rem;font-style:italic;font-weight:700;line-height:1.2}
input,button,a.button{display:block;width:100%;font:inherit;margin:.7rem 0;border-radius:.35rem}
input{font-size:1.3rem;padding:.9rem 1rem;background:#fff;color:var(--ink);border:1.5px solid var(--ink)}
input::placeholder{color:#8a7461;font-style:italic}
input:focus{outline:3px solid var(--mustard);outline-offset:2px}
button,a.button{min-height:3.5rem;padding:.85rem 1rem;font-size:1.2rem;font-weight:700;letter-spacing:.1em;text-transform:uppercase;text-align:center;text-decoration:none;cursor:pointer;color:var(--card);background:var(--ink);border:1.5px solid var(--ink)}
button:hover,a.button:hover{background:#4a3729}
button.alt,a.button.alt{color:var(--ink);background:transparent}
button.alt:hover,a.button.alt:hover{background:#f1e7d6}
.or{display:flex;align-items:center;gap:1rem;margin:1.6rem 0;font-style:italic;color:var(--muted);font-size:1.25rem}
.or::before,.or::after{content:"";flex:1;height:1px;background:var(--line)}
.note{color:var(--muted);font-style:italic;font-size:1.15rem;margin:.9rem 0 0}
.foot{color:var(--muted);font-style:italic;font-size:1.15rem;margin-top:1.6rem}
.foot b{font-style:normal;color:var(--ink);word-break:break-word}
.src{font-size:.95rem;margin-top:.8rem}
.src a{color:var(--muted)}
.error{text-align:left;font-weight:700;color:#7a3519;background:#f5e4d6;border-left:4px solid var(--rust);padding:.8rem 1rem;margin:0 0 1.2rem;border-radius:.2rem}
a{color:var(--rust)}
.item{text-align:left;padding:1.4rem 0 .6rem;border-top:1px dashed var(--line)}
.item:first-of-type{border-top:0;padding-top:.6rem}
.item .no{color:var(--rust);font-style:italic;font-size:1.15rem}
.item .title{font-weight:700;font-size:1.3rem;line-height:1.3;margin:.15rem 0 .3rem}
.item .meta{display:flex;align-items:baseline;gap:.5rem;color:var(--muted);font-size:1.15rem}
.item .meta .dots{flex:1;min-width:1rem;border-bottom:2px dotted var(--line);transform:translateY(-.3rem)}
.item .meta .time{color:var(--ink);font-weight:700;font-variant-numeric:tabular-nums}
.item img{width:100%;display:block;margin:.9rem 0 .3rem;border:1px solid var(--line);border-radius:.25rem}
.preview iframe{width:100%;aspect-ratio:16/9;border:0;border-radius:.25rem;margin-top:.5rem}
.name{font-weight:700;font-size:1.3rem;min-height:1.6em;margin:.4rem 0}
.status{font-size:1.45rem;font-weight:700;margin:.4rem 0 1.2rem}
.bar{height:1.1rem;background:#e7dcc9;border:1.5px solid var(--ink);border-radius:1rem;overflow:hidden;margin:1.2rem 0}
.bar div{height:100%;width:0;background:var(--rust);transition:width .4s}
.bar.busy div{background-image:repeating-linear-gradient(45deg,rgba(251,247,239,.35) 0 .5rem,transparent .5rem 1rem);background-size:1.42rem 1.42rem;animation:stripes 1s linear infinite}
@keyframes stripes{to{background-position:1.42rem 0}}
@media (max-width:30rem){.brand h1{font-size:2.5rem}.card{padding:1.75rem 1.25rem}}
</style>"""

HEAD = """<!doctype html>
<!-- Jukebox Ver. 1.0. Developed by Kalightortaio, 2026 -->
<html lang="en"><head><meta charset="utf-8"><meta name="author" content="Kalightortaio"><title>Jukebox</title><link rel="icon" type="image/svg+xml" href="/icon.svg"><link rel="apple-touch-icon" href="/apple-touch-icon.png">{{style}}</head><body><div class="wrap">"""

BRAND = """<header class="brand"><div class="rule">Ver. 1.0</div><h1>Jukebox</h1><div class="tag">{{tag}}</div></header>"""

HOME = HEAD + BRAND.replace("{{tag}}", "Songs &amp; videos, on request") + """
<main class="card">
{{error}}<form action="/go">
<input name="q" autofocus required autocomplete="off" placeholder="Paste a YouTube link" aria-label="YouTube link">
{{buttons}}
</form>
<div class="or">or</div>
<form action="/search">
<input name="q" required autocomplete="off" placeholder="Search for a song or video" aria-label="Search">
<button>Search</button>
</form>
<p id="note" class="note" aria-live="polite"></p>
</main>
<p class="foot">Bookmark this page. This jukebox lives at<br><b>{{address}}</b></p>
<p class="src"><a href="https://github.com/Kalightortaio/jukebox" target="_blank" rel="noopener">Source code on GitHub</a></p>
</div>
<script>
document.querySelectorAll("form").forEach(f => f.addEventListener("submit", () => { document.getElementById("note").textContent = "Working on it..." }));
</script>
</body></html>"""

SEARCH = HEAD + BRAND.replace("{{tag}}", "Today&rsquo;s selections") + """
<main class="card">
<h2>Is it one of these?</h2>
<p class="note">Results for &ldquo;{{query}}&rdquo;. Preview one to be sure.</p>
{{cards}}
<a class="button alt" href="/">Search again</a>
</main>
</div>
<script>
function preview(id) {
  const box = document.getElementById("p-" + id);
  const open = box.firstChild;
  document.querySelectorAll(".preview").forEach(el => el.replaceChildren());
  if (open) return;
  const frame = document.createElement("iframe");
  frame.src = `https://www.youtube-nocookie.com/embed/${id}?autoplay=1`;
  frame.allow = "autoplay; encrypted-media; picture-in-picture";
  frame.referrerPolicy = "strict-origin-when-cross-origin";
  frame.allowFullscreen = true;
  box.replaceChildren(frame);
}
</script>
</body></html>"""

CARD = """<div class="item">
<div class="no">No. {{num}}</div>
<div class="title">{{title}}</div>
<div class="meta"><span>{{who}}</span><span class="dots"></span><span class="time">{{time}}</span></div>
<img src="https://i.ytimg.com/vi/{{id}}/mqdefault.jpg" alt="" loading="lazy">
<div class="preview" id="p-{{id}}"></div>
<button type="button" class="alt" onclick="preview('{{id}}')">Preview</button>
<a class="button" href="/go?q={{id}}&amp;f=mp3">Get song (MP3)</a>
<a class="button alt" href="/go?q={{id}}&amp;f=mp4">Get video (MP4)</a>
</div>"""

JOB = HEAD + BRAND.replace("{{tag}}", "Now playing") + """
<main class="card">
<h2 id="title">Getting your file</h2>
<p id="name" class="name"></p>
<div class="bar" id="bar"><div id="fill"></div></div>
<p id="status" class="status" aria-live="polite">Starting...</p>
<a class="button alt" href="/">Get another one</a>
</main>
</div>
<script>
const id = "{{id}}";
const title = document.getElementById("title"), status = document.getElementById("status"), fill = document.getElementById("fill"), bar = document.getElementById("bar"), nameEl = document.getElementById("name");
let fetched = false;
try { fetched = sessionStorage.getItem("got-" + id) === "1" } catch (e) {}

async function poll() {
  let s;
  try { s = await (await fetch("/api/job/" + id, { cache: "no-store" })).json() } catch (e) { return setTimeout(poll, 2000) }
  if (s.name) nameEl.textContent = s.name;
  fill.style.width = s.percent + "%";
  bar.classList.toggle("busy", s.status === "finding" || s.status === "converting");
  if (s.status === "queued") status.textContent = s.ahead ? `Waiting in line (${s.ahead} ahead of you)` : "Starting...";
  if (s.status === "finding") status.textContent = "Finding it on YouTube...";
  if (s.status === "downloading") status.textContent = `Downloading... ${s.download}%`;
  if (s.status === "converting") status.textContent = s.fmt === "mp4" ? "Putting the video together..." : `Converting to ${s.fmt.toUpperCase()}...`;

  if (s.status === "error") {
    title.textContent = "Couldn't get that one";
    status.textContent = s.error;
    bar.hidden = true;
    return;
  }

  if (s.status === "done") {
    title.textContent = "Done!";
    status.innerHTML = `Check your Downloads folder.<br><a href="/file/${id}">Didn't download? Tap here.</a>`;
    if (!fetched) {
      fetched = true;
      try { sessionStorage.setItem("got-" + id, "1") } catch (e) {}
      location.href = "/file/" + id;
    }
    return;
  }

  setTimeout(poll, 1000);
}

poll();
</script>
</body></html>"""



class Handler(BaseHTTPRequestHandler):
    server_version = "Jukebox"

    def log_message(self, fmt, *args):
        if not self.path.startswith("/api/"): super().log_message(fmt, *args)

    def do_GET(self):
        parts = urlsplit(self.path)
        path, query = parts.path, parts.query
        if path == "/": return self.home()
        if path == "/icon.svg": return self.send_bytes(200, ICON_SVG, "image/svg+xml", cache="public, max-age=604800")
        if path in ("/favicon.ico", "/favicon.png"): return self.send_bytes(200, ICON_FAVICON, "image/png", cache="public, max-age=604800")
        if path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/icon.png"): return self.send_bytes(200, ICON_TOUCH, "image/png", cache="public, max-age=604800")
        if path == "/go": return self.go(parse_qs(query))
        if path == "/search": return self.search_page(parse_qs(query))
        if path.startswith("/job/"): return self.job_page(path[5:])
        if path.startswith("/api/job/"): return self.job_api(path[9:])
        if path.startswith("/file/"): return self.send_job_file(path[6:])

        head, _, rest = path.lstrip("/").partition("/")
        fmt, rest = (head, rest) if head in FORMATS else (self.host_format(), path)
        target = from_path(rest, query)
        if not target: return self.redirect("/")
        self.redirect(f"/job/{submit(target, fmt)}")

    def host_format(self):
        label = self.headers.get("Host", "").split(":")[0].split(".")[0].lower()
        return label if label in FORMATS else "mp3"

    def home(self, error=""):
        first = self.host_format()
        order = [first] + [key for key in FORMATS if key != first]
        buttons = "".join(f'<button name="f" value="{key}"{"" if i == 0 else " class=alt"}>{html.escape(FORMATS[key]["label"])}</button>' for i, key in enumerate(order))
        ip = local_ip()
        address = "http://jukebox.local" + (f" or http://{ip}" if ip else "")
        self.send_html(render(HOME, style=STYLE, buttons=buttons, address=html.escape(address), error=f'<p class="error">{html.escape(error)}</p>' if error else ""))

    def go(self, params):
        text = (params.get("q") or [""])[0].strip()
        fmt = (params.get("f") or ["mp3"])[0]
        if not text or fmt not in FORMATS: return self.redirect("/")
        kind, value = check_link(text)
        if kind == "search": return self.redirect(f"/search?q={quote(value)}") if value else self.home(NOT_A_LINK)
        if kind == "error": return self.home(value)
        if kind != "url": return self.home(NOT_A_LINK)
        self.redirect(f"/job/{submit(value, fmt)}")

    def search_page(self, params):
        text = (params.get("q") or [""])[0].strip()
        if not text: return self.redirect("/")
        if URL_IN_TEXT.search(text): return self.home(SEARCH_BOX_LINK)
        results = search(text)
        if results is None and update_ytdlp(): results = search(text)
        if results is None: return self.home("Search isn't working right now. Try pasting a link from YouTube instead.")
        if not results: return self.home("Nothing came up for that. Try different words, or paste a link from YouTube.")

        cards = "".join(render(CARD, num=str(n), id=r["id"], title=html.escape(r["title"]), who=html.escape(" \u00b7 ".join(x for x in (r["channel"], view_text(r["views"])) if x)), time=clock(r["duration"])) for n, r in enumerate(results, 1))
        self.send_html(render(SEARCH, style=STYLE, query=html.escape(text), cards=cards))

    def job_page(self, job_id):
        if not JOB_ID_RE.match(job_id) or not snapshot(job_id): return self.redirect("/")
        self.send_html(render(JOB, style=STYLE, id=job_id))

    def job_api(self, job_id):
        state = snapshot(job_id) if JOB_ID_RE.match(job_id) else None
        if not state: return self.send_json(404, {"status": "error", "percent": 0, "download": 0, "fmt": "mp3", "name": None, "error": "That request expired. Go back and try again.", "ahead": 0})
        self.send_json(200, state)

    def send_job_file(self, job_id):
        with lock: job = dict(jobs.get(job_id) or {}) if JOB_ID_RE.match(job_id) else {}
        path = job.get("path")
        if not path or not os.path.exists(path): return self.send_bytes(404, b"That file has expired. Go back and request it again.", "text/plain; charset=utf-8")

        self.send_response(200)
        self.send_header("Content-Type", FORMATS[job["fmt"]]["type"])
        self.send_header("Content-Length", str(os.path.getsize(path)))
        self.send_header("Content-Disposition", disposition(os.path.basename(path)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            with open(path, "rb") as source: shutil.copyfileobj(source, self.wfile)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def send_html(self, body):
        self.send_bytes(200, body.encode(), "text/html; charset=utf-8")

    def send_json(self, code, data):
        self.send_bytes(code, json.dumps(data).encode(), "application/json")

    def send_bytes(self, code, body, content_type, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(body)


class DualStackServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server():
    try: return DualStackServer(("::", PORT), Handler)
    except OSError: return ThreadingHTTPServer(("", PORT), Handler)


def main():
    shutil.rmtree(JOBS_DIR, ignore_errors=True)
    os.makedirs(JOBS_DIR, exist_ok=True)
    for _ in range(WORKERS): threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=cleanup, daemon=True).start()
    make_server().serve_forever()


if __name__ == "__main__":
    main()
