"""从《无限暖暖》官网自动抓取当前版本与共鸣（卡池）时间。

官网没有单独的卡池 API，这里用官网的新闻列表接口 + 新闻详情页：
- 版本更新预告：取维护结束时间作为版本开始时间；
- 新版本预告发布后，把上一版本的结束时间补成新版本开始时间；
- 共鸣公告（奇想衣橱 / 限定共鸣）里的「共鸣时间」换算成具体起止时间。

用法：
    python tools/fetch_nikki.py [games.json] [--dry-run]
"""
import gzip
import html as htmlmod
import json
import re
import ssl
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "datasource" / "games.json"
NEWS_LIST = "https://infinitynikki.nuanpaper.com/api/news?offset={offset}&limit={limit}"
NEWS_PAGE = "https://infinitynikki.nuanpaper.com/news/{nid}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

VERSION_RE = re.compile(r"(\d+\.\d+)\s*版本更新(?:预告|公告)")
MAINT_RE = re.compile(
    r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})\s*[~～\-—]\s*(\d{1,2}):(\d{2})"
)
TIME_RE = re.compile(
    r"(\d{4})年(\d{1,2})月(\d{1,2})日([^—~\-]{0,40}?)[—~\-]\s*"
    r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})"
)
OUTFIT_RE = re.compile(r"(?:星冕|五星|四星)套装((?:「[^」]+」)+)")
RE_NAME_RE = re.compile(r"「([^」]+)」")


def fetch_text(url, retries=3):
    ctx = ssl.create_default_context()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt + 1 < retries:
                time.sleep(2)
    raise RuntimeError(f"请求失败：{url}：{last}")


def fetch_json(url):
    return json.loads(fetch_text(url))


def bj(*parts):
    y, mo, d, h, mi = [int(x) for x in parts]
    return datetime(y, mo, d, h, mi, tzinfo=BJ)


def parse_publish(s):
    dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return dt.astimezone(BJ)


def ms_to_bj(ms):
    return datetime.fromtimestamp(int(ms) / 1000, BJ)


