"""从《明日方舟：终末地》官网公告抓取当前版本与寻访（卡池）时间。

官网公告列表是 Next.js 页面，公告数据在 RSC 载荷里；详情页是普通 HTML。
版本名/版本开始时间取「...版本更新说明」，卡池取标题含「寻访」的公告。
官网没写下一版本日期时，从 Endfield Talos Wiki 的 Versions 表取结束时间；
两边都取不到才写 null（组件显示「待公布」），不再拿当前寻访的结束时间冒充版本结束。

用法：
    python tools/fetch_endfield.py [games.json] [--dry-run]
"""
import gzip
import html as htmlmod
import json
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "datasource" / "games.json"
NEWS_LIST = "https://endfield.hypergryph.com/news"
NEWS_DETAIL = "https://endfield.hypergryph.com/news/{cid}"
WIKI_API = "https://endfield.wiki.gg/api.php"
WIKI_VERSION_PAGE = "https://endfield.wiki.gg/wiki/Version"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

MAINT_RE = re.compile(
    r"更新维护时间\s*(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})"
    r"\s*[-—~～]\s*(?:(\d{4})/(\d{1,2})/(\d{1,2})\s+)?(\d{1,2}):(\d{2})"
)
DATE_RE = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})")
BANNER_TITLE_RE = re.compile(r"「[^」]+」[^「]*")


def fetch_text(url, retries=3):
    ctx = ssl.create_default_context()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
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


def bj(*parts):
    y, mo, d, h, mi = [int(x) for x in parts]
    return datetime(y, mo, d, h, mi, tzinfo=BJ)


def epoch_to_bj(ts):
    return datetime.fromtimestamp(int(ts), BJ)


def parse_dt(text):
    m = DATE_RE.search(text)
    if not m:
        return None
    return bj(*m.groups())


def strip_html(raw):
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw or "", flags=re.S)
    t = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</h\d>|\n", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = htmlmod.unescape(t)
    t = re.sub(r"[ \t\u00a0]+", " ", t)
    t = re.sub(r"\n\s*\n+", "\n", t)
    return t.strip()


def rsc_payload(raw):
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', raw, re.S)
    if not chunks:
        raise RuntimeError("公告列表结构变化：没有找到 __next_f 数据")
    return "".join(json.loads('"' + c + '"') for c in chunks)


def bulletins():
    raw = fetch_text(NEWS_LIST)
    payload = rsc_payload(raw)
    dec = json.JSONDecoder()
    pos = 0
    while True:
        i = payload.find('"bulletins":', pos)
        if i < 0:
            break
        a = payload.find("[", i)
        if a < 0:
            break
        try:
            arr, _ = dec.raw_decode(payload, a)
        except json.JSONDecodeError:
            pos = i + 1
            continue
        if isinstance(arr, list) and arr and isinstance(arr[0], dict) and "cid" in arr[0]:
            return arr
        pos = a + 1
    raise RuntimeError("公告列表结构变化：没有找到 bulletins 数组")


class Details:
    def __init__(self):
        self._cache = {}

    def text(self, cid):
        if cid not in self._cache:
            self._cache[cid] = strip_html(fetch_text(NEWS_DETAIL.format(cid=cid)))
        return self._cache[cid]


def parse_version(item, details):
    text = details.text(item["cid"])
    m = MAINT_RE.search(text)
    if not m:
        raise RuntimeError(f"版本公告 {item['cid']} 没解析到维护时间")
    y1, mo1, d1, h1, mi1, y2, mo2, d2, h2, mi2 = m.groups()
    start = bj(y1, mo1, d1, h1, mi1)
    end = bj(y2 or y1, mo2 or mo1, d2 or d1, h2, mi2)
    version_start = end if end > start else start
    tm = re.search(r"「([^」]+)」\s*版本更新说明", item["title"])
    name = f"「{tm.group(1)}」" if tm else item["title"].replace("版本更新说明", "").strip()
    return {
        "cid": item["cid"],
        "title": item["title"],
        "name": name,
        "start": version_start,
        "display": epoch_to_bj(item.get("displayTime", 0)),
    }


def banner_names(title):
    """从公告标题里提取「寻访」卡池名（跳过同一公告里的武器申领）。"""
    out = []
    for seg in BANNER_TITLE_RE.findall(title):
        seg = re.sub(r"\s*(?:与|及|开放|说明|限时)\s*$", "", seg.strip()).strip()
        if "寻访" in seg and "申领" not in seg:
            out.append(seg)
    if not out and "寻访" in title and "申领" not in title:
        out.append(re.sub(r"\s*(?:开放|说明)\s*$", "", title).strip())
    return out


def wiki_version_end(version_start):
    """官方没写下一版本日期时，从 Endfield Talos Wiki 的 Versions 表取结束时间。"""
    params = {
        "action": "cargoquery",
        "tables": "Versions",
        "fields": "Version,StartTime,EndTime",
        "where": "StartTime IS NOT NULL",
        "order_by": "StartTime DESC",
        "limit": "10",
        "format": "json",
    }
    url = WIKI_API + "?" + urllib.parse.urlencode(params)
    data = json.loads(fetch_text(url))
    for row in data.get("cargoquery") or []:
        t = row.get("title") or {}
        s, e = t.get("StartTime"), t.get("EndTime")
        if not s or not e:
            continue
        try:
            sd = datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc).astimezone(BJ)
            ed = datetime.strptime(e, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc).astimezone(BJ)
        except ValueError:
            continue
        if abs((sd - version_start).total_seconds()) <= 6 * 3600:
            return ed
    return None


