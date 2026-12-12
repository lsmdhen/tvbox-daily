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
import re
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
            with urllib.request.urlopen(req, timeout=8) as r:
                if r.status < 400:
                    return True
        except Exception:
            continue
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", type=int, default=1, help="1=探测采集站可用性(默认开), 0=关")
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

    # ---- 直播源：精选固定源 + 自动探测的聚合源，上游源全部保留在后面 ----
    def _live_streams(url):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                txt = r.read().decode("utf-8", "ignore")
        except Exception:
            return 0
        return sum(1 for ln in txt.splitlines()
                   if re.search(r"https?://\S+", ln)
                   and re.search(r"m3u8|\.ts|flv|/live", ln))

    LIVE_CANDIDATES = [
        ("①zbds公网", "https://live.zbds.top/tv/iptv4.m3u", 1),
        ("②Kimentanm", "https://ghproxy.net/https://raw.githubusercontent.com/Kimentanm/aptv/master/m3u/iptv.m3u", 1),
        ("③央视频", "https://mpimg.cn/down.php/caac7a6dae8f835257a11e7a11291bf2.txt", 1),
        ("④CNTV", "https://peterhchina.github.io/iptv/CNTV-V4.m3u", 1),
        ("⑤中文台", "https://iptv-org.github.io/iptv/languages/zho.m3u", 1),
        ("⑥聚合A", "https://gh-proxy.com/https://raw.githubusercontent.com/Supprise0901/TVBox_live/main/live.txt", 0),
        ("⑦聚合B", "https://gh-proxy.com/https://raw.githubusercontent.com/vinkerq/iptv-api/refs/heads/master/iptv.txt", 0),
        ("⑧聚合C", "https://gh-proxy.com/https://raw.githubusercontent.com/wwb521/live/main/tv.m3u", 1),
    ]

    _kept, _seen = [], set()
    for _name, _url, _typ in LIVE_CANDIDATES:
        if "聚合" in _name:                       # 自动探测的源，挂掉就跳过
            _n = _live_streams(_url)
            if _n < 50:
                report.append(f"[直播] 跳过 {_name}（仅 {_n} 条）")
                continue
            report.append(f"[直播] 自动加入 {_name}（{_n} 条流）")
        _kept.append({"name": _name, "type": _typ, "url": _url, "playerType": 1})
        _seen.add(_url)

    _rest = [l for l in merged["lives"] if str(l.get("url")) not in _seen]
    report.append(f"[直播] 精选 {len(_kept)} 条 + 上游 {len(_rest)} 条")
    merged["lives"] = _kept + _rest

    # ---- 指定站点置顶：半日排第一，其余保持原顺序 ----
    PIN_FIRST = ["半日"]
    _pin = [x for x in merged["sites"]
            if any(k in str(x.get("name") or "") for k in PIN_FIRST)]
    if _pin:
        _rest_sites = [x for x in merged["sites"] if x not in _pin]
        merged["sites"] = _pin + _rest_sites
        report.append(f"[站点] 置顶: {[x.get('name') for x in _pin]}")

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
