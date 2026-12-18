"""Post to Discord when a matching YouTube live stream is about to start or goes live.

Needs these environment variables:
  YT_API_KEY           YouTube Data API v3 key
  DISCORD_WEBHOOK_URL  Webhook URL of the Discord channel to post in
  YT_HANDLE            Channel handle without the @ (default: VSPEED)
  TITLE_KEYWORDS       Optional. Only post streams whose title contains one of
                       these comma-separated words, e.g. "League Name,LN"
  LEAD_MINUTES         Optional. Post this many minutes before the scheduled
                       start (default 15). Set to 0 to post only once it is live.

Each stream is posted once. Scheduled streams are remembered and watched until
they start, so a whole season can be scheduled months ahead.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

API = "https://www.googleapis.com/youtube/v3/"
STATE = Path(__file__).with_name("state.json")
KEY = os.environ["YT_API_KEY"]
WEBHOOK = os.environ["DISCORD_WEBHOOK_URL"]
HANDLE = os.environ.get("YT_HANDLE", "VSPEED").lstrip("@")
KEYWORDS = [k.strip().lower() for k in os.environ.get("TITLE_KEYWORDS", "").split(",") if k.strip()]
LEAD = int(os.environ.get("LEAD_MINUTES", "15")) * 60
HEADERS = {"User-Agent": "yt-schedule-bot/1.0", "Content-Type": "application/json"}


def yt(endpoint, **params):
    params["key"] = KEY
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def post_to_discord(text):
    body = json.dumps({"content": text}).encode()
    req = urllib.request.Request(WEBHOOK, data=body, headers=HEADERS)
    urllib.request.urlopen(req, timeout=30).close()


def save(state):
    state["seen"] = state["seen"][-1000:]
    state["posted"] = state["posted"][-500:]
    STATE.write_text(json.dumps(state))


def start_time(video):
    start = video.get("liveStreamingDetails", {}).get("scheduledStartTime")
    if not start:
        return None
    return int(datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp())


def main():
    state = {"uploads": None, "seen": [], "watch": [], "posted": []}
    if STATE.exists():
        state.update(json.loads(STATE.read_text()))
    before = json.dumps(state)

    if not state["uploads"]:
        channel = yt("channels", part="contentDetails", forHandle=HANDLE)
        if not channel.get("items"):
            sys.exit(f"No channel found for handle @{HANDLE}")
        state["uploads"] = channel["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]

    # Newest 200 videos on the channel, to find streams not seen before.
    ids, page = [], None
    for _ in range(4):
        params = dict(part="contentDetails", playlistId=state["uploads"], maxResults=50)
        if page:
            params["pageToken"] = page
        recent = yt("playlistItems", **params)
        ids += [i["contentDetails"]["videoId"] for i in recent.get("items", [])]
        page = recent.get("nextPageToken")
        if not page:
            break

    done = set(state["seen"]) | set(state["posted"])
    to_check = list(dict.fromkeys(state["watch"] + [v for v in ids if v not in done]))

    found = []
    for n in range(0, len(to_check), 50):
        batch = yt("videos", part="snippet,liveStreamingDetails", id=",".join(to_check[n:n + 50]))
        found += batch.get("items", [])
    found.sort(key=lambda v: start_time(v) or 0)

    still_exists = {v["id"] for v in found}
    state["watch"] = [v for v in state["watch"] if v in still_exists]  # drop deleted streams
    now = time.time()

    for v in found:
        vid = v["id"]
        status = v["snippet"].get("liveBroadcastContent")
        if status == "none":  # ordinary video, or a stream that has ended
            state["seen"].append(vid)
            if vid in state["watch"]:
                state["watch"].remove(vid)
            continue
        title = v["snippet"]["title"]
        if KEYWORDS and not any(k in title.lower() for k in KEYWORDS):
            continue  # another league; checked again later in case the title changes
        if vid not in state["watch"]:
            state["watch"].append(vid)

        start = start_time(v)
        starting_soon = LEAD > 0 and start is not None and -3600 <= start - now <= LEAD
        if status != "live" and not starting_soon:
            continue

        if status == "live":
            headline = f"🔴 **Live now:** {title}"
        else:
            headline = f"🏁 **Starting <t:{start}:R>:** {title}\n<t:{start}:F>"
        post_to_discord(f"{headline}\nhttps://www.youtube.com/watch?v={vid}")
        state["posted"].append(vid)
        state["watch"].remove(vid)
        save(state)  # save right away so a later failure can't cause repeats
        print("Posted", vid)
        time.sleep(1)  # stay under Discord's webhook rate limit

    if json.dumps(state) != before:
        save(state)


if __name__ == "__main__":
    main()