def strip_html(raw):
    t = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</h\d>", "\n", raw or "")
    t = re.sub(r"<[^>]+>", "", t)
    t = htmlmod.unescape(t)
    t = re.sub(r"[ \t\u00a0]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t.strip()


def parse_maint(text):
    m = MAINT_RE.search(text)
    if not m:
        return None
    y, mo, d, sh, sm, eh, em = m.groups()
    start = bj(y, mo, d, sh, sm)
    end = bj(y, mo, d, eh, em)
    return start if start < end else end, (end if start < end else start)


class News:
    def __init__(self, now):
        self.now = now
        self.items = []
        self._detail = {}
        self._scan()

    def _scan(self):
        cutoff = self.now - timedelta(days=120)
        seen = set()
        for page in range(6):
            url = NEWS_LIST.format(offset=page * 50, limit=50)
            payload = fetch_json(url)
            arr = (payload.get("data") or {}).get("data") or []
            if not arr:
                break
            for it in arr:
                nid = it.get("id")
                if nid in seen:
                    continue
                seen.add(nid)
                try:
                    dt = parse_publish(it.get("publish_time"))
                except Exception:  # noqa: BLE001
                    continue
                self.items.append({
                    "id": nid,
                    "title": it.get("title") or "",
                    "publish": dt,
                    "raw": it,
                })
            oldest = min(x["publish"] for x in self.items)
            if oldest < cutoff:
                break
        self.items.sort(key=lambda x: x["publish"], reverse=True)

    def detail(self, nid):
        if nid not in self._detail:
            html = fetch_text(NEWS_PAGE.format(nid=nid))
            m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
            if not m:
                raise RuntimeError(f"新闻 {nid} 页面结构变化：没有 __NEXT_DATA__")
            nd = json.loads(m.group(1))
            page = ((nd.get("props") or {}).get("pageProps") or {}).get("pageData") or {}
            self._detail[nid] = {
                "title": page.get("title") or "",
                "publish": ms_to_bj(page.get("publish_time")) if page.get("publish_time") else None,
                "html": page.get("content_html") or "",
            }
        return self._detail[nid]

    def text(self, nid):
        return strip_html(self.detail(nid)["html"])


def find_versions(news):
    out = []
    for it in news.items:
        m = VERSION_RE.search(it["title"])
        if not m:
            continue
        try:
            text = news.text(it["id"])
        except Exception as e:  # noqa: BLE001
            print(f"  读取版本公告 {it['id']} 失败：{e}", file=sys.stderr)
            continue
        maint = parse_maint(text)
        if not maint:
            print(f"  版本公告 {it['id']} 没解析到维护时间：{it['title']}", file=sys.stderr)
            continue
        subtitle = None
        sm = re.search(r"「([^」]+)」主线任务", text)
        if sm:
            subtitle = sm.group(1)
        out.append({
            "id": it["id"],
            "version": m.group(1),
            "subtitle": subtitle,
            "start": maint[1],
            "title": it["title"],
            "text": text,
        })
    out.sort(key=lambda x: x["start"])
    return out


def build_maint_map(news, version_start):
    """日期 -> 当日维护结束时间，用于把「版本更新后」换算成具体时刻。"""
    out = {}
    for it in news.items:
        if it["publish"] < version_start - timedelta(days=14):
            continue
        title = it["title"]
        if "更新预告" not in title and "更新完成" not in title:
            continue
        try:
            maint = parse_maint(news.text(it["id"]))
        except Exception:  # noqa: BLE001
            continue
        if maint:
            out[maint[0].date()] = maint[1]
    return out


def resolve_start(date, middle, maint_map, version_start):
    tm = re.search(r"(\d{1,2}):(\d{2})", middle)
    if tm:
        return bj(date.year, date.month, date.day, tm.group(1), tm.group(2))
    if "更新后" in middle:
        end = maint_map.get(date)
        if end:
            return end
        if date == version_start.date():
            return version_start
    return bj(date.year, date.month, date.day, 11, 0)


def parse_banner(text, title, maint_map, version_start, now):
    seg = text
    i = seg.find("共鸣时间")
    if i >= 0:
        seg = seg[i:]
    m = TIME_RE.search(seg)
    if not m:
        m = TIME_RE.search(text)
    if not m:
        return None
    y1, mo1, d1, middle, y2, mo2, d2, eh, em = m.groups()
    date1 = datetime(int(y1), int(mo1), int(d1)).date()
    start = resolve_start(date1, middle, maint_map, version_start)
    end = bj(y2, mo2, d2, eh, em)
    if end <= start:
        return None
    if end < now - timedelta(days=1):
        return None

    names = []
    block = re.search(r"前往(.{0,80}?)进行共鸣", text)
    if block:
        names = RE_NAME_RE.findall(block.group(1))
    if not names:
        tm = re.search(r"「([^」]+)」\s*(?:星冕)?限定共鸣", title)
        if tm:
            names = [tm.group(1)]

    featured = []
    if "|" in title:
        suffix = title.split("|")[-1].strip()
        if suffix:
            featured.append(suffix)
    for om in OUTFIT_RE.finditer(text):
        for name in RE_NAME_RE.findall(om.group(1)):
            if name not in featured:
                featured.append(name)
    return {
        "names": names,
        "start": start,
        "end": end,
        "featured": featured,
        "replay": "复刻" in title,
        "title": title,
    }


def collect_pools(news, version_start, now):
    maint_map = build_maint_map(news, version_start)
    since = version_start - timedelta(days=14)
    pools = {}
    for it in news.items:
        if it["publish"] < since or it["publish"] > now + timedelta(days=1):
            continue
        title = it["title"]
        if not any(k in title for k in ("奇想衣橱", "限定共鸣", "星冕", "共鸣复刻", "共鸣开启")):
            continue
        try:
            text = news.text(it["id"])
        except Exception as e:  # noqa: BLE001
            print(f"  读取共鸣公告 {it['id']} 失败：{e}", file=sys.stderr)
            continue
        info = parse_banner(text, title, maint_map, version_start, now)
        if not info or not info["names"]:
            continue
        for name in info["names"]:
            key = (name, info["start"].isoformat(), info["end"].isoformat())
            if key not in pools:
                pools[key] = {
                    "name": f"「{name}」限定共鸣" + ("（复刻）" if info["replay"] else ""),
                    "type": "character",
                    "start": info["start"].isoformat(timespec="seconds"),
                    "end": info["end"].isoformat(timespec="seconds"),
                    "featured": list(info["featured"]),
                }
            else:
                for f in info["featured"]:
                    if f not in pools[key]["featured"]:
                        pools[key]["featured"].append(f)
    out = sorted(pools.values(), key=lambda p: (p["start"], p["name"]))
    return out[:8]


def main():
    argv = sys.argv[1:]
    dry = "--dry-run" in argv
    args = [a for a in argv if not a.startswith("--")]
    data_path = Path(args[0]) if args else DATA
    now = datetime.now(BJ)

    print("读取无限暖暖官网新闻列表…")
    news = News(now)
    print(f"  新闻 {len(news.items)} 条（{news.items[-1]['publish'].date()} ~ {news.items[0]['publish'].date()}）")

    versions = find_versions(news)
    started = [v for v in versions if v["start"] <= now]
    if not started:
        print("没有找到已经开始过的版本更新预告，保持原数据不变")
        return 1
    current = started[-1]
    later = [v for v in versions if v["start"] > current["start"]]
    next_start = min((v["start"] for v in later), default=None)
    vname = current["version"] + (f"「{current['subtitle']}」" if current["subtitle"] else "")

    print(f"  当前版本：{vname}  开始 {current['start'].isoformat()}  "
          f"结束 {next_start.isoformat() if next_start else '待公布'}")

    pools = collect_pools(news, current["start"], now)
    for p in pools:
        print(f"    - {p['name']}  {p['start'][:16]} → {p['end'][:16]}  {'、'.join(p['featured'])}")

    data = json.loads(data_path.read_text(encoding="utf-8"))
    game = next((g for g in data.get("games", []) if g.get("id") == "nikki"), None)
    if game is None:
        print("games.json 里没有 nikki 条目")
        return 1

    new_version = {
        "name": vname,
        "start": current["start"].isoformat(timespec="seconds"),
        "end": next_start.isoformat(timespec="seconds") if next_start else None,
        "endNote": ("下一版本开启时间（官方更新预告）" if next_start
                    else "下一版本更新时间待公布"),
    }
    new_fields = {
        "version": new_version,
        "pools": pools,
        "source": NEWS_PAGE.format(nid=current["id"]),
        "confidence": "auto",
        "note": "版本由官网版本更新预告自动同步；卡池由官网共鸣公告自动同步（tools/fetch_nikki.py）",
    }
    changed = any(game.get(k) != v for k, v in new_fields.items())
    if changed:
        game.update(new_fields)
        game["updatedAt"] = now.strftime("%Y-%m-%d")
        data["updatedAt"] = now.isoformat(timespec="seconds")

    if dry:
        print("\n[dry-run] 未写入文件")
        return 0
    if changed:
        data_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n已写入 {data_path}")
    else:
        print("\n没有变化，未写入文件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
