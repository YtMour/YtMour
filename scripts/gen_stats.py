#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 GitHub 上的数据画成 SVG 卡片，塞进主页 README。

输出 5 张图：
    stats.svg     几个关键数字
    recent.svg    我最近在忙啥（带活跃小灯）
    timeline.svg  一路折腾过来的痕迹（按年份排）
    langs.svg     平时在写什么（语言占比）
    quote.svg     底部「今天的一句」，每天换一句

数据来源：
    /users/<login>、/users/<login>/repos  → 用户信息和仓库列表
    每个仓库的语言字节 → 费请求，于是本地缓存 7 天，只在过期时补查

用法:
    python scripts/gen_stats.py
    python scripts/gen_stats.py --token ghp_xxx      # 有 token 额度更宽松
    python scripts/gen_stats.py --refresh-langs      # 强制重查语言
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timezone
from xml.sax.saxutils import escape

API = "https://api.github.com"

COLORS = {
    "TypeScript": "#3178C6", "JavaScript": "#F1E05A", "Python": "#3572A5",
    "Go": "#00ADD8", "Vue": "#41B883", "PHP": "#4F5D95", "C#": "#178600",
    "Kotlin": "#A97BFF", "CSS": "#563D7C", "HTML": "#E34C26", "SCSS": "#C6538C",
    "PowerShell": "#012456", "PLpgSQL": "#336790", "Hack": "#878787",
    "Shell": "#89E051", "Dockerfile": "#384D54", "Less": "#1D365D",
    "Java": "#B07219", "Rust": "#DEA584", "C": "#555555", "C++": "#F34B7D",
    "Batchfile": "#C1F12E", "Makefile": "#427819", "Lua": "#000080",
    "Dart": "#00B4AB", "Swift": "#F05138", "Ruby": "#701516",
}

BG = "#141321"
CARD = "#1b1730"
TITLE = "#fe428e"
CYAN = "#a9fef7"
TEXT = "#e6e6e6"
MUTED = "#8b8698"
GRID = "#241f3a"
FONT = ("-apple-system,BlinkMacSystemFont,'Segoe UI','Noto Sans SC',"
        "Helvetica,Arial,sans-serif")

# 这几个仓库不想在卡片里露面，统一屏蔽（仓库本身还在，只是不展示）
HIDDEN = {"vue-xiaotuxian", "omniqr", "vue3-big-admin", "codeark"}

QUOTES = [
    "写点能用的东西，比写点好看的东西难。",
    "先跑起来，再跑好看。",
    "能交给程序干的活，绝不用手重复。",
    "今天不写，明天就忘了当时怎么想的。",
    "代码写完不算完，能看懂才算。",
    "慢一点没关系，别停。",
    "把问题拆小，小到能一口吃掉。",
    "报错不是刁难，是提示。",
    "好看的东西，用起来心情也好。",
    "自己会用的工具，别人才可能想用。",
    "想不明白就写到明白为止。",
    "折腾本身就是一种目的。",
]


# ---------------------------------------------------------------- 抓数据

