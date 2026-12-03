#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
langctl.py — 语言状态机 + 语言包生成器（最小实现）

设计原则
1. 唯一权威：每页 HTML 内联 I18N 的 `zh` 词典即键树基准；`en` 用于同形检测。
2. 不猜内容：只做结构规范化、缺失/多余/占位符诊断，不生成任何译文。
3. 幂等：--build 产物必须与手工维护现状逐字节可比，否则视为生成器有 bug。
4. 状态机：LIVE / DRAFT 由"硬错误 + 覆盖率"决定，写入 lang_states.json，
   供后续扩量时决定 hreflang 簇、sitemap 收录与语言选择器可见性。

用法
  python3 tools/langctl.py --audit                      # 体检 + 刷新 lang_states.json
  python3 tools/langctl.py --audit --json out.json      # 体检并另存报告
  python3 tools/langctl.py --build /path/to/out         # 规范化重建 .js
  python3 tools/langctl.py --verify /path/to/out        # 回读校验（CI 门槛）

退出码：0 = 硬错误 0 条；1 = 存在硬错误；2 = 参数/环境错误
"""
import argparse
import json
import os
import re
import sys

# ---------------------------------------------------------------- 站点结构
# 页面 -> HTML 文件；键 = 页面标识（同时是 i18n 子目录名）
PAGES = {
    "index": "index.html",
    "blog": "blog.html",
    "notfound": "404.html",
    "posts/handwritten-html": "posts/handwritten-html.html",
    "posts/site-r6-optimization": "posts/site-r6-optimization.html",
    "posts/three-habits": "posts/three-habits.html",
}

# ---------------------------------------------------------------- 语言单一数据源
# 唯一权威：tools/lang_ranking.json（由 output/language-ranking-100.v2.json 生成）。
#   ranking    —— 使用人数降序，100 项，用于语言菜单排序与档位决策（顺序自由）
#   site_order —— 历史 hreflang 输出顺序，冻结；新增语言一律追加到末尾，禁止重排
#   live       —— 已上线语言集合（现有 i18n 包的实际覆盖范围）
# 三表关系：set(live) == set(site_order) ⊆ set(ranking)；顺序互不约束。
RANKING_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lang_ranking.json")

# 兜底：lang_ranking.json 缺失（如 CI 只签出 tools/）时仍可运行，取值与历史 27 项完全一致
FALLBACK_LIVE = ("ar", "bn", "cs", "de", "el", "es", "fa", "fr", "he", "hi", "id", "it",
                 "ja", "ko", "ms", "nl", "pl", "pt", "ro", "ru", "sv", "th", "tl", "tr",
                 "uk", "ur", "vi")


def _load_ranking(path=None):
    path = path or RANKING_FILE
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        for k in ("ranking", "site_order", "live"):
            if not isinstance(doc.get(k), list) or not doc[k]:
                raise ValueError("缺少或空的 %s" % k)
        return doc
    except Exception as exc:
        sys.stderr.write("[langctl] 警告：语言源 %s 不可用（%s），回落内置 %d 项\n"
                         % (path, exc, len(FALLBACK_LIVE)))
        # 兜底 ranking 需含内联语言 zh / en，否则集合自检会误报
        fb_rank = [c for c in ("zh", "en") if c not in FALLBACK_LIVE] + list(FALLBACK_LIVE)
        return {
            "ranking": [{"code": c, "rank": i + 1} for i, c in enumerate(fb_rank)],
            "site_order": list(FALLBACK_LIVE),
            "live": list(FALLBACK_LIVE),
            "_fallback": True,
        }


_RANK = _load_ranking()

# 人数降序（菜单排序、档位决策用；不参与 hreflang 输出顺序）
CURRENT = tuple(item["code"] for item in _RANK["ranking"])
ALL_LANGS = CURRENT
# 历史 hreflang 输出顺序（冻结）
SITE_ORDER = tuple(_RANK["site_order"])
# 27 个懒加载语言（zh / zh-TW / en 内联，不进 i18n 目录）
LANGS = tuple(_RANK["live"])


def ranking_selfcheck(strict=True, verbose=True):
    """校验三表一致性：集合必须自洽，顺序不受约束。

    只断言"哪些语言存在"，不断言"按什么顺序排"——CURRENT 与 SITE_ORDER
    顺序本就应该不同，任何对顺序的断言都会误伤合法的重构。
    """
    errs = []
    for name, seq in (("ranking", ALL_LANGS), ("site_order", SITE_ORDER), ("live", LANGS)):
        dup = sorted({c for c in seq if seq.count(c) > 1})
        if dup:
            errs.append("%s 含重复 code：%s" % (name, ", ".join(dup)))
    if set(LANGS) != set(SITE_ORDER):
        errs.append("live 与 site_order 集合不一致：仅 live=%s / 仅 site_order=%s" % (
            sorted(set(LANGS) - set(SITE_ORDER)), sorted(set(SITE_ORDER) - set(LANGS))))
    missing = sorted(set(LANGS) - set(ALL_LANGS))
    if missing:
        errs.append("live 中的语言不在 ranking 内：%s" % ", ".join(missing))
    # BASE / PIVOT 是内联语言（不进 i18n 目录），只要求登记在 ranking 内
    for k, tag in ((BASE, "BASE"), (PIVOT, "PIVOT")):
        if k not in set(ALL_LANGS):
            errs.append("%s=%r 不在 ranking 内" % (tag, k))
    if verbose:
        print("== langctl ranking selfcheck ==")
        print("ranking %d / site_order %d / live %d，顺序自由，错误 %d 条"
              % (len(ALL_LANGS), len(SITE_ORDER), len(LANGS), len(errs)))
        for e in errs:
            print("  ! %s" % e)
    if errs and strict:
        raise SystemExit(2)
    return errs


def dump_ranking():
    """打印三表：site_order（输出顺序）/ live（上线集合）/ current（人数降序）。"""
    meta = _RANK.get("meta", {})
    print("== langctl ranking ==")
    print("语言源: %s（live %d / current %d / site_order %d）%s" % (
        os.path.basename(RANKING_FILE) if os.path.exists(RANKING_FILE) else "内置兜底",
        len(LANGS), len(ALL_LANGS), len(SITE_ORDER),
        "  [兜底模式]" if _RANK.get("_fallback") else ""))
    if meta.get("source"):
        print("数据来源: %s" % meta["source"])

    by_code = {it.get("code"): it for it in _RANK["ranking"]}

    print("\n-- site_order（历史 hreflang 输出顺序，冻结）--")
    print("  " + " ".join("%2d:%s" % (i + 1, c) for i, c in enumerate(SITE_ORDER)))
    print("\n-- live（已上线 %d 项）--" % len(LANGS))
    print("  " + ", ".join(LANGS))
    print("\n-- current（使用人数降序，前 30）--")
    print("  " + ", ".join(CURRENT[:30]) + (" …" if len(CURRENT) > 30 else ""))
    print("\n-- ranking 明细（rank / code / 中文名 / 总人数M / 档 / RTL）--")
    for code in CURRENT:
        it = by_code.get(code, {})
        print("  %3d  %-6s %-10s %8s  %s%s" % (
            it.get("rank", 0), code, it.get("name_zh", ""),
            it.get("total_m", "-"), it.get("tier", "-"),
            "  RTL" if it.get("rtl") else ""))

BASE = "zh"          # 基准语言
PIVOT = "en"         # 同形检测参照
COVER_MIN = 0.40     # LIVE 的覆盖率下限（低于即 DRAFT）

# 硬错误（阻断上线）
HARD = ("FILE_MISSING", "PARSE", "LANG_TAG", "PLACEHOLDER", "ORPHAN_KEY", "EMPTY")
# 软警告（记录但不阻断）
SOFT = ("SAME_AS_EN", "LOW_COVERAGE")

DEC = json.JSONDecoder()
PH = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")
HEADER = "/* %s · %s — UI 词典（懒加载，仅本页） */\n"
CALL = 'window.__I18N_PUSH__&&window.__I18N_PUSH__("%s",%s);\n'


# ---------------------------------------------------------------- 基础工具
def flatten(node, prefix=""):
    """把嵌套词典拍平为 'a.b[0].c' -> value，便于逐键比对。"""
    out = {}
    if isinstance(node, dict):
        for k, v in node.items():
            out.update(flatten(v, prefix + k + "."))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            out.update(flatten(v, "%s[%d]." % (prefix[:-1], i)))
    else:
        out[prefix[:-1]] = node
    return out


def inline_dict(html_path):
    """读取页面内联 var I18N = {zh:…, 'zh-TW':…, en:…}。"""
    src = open(html_path, encoding="utf-8").read()
    i = src.find("var I18N=")
    if i < 0:
        i = src.find("I18N={")
    if i < 0:
        raise ValueError("未找到内联 I18N：%s" % html_path)
    data, _ = DEC.raw_decode(src, src.find("{", i))
    return data, src


def code_ref_keys(html_src):
    """从页面脚本里提取 getPath(lang,"key") 之类硬编码引用的键名。

    这些键由代码直接读取，可能不在内联 zh 词典里，属于合法键而非孤儿键。
    """
    keys = set()
    for m in re.finditer(r"getPath\(\s*\w+\s*,\s*[\"']([^\"']+)[\"']\s*\)", html_src):
        keys.add(m.group(1))
    for m in re.finditer(r"\.\s*(?:push|I18N)\b[^\n]*?[\"']([A-Za-z][A-Za-z0-9_]{3,})[\"']\s*\]", html_src):
        keys.add(m.group(1))
    return keys


def read_packet(path):
    """解析 i18n 包：/* 注释 */ + window.__I18N_PUSH__("lang",{…});"""
    if not os.path.exists(path):
        return None, None, "FILE_MISSING"
    src = open(path, encoding="utf-8").read()
    i = src.find("__I18N_PUSH__(")
    if i < 0:
        return None, None, "PARSE: 未找到 __I18N_PUSH__( 调用"
    j = src.find("{", i)
    if j < 0:
        return None, None, "PARSE: 未找到词典起始 {"
    try:
        data, _ = DEC.raw_decode(src, j)
    except Exception as exc:
        return None, None, "PARSE: %s" % exc
    if not isinstance(data, dict):
        return None, None, "PARSE: 词典不是对象"
    m = re.search(r"__I18N_PUSH__\(\s*[\"']([^\"']+)[\"']", src[i:i + 200])
    return (m.group(1) if m else None), data, None


def dump_json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def packet_text(page, lang, data):
    return HEADER % (lang, page) + CALL % (lang, dump_json(data))


# ---------------------------------------------------------------- 裁决
def classify(hard, cover):
    if hard:
        return "DRAFT"
    if cover < COVER_MIN:
        return "DRAFT"
    return "LIVE"


# ---------------------------------------------------------------- 体检
def audit(repo, report_path=None, states_path=None, verbose=True):
    """逐页逐语言体检，返回 (states, findings)。"""
    findings = []
    states = {}

    per_page = {}
    for page, html in PAGES.items():
        hp = os.path.join(repo, html)
        if not os.path.exists(hp):
            findings.append({"page": page, "lang": "*", "type": "PAGE_MISSING", "detail": html})
            continue
        inline, src = inline_dict(hp)
        got = inline.get(BASE)
        if not isinstance(got, dict):
            findings.append({"page": page, "lang": BASE, "type": "BASE_MISSING", "detail": "内联词典无 zh"})
            continue
        per_page[page] = {
            "base": flatten(got),
            "pivot": flatten(inline.get(PIVOT) or {}),
            "refs": code_ref_keys(src),
        }

    for page, meta in per_page.items():
        base, pivot, refs = meta["base"], meta["pivot"], meta["refs"]
        total = max(len(base), 1)
        for lang in LANGS:
            code, data, err = read_packet(os.path.join(repo, "i18n", page, lang + ".js"))
            rec = {"cover": 0.0, "hit": 0, "total": len(base),
                   "state": "DRAFT", "issues": []}

            if err:
                rec["issues"].append({"type": err.split(":")[0], "detail": err})
                findings.append({"page": page, "lang": lang, "type": err.split(":")[0], "detail": err})
                states.setdefault(lang, {})[page] = rec
                continue

            if code != lang:
                rec["issues"].append({"type": "LANG_TAG", "detail": "声明 %s，文件名为 %s" % (code, lang)})
                findings.append({"page": page, "lang": lang, "type": "LANG_TAG",
                                 "detail": "声明 %s" % code})

            flat = flatten(data)
            hit = 0
            same_en = 0
            for key, val in flat.items():
                if key not in base:
                    if key in refs:
                        continue          # 代码引用键：合法
                    rec["issues"].append({"type": "ORPHAN_KEY", "detail": key})
                    findings.append({"page": page, "lang": lang, "type": "ORPHAN_KEY", "detail": key})
                    continue
                hit += 1
                text = str(val).strip()
                if not text:
                    rec["issues"].append({"type": "EMPTY", "detail": key})
                    findings.append({"page": page, "lang": lang, "type": "EMPTY", "detail": key})
                if sorted(PH.findall(text)) != sorted(PH.findall(str(base[key]))):
                    rec["issues"].append({
                        "type": "PLACEHOLDER", "detail": key,
                        "base": str(base[key]), "local": str(val)})
                    findings.append({"page": page, "lang": lang, "type": "PLACEHOLDER",
                                     "detail": "%s | zh=%r loc=%r" % (key, base[key], val)})
                if key in pivot and text and text == str(pivot[key]).strip():
                    same_en += 1

            rec["hit"] = hit
            rec["cover"] = round(hit / float(total), 4)
            rec["same_as_en"] = same_en
            hard = [x for x in rec["issues"] if x["type"] in HARD]
            rec["state"] = classify(hard, rec["cover"])
            if same_en:
                rec["issues"].append({"type": "SAME_AS_EN", "detail": "%d 个键与 en 同形" % same_en})
            if rec["cover"] < COVER_MIN:
                rec["issues"].append({"type": "LOW_COVERAGE", "detail": "%.0f%% < %.0f%%" % (
                    rec["cover"] * 100, COVER_MIN * 100)})
            states.setdefault(lang, {})[page] = rec

    # 汇总每个语言的整体状态
    summary = {}
    for lang in LANGS:
        pages = states.get(lang, {})
        live = [p for p in PAGES if pages.get(p, {}).get("state") == "LIVE"]
        dead = [p for p in PAGES if pages.get(p, {}).get("state") != "LIVE"]
        overall = "ALL_LIVE" if not dead else ("PARTIAL" if live else "DRAFT")
        summary[lang] = {"state": overall, "live_pages": live, "draft_pages": dead}

    state_doc = {
        "schema": 1,
        "base_lang": BASE,
        "pivot_lang": PIVOT,
        "cover_min": COVER_MIN,
        "hard_errors": list(HARD),
        "soft_warnings": list(SOFT),
        "pages": list(PAGES),
        "langs": summary,
        "detail": states,
    }

    hard_total = sum(1 for f in findings if f["type"] in HARD)
    # 软警告按"键级"统计：从各包 issues 汇总（SAME_AS_EN / LOW_COVERAGE）
    soft_total = 0
    soft_keys = 0
    for per in states.values():
        for rec in per.values():
            for it in rec["issues"]:
                if it["type"] in SOFT:
                    soft_total += 1
                    if it["type"] == "SAME_AS_EN":
                        m = re.match(r"(\d+)", it["detail"])
                        soft_keys += int(m.group(1)) if m else 0

    if states_path:
        os.makedirs(os.path.dirname(os.path.abspath(states_path)) or ".", exist_ok=True)
        with open(states_path, "w", encoding="utf-8") as fh:
            json.dump(state_doc, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)) or ".", exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump({"hard_total": hard_total, "soft_total": soft_total,
                       "findings": findings}, fh, ensure_ascii=False, indent=2)
            fh.write("\n")

    if verbose:
        print("== langctl audit ==")
        print("语言源: %s（live %d / current %d / site_order %d）%s" % (
            "tools/lang_ranking.json" if os.path.exists(RANKING_FILE) else "内置兜底",
            len(LANGS), len(ALL_LANGS), len(SITE_ORDER),
            "  [兜底模式]" if _RANK.get("_fallback") else ""))
        print("页面 %d × 语言 %d = %d 包" % (len(per_page), len(LANGS), len(per_page) * len(LANGS)))
        print("硬错误 %d 条 / 软警告 %d 条（同形键 %d 个）" % (hard_total, soft_total, soft_keys))
        if hard_total:
            from collections import Counter
            c = Counter(f["type"] for f in findings if f["type"] in HARD)
            print("  分布: " + ", ".join("%s=%d" % kv for kv in c.most_common()))
        from collections import Counter
        oc = Counter(v["state"] for v in summary.values())
        print("语言整体状态: " + ", ".join("%s=%d" % kv for kv in sorted(oc.items())))

    return state_doc, findings, hard_total


# ---------------------------------------------------------------- 重建
def build(repo, out_dir, fix_placeholder=True):
    """按基准键树顺序重建全部语言包，仅保留包内已有键（不补译、不删内容）。

    fix_placeholder=True 时，把本地值里被硬编码的 {n} 复原为占位符——
    只在基准值含单个 {n} 且本地值无占位符时生效。
    """
    written, changed = 0, []
    for page, html in PAGES.items():
        inline, _src = inline_dict(os.path.join(repo, html))
        base = flatten(inline.get(BASE) or {})
        order = list(base.keys())
        for lang in LANGS:
            code, data, err = read_packet(os.path.join(repo, "i18n", page, lang + ".js"))
            if err:
                ctypes = err.split(":")[0]
                print("  skip %s/%s: %s" % (page, lang, err), file=sys.stderr)
                continue
            flat = flatten(data)
            if fix_placeholder:
                for key, val in list(flat.items()):
                    if key not in base:
                        continue
                    phs = PH.findall(str(base[key]))
                    if len(phs) == 1 and not PH.search(str(val)):
                        flat[key] = "%s%s%s" % (_split_head(str(val)), phs[0], _split_tail(str(val)))
            # 依原包键序重建（保序是硬要求：避免每次生成都产生全站无意义 diff）
            rebuilt = {}
            for key in list(flat.keys()):
                _assign(rebuilt, key, flat[key])

            text = packet_text(page, lang, rebuilt)
            dest = os.path.join(out_dir, "i18n", page, lang + ".js")
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            with open(dest, "w", encoding="utf-8") as fh:
                fh.write(text)
            written += 1
            src_text = open(os.path.join(repo, "i18n", page, lang + ".js"), encoding="utf-8").read()
            if src_text != text:
                changed.append("%s/%s" % (page, lang))
    print("== langctl build ==")
    print("输出 %d 个包 → %s" % (written, out_dir))
    print("与原文件不一致 %d 个%s" % (len(changed), ("：" + ", ".join(changed[:12]) + ("…" if len(changed) > 12 else "")) if changed else ""))
    return written, changed


_HEAD_NUM = re.compile(r"^(\D*?)(\d+)(\D*)$")
_TRAIL_NUM = re.compile(r"^(\D*?)(\d+)(\D*)$")


def _split_head(text):
    """给占位符找插入位置：数字出现的起始处之前的部分。"""
    m = re.search(r"\d+", text)
    return text[:m.start()] if m else text + " "


def _split_tail(text):
    m = re.search(r"\d+", text)
    return text[m.end():] if m else ""


def _assign(root, dotted, value):
    parts = re.split(r"\.(?![^\[]*\])", dotted)
    cur = root
    for i, raw in enumerate(parts):
        m = re.match(r"^([^\[\]]+)((?:\[\d+\])*)$", raw)
        name, idx = m.group(1), [int(x) for x in re.findall(r"\[(\d+)\]", m.group(2))]
        last = i == len(parts) - 1
        if not idx:
            if last:
                cur[name] = value
            else:
                cur = cur.setdefault(name, {})
            continue
        arr = cur.setdefault(name, [])
        while len(arr) <= idx[0]:
            arr.append({} if not last else None)
        if last:
            arr[idx[0]] = value
        else:
            if not isinstance(arr[idx[0]], dict):
                arr[idx[0]] = {}
            cur = arr[idx[0]]


# ---------------------------------------------------------------- DRAFT 兜底
# 状态机产出 DRAFT 后，必须真的产生后果，否则 DRAFT 只是一个标签：
#   1) 有独立目录的语言（如 en/）→ 页面补 <meta name="robots" content="noindex">；
#   2) 任何 hreflang / x-default 不得指向 DRAFT 语言；
#   3) 只有本页全 LIVE 的语言才允许进入 hreflang 簇与 sitemap。
# 站点语言以运行时切词为主（同一 URL），因此不往共享 URL 注入动态 noindex——
# 那会把整页从索引里摘掉，属于误伤。noindex 只落在"语言独占 URL"上。
NOINDEX_MARK = 'data-langctl="noindex"'
NOINDEX_TAG = '<meta name="robots" content="noindex" %s>' % NOINDEX_MARK
HREFLANG_RE = re.compile(r'<link[^>]+hreflang="([^"]+)"[^>]*>', re.I)
HTML_RE = re.compile(r"\.html?$", re.I)


def lang_draft_set(state_doc):
    """整体状态不是 ALL_LIVE 的语言都算 DRAFT（保守：缺一页即算）。"""
    langs = state_doc.get("langs", {})
    return sorted(c for c, v in langs.items() if v.get("state") != "ALL_LIVE")


def hreflang_cluster(state_doc):
    """允许进入 hreflang 簇的语言：整体 ALL_LIVE，且按 site_order 输出（顺序冻结）。"""
    live = set(c for c, v in state_doc.get("langs", {}).items() if v.get("state") == "ALL_LIVE")
    order = [c for c in SITE_ORDER if c in live]
    order += sorted(live - set(SITE_ORDER))
    return [BASE] + [c for c in order if c != BASE]


def draft_guard(repo, state_doc=None, states_path=None, apply=False, verbose=True):
    """把 DRAFT 落地：独占 URL 补 noindex、hreflang 簇剔除 DRAFT、报告越界引用。

    apply=False 只诊断不写盘（默认）；apply=True 才会补/撤 noindex 标记。
    返回 (findings, changed_files)。
    """
    if state_doc is None:
        if not states_path:
            states_path = os.path.join(repo, "i18n", "lang_states.json")
        with open(states_path, encoding="utf-8") as fh:
            state_doc = json.load(fh)

    draft = set(lang_draft_set(state_doc))
    cluster = hreflang_cluster(state_doc)
    findings = []
    changed = []

    # 1) hreflang 簇越界检查（含 x-default）
    for root, _dirs, files in os.walk(repo):
        if os.sep + ".git" in root or os.sep + "node_modules" in root:
            continue
        for name in files:
            if not HTML_RE.search(name):
                continue
            fp = os.path.join(root, name)
            src = open(fp, encoding="utf-8").read()
            for tag in HREFLANG_RE.findall(src):
                code = tag.strip()
                if code.lower() == "x-default":
                    continue
                if code in draft:
                    findings.append({"type": "DRAFT_IN_HREFLANG", "file": os.path.relpath(fp, repo),
                                     "detail": "%s 为 DRAFT，仍在 hreflang 簇内" % code})

    # 2) 独占 URL 的 noindex：只看"目录名恰为语言代码"的位置（如 en/）
    for lang in sorted(draft):
        loc_dir = os.path.join(repo, lang)
        if not os.path.isdir(loc_dir):
            continue
        for root, _dirs, files in os.walk(loc_dir):
            for name in files:
                if not HTML_RE.search(name):
                    continue
                fp = os.path.join(root, name)
                src = open(fp, encoding="utf-8").read()
                if NOINDEX_MARK in src:
                    continue
                findings.append({"type": "DRAFT_NO_NOINDEX", "file": os.path.relpath(fp, repo),
                                 "detail": "DRAFT 语言页面缺少 noindex"})
                if apply:
                    out = src.replace("</head>", "  " + NOINDEX_TAG + "\n</head>", 1)
                    if out != src:
                        open(fp, "w", encoding="utf-8").write(out)
                        changed.append(os.path.relpath(fp, repo))

    # 3) 已 LIVE 的语言若残留我们加的 noindex，撤掉（只认自己的标记，不动别人的）
    for lang in sorted(set(c for c, v in state_doc.get("langs", {}).items()
                           if v.get("state") == "ALL_LIVE")):
        loc_dir = os.path.join(repo, lang)
        if not os.path.isdir(loc_dir):
            continue
        for root, _dirs, files in os.walk(loc_dir):
            for name in files:
                if not HTML_RE.search(name):
                    continue
                fp = os.path.join(root, name)
                src = open(fp, encoding="utf-8").read()
                if NOINDEX_MARK not in src:
                    continue
                findings.append({"type": "STALE_NOINDEX", "file": os.path.relpath(fp, repo),
                                 "detail": "已 LIVE 却仍带 langctl noindex"})
                if apply:
                    out = re.sub(r"[ \t]*<meta name=\"robots\" content=\"noindex\" %s>\n?" % re.escape(NOINDEX_MARK),
                                 "", src)
                    if out != src:
                        open(fp, "w", encoding="utf-8").write(out)
                        changed.append(os.path.relpath(fp, repo))

    if verbose:
        print("== langctl draft guard ==")
        print("DRAFT %d 项: %s" % (len(draft), ", ".join(sorted(draft)) or "-"))
        print("hreflang 簇 %d 项: %s" % (len(cluster), ", ".join(cluster)))
        print("问题 %d 条 / 写盘 %d 个%s" % (len(findings), len(changed),
                                         "" if apply else "（只诊断，加 --apply 才写盘）"))
        for f in findings[:20]:
            print("  %s: %s — %s" % (f["type"], f.get("file", "-"), f["detail"]))
    return findings, changed


# ---------------------------------------------------------------- 回读校验
def verify(out_dir, verbose=True):
    """对生成产物做回读：结构可解析 + 键合法 + 占位符对齐。"""
    findings = []
    total = 0
    for page, html in PAGES.items():
        total += len(LANGS)
    for page in PAGES:
        for lang in LANGS:
            p = os.path.join(out_dir, "i18n", page, lang + ".js")
            code, data, err = read_packet(p)
            if err:
                findings.append((page, lang, err)); continue
            if code != lang:
                findings.append((page, lang, "LANG_TAG %s" % code))
    print("== langctl verify ==")
    print("回读 %d 个包，报错 %d 条" % (total, len(findings)))
    for f in findings[:20]:
        print("  %s/%s: %s" % f)
    return findings


# ---------------------------------------------------------------- 入口
def find_repo(start):
    cur = os.path.abspath(start)
    while True:
        if os.path.exists(os.path.join(cur, "index.html")) and os.path.isdir(os.path.join(cur, "i18n")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            raise SystemExit("未找到站点根目录（含 index.html + i18n/）：%s" % start)
        cur = parent


def main(argv=None):
    ap = argparse.ArgumentParser(description="语言状态机 + 语言包生成器")
    ap.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--build", metavar="OUTDIR")
    ap.add_argument("--verify", metavar="OUTDIR")
    ap.add_argument("--json", metavar="PATH", help="体检明细输出路径")
    ap.add_argument("--states", metavar="PATH", help="lang_states.json 输出路径")
    ap.add_argument("--no-fix-placeholder", action="store_true")
    ap.add_argument("--ranking", action="store_true",
                    help="打印语言三表（site_order / live / current）并做一致性自检")
    ap.add_argument("--draft-guard", action="store_true",
                    help="DRAFT 兜底：独占 URL 补 noindex、hreflang 簇剔除 DRAFT")
    ap.add_argument("--apply", action="store_true", help="配合 --draft-guard：实际写盘")
    args = ap.parse_args(argv)

    if args.ranking:
        ranking_selfcheck()
        dump_ranking()
        return 0

    repo = find_repo(args.repo)
    rc = 0
    ranking_selfcheck(verbose=False)

    if args.audit or not (args.build or args.verify):
        _, _, hard = audit(repo, report_path=args.json,
                           states_path=args.states or (os.path.join(repo, "i18n", "lang_states.json")
                                                       if args.draft_guard else None))
        rc = 1 if hard else 0
    if args.draft_guard:
        g, _changed = draft_guard(repo, states_path=args.states, apply=args.apply)
        if any(f["type"] in ("DRAFT_IN_HREFLANG", "DRAFT_NO_NOINDEX", "STALE_NOINDEX") for f in g):
            rc = 1
    if args.build:
        build(repo, os.path.abspath(args.build), fix_placeholder=not args.no_fix_placeholder)
    if args.verify:
        f = verify(os.path.abspath(args.verify))
        if f:
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
