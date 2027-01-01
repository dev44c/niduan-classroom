"""单条规则的编译与匹配。

支持的 pattern 形式
-------------------
- 精确域名: ``example.com`` → 完全匹配, 区分子域
- 域名后缀: ``.example.com`` 或 ``*.example.com`` → 匹配 example.com 及其任意子域
- AdBlock 格式: ``||example.com^`` → 等价于 ``*.example.com``
- 正则: ``/.../`` 两侧带斜杠

关键词 match_type
-----------------
- url:   对完整 URL 匹配
- title: 对 HTML <title> 匹配
- body:  对 HTML 正文文本匹配
- any:   任意位置匹配(URL/title/body 均尝试)
"""
from __future__ import annotations

import re
from dataclasses import dataclass


# ---------------------------------------------------------------------------
# 域名规则
# ---------------------------------------------------------------------------
@dataclass
class DomainRule:
    pattern: str          # 原始写法, 用于日志
    kind: str             # 'exact' / 'suffix' / 'regex' / 'all'
    exact: str = ""       # kind=exact 时用
    suffix: str = ""      # kind=suffix 时用, 不带前导点
    regex: re.Pattern | None = None
    path_prefixes: tuple[str, ...] = ()   # scan 规则与路径黑名单用;含 "" 元素＝整域;allow 永不读


def _parse_adblock(pat: str) -> str | None:
    """将 ``||example.com^`` / ``||example.com`` 归一化为 ``.example.com`` 后缀写法。"""
    s = pat.strip()
    if s.startswith("||"):
        s = s[2:]
        s = s.rstrip("^").rstrip("/")
        return s
    return None


def compile_domain_rule(pattern: str) -> DomainRule | None:
    """把一条用户输入的规则编译为 DomainRule; 非法返回 None。"""
    p = (pattern or "").strip().lower()
    if not p or p.startswith("#") or p.startswith("!"):
        return None

    # 裸通配符 "*" —— 匹配所有非空域名(考试模式用;配合白名单实现纯白名单放行)
    if p == "*":
        return DomainRule(pattern=pattern, kind="all")

    # 正则
    if len(p) >= 2 and p.startswith("/") and p.endswith("/"):
        body = p[1:-1]
        try:
            return DomainRule(pattern=pattern, kind="regex", regex=re.compile(body))
        except re.error:
            return None

    # AdBlock 语法
    adblock = _parse_adblock(p)
    if adblock is not None:
        suf = adblock.strip(".")
        if not suf:
            return None
        return DomainRule(pattern=pattern, kind="suffix", suffix=suf)

    # *.example.com
    if p.startswith("*."):
        suf = p[2:].strip(".")
        if not suf:
            return None
        return DomainRule(pattern=pattern, kind="suffix", suffix=suf)

    # .example.com (AdGuard Home 风格)
    if p.startswith("."):
        suf = p[1:].strip(".")
        if not suf:
            return None
        return DomainRule(pattern=pattern, kind="suffix", suffix=suf)

    # 精确
    exact = p.strip(".")
    if not exact:
        return None
    return DomainRule(pattern=pattern, kind="exact", exact=exact)


def domain_matches(rule: DomainRule, qname: str) -> bool:
    q = (qname or "").lower().strip(".")
    if not q:
        return False
    if rule.kind == "all":
        return True
    if rule.kind == "exact":
        return q == rule.exact
    if rule.kind == "suffix":
        if not rule.suffix:
            return False
        return q == rule.suffix or q.endswith("." + rule.suffix)
    if rule.kind == "regex" and rule.regex is not None:
        return rule.regex.search(q) is not None
    return False


# ---------------------------------------------------------------------------
# 关键词规则
# ---------------------------------------------------------------------------
_ASCII_TOKEN_RE = re.compile(r"^[a-z0-9_.\-]+$")
_EXCLUDE_SPLIT_RE = re.compile(r"[,，\r\n]+")
_ZW_NORM_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]+")
_WS_NORM_RE = re.compile(r"\s+")


