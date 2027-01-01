"""高精度网页关键词扫描引擎 —— 归一化 + URL 噪参过滤 + HTML 语义分区 + 加权评分。

设计目标（与 C++ native/netguard_engine 保持 100% 语义一致）
-----------------------------------------------------------------
1. 解决误判：
   - 剥离 <script> / <style> / <noscript> / <template> / <svg> / 注释 / hidden 元素
   - 忽略噪音容器（<nav>/<aside>/<footer> 与 sidebar/hotsearch/recommend/advert 等 class/id）
   - ASCII 字母数字词默认启用词边界（av 不误伤 java/save，cs 不误伤 css/docs）
   - 搜索 URL 过滤历史残留/追踪参数（oq=/bs=/rsv_*/token=/utm_* 等）
   - 正文（body）默认走多信号加权评分（title/h1/meta/main 递减累加 >= threshold 才拦），
     支持 '+' 组合词 AND 与上下文排除短语（±20 字符窗口）
2. 解决漏扫：
   - 全角转半角 + 剥离零宽字符 + 空白归一化，防字符混淆绕过
   - HTML5 标签内文本自动解码实体（&amp; / &#x...;）
   - 搜索引擎结果页（SERP）与普通落地页分治降噪
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Iterable, Optional
from urllib.parse import parse_qsl, unquote, unquote_plus, urlsplit

from .matcher import KeywordRule, ascii_word_boundary_match, split_combo_terms

# 零宽 / 软连字符 / 方向控制符
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]+")
_WHITESPACE_RE = re.compile(r"\s+")

# URL 中不代表当前搜索意图的追踪、随机 token 与历史搜索残留参数
_NOISE_QUERY_KEYS = frozenset({
    "oq", "bs", "rsv_pq", "rsv_t", "rsv_bp", "rsv_idx", "rsv_enter",
    "rsv_sug", "rsv_sug1", "rsv_sug2", "rsv_sug3", "rsv_sug4", "rsv_sug5",
    "rsv_sug6", "rsv_sug7", "rsv_sug8", "rsv_sug9", "rsv_n", "rqlang",
    "inputt", "ei", "ved", "gs_lcrp", "sxsrf", "sca_esv", "uact",
    "biw", "bih", "dpr", "token", "sig", "signature", "nonce",
    "fbclid", "gclid", "msclkid", "spm", "scm", "ts", "timestamp", "_t",
    "ie", "oe", "tn", "fenlei", "usm", "sa", "sourceid", "client",
    "cvid", "pq", "qs", "sc", "sk", "sp", "ghc", "lq", "form",
})

_NOISE_CONTAINER_RE = re.compile(
    r"(?:^|[-_\s])("
    r"sidebar|side-bar|hotsearch|hot-search|hot_search|s-hotsearch|"
    r"recommend|related|trending|advert|advertisement|ad-slot|ad_box|adbox|"
    r"banner|footer|comment|comments|content_right|b_context|cr-offset|"
    r"right-rail|right_rail|navbar|nav-bar|topbar|menu|breadcrumb|copyright"
    r")(?:$|[-_\s])",
    re.IGNORECASE,
)

_SERP_HOSTS = (
    "baidu.com", "bing.com", "google.com", "sogou.com", "so.com",
    "sm.cn", "duckduckgo.com", "yandex.com", "yandex.ru", "quark.cn",
)
_SERP_PATHS = ("/s", "/search", "/web", "/sogou", "/cse")

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg", "textarea", "canvas"})
_NOISE_TAGS = frozenset({"nav", "aside", "footer"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3"})


def normalize_text(text: str) -> str:
    """文本归一化：剥离零宽字符、全角转半角、小写折叠、空白归一。"""
    if not text:
        return ""
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    out_chars: list[str] = []
    for ch in cleaned:
        code = ord(ch)
        if code == 0x3000:
            out_chars.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            out_chars.append(chr(code - 0xFEE0))
        else:
            out_chars.append(ch)
    norm = "".join(out_chars).lower()
    return _WHITESPACE_RE.sub(" ", norm).strip()


def filter_url_for_keyword_scan(url: str) -> str:
    """解码 URL（最多两轮）并剥离高熵追踪/历史残留 query 参数（如百度 oq=/rsv_t=）。"""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except Exception:
        return normalize_text(unquote_plus(raw, errors="replace"))

    def _decode2(s: str, *, plus_first: bool = False) -> str:
        d1 = unquote_plus(s, encoding="utf-8", errors="replace") if plus_first else unquote(s, encoding="utf-8", errors="replace")
        if "%" in d1:
            return unquote(d1, encoding="utf-8", errors="replace")
        return d1

    host = (parts.hostname or "").lower()
    path = _decode2(parts.path or "")
    kept_params: list[str] = []
    if parts.query:
        for k, v in parse_qsl(parts.query, keep_blank_values=True):
            kl = k.lower()
            if kl in _NOISE_QUERY_KEYS or kl.startswith("utm_"):
                continue
            # parse_qsl already ran 1 unquote_plus pass; preserve decoded '+' (e.g. %2B -> '+')
            dv = unquote(v, encoding="utf-8", errors="replace") if "%" in v else v
            if dv:
                kept_params.append(f"{k}={dv}")
    frag = _decode2(parts.fragment or "", plus_first=True)
    pieces = [host, path]
    if kept_params:
        pieces.append("&".join(kept_params))
    if frag:
        pieces.append(frag)
    return normalize_text(" ".join(p for p in pieces if p))


@dataclass
class HtmlZones:
    title: str = ""
    heading: str = ""
    meta: str = ""
    main: str = ""


class _ZoneHtmlParser(HTMLParser):
    """单趟轻量 HTML 语义分区抽取器。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, int]] = []  # (tag, flags_bitmask)
        # flags: 1=skip, 2=hidden, 4=noise, 8=title, 16=heading
        self._skip_depth = 0
        self._hidden_depth = 0
        self._noise_depth = 0
        self._title_depth = 0
        self._heading_depth = 0

        self.title_parts: list[str] = []
        self.og_title_parts: list[str] = []
        self.heading_parts: list[str] = []
        self.meta_parts: list[str] = []
        self.main_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        attr_map: dict[str, str] = {}
        for k, v in attrs:
            if k:
                attr_map[k.lower()] = (v or "")

        # <meta> 自闭合语义提取
        if t == "meta":
            name = (attr_map.get("name") or "").strip().lower()
            prop = (attr_map.get("property") or "").strip().lower()
            content = (attr_map.get("content") or "").strip()
            if content:
                if prop in ("og:title", "twitter:title"):
                    self.og_title_parts.append(content)
                elif name in ("description", "keywords"):
                    self.meta_parts.append(content)
            return

        if t in ("br", "hr", "img", "input", "link", "base"):
            # 空标签不入栈，防止压坏深度栈
            if t == "img" and self._skip_depth == 0 and self._hidden_depth == 0 and self._noise_depth == 0:
                alt = (attr_map.get("alt") or "").strip()
                if alt:
                    self.main_parts.append(alt)
            return

        flags = 0
        if t in _SKIP_TAGS:
            flags |= 1
            self._skip_depth += 1

        is_hidden = "hidden" in attr_map or attr_map.get("aria-hidden", "").strip().lower() == "true"
        if not is_hidden:
            style = attr_map.get("style", "").lower().replace(" ", "")
            if "display:none" in style or "visibility:hidden" in style:
                is_hidden = True
        if is_hidden:
            flags |= 2
            self._hidden_depth += 1

        is_noise = t in _NOISE_TAGS
        if not is_noise:
            role = attr_map.get("role", "").lower()
            if role in ("navigation", "banner", "contentinfo", "complementary"):
                is_noise = True
        if not is_noise:
            ident = f"{attr_map.get('id', '')} {attr_map.get('class', '')}"
            if ident.strip() and _NOISE_CONTAINER_RE.search(ident):
                is_noise = True
        if is_noise:
            flags |= 4
            self._noise_depth += 1

        if t == "title":
            flags |= 8
            self._title_depth += 1
        elif t in _HEADING_TAGS:
            flags |= 16
            self._heading_depth += 1

        self._stack.append((t, flags))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        # 容错匹配：向上找到同名标签并弹栈
        idx = -1
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == t:
                idx = i
                break
        if idx < 0:
            return
        while len(self._stack) > idx:
            _, flags = self._stack.pop()
            if flags & 1:
                self._skip_depth = max(0, self._skip_depth - 1)
            if flags & 2:
                self._hidden_depth = max(0, self._hidden_depth - 1)
            if flags & 4:
                self._noise_depth = max(0, self._noise_depth - 1)
            if flags & 8:
                self._title_depth = max(0, self._title_depth - 1)
            if flags & 16:
                self._heading_depth = max(0, self._heading_depth - 1)

    def handle_data(self, data: str) -> None:
        if not data or not data.strip():
            return
        if self._title_depth > 0:
            self.title_parts.append(data)
            return
        if self._skip_depth > 0 or self._hidden_depth > 0 or self._noise_depth > 0:
            return
        if self._heading_depth > 0:
            self.heading_parts.append(data)
        else:
            self.main_parts.append(data)