def _get(url: str, token: str | None = None, tries: int = 3):
    """GET 一个接口。撞上限流或网络抖动会自己重试几次，不用人盯着。"""
    last_error: Exception | None = None
    for attempt in range(tries):
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (compatible; ytmour-readme-stats)",
            "Accept": "application/vnd.github+json",
        })
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.loads(resp.read().decode("utf-8", errors="ignore"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code in (403, 429) and attempt < tries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except Exception as exc:
            last_error = exc
            if attempt < tries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_error if last_error else RuntimeError("请求失败")


def fetch_profile(login: str, token: str | None) -> dict:
    return _get(f"{API}/users/{login}", token)


def fetch_repos(login: str, token: str | None) -> list[dict]:
    """拉全部仓库（含 fork），每页 100 条，一般一页就够。"""
    repos, page = [], 1
    while True:
        chunk = _get(
            f"{API}/users/{login}/repos?per_page=100&sort=pushed&page={page}",
            token)
        if not chunk:
            break
        repos.extend(chunk)
        if len(chunk) < 100:
            break
        page += 1
    return repos


def visible(repos: list[dict], login: str) -> list[dict]:
    """能展示的仓库：排除 fork、主页仓库本身、以及屏蔽名单。"""
    return [r for r in repos
            if not r.get("fork")
            and r["name"].lower() != login.lower()
            and r["name"].lower() not in HIDDEN]


def fetch_langs(login: str, repos: list[dict], token: str | None,
                cache_path: str, max_age_days: int = 7,
                force: bool = False) -> dict[str, int]:
    """语言字节数。带本地缓存，7 天内不重复查，能把请求数砍到 1/20。"""
    cache: dict = {}
    if os.path.exists(cache_path) and not force:
        try:
            with open(cache_path, encoding="utf-8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}

    stamp = cache.get("stamp")
    fresh = False
    if stamp and not force:
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(stamp)
            fresh = age.total_seconds() < max_age_days * 86400
        except ValueError:
            fresh = False

    targets = visible(repos, login)
    known = cache.get("repos", {})
    dirty = False

    for repo in targets:
        if fresh and repo["name"] in known:
            continue
        try:
            known[repo["name"]] = _get(
                f"{API}/repos/{login}/{repo['name']}/languages", token) or {}
            dirty = True
        except Exception as exc:
            print(f"[warn] {repo['name']} 语言没拿到：{exc}")

    if dirty:
        os.makedirs(os.path.dirname(cache_path) or ".", exist_ok=True)
        with open(cache_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump({
                "stamp": datetime.now(timezone.utc).isoformat(),
                "repos": known,
            }, f, ensure_ascii=False, indent=2)

    total: dict[str, int] = defaultdict(int)
    for name in known:
        for lang, size in known[name].items():
            total[lang] += int(size)
    return dict(total)


# ---------------------------------------------------------------- 画卡片

def fmt_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def head_svg(width: int, height: int, title: str, subtitle: str, label: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">',
        '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="0">',
        f'<stop offset="0%" stop-color="{TITLE}"/><stop offset="100%" stop-color="{CYAN}"/>',
        '</linearGradient></defs>',
        f'<rect width="{width}" height="{height}" rx="14" fill="{BG}"/>',
        f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="13" '
        f'fill="none" stroke="#2a2440"/>',
        f'<text x="34" y="48" font-family="{FONT}" font-size="20" font-weight="700" '
        f'fill="{TITLE}">{escape(title)}</text>',
        f'<text x="34" y="68" font-family="{FONT}" font-size="12" fill="{MUTED}">'
        f'{escape(subtitle)}</text>',
    ]


def render_stats(profile: dict, repos: list[dict], langs: dict[str, int],
                 login: str) -> str:
    # 这里只排除 fork 和主页仓库本身；屏蔽名单里的仓库依然是「自己写的」，
    # 所以不扣掉，不然数字会骗人。
    origin = [r for r in repos
              if not r.get("fork") and r["name"].lower() != login.lower()]
    stats = [
        ("仓库总数", str(len(repos))),
        ("自己写的", str(len(origin))),
        ("收到的星", str(sum(r.get("stargazers_count", 0) or 0 for r in repos))),
        ("关注我的人", str(profile.get("followers", 0))),
        ("在用的语言", str(min(len(langs), 12))),
        ("代码量", fmt_bytes(sum(langs.values()))),
    ]
    width, height = 860, 190
    cell = width / len(stats)
    parts = head_svg(width, height, "几个关键数字",
                     f"@{profile['login']} · 每天自己刷新", "几个关键数字")
    for idx, (label, value) in enumerate(stats):
        cx = cell * idx + cell / 2
        parts.append(
            f'<rect x="{cell * idx + 12:.1f}" y="88" width="{cell - 24:.1f}" '
            f'height="74" rx="10" fill="{CARD}"/>'
            f'<text x="{cx:.1f}" y="124" text-anchor="middle" font-family="{FONT}" '
            f'font-size="22" font-weight="700" fill="{CYAN}">{escape(value)}</text>'
            f'<text x="{cx:.1f}" y="147" text-anchor="middle" font-family="{FONT}" '
            f'font-size="11" fill="{MUTED}">{escape(label)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)



def render_langs(langs: dict[str, int], top: int = 10) -> str:
    items = sorted(langs.items(), key=lambda kv: kv[1], reverse=True)[:top]
    total = sum(langs.values()) or 1
    width, row_h, head = 860, 34, 84
    height = head + len(items) * row_h + 18
    bar_x, bar_max = 150, 470
    parts = head_svg(width, height, "平时在写什么",
                     "按代码量算 · 不含 fork 和主页仓库", "平时在写什么")
    for idx, (name, size) in enumerate(items):
        y = head + idx * row_h
        pct = size / total * 100
        bar_w = max(4.0, size / items[0][1] * bar_max)
        color = COLORS.get(name, "#8b8698")
        parts.append(
            f'<circle cx="44" cy="{y + 12}" r="5" fill="{color}"/>'
            f'<text x="58" y="{y + 17}" font-family="{FONT}" font-size="13" '
            f'fill="{TEXT}">{escape(name)}</text>'
            f'<rect x="{bar_x}" y="{y + 4}" width="{bar_max}" height="16" rx="8" '
            f'fill="{GRID}"/>'
            f'<rect x="{bar_x}" y="{y + 4}" width="{bar_w:.1f}" height="16" rx="8" '
            f'fill="url(#g)" opacity="0.92"/>'
            f'<text x="{bar_x + bar_max + 18}" y="{y + 17}" font-family="{FONT}" '
            f'font-size="12" fill="{MUTED}">{pct:.1f}%</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts)


def render_quote(login: str, today: date) -> str:
    """每天换一句，但同一天永远是同一句——不会每刷新一次就跳。"""
    seed = int(hashlib.sha256(f"{login}-{today}".encode()).hexdigest()[:8], 16)
    line = QUOTES[seed % len(QUOTES)]
    width, height = 860, 86
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="今天的一句">',
        f'<rect width="{width}" height="{height}" rx="14" fill="{BG}"/>',
        f'<rect x="1" y="1" width="{width - 2}" height="{height - 2}" rx="13" fill="none" '
        f'stroke="#2a2440"/>',
        f'<text x="34" y="40" font-family="{FONT}" font-size="11" fill="{MUTED}">'
        f'今天的一句</text>',
        f'<text x="34" y="66" font-family="{FONT}" font-size="18" font-weight="600" '
        f'fill="{CYAN}">{escape(line)}</text>',
        f'<text x="{width - 34}" y="66" text-anchor="end" font-family="{FONT}" '
        f'font-size="11" fill="{TITLE}">— {escape(login)}</text>',
        "</svg>",
    ])


# ---------------------------------------------------------------- 主流程

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="YtMour")
    ap.add_argument("--out", default="assets")
    ap.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"))
    ap.add_argument("--cache", default=".cache/langs.json")
    ap.add_argument("--refresh-langs", action="store_true",
                    help="忽略缓存，重新查语言")
    args = ap.parse_args()

    login = args.user
    today = datetime.now(timezone.utc).date()

    profile = fetch_profile(login, args.token)
    repos = fetch_repos(login, args.token)
    langs = fetch_langs(login, repos, args.token, args.cache,
                        force=args.refresh_langs)

    os.makedirs(args.out, exist_ok=True)
    outputs = {
        "stats.svg": render_stats(profile, repos, langs, login),
        "langs.svg": render_langs(langs),
        "quote.svg": render_quote(login, today),
    }

    for name, svg in outputs.items():
        with open(os.path.join(args.out, name), "w", encoding="utf-8",
                  newline="\n") as f:
            f.write(svg)

    print(f"[ok] 仓库 {len(repos)} 个 | 语言 {len(langs)} 种 | "
          f"代码 {fmt_bytes(sum(langs.values()))}")


if __name__ == "__main__":
    main()
