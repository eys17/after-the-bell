"""Step 5 (runs in GitHub Actions, not in the Claude session): post an approved carousel to Instagram.

usage: python pipeline/publish.py <date>
needs env: IG_USER_ID, IG_ACCESS_TOKEN, GITHUB_REPOSITORY, GITHUB_SHA
Posts only when posts/<date>/APPROVED exists and PUBLISHED and ATTEMPTED do not, and the post is
at most 2 days old. Writes posts/<date>/PUBLISHED with the media id and permalink.
"""
import json, os, sys, time, datetime as dt
from pathlib import Path
import urllib.request, urllib.parse, urllib.error

ROOT = Path(__file__).resolve().parents[1]
VERSION = "v25.0"


def api_base() -> str:
    """Facebook-login tokens (EAA...) use graph.facebook.com; Instagram-login tokens (IG...) use graph.instagram.com."""
    tok = os.environ["IG_ACCESS_TOKEN"]
    return f"https://graph.facebook.com/{VERSION}" if tok.startswith("EAA") else f"https://graph.instagram.com/{VERSION}"


def call(method: str, path: str, **params) -> dict:
    params["access_token"] = os.environ["IG_ACCESS_TOKEN"]
    data = urllib.parse.urlencode(params).encode()
    url = f"{api_base()}/{path}"
    req = urllib.request.Request(url + ("?" + data.decode() if method == "GET" else ""),
                                 data=None if method == "GET" else data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode()[:800]
        raise SystemExit(f"Instagram API error on {path}: {e.code} {body}".replace(os.environ["IG_ACCESS_TOKEN"], "***"))


def wait_ready(cid: str) -> None:
    for _ in range(30):
        s = call("GET", cid, fields="status_code").get("status_code")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            raise SystemExit(f"container {cid} status {s}")
        time.sleep(10)
    raise SystemExit(f"container {cid} not ready after 5 minutes")


def check() -> int:
    """Connection test: confirms the token can see the account. Posts nothing."""
    uid = os.environ["IG_USER_ID"]
    me = call("GET", uid, fields="username")
    lim = call("GET", f"{uid}/content_publishing_limit", fields="quota_usage,config")
    print(f"connected to @{me.get('username')} via {api_base().split('/')[2]}; publishing quota: {lim.get('data')}")
    if os.environ["IG_ACCESS_TOKEN"].startswith("EAA"):
        perms = call("GET", "me/permissions").get("data", [])
        print("token permissions:", ", ".join(f"{x['permission']}={x['status']}" for x in perms))
    return 0


def already_live(uid: str, day: str, caption: str):
    """Instagram sometimes answers media_publish with an error but posts anyway.
    Look for a recent post whose caption matches ours (posted on or after the post date, New York time)."""
    from zoneinfo import ZoneInfo
    want = caption.strip()[:80]
    items = call("GET", f"{uid}/media", fields="id,caption,timestamp,permalink", limit="10").get("data", [])
    for m in items:
        ts = dt.datetime.strptime(m["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(ZoneInfo("America/New_York")).date().isoformat()
        if ts >= day and (m.get("caption") or "").strip()[:80] == want:
            return m
    return None


def mark(d: Path, media: str, link: str, note: str = "") -> None:
    info = {"media_id": media, "permalink": link,
            "published_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    if note:
        info["note"] = note
    (d / "PUBLISHED").write_text(json.dumps(info, indent=1))


def main(day: str) -> int:
    d = ROOT / "posts" / day
    if (d / "PUBLISHED").exists():
        print(day, "already published - nothing to do"); return 0
    if not (d / "APPROVED").exists():
        print(day, "not approved - refusing to post"); return 1
    from zoneinfo import ZoneInfo
    today_ny = dt.datetime.now(ZoneInfo("America/New_York")).date()
    if dt.date.fromisoformat(day) > today_ny:
        print(day, "is scheduled for a later day - not posting yet"); return 0
    age = (today_ny - dt.date.fromisoformat(day)).days
    if age > 2:
        print(day, f"is {age} days old - too stale to post"); return 1
    slides = sorted(d.glob("slide_*.jpg"), key=lambda p: int(p.stem.split("_")[1]))
    if not 5 <= len(slides) <= 10:
        print("expected 5-10 slides, found", len(slides)); return 1
    if (d / "ATTEMPTED").exists():
        print(day, "already tried once - no automatic retries (delete ATTEMPTED to allow one more try)"); return 0
    caption = (d / "caption.txt").read_text()
    repo, sha, uid = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"], os.environ["IG_USER_ID"]
    live = already_live(uid, day, caption)
    if live:
        mark(d, live["id"], live.get("permalink", ""), "found already live on Instagram; not posting again")
        print(day, "already live on Instagram - marked PUBLISHED, not posting again"); return 0
    # One attempt per post: record it before touching Instagram so a failed or blocked post
    # is never retried automatically (retries caused duplicate posts on Lamp & Light, 4 Dec 2026).
    (d / "ATTEMPTED").write_text(dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds") + "\n")
    urls = [f"https://raw.githubusercontent.com/{repo}/{sha}/posts/{day}/{p.name}" for p in slides]

    children = []
    for u in urls:
        cid = call("POST", f"{uid}/media", image_url=u, is_carousel_item="true")["id"]
        wait_ready(cid); children.append(cid)
    carousel = call("POST", f"{uid}/media", media_type="CAROUSEL", children=",".join(children), caption=caption)["id"]
    wait_ready(carousel)
    try:
        media = call("POST", f"{uid}/media_publish", creation_id=carousel)["id"]
    except SystemExit as err:
        time.sleep(30)
        live = already_live(uid, day, caption)
        if not live:
            raise
        mark(d, live["id"], live.get("permalink", ""), f"Instagram returned an error but the post went live: {str(err)[:200]}")
        print(day, "Instagram reported an error but the post is live - marked PUBLISHED"); return 0
    link = call("GET", media, fields="permalink").get("permalink", "")
    mark(d, media, link)
    print("published", day, link)
    return 0


if __name__ == "__main__":
    sys.exit(check() if sys.argv[1] == "--check" else main(sys.argv[1]))
