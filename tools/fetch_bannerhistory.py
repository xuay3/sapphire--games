"""从 BannerHistory 自动抓取原神 / 星穹铁道 / 绝区零 / 鸣潮 的版本与卡池。

数据来源是 BannerHistory 的卡池时间表页面（第三方公开汇总，每周核对）。
每款游戏取「已经开始的最新版本」，版本起止时间与卡池都来自该版本已公布的阶段；
尚未开始的下一版本只用于后续自动切换，不会提前写进当前版本。

用法：
    python tools/fetch_bannerhistory.py                 # 更新全部 4 款
    python tools/fetch_bannerhistory.py genshin hsr     # 只更新指定游戏
    python tools/fetch_bannerhistory.py --dry-run       # 只打印，不写文件
    python tools/fetch_bannerhistory.py games.json      # 指定文件（Actions 用）
"""
import gzip
import json
import re
import ssl
import sys
import time
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

BJ = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "datasource" / "games.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

GAMES = {
    "genshin": {"slug": "genshin-pickup-history", "url": "https://bannerhistory.app/zh/genshin-pickup-history"},
    "hsr": {"slug": "hsr-pickup-history", "url": "https://bannerhistory.app/zh/hsr-pickup-history"},
    "zzz": {"slug": "zzz-pickup-history", "url": "https://bannerhistory.app/zh/zzz-pickup-history"},
    "wuwa": {"slug": "wuwa-pickup-history", "url": "https://bannerhistory.app/zh/wuwa-pickup-history"},
}

# 版本边界和卡池只采用「正常卡池」；联动/赠送/自选频段不改写版本时间
NORMAL_KINDS = {
    "genshin": {"character", "chronicled"},
    "hsr": {"main", "warp"},
    "zzz": None,   # 见 is_normal_pickup
    "wuwa": None,
}
SKIP_KINDS = {"collab", "legacy", "giveaway", "selector", "custom", "anniversary"}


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


def extract_pickups(html):
    """从 Next.js 的 RSC 载荷里取出 pickups 数组。"""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S)
    if not chunks:
        raise RuntimeError("页面结构变化：没有找到 __next_f 数据")
    payload = "".join(json.loads('"' + c + '"') for c in chunks)
    dec = json.JSONDecoder()
    pos = 0
    while True:
        key = payload.find('"pickups":', pos)
        if key < 0:
            break
        start = payload.find("[", key)
        if start < 0:
            break
        try:
            obj, _ = dec.raw_decode(payload, start)
        except json.JSONDecodeError:
            pos = key + 1
            continue
        if isinstance(obj, list) and obj and isinstance(obj[0], dict) and "version" in obj[0]:
            return obj
        pos = start + 1
    raise RuntimeError("页面结构变化：没有找到 pickups 数组")


def ok(v):
    return v not in (None, "", "$undefined")


def iso_ms(ms):
    return datetime.fromtimestamp(int(ms) / 1000, BJ).isoformat(timespec="seconds")


def char_names(item):
    out = []
    for c in item.get("characters") or []:
        if isinstance(c, dict):
            name = c.get("zhName") or c.get("name") or c.get("id")
            if ok(name) and name not in out:
                out.append(str(name))
    return out


def is_normal(game_id, entry):
    if entry["kind"] and entry["kind"] != "$undefined" and entry["kind"] in SKIP_KINDS:
        return False
    if entry.get("collab") and entry["collab"] != "$undefined":
        return False
    normal = NORMAL_KINDS.get(game_id)
    if normal is not None:
        kind = entry.get("kind")
        if kind == "$undefined":
            kind = None
        if kind not in normal:
            return False
    if game_id == "wuwa":
        kind = entry.get("kind")
        if kind == "$undefined":
            kind = None
        if kind and kind not in (None,):
            return False
    if game_id == "zzz":
        # ZZZ 的普通限时频段没有 kind 字段
        kind = entry.get("kind")
        if kind not in (None, "$undefined"):
            return False
    return True


def flatten(game_id, pickups):
    out = []
    if game_id == "hsr":
        for p in pickups:
            version = str(p.get("version") or "")
            if not version:
                continue
            groups = p.get("groups") or []
            for g in groups:
                if not isinstance(g, dict):
                    continue
                entry = {
                    "version": version,
                    "kind": g.get("kind"),
                    "phase": g.get("phase"),
                    "startAt": g.get("startAt"),
                    "endAt": g.get("endAt"),
                    "characters": g.get("characters") or [],
                    "collab": g.get("collab"),
                }
                if isinstance(entry["startAt"], (int, float)) and isinstance(entry["endAt"], (int, float)):
                    out.append(entry)
        return out

    for p in pickups:
        if not isinstance(p, dict):
            continue
        version = str(p.get("version") or "")
        if not version:
            continue
        entry = {
            "version": version,
            "kind": p.get("kind"),
            "phase": p.get("phase"),
            "startAt": p.get("startAt"),
            "endAt": p.get("endAt"),
            "characters": p.get("characters") or [],
            "collab": p.get("collab"),
        }
        if isinstance(entry["startAt"], (int, float)) and isinstance(entry["endAt"], (int, float)):
            out.append(entry)
    return out