def extract_html_zones(html_text: str, title_override: str = "") -> HtmlZones:
    """将原始 HTML 抽取为 4 个干净、归一化后的语义区。"""
    parser = _ZoneHtmlParser()
    try:
        parser.feed(html_text or "")
        parser.close()
    except Exception:
        pass
    title_raw = " ".join(parser.title_parts).strip() or title_override.strip()
    if parser.og_title_parts:
        og = " ".join(parser.og_title_parts).strip()
        if og and og.lower() not in title_raw.lower():
            title_raw = f"{title_raw} {og}".strip()
    return HtmlZones(
        title=normalize_text(title_raw),
        heading=normalize_text(" ".join(parser.heading_parts)),
        meta=normalize_text(" ".join(parser.meta_parts)),
        main=normalize_text(" ".join(parser.main_parts)),
    )


def _is_serp_page(host: str, path: str) -> bool:
    h = (host or "").lower().strip(".")
    p = (path or "/").split("?", 1)[0].lower()
    if not any(h == sh or h.endswith("." + sh) for sh in _SERP_HOSTS):
        return False
    if h.startswith("duckduckgo."):
        return True
    return any(p == sp or p.startswith(sp + "/") for sp in _SERP_PATHS)


def _find_non_excluded_hits(
    text: str,
    term: str,
    word_boundary: bool,
    excludes: tuple[str, ...],
    max_hits: int = 16,
) -> list[tuple[int, int]]:
    """在已归一化文本中找所有非排除命中区间 [(start, end), ...]。"""
    if not text or not term:
        return []
    hits: list[tuple[int, int]] = []
    pos = 0
    tlen = len(term)
    nlen = len(text)
    while pos <= nlen - tlen and len(hits) < max_hits:
        idx = text.find(term, pos)
        if idx < 0:
            break
        pos = idx + tlen
        if word_boundary and not ascii_word_boundary_match(text, idx, idx + tlen):
            continue
        if excludes:
            w_start = max(0, idx - 20)
            w_end = min(nlen, idx + tlen + 20)
            window = text[w_start:w_end]
            if any(ex in window for ex in excludes):
                continue
        hits.append((idx, idx + tlen))
    return hits


