#!/usr/bin/env python3
"""
Download timestamped transcripts for every video in a YouTube playlist.

Setup (once):
    pip install yt-dlp

Usage:
    python get_playlist_transcripts.py "<playlist URL>" [output_dir] [--lang en] [--cookies-from-browser chrome]

Output (in output_dir, default ./transcripts):
    01 - Video Title.md        one file per video, with metadata + [mm:ss] transcript
    playlist_index.json        every video: position, id, title, url, duration, status, source, file

Notes:
  - Manually uploaded captions are preferred; auto-generated captions are the fallback.
    The "Transcript source" line in each file says which was used.
  - Re-running skips videos already saved (resumable). Delete a file to re-fetch it.
  - Videos with no captions are recorded as "No captions" in the index, never silently skipped.
  - If YouTube returns HTTP 429 / bot checks, retry with --cookies-from-browser chrome (or firefox, edge...).
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

try:
    import yt_dlp
except ImportError:
    sys.exit("yt-dlp is not installed. Run:  pip install yt-dlp")


def safe_name(text: str) -> str:
    text = re.sub(r'[\\/:*?"<>|]', "-", text)
    return re.sub(r"\s+", " ", text).strip()[:120]


def fmt_ts(ms: int) -> str:
    s = ms // 1000
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def fmt_duration(seconds):
    if not seconds:
        return "unknown"
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def pick_track(info, lang):
    """Return (url, source_label) preferring manual captions, then auto captions."""
    for key, label in (("subtitles", "Manual captions"), ("automatic_captions", "Auto-generated captions")):
        tracks = info.get(key) or {}
        # exact language first, then any variant like en-US / en-GB / en-orig
        codes = [c for c in tracks if c == lang] + [c for c in tracks if c.startswith(lang) and c != lang]
        for code in codes:
            for fmt in tracks[code]:
                if fmt.get("ext") == "json3":
                    return fmt["url"], f"{label} ({code})"
    return None, None


def fetch_json3(ydl, url, retries=6):
    """Download a caption track using yt-dlp's own session (shares cookies/headers).
    On HTTP 429 wait progressively longer: 30s, 60s, 120s, 240s, ..."""
    last = None
    for attempt in range(retries):
        try:
            with ydl.urlopen(url) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            rate_limited = "429" in str(e)
            wait = 30 * (2 ** attempt) if rate_limited else 3 * (attempt + 1)
            if attempt < retries - 1:
                print(f"    retry {attempt + 1}/{retries - 1} in {wait}s ({'rate limited' if rate_limited else e})")
                time.sleep(wait)
    raise RuntimeError(f"download failed: {last}")


def json3_to_lines(data):
    lines = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        text = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
        if not text:
            continue
        lines.append((ev.get("tStartMs", 0), text))
    # drop exact consecutive duplicates (common in auto captions)
    out = []
    for t, text in lines:
        if out and out[-1][1] == text:
            continue
        out.append((t, text))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("playlist")
    ap.add_argument("outdir", nargs="?", default="transcripts")
    ap.add_argument("--lang", default="en")
    ap.add_argument("--cookies-from-browser", default=None)
    ap.add_argument("--delay", type=float, default=6.0, help="seconds between videos")
    args = ap.parse_args()

    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    index_path = out / "playlist_index.json"

    base_opts = {"quiet": True, "no_warnings": True, "skip_download": True}
    if args.cookies_from_browser:
        base_opts["cookiesfrombrowser"] = (args.cookies_from_browser,)

    # 1. enumerate playlist
    with yt_dlp.YoutubeDL({**base_opts, "extract_flat": "in_playlist"}) as ydl:
        pl = ydl.extract_info(args.playlist, download=False)
    entries = [e for e in pl.get("entries", []) if e]
    print(f"Playlist: {pl.get('title')}  ({len(entries)} videos)")

    index = []
    if index_path.exists():
        index = json.loads(index_path.read_text(encoding="utf-8"))
    done = {r["id"]: r for r in index if r.get("status") == "Complete"}
    records = {}

    with yt_dlp.YoutubeDL(base_opts) as ydl:
        for pos, e in enumerate(entries, 1):
            vid = e["id"]
            url = f"https://www.youtube.com/watch?v={vid}"
            if vid in done and (out / done[vid]["file"]).exists():
                print(f"[{pos}/{len(entries)}] skip (already saved): {done[vid]['title']}")
                records[vid] = done[vid]
                continue

            rec = {"position": pos, "id": vid, "title": e.get("title"), "url": url,
                   "duration": None, "status": "Failed", "source": None, "file": None, "notes": ""}
            try:
                info = ydl.extract_info(url, download=False)
                rec["title"] = info.get("title", rec["title"])
                rec["duration"] = fmt_duration(info.get("duration"))
                track_url, source = pick_track(info, args.lang)
                if not track_url:
                    rec["status"] = "No captions"
                    rec["notes"] = f"No '{args.lang}' captions found"
                else:
                    lines = json3_to_lines(fetch_json3(ydl, track_url))
                    if not lines:
                        rec["status"] = "Failed"
                        rec["notes"] = "Caption track was empty"
                    else:
                        fname = f"{pos:02d} - {safe_name(rec['title'])}.md"
                        body = [
                            f"# {rec['title']}", "",
                            f"- Original YouTube URL: {url}",
                            f"- Playlist position: {pos}",
                            f"- Video duration: {rec['duration']}",
                            f"- Transcript source: {source}",
                            f"- Transcript length: {len(lines)} caption lines, last timestamp {fmt_ts(lines[-1][0])}",
                            "", "## Transcript", "",
                        ]
                        body += [f"[{fmt_ts(t)}] {text}" for t, text in lines]
                        (out / fname).write_text("\n".join(body) + "\n", encoding="utf-8")
                        rec.update(status="Complete", source=source, file=fname)
            except Exception as ex:  # noqa: BLE001
                rec["notes"] = str(ex)[:300]

            records[vid] = rec
            print(f"[{pos}/{len(entries)}] {rec['status']}: {rec['title']}  {rec['notes']}")
            # save index after every video so an interruption loses nothing
            index_path.write_text(json.dumps(list(records.values()), indent=2, ensure_ascii=False), encoding="utf-8")
            time.sleep(args.delay)

    ordered = sorted(records.values(), key=lambda r: r["position"])
    index_path.write_text(json.dumps(ordered, indent=2, ensure_ascii=False), encoding="utf-8")
    ok = sum(r["status"] == "Complete" for r in ordered)
    print(f"\nDone: {ok}/{len(ordered)} complete. Index: {index_path}")
    bad = [r for r in ordered if r["status"] != "Complete"]
    for r in bad:
        print(f"  NOT complete: [{r['position']}] {r['title']} -> {r['status']} {r['notes']}")


if __name__ == "__main__":
    main()