def phase_label(index):
    return {1: "上半", 2: "下半"}.get(index, f"第{index}期")


def build_pools(game_id, version, entries):
    pools = []
    warp_no = 0
    for e in entries:
        featured = char_names(e)
        if game_id == "genshin":
            kind = e.get("kind")
            if kind == "chronicled":
                name, ptype = "集录祈愿", "standard"
            else:
                name, ptype = f"角色活动祈愿 · {version} 第{e.get('phase')}期", "character"
        elif game_id == "hsr":
            kind = e.get("kind")
            if kind == "main":
                name = "主要跃迁" + (f"「{featured[0]}」" if len(featured) == 1 else "")
            else:
                warp_no += 1
                name = f"角色活动跃迁 · {phase_label(warp_no)}"
            ptype = "character"
        elif game_id == "zzz":
            warp_no += 1
            name, ptype = f"限时频段 · {phase_label(warp_no)}", "character"
        elif game_id == "wuwa":
            warp_no += 1
            name, ptype = f"角色活动唤取 · {phase_label(warp_no)}", "character"
        else:
            continue
        pools.append({
            "name": name,
            "type": ptype,
            "start": iso_ms(e["startAt"]),
            "end": iso_ms(e["endAt"]),
            "featured": featured,
        })
    return pools[:8]


def pick_version_name(old_name, version):
    """版本号没变时保留原有副标题（如鸣潮 3.8「旧梦凋零的百合」）。"""
    old = str(old_name or "")
    if old == version or old.startswith(version + "「") or old.startswith(version + " "):
        return old
    return version


def update_one(data, game_id, now):
    info = GAMES[game_id]
    html = fetch_text(info["url"])
    pickups = extract_pickups(html)
    entries = flatten(game_id, pickups)
    entries = [e for e in entries if is_normal(game_id, e)]
    if not entries:
        raise RuntimeError("没有可用的版本/卡池条目")

    now_ms = int(now.timestamp() * 1000)
    by_version = defaultdict(list)
    for e in entries:
        by_version[e["version"]].append(e)
    started = [v for v, es in by_version.items()
               if min(e["startAt"] for e in es) <= now_ms]
    if not started:
        raise RuntimeError("没有已经开始的版本，保持原数据不变")
    version = max(started, key=lambda v: min(e["startAt"] for e in by_version[v]))
    es = sorted(by_version[version], key=lambda e: (e["startAt"], e.get("phase") or 0))

    game = next((g for g in data.get("games", []) if g.get("id") == game_id), None)
    if game is None:
        raise RuntimeError(f"games.json 里没有 {game_id} 条目")

    start_ms = min(e["startAt"] for e in es)
    end_ms = max(e["endAt"] for e in es)
    old_name = (game.get("version") or {}).get("name") or ""
    new_version = {
        "name": pick_version_name(old_name, version),
        "start": iso_ms(start_ms),
        "end": iso_ms(end_ms),
        "endNote": "版本末批卡池结束（BannerHistory 自动同步）",
    }
    new_pools = build_pools(game_id, version, es)
    new_fields = {
        "version": new_version,
        "pools": new_pools,
        "source": info["url"],
        "confidence": "auto",
        "note": "版本与卡池由 tools/fetch_bannerhistory.py 从 BannerHistory 自动同步（第三方汇总）",
    }

    changed = any(game.get(k) != v for k, v in new_fields.items())
    print(f"[{game_id}] 版本 {new_version['name']}  "
          f"{new_version['start'][:16]} → {new_version['end'][:16]}  "
          f"卡池 {len(new_pools)} 个{'' if changed else '（无变化）'}")
    for p in new_pools:
        print(f"    - {p['name']}  {p['start'][:16]} → {p['end'][:16]}  "
              f"{'、'.join(p['featured'])}")
    if changed:
        game.update(new_fields)
        game["updatedAt"] = now.strftime("%Y-%m-%d")
    return changed


def main():
    argv = sys.argv[1:]
    dry = "--dry-run" in argv
    args = [a for a in argv if not a.startswith("--")]
    data_path = DATA
    wanted = []
    for a in args:
        if a in GAMES:
            wanted.append(a)
        else:
            data_path = Path(a)
    if not wanted:
        wanted = list(GAMES)

    now = datetime.now(BJ)
    data = json.loads(data_path.read_text(encoding="utf-8"))
    changed = False
    failed = []
    for game_id in wanted:
        try:
            changed = update_one(data, game_id, now) or changed
        except Exception as e:  # noqa: BLE001
            failed.append(game_id)
            print(f"[{game_id}] 抓取失败：{e}", file=sys.stderr)

    if changed:
        data["updatedAt"] = now.isoformat(timespec="seconds")
    if changed and not dry:
        data_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n已写入 {data_path}")
    elif dry:
        print("\n[dry-run] 未写入文件")
    else:
        print("\n没有变化，未写入文件")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
