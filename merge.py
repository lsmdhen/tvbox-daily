#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TVBox 配置日更合并器
把多个上游接口 json 合并成一份，自动把 "./xxx" 相对路径改写成上游绝对地址，
避免合到自己仓库后 jar / js 全部 404。

用法：
    python merge.py                # 合并，输出 dist/tvbox.json
    python merge.py --probe 1      # 顺便探测 type=1 的采集站(只留通的)

只依赖标准库，GitHub Actions 里直接跑。
"""
import argparse
import json
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TIMEOUT = 20
UA = "Mozilla/5.0 (Linux; Android 9) TVBox"

# ---- 上游接口：按顺序合并，第一个当底座(spider/parses/flags 优先取它) ----
UPSTREAMS = [
    ("qist",     "https://raw.githubusercontent.com/qist/tvbox/master/jsm.json"),
    ("fty",      "https://raw.githubusercontent.com/qist/tvbox/master/fty.json"),
    ("niubihu1", "https://raw.githubusercontent.com/niubihu1/tvbox/main/1.json"),
    ("tvyuan",   "https://raw.githubusercontent.com/25175/tvyuan/master/tvbox_full.json"),
    ("liu673cn", "https://raw.liucn.cc/box/m.json"),
]

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "dist")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read().decode("utf-8-sig", "ignore")
    # 有些源带 BOM / 整行 // 注释（如 liu673cn），先清洗再截到第一个 {
    lines = [l for l in raw.splitlines() if not l.strip().startswith("//")]
    raw = "\n".join(lines)
    return json.loads(raw[raw.find("{"):])


def raw_base(url):
    """https://raw.githubusercontent.com/u/r/branch/a/b.json -> .../u/r/branch/"""
    head, _, _ = url.rpartition("/")
    return head + "/"


def absolutize(node, base):
    """递归把 "./xxx" 改写成 base+xxx"""
    if isinstance(node, str):
        if node.startswith("./"):
            return base + node[2:]
        return node
    if isinstance(node, list):
        return [absolutize(x, base) for x in node]
    if isinstance(node, dict):
        return {k: absolutize(v, base) for k, v in node.items()}
    return node


def probe(site):
    """只探 type=1(json/xml采集站) 的 api，HEAD 不通再 GET 一次"""
    api = site.get("api") or ""
    if not api.startswith("http"):
        return True
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(api, method=method, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=4) as r:
                if r.status < 400:
                    return True
        except Exception:
            continue
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", type=int, default=0, help="1=探测采集站可用性")
    ap.add_argument("--out", default="tvbox.json")
    args = ap.parse_args()

    merged, seen_site, seen_live, seen_parse, seen_name = {}, set(), set(), set(), set()
    report = []

    for name, url in UPSTREAMS:
        try:
            cfg = absolutize(fetch(url), raw_base(url))
        except Exception as e:
            report.append(f"[跳过] {name}: {type(e).__name__}")
            continue

        if not merged:                       # 底座：spider/parses/flags/wallpaper 全拿
            for k in ("spider", "parses", "flags", "wallpaper", "ads"):
                if k in cfg:
                    merged[k] = cfg[k]
            if "parses" in merged:
                seen_parse = {p.get("name") for p in merged["parses"]}

        add_site = add_live = 0
        for s in cfg.get("sites") or []:
            key = s.get("key") or s.get("name")
            name_ = s.get("name") or key
            if not key or key in seen_site or name_ in seen_name:
                continue
            seen_site.add(key)
            seen_name.add(name_)
            merged.setdefault("sites", []).append(s)
            add_site += 1
        for l in cfg.get("lives") or []:
            key = l.get("name") or l.get("url")
            if not key or key in seen_live:
                continue
            seen_live.add(key)
            merged.setdefault("lives", []).append(l)
            add_live += 1
        for p in cfg.get("parses") or []:
            key = p.get("name")
            if key and key not in seen_parse:
                seen_parse.add(key)
                merged.setdefault("parses", []).append(p)

        report.append(f"[合并] {name}: +{add_site} 站点 / +{add_live} 直播")

    # 兜底：sites 必须存在，否则 TVBox 直接白屏
    merged.setdefault("sites", [])
    merged.setdefault("lives", [])
    merged.setdefault("parses", [])

    # ---- 直播源：只保留精选公网源（实测 zbds 可播），其余上游带的源一律丢弃 ----
    LIVE_WHITELIST = [
        {"name": "①zbds公网", "type": 1,
         "url": "https://live.zbds.top/tv/iptv4.m3u", "playerType": 1},
        {"name": "②Kimentanm", "type": 1,
         "url": "https://ghproxy.net/https://raw.githubusercontent.com/Kimentanm/aptv/master/m3u/iptv.m3u",
         "playerType": 1},
        {"name": "③央视频", "type": 1,
         "url": "https://mpimg.cn/down.php/caac7a6dae8f835257a11e7a11291bf2.txt", "playerType": 1},
        {"name": "④CNTV", "type": 1,
         "url": "https://peterhchina.github.io/iptv/CNTV-V4.m3u", "playerType": 1},
        {"name": "⑤中文台", "type": 1,
         "url": "https://iptv-org.github.io/iptv/languages/zho.m3u", "playerType": 1},
    ]
    dropped = len(merged["lives"])
    merged["lives"] = [dict(x) for x in LIVE_WHITELIST]
    report.append(f"[直播] 上游 {dropped} 条源全部丢弃，只保留精选 {len(LIVE_WHITELIST)} 条")

    if args.probe:
        cand = [s for s in merged["sites"] if str(s.get("type")) == "1"]
        with ThreadPoolExecutor(max_workers=16) as ex:
            ok = dict(zip([id(s) for s in cand], ex.map(probe, cand)))
        before = len(merged["sites"])
        merged["sites"] = [
            s for s in merged["sites"]
            if str(s.get("type")) != "1" or ok.get(id(s), True)
        ]
        report.append(f"[探测] {len(cand)} 个采集站，剔除 {before - len(merged['sites'])} 个死链")

    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, args.out)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False, indent=1)

    size = os.path.getsize(path) / 1024
    print("\n".join(report))
    print(f"[完成] {len(merged['sites'])} 站点 / {len(merged['lives'])} 直播 "
          f"/ {len(merged['parses'])} 解析 -> {path} ({size:.1f}KB)")
    return 0 if merged["sites"] else 1


if __name__ == "__main__":
    sys.exit(main())