def _rule_hits_in_text(
    rule: KeywordRule,
    norm_text: str,
    *,
    max_hits: int = 16,
) -> tuple[int, str]:
    """返回 (非排除有效命中次数, 首个命中上下文片段)。
    对 '+' 组合词（terms >= 2）要求所有词均在文本中有非排除命中，取最小次数。
    """
    if not norm_text:
        return 0, ""
    terms = rule.terms or split_combo_terms(rule.keyword)
    if not terms:
        return 0, ""
    # 检查整段文本短标题级的排除词？已在窗口里逐个查，此外对 title/heading 可整区排除
    counts: list[int] = []
    first_span: tuple[int, int] | None = None
    for term in terms:
        wb = bool(re.fullmatch(r"[a-z0-9_.\-]+", term))
        hits = _find_non_excluded_hits(norm_text, term, wb, rule.exclude_words, max_hits=max_hits)
        if not hits:
            return 0, ""
        counts.append(len(hits))
        if first_span is None:
            first_span = hits[0]
    snippet = ""
    if first_span is not None:
        s = max(0, first_span[0] - 20)
        e = min(len(norm_text), first_span[1] + 20)
        snippet = norm_text[s:e]
    return min(counts), snippet


@dataclass
class ScanDecision:
    blocked: bool = False
    audit_only: bool = False
    matched_keyword: str = ""
    hit_scope: str = ""      # url / title / heading / meta / main
    score: int = 0
    hit_count: int = 0
    snippet: str = ""