def parse_banner(item, details, version_start, version_end, now):
    text = details.text(item["cid"])
    names = banner_names(item["title"])
    if not names:
        return []
    m = re.search(r"开放时间\s*[：:]?\s*([^\n]+)", text)
    if not m:
        return []
    line = m.group(1).replace("（服务器时间）", "").replace("(服务器时间)", "")
    parts = re.split(r"\s*(?:-|—|–|~|～|至)\s*", line, maxsplit=1)
    if len(parts) != 2:
        return []
    start_part, end_part = parts
    if "版本更新" in start_part or "版本维护" in start_part:
        start = version_start
    else:
        start = parse_dt(start_part)
    if "版本更新维护前" in end_part or "版本更新前" in end_part or "版本结束" in end_part:
        end = version_end
    else:
        end = parse_dt(end_part)
    if start is None:
        return []
    featured = []
    fm = re.search(r"6星干员【([^】]+)】", text)
    if fm:
        featured = [fm.group(1)]
    pools = []
    for name in names:
        pools.append({
            "name": name,
            "type": "character",
            "start": start.isoformat(timespec="seconds"),
            "end": end.isoformat(timespec="seconds") if end else None,
            "featured": featured,
        })
    return pools


def main():
    argv = sys.argv[1:]
    dry = "--dry-run" in argv
    args = [a for a in argv if not a.startswith("--")]
    data_path = Path(args[0]) if args else DATA
    now = datetime.now(BJ)

    try:
        items = bulletins()
        details = Details()
        versions = [parse_version(it, details)
                    for it in items if "版本更新说明" in it.get("title", "")]
        started = [v for v in versions if v["start"] <= now]
        if not started:
            raise RuntimeError("没有已开始的版本更新公告")
        current = max(started, key=lambda v: v["start"])
        later = [v["start"] for v in versions if v["start"] > current["start"]]
        next_start = min(later) if later else None
        version_end = next_start
        end_source = "official" if next_start else ""
        if version_end is None:
            try:
                wiki_end = wiki_version_end(current["start"])
            except Exception as e:  # noqa: BLE001
                print(f"::warning::终末地社区版本表读取失败：{e}")
                wiki_end = None
            if wiki_end:
                version_end = wiki_end
                end_source = "wiki"

        pools = []
        since = current["start"] - timedelta(days=14)
        for it in items:
            title = it.get("title", "")
            if "版本更新说明" in title:
                continue
            if "寻访" not in title and not ("申领" in title and "开放" in title):
                continue
            if epoch_to_bj(it.get("displayTime", 0)) < since:
                continue
            pools.extend(parse_banner(it, details, current["start"], version_end, now))
        # 同名卡池去重，按开始时间排序
        uniq = {}
        for p in pools:
            uniq[(p["name"], p["start"], p["end"])] = p
        pools = sorted(uniq.values(), key=lambda p: (p["start"], p["name"]))[:8]
    except Exception as e:  # noqa: BLE001
        # 单一数据源失败不应该拖垮其它 6 款游戏的提交
        print(f"::warning::终末地抓取失败，保留原数据：{e}")
        return 0

    print(f"当前版本：{current['name']}  开始 {current['start'].isoformat()}  "
          f"结束 {version_end.isoformat() if version_end else '待公布'}")
    for p in pools:
        print(f"  - {p['name']}  {p['start'][:16]} → "
              f"{p['end'][:16] if p['end'] else '版本更新维护前'}  {'、'.join(p['featured'])}")

    data = json.loads(data_path.read_text(encoding="utf-8"))
    game = next((g for g in data.get("games", []) if g.get("id") == "endfield"), None)
    if game is None:
        print("games.json 里没有 endfield 条目")
        return 1

    banner_source = ""
    for it in items:
        if "寻访" in it.get("title", ""):
            banner_source = NEWS_DETAIL.format(cid=it["cid"])
            break

    new_version = {
        "name": current["name"],
        "start": current["start"].isoformat(timespec="seconds"),
        "end": version_end.isoformat(timespec="seconds") if version_end else None,
        "endNote": ("下一版本更新（官方版本更新说明）" if end_source == "official"
                    else "社区版本表（Endfield Talos Wiki）自动同步" if end_source == "wiki"
                    else "官方尚未公布下一版本时间"),
    }
    new_fields = {
        "version": new_version,
        "pools": pools,
        "source": NEWS_DETAIL.format(cid=current["cid"]),
        "sourceAlt": banner_source,
        "confidence": "mixed" if end_source == "wiki" else "auto",
        "note": ("版本名/开始时间/寻访取官网公告；版本结束时间取 Endfield Talos Wiki 版本表"
                 if end_source == "wiki"
                 else "版本与寻访由 tools/fetch_endfield.py 从官网公告自动同步"),
        "updateRef": WIKI_VERSION_PAGE,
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
