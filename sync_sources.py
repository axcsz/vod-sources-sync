#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub 公开片源每日同步脚本（供 GitHub Actions 调用）

流程：
  1. 全网搜索 GitHub 公开仓库 + 读取来源仓库清单
  2. 拉取配置文件，提取 macCMS VOD 接口地址
  3. 与现有清单对比：已有的跳过，仅处理新增候选
  4. 实测全部现有源 + 新增候选，剔除失效
  5. 按地址变体与片库指纹去重，写回 JSON（并追加新来源仓库）

仅使用 Python 标准库；在 Actions 中自动使用 GITHUB_TOKEN 提高 API 限额。
"""

import argparse
import concurrent.futures
import datetime
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"
CTX = ssl.create_default_context()
TOKEN = os.environ.get("GITHUB_TOKEN", "")

URL_RE = re.compile(r'https?://[A-Za-z0-9._~:/?#@!$&\'()*+,;=%-]+')
API_KEYWORDS = ("provide/vod", "apijson.php", "api/json", "api_mac_m3u8", "apijson_vod")
SKIP_HOST_WORDS = ("sex", "heiliao", "gav", "porn", "xiangjiao", "91jp", "souav", "example.com", "localhost")
SEARCH_QUERIES = [
    "LunaTV-config in:name",
    "tvbox-config in:name",
    "MoonTV in:name,description config",
    "maccms in:name,description",
    "libretv OR KatelyaTV in:name,description",
    "影视源 OR 采集接口 OR 片源 in:name,description",
    "tvbox in:name,description stars:>10",
    "api_site in:description",
]
REPO_KW = ("tvbox", "lunatv", "moontv", "katelya", "libretv", "maccms", "api_site", "provide/vod",
           "影视仓", "采集站", "采集接口", "片源", "点播源", "vod", "tv-source", "sources")
REPO_EXCLUDE = ("插件源", "网盘", "apk", "AI 影视创作", "地图", "文档管理", "portfolio", "wordpress",
                "blog", "iptv", "直播源", "epg", "tvg", "课程", "教程", "navigation", "导航", "book")


def http_get(url, timeout=14, max_bytes=3_000_000):
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    if TOKEN and "api.github.com" in url:
        headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return r.read(max_bytes).decode("utf-8", "replace")


def norm(u):
    """折叠 /from/xxx、/at/json 等路径变体，得到同源唯一键。"""
    try:
        p = urllib.parse.urlparse(u.split("?")[0])
        path = re.split(r'/(?:from|at|type|t)(?=/|$)', p.path)[0].rstrip("/")
        return ((p.hostname or "").lower() + path).rstrip("/")
    except ValueError:
        return u.split("?")[0].rstrip("/")


def valid_url(u):
    if "[" in u or "]" in u or "?" in u:
        return False
    try:
        p = urllib.parse.urlparse(u)
        h = (p.hostname or "").lower()
    except ValueError:
        return False
    return (bool(h) and h not in ("localhost", "127.0.0.1")
            and not re.fullmatch(r'[0-9a-f:]+', h)
            and not any(w in h for w in SKIP_HOST_WORDS)
            and any(k in u for k in API_KEYWORDS))


def discover_repos():
    """全网搜索公开仓库，返回新发现的相关仓库元数据。"""
    def one(q):
        url = "https://api.github.com/search/repositories?q=" + urllib.parse.quote(q) + "&sort=updated&order=desc&per_page=60"
        try:
            return json.loads(http_get(url, 20)).get("items", [])
        except Exception:
            return []

    found = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for items in ex.map(one, SEARCH_QUERIES):
            for it in items:
                s = (it["full_name"] + " " + (it.get("description") or "")).lower()
                if it.get("archived") or not any(k in s for k in REPO_KW) or any(k in s for k in REPO_EXCLUDE):
                    continue
                found[it["full_name"]] = {
                    "full_name": it["full_name"],
                    "html_url": it["html_url"],
                    "stars": it["stargazers_count"],
                    "updated_at": it["pushed_at"] or it["updated_at"],
                    "description": (it.get("description") or "")[:120],
                }
    return found


def repo_tree(repo):
    try:
        t = json.loads(http_get("https://api.github.com/repos/%s/git/trees/HEAD?recursive=1" % repo, 18))
        files = [it["path"] for it in t.get("tree", [])
                 if it.get("type") == "blob" and 20 <= it.get("size", 0) <= 3_000_000
                 and it["path"].lower().endswith((".json", ".md", ".txt", ".js", ".py", ".yaml", ".yml", ".csv"))]
        return repo, files[:120]
    except Exception:
        return repo, []


def fetch_raw(task):
    repo, path = task
    for branch in ("main", "master"):
        try:
            return http_get("https://raw.githubusercontent.com/%s/%s/%s" % (repo, branch, path.replace(" ", "%20")), 10)
        except Exception:
            continue
    return ""


def probe(url, timeout=9):
    sep = "&" if "?" in url else "?"
    try:
        raw = urllib.request.urlopen(
            urllib.request.Request(url + sep + "ac=list", headers={"User-Agent": UA}),
            timeout=timeout, context=CTX).read(2_000_000)
        d = json.loads(raw.decode("utf-8", "replace"))
        if not isinstance(d, dict):
            return False, None, ""
        lst = d.get("list")
        n = len(lst) if isinstance(lst, list) else 0
        pf = str((lst[0] if n else {}).get("vod_play_from", ""))[:60]
        return (str(d.get("code")) == "1" and n > 0), d.get("total"), pf
    except Exception:
        return False, None, ""


def same_store(a, b):
    if not a["pf"] or a["pf"] != b["pf"]:
        return False
    ta, tb = a["total"] or 0, b["total"] or 0
    return bool(ta and tb and abs(ta - tb) / max(ta, tb) <= 0.005)


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default=os.path.join(base, "sources_clean.json"))
    ap.add_argument("--repos-file", default=os.path.join(base, "sources_repos.json"))
    ap.add_argument("--max-repos", type=int, default=60)
    ap.add_argument("--max-candidates", type=int, default=100)
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    current = json.load(open(args.target, encoding="utf-8"))
    repos_doc = json.load(open(args.repos_file, encoding="utf-8")) if os.path.exists(args.repos_file) else {"repos": [], "meta": []}
    pinned = list(repos_doc.get("repos", []))
    print("[1/5] 全网搜索公开仓库...", flush=True)
    discovered = discover_repos()
    new_repos = sorted([v for k, v in discovered.items() if k not in set(pinned)], key=lambda x: -x["stars"])
    # 来源清单只追加新仓库，已有的跳过
    merged_repos = pinned + [r["full_name"] for r in new_repos]
    scan_list = merged_repos[:args.max_repos]
    print("      固定来源 %d 个，新发现 %d 个，本轮扫描 %d 个" % (len(pinned), len(new_repos), len(scan_list)), flush=True)

    print("[2/5] 拉取配置文件并提取接口...", flush=True)
    trees = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for repo, files in ex.map(repo_tree, scan_list):
            if files:
                trees[repo] = files
    tasks = [(r, p) for r, fs in trees.items() for p in fs]
    hot = defaultdict(set)
    variants = defaultdict(lambda: defaultdict(int))
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for (repo, _), text in zip(tasks, ex.map(fetch_raw, tasks)):
            if not text:
                continue
            for m in URL_RE.finditer(text):
                u = m.group(0).rstrip(".,;)")
                if not valid_url(u):
                    continue
                k = norm(u)
                hot[k].add(repo)
                variants[k][u] += 1
    print("      下载 %d 个文件，提取 %d 个唯一接口" % (len(tasks), len(hot)), flush=True)

    # 与现有清单对比：已有的跳过，只取新增候选
    existing_keys = {norm(it["api"]) for it in current}
    candidates = []
    for k, rset in hot.items():
        if k in existing_keys:
            continue
        vs = variants[k]
        std = [u for u in vs if not re.search(r'/(?:from|at|type|t)(?=/|$)', urllib.parse.urlparse(u).path)]
        best = max(std or vs, key=lambda u: vs[u])
        candidates.append((len(rset), best))
    candidates.sort(key=lambda x: (-x[0], x[1]))
    candidates = candidates[:args.max_candidates]
    print("[3/5] 对比现有清单：跳过 %d 个已有接口，实测新增候选 %d 个" % (len(existing_keys & set(hot)), len(candidates)), flush=True)

    # 复核现有清单（剔除失效）+ 实测新增候选
    def test_existing(it):
        ok, total, pf = probe(it["api"])
        return {"name": it["name"], "api": it["api"], "ok": ok, "total": total, "pf": pf, "hot": 0}

    def test_new(item):
        h, u = item
        ok, total, pf = probe(u)
        return {"name": urllib.parse.urlparse(u).hostname, "api": u, "ok": ok, "total": total, "pf": pf, "hot": h}

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        old_res = list(ex.map(test_existing, current))
        new_res = list(ex.map(test_new, candidates))

    kept = [r for r in old_res if r["ok"]]
    added = [r for r in new_res if r["ok"]]
    removed = [r for r in old_res if not r["ok"]]
    print("[4/5] 现有可用 %d / 失效删除 %d；新增可用 %d" % (len(kept), len(removed), len(added)), flush=True)

    # 地址变体去重 + 片库指纹去重
    pool = sorted(kept + added, key=lambda x: (-x["hot"], x["api"]))
    unique, seen_key = [], set()
    for r in pool:
        k = norm(r["api"])
        if k in seen_key:
            continue
        if any(same_store(r, u) for u in unique):
            continue
        seen_key.add(k)
        unique.append(r)

    final = [{"name": r["name"], "api": r["api"]} for r in unique]
    summary = {
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scanned_repos": len(scan_list),
        "files": len(tasks),
        "found_apis": len(hot),
        "skipped_existing": len(existing_keys & set(hot)),
        "removed": len(removed),
        "added": len(added),
        "final": len(final),
    }
    print("[5/5] 汇总: %s" % json.dumps(summary, ensure_ascii=False), flush=True)

    if args.dry_run:
        print("dry-run 模式，未写入文件")
        return

    if final != current:
        with open(args.target, "w", encoding="utf-8") as f:
            json.dump(final, f, ensure_ascii=False, indent=2)
    if new_repos:
        meta = repos_doc.get("meta", [])
        known = {m["full_name"] for m in meta}
        meta += [v for v in new_repos if v["full_name"] not in known]
        repos_doc["meta"] = meta[:150]
        repos_doc["repos"] = [m["full_name"] for m in repos_doc["meta"][:150]]
        with open(args.repos_file, "w", encoding="utf-8") as f:
            json.dump(repos_doc, f, ensure_ascii=False, indent=2)

    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as f:
            f.write("## 片源同步结果\n\n")
            f.write("| 指标 | 数值 |\n|---|---:|\n")
            for k, v in summary.items():
                f.write("| %s | %s |\n" % (k, v))
            f.write("\n### 本轮新增\n\n")
            for r in added:
                f.write("- `%s`\n" % r["api"])
            f.write("\n### 本轮删除（实测失效）\n\n")
            for r in removed:
                f.write("- %s：`%s`\n" % (r["name"], r["api"]))


if __name__ == "__main__":
    main()