def evaluate_url_rules(rules: Iterable[KeywordRule], url: str) -> ScanDecision:
    """对 URL 执行高精度关键词检查（支持噪参过滤、组合词、词边界、排除短语与 audit 模式）。"""
    norm_url = filter_url_for_keyword_scan(url)
    if not norm_url:
        return ScanDecision()
    audit_hit: ScanDecision | None = None
    for rule in rules:
        cnt, snip = _rule_hits_in_text(rule, norm_url, max_hits=4)
        if cnt <= 0:
            continue
        if rule.severity == "audit":
            if audit_hit is None:
                audit_hit = ScanDecision(
                    blocked=False, audit_only=True, matched_keyword=rule.keyword,
                    hit_scope="url", score=100, hit_count=cnt, snippet=snip,
                )
            continue
        return ScanDecision(
            blocked=True, audit_only=False, matched_keyword=rule.keyword,
            hit_scope="url", score=100, hit_count=cnt, snippet=snip,
        )
    return audit_hit or ScanDecision()


def evaluate_html_zones(
    title_rules: Iterable[KeywordRule],
    body_rules: Iterable[KeywordRule],
    host: str,
    path: str,
    html_text: str,
    title_override: str = "",
) -> ScanDecision:
    """对 HTML 文档执行语义分区抽样 + 多信号加权评分决策。"""
    t_rules = list(title_rules)
    b_rules = list(body_rules)
    if not t_rules and not b_rules:
        return ScanDecision()

    zones = extract_html_zones(html_text, title_override=title_override)
    serp = _is_serp_page(host, path)

    audit_hit: ScanDecision | None = None

    # 1. 标题规则（kw_title）：auto/strict 命中即 100 分直拦；scored 计 85 分并可与 body 累加
    rule_scores: dict[int, int] = {}
    rule_meta: dict[int, tuple[KeywordRule, str, int, str]] = {}

    for rule in t_rules:
        if not zones.title:
            continue
        cnt, snip = _rule_hits_in_text(rule, zones.title, max_hits=4)
        if cnt <= 0:
            continue
        if rule.severity == "audit":
            if audit_hit is None:
                audit_hit = ScanDecision(
                    blocked=False, audit_only=True, matched_keyword=rule.keyword,
                    hit_scope="title", score=85, hit_count=cnt, snippet=snip,
                )
            continue
        if rule.severity in ("auto", "strict"):
            return ScanDecision(
                blocked=True, audit_only=False, matched_keyword=rule.keyword,
                hit_scope="title", score=100, hit_count=cnt, snippet=snip,
            )
        # scored
        rid = id(rule)
        rule_scores[rid] = rule_scores.get(rid, 0) + 85
        rule_meta[rid] = (rule, "title", cnt, snip)

    # 2. 正文规则（kw_body）：多信号加权评分（strict 规则允许在 heading/main 直接 100 分拦截）
    if b_rules:
        total_scored = sum(rule_scores.values())
        best_rule: KeywordRule | None = None
        best_rule_score = 0
        best_scope = ""
        best_count = 0
        best_snip = ""

        for rule, sc_info in ((m[0], (m[1], m[2], m[3])) for m in rule_meta.values()):
            sc = rule_scores.get(id(rule), 0)
            if sc > best_rule_score:
                best_rule, best_rule_score = rule, sc
                best_scope, best_count, best_snip = sc_info

        for rule in b_rules:
            sev = rule.severity or "auto"
            # body 的 auto 策略就是 scored（防误杀），仅显式 strict 才单次即拦
            is_strict = (sev == "strict")
            is_audit = (sev == "audit")

            r_score = 0
            r_scope = ""
            r_count = 0
            r_snip = ""

            # 2a. title
            if zones.title:
                c, s = _rule_hits_in_text(rule, zones.title, max_hits=4)
                if c > 0:
                    if is_strict:
                        return ScanDecision(
                            blocked=True, matched_keyword=rule.keyword,
                            hit_scope="title", score=100, hit_count=c, snippet=s,
                        )
                    r_score += 85
                    r_scope, r_count, r_snip = "title", c, s

            # 2b. heading (h1-h3)
            if zones.heading:
                c, s = _rule_hits_in_text(rule, zones.heading, max_hits=4)
                if c > 0:
                    if is_strict:
                        return ScanDecision(
                            blocked=True, matched_keyword=rule.keyword,
                            hit_scope="heading", score=100, hit_count=c, snippet=s,
                        )
                    r_score += 70
                    if not r_scope:
                        r_scope, r_count, r_snip = "heading", c, s

            # 2c. meta (description / keywords)
            if zones.meta:
                c, s = _rule_hits_in_text(rule, zones.meta, max_hits=4)
                if c > 0:
                    r_score += 40
                    if not r_scope:
                        r_scope, r_count, r_snip = "meta", c, s

            # 2d. main body (收益递减 + SERP 降噪)
            if zones.main:
                c, s = _rule_hits_in_text(rule, zones.main, max_hits=16)
                if c > 0:
                    if is_strict and not serp:
                        return ScanDecision(
                            blocked=True, matched_keyword=rule.keyword,
                            hit_scope="main", score=100, hit_count=c, snippet=s,
                        )
                    if serp:
                        pts = min(45, 12 + int(8 * math.log2(c)))
                    else:
                        pts = min(105, 25 + int(22 * math.log2(c)))
                    r_score += pts
                    if not r_scope:
                        r_scope, r_count, r_snip = "main", c, s

            if r_score <= 0:
                continue

            if is_audit:
                if audit_hit is None or r_score > audit_hit.score:
                    audit_hit = ScanDecision(
                        blocked=False, audit_only=True, matched_keyword=rule.keyword,
                        hit_scope=r_scope, score=r_score, hit_count=r_count, snippet=r_snip,
                    )
                continue

            total_scored += r_score
            if r_score > best_rule_score:
                best_rule_score = r_score
                best_rule = rule
                best_scope, best_count, best_snip = r_scope, r_count, r_snip

            eff_th = max(20, int(rule.threshold or 100))
            if r_score >= eff_th or total_scored >= eff_th:
                return ScanDecision(
                    blocked=True, audit_only=False, matched_keyword=rule.keyword,
                    hit_scope=r_scope or best_scope, score=max(r_score, total_scored),
                    hit_count=r_count or best_count, snippet=r_snip or best_snip,
                )

        if best_rule is not None and total_scored >= max(20, int(best_rule.threshold or 100)):
            return ScanDecision(
                blocked=True, audit_only=False, matched_keyword=best_rule.keyword,
                hit_scope=best_scope, score=total_scored, hit_count=best_count, snippet=best_snip,
            )

    return audit_hit or ScanDecision()