def _norm_basic(text: str) -> str:
    if not text:
        return ""
    cleaned = _ZW_NORM_RE.sub("", text)
    chars: list[str] = []
    for ch in cleaned:
        c = ord(ch)
        if c == 0x3000:
            chars.append(" ")
        elif 0xFF01 <= c <= 0xFF5E:
            chars.append(chr(c - 0xFEE0))
        else:
            chars.append(ch)
    return _WS_NORM_RE.sub(" ", "".join(chars).lower()).strip()


def split_combo_terms(keyword: str) -> tuple[str, ...]:
    """将 '词A + 词B' 拆成组合词元组；保留 'c++' 等含连续加号的词。"""
    k = _norm_basic(keyword)
    if not k:
        return ()
    if "+" in k and "++" not in k:
        parts = [p.strip() for p in re.split(r"\s*\+\s*", k) if p.strip()]
        if len(parts) >= 2:
            return tuple(parts)
    return (k,)


def ascii_word_boundary_match(text: str, start: int, end: int) -> bool:
    """检查 text[start:end] 前后是否满足非 ASCII 字母/数字边界。"""
    if start > 0:
        ch = text[start - 1]
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            return False
    if end < len(text):
        ch = text[end]
        if ("a" <= ch <= "z") or ("0" <= ch <= "9"):
            return False
    return True


@dataclass
class KeywordRule:
    keyword: str                              # 归一化后的小写
    match_type: str                           # 'url' / 'title' / 'body' / 'any'
    severity: str = "auto"                    # 'auto' / 'strict' / 'scored' / 'audit'
    exclude_words: tuple[str, ...] = ()       # 归一化后的排除短语
    threshold: int = 100                      # 评分阈值
    terms: tuple[str, ...] = ()               # '+' 组合词拆分结果
    ascii_word_boundary: bool = False


def compile_keyword(
    keyword: str,
    match_type: str = "any",
    severity: str = "auto",
    exclude_words: str = "",
    threshold: int = 100,
) -> KeywordRule | None:
    k = _norm_basic(keyword)
    mt = (match_type or "any").strip().lower()
    if not k:
        return None
    if mt not in ("url", "title", "body", "any"):
        mt = "any"
    sev = (severity or "auto").strip().lower()
    if sev not in ("auto", "strict", "scored", "audit"):
        sev = "auto"
    excludes = tuple(
        part for part in (_norm_basic(x) for x in _EXCLUDE_SPLIT_RE.split(exclude_words or ""))
        if part
    )
    try:
        th = max(20, min(500, int(threshold)))
    except (TypeError, ValueError):
        th = 100
    terms = split_combo_terms(k)
    wb = len(terms) == 1 and bool(_ASCII_TOKEN_RE.fullmatch(terms[0]))
    return KeywordRule(
        keyword=k,
        match_type=mt,
        severity=sev,
        exclude_words=excludes,
        threshold=th,
        terms=terms,
        ascii_word_boundary=wb,
    )


def _term_matched_non_excluded(
    text: str, term: str, wb: bool, excludes: tuple[str, ...],
) -> bool:
    pos = 0
    tlen = len(term)
    nlen = len(text)
    while pos <= nlen - tlen:
        idx = text.find(term, pos)
        if idx < 0:
            return False
        pos = idx + tlen
        if wb and not ascii_word_boundary_match(text, idx, idx + tlen):
            continue
        if excludes:
            w = text[max(0, idx - 20):min(nlen, idx + tlen + 20)]
            if any(ex in w for ex in excludes):
                continue
        return True
    return False


def keyword_matches(
    rule: KeywordRule,
    scope: str,
    text: str,
    *,
    pre_normalized: bool = False,
) -> bool:
    """scope ∈ {'url','title','body'}; 支持词边界、组合词与排除短语。"""
    if not text:
        return False
    if rule.match_type != "any" and rule.match_type != scope:
        return False
    if rule.severity == "audit":
        return False
    norm = text if pre_normalized else _norm_basic(text)
    if not norm:
        return False
    terms = rule.terms or (rule.keyword,)
    for term in terms:
        wb = bool(_ASCII_TOKEN_RE.fullmatch(term))
        if not _term_matched_non_excluded(norm, term, wb, rule.exclude_words):
            return False
    return True
