"""规则引擎 —— 域名 + 关键词双层匹配。

性能设计
--------
- 精确域名: ``dict[str, DomainRule]``, O(1) 查找
- 域名后缀: 按 suffix 分组的 dict, 对输入 qname 从最长级逐级上查 O(labels)
- 正则: 线性列表, 最后尝试(用户一般不多)
- 关键词: 按 match_type 分桶的 list
- 白名单优先: 先命中白名单 → 直接放行
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .matcher import (
    DomainRule,
    KeywordRule,
    compile_domain_rule,
    compile_keyword,
    domain_matches,
    keyword_matches,
)
from .scanner import (
    ScanDecision,
    evaluate_html_zones,
    evaluate_url_rules,
    normalize_text,
)


@dataclass
class MatchResult:
    blocked: bool = False
    matched_pattern: str = ""
    matched_keyword: str = ""
    reason: str = ""      # 'block_rule' / 'keyword' / 'allow' / 'default_allow'


@dataclass
class RuleEngine:
    """整个客户端的不可变规则快照; loader 在 reload 时整体替换。"""

    # 黑名单
    block_exact: dict[str, DomainRule] = field(default_factory=dict)
    block_suffix: dict[str, DomainRule] = field(default_factory=dict)   # key 是 suffix
    block_regex: list[DomainRule] = field(default_factory=list)

    # 路径黑名单(host + path 前缀):DNS 层不拦整域,该 host 强制 MITM,
    # 请求级按 path_prefixes 前缀拦截。裸域名=精确(与域名黑名单语义一致,不提升为后缀)。
    block_path_exact: dict[str, DomainRule] = field(default_factory=dict)
    block_path_suffix: dict[str, DomainRule] = field(default_factory=dict)
    block_path_regex: list[DomainRule] = field(default_factory=list)

    # 白名单
    allow_exact: dict[str, DomainRule] = field(default_factory=dict)
    allow_suffix: dict[str, DomainRule] = field(default_factory=dict)
    allow_regex: list[DomainRule] = field(default_factory=list)

    # 扫描域名(选择性 MITM:只有命中这些的主机才解密扫描,其余盲隧道直穿)
    scan_exact: dict[str, DomainRule] = field(default_factory=dict)
    scan_suffix: dict[str, DomainRule] = field(default_factory=dict)
    scan_regex: list[DomainRule] = field(default_factory=list)

    # 全量扫描(实验):True → MITM 所有站,除 bypass(锁定/关键域名)+ 白名单。默认 False。
    scan_all: bool = False
    # bypass 名单(仅 scan_all 模式下生效):命中即盲隧道,永不解密。由内置
    # DEFAULT_SCAN_BYPASS_DOMAINS 构建,无论 scan_all 是否开都会建好(查时才用)。
    bypass_exact: dict[str, DomainRule] = field(default_factory=dict)
    bypass_suffix: dict[str, DomainRule] = field(default_factory=dict)
    bypass_regex: list[DomainRule] = field(default_factory=list)

    # 关键词(按 match_type 分桶, 'any' 同时在三桶里)
    kw_url: list[KeywordRule] = field(default_factory=list)
    kw_title: list[KeywordRule] = field(default_factory=list)
    kw_body: list[KeywordRule] = field(default_factory=list)

    version: str = "0"

    # ------------------------------------------------------------------
    # 构造
    # ------------------------------------------------------------------
    @classmethod
    def from_raw(
        cls,
        block_patterns: Iterable,               # str 或 (pattern, path_prefix)
        allow_patterns: Iterable[str],
        keywords: Iterable[tuple],              # (kw, mt) 或 (kw, mt, severity, exclude_words, threshold)
        version: str = "0",
        scan_patterns: Iterable[str] | None = None,
        scan_all: bool = False,
    ) -> "RuleEngine":
        eng = cls(version=version, scan_all=bool(scan_all))

        def _put(pat: str, ex: dict, sx: dict, rx: list) -> None:
            rule = compile_domain_rule(pat)
            if rule is None:
                return
            if rule.kind == "exact":
                ex[rule.exact] = rule
            elif rule.kind == "suffix":
                sx[rule.suffix] = rule
            elif rule.kind in ("regex", "all"):
                rx.append(rule)

        def _norm_path_prefix(p: str) -> str:
            p = (p or "").strip()
            if not p:
                return ""
            return p if p.startswith("/") else "/" + p

        def _merge_paths(existing: "DomainRule | None", pp: str) -> tuple[str, ...]:
            cur = list(existing.path_prefixes) if existing is not None else []
            if pp not in cur:
                cur.append(pp)
            return tuple(cur)

        def _put_block_path(pat: str, path_prefix: str) -> None:
            # 带路径的黑名单:裸域名保持精确语义(不像 scan 那样提升为后缀);
            # 同 host 多条按并集合并 path_prefixes。
            rule = compile_domain_rule(pat)
            if rule is None:
                return
            pp = _norm_path_prefix(path_prefix)
            if not pp:
                _put(pat, eng.block_exact, eng.block_suffix, eng.block_regex)
                return
            if rule.kind == "exact":
                key = rule.exact
                merged = _merge_paths(eng.block_path_exact.get(key), pp)
                eng.block_path_exact[key] = DomainRule(
                    pattern=rule.pattern, kind="exact", exact=key, path_prefixes=merged,
                )
            elif rule.kind == "suffix":
                key = rule.suffix
                merged = _merge_paths(eng.block_path_suffix.get(key), pp)
                eng.block_path_suffix[key] = DomainRule(
                    pattern=rule.pattern, kind="suffix", suffix=key, path_prefixes=merged,
                )
            elif rule.kind in ("regex", "all"):
                rule.path_prefixes = (pp,)
                eng.block_path_regex.append(rule)

        for item in block_patterns:
            if isinstance(item, str):
                _put(item, eng.block_exact, eng.block_suffix, eng.block_regex)
            else:
                pat = item[0]
                pp = item[1] if len(item) > 1 else ""
                _put_block_path(pat, pp)
        for p in allow_patterns:
            _put(p, eng.allow_exact, eng.allow_suffix, eng.allow_regex)

        def _put_scan(pat: str, path_prefix: str) -> None:
            # 扫描域名语义 = "该站点及其子域"。裸域名(exact)一律提升为 suffix;
            # path_prefix 挂在 DomainRule.path_prefixes 上,同 host 多条按并集合并。
            rule = compile_domain_rule(pat)
            if rule is None:
                return
            pp = _norm_path_prefix(path_prefix)
            if rule.kind == "exact":
                key = rule.exact
                merged = _merge_paths(eng.scan_suffix.get(key), pp)
                eng.scan_suffix[key] = DomainRule(
                    pattern=rule.pattern, kind="suffix", suffix=rule.exact,
                    path_prefixes=merged,
                )
            elif rule.kind == "suffix":
                key = rule.suffix
                merged = _merge_paths(eng.scan_suffix.get(key), pp)
                eng.scan_suffix[key] = DomainRule(
                    pattern=rule.pattern, kind="suffix", suffix=rule.suffix,
                    path_prefixes=merged,
                )
            elif rule.kind in ("regex", "all"):
                rule.path_prefixes = (pp,)
                eng.scan_regex.append(rule)

        for item in (scan_patterns or []):
            if isinstance(item, str):
                _put_scan(item, "")
            else:
                pat = item[0]
                pp = item[1] if len(item) > 1 else ""
                _put_scan(pat, pp)

        # bypass 名单(scan_all 模式的安全网):内置锁定/关键域名,裸域提升为 suffix(覆盖子域)。
        def _put_bypass(pat: str) -> None:
            rule = compile_domain_rule(pat)
            if rule is None:
                return
            if rule.kind == "exact":
                eng.bypass_suffix[rule.exact] = DomainRule(
                    pattern=rule.pattern, kind="suffix", suffix=rule.exact,
                )
            elif rule.kind == "suffix":
                eng.bypass_suffix[rule.suffix] = rule
            elif rule.kind in ("regex", "all"):
                eng.bypass_regex.append(rule)

        try:
            from ..config import DEFAULT_SCAN_BYPASS_DOMAINS
        except Exception:
            DEFAULT_SCAN_BYPASS_DOMAINS = []
        for p in DEFAULT_SCAN_BYPASS_DOMAINS:
            _put_bypass(p)

        for item in keywords:
            kw = item[0]
            mt = item[1] if len(item) > 1 else "any"
            sev = item[2] if len(item) > 2 else "auto"
            ex = item[3] if len(item) > 3 else ""
            th = item[4] if len(item) > 4 else 100
            rule = compile_keyword(kw, mt, severity=sev, exclude_words=ex, threshold=th)
            if rule is None:
                continue
            if rule.match_type in ("url", "any"):
                eng.kw_url.append(rule)
            if rule.match_type in ("title", "any"):
                eng.kw_title.append(rule)
            # 正文(body)扫描保留显式 'body' match_type, 现已内置多信号加权防误杀评分:
            # 普通提及仅 25 分不误拦, 多处/标题/H1/多词共现破百才拦截。
            if rule.match_type == "body":
                eng.kw_body.append(rule)

        return eng

    # ------------------------------------------------------------------
    # 匹配 API
    # ------------------------------------------------------------------
    def match_domain(self, qname: str) -> MatchResult:
        """查询单个域名是否应被拦截。"""
        q = (qname or "").lower().strip(".")
        if not q:
            return MatchResult(blocked=False, reason="empty")

        # 1. 白名单优先
        hit = self._lookup(q, self.allow_exact, self.allow_suffix, self.allow_regex)
        if hit is not None:
            return MatchResult(blocked=False, matched_pattern=hit.pattern, reason="allow")

        # 2. 黑名单
        hit = self._lookup(q, self.block_exact, self.block_suffix, self.block_regex)
        if hit is not None:
            return MatchResult(blocked=True, matched_pattern=hit.pattern, reason="block_rule")

        return MatchResult(blocked=False, reason="default_allow")

    def is_allowed(self, host: str) -> bool:
        """host 是否显式命中白名单(含临时放行)。"""
        h = (host or "").lower().strip(".")
        if not h:
            return False
        return self._lookup(h, self.allow_exact, self.allow_suffix, self.allow_regex) is not None

    def _is_bypassed(self, h: str) -> bool:
        """host 是否命中 bypass 名单(锁定/关键域名)→ 永不解密。"""
        return self._lookup(h, self.bypass_exact, self.bypass_suffix, self.bypass_regex) is not None

    def should_mitm(self, host: str) -> bool:
        """选择性 MITM 判定:host 是否需要 TLS 解密 + 关键词扫描。

        - ``scan_all`` 开(实验全量模式):除 bypass 名单(锁定/关键域名)外**全部** MITM。
        - ``scan_all`` 关(默认):仅命中"扫描域名"集合的主机 MITM;空集合 → 恒 False(全隧道,
          最安全降级,绝不破网)。
        其余一律盲隧道直穿(不解密)。注意:白名单(allow)在 `_handle_connect` 里先于本判定就
        盲隧道,故白名单恒豁免,不受 scan_all 影响。
        """
        h = (host or "").lower().strip(".")
        if not h:
            return False
        # 路径黑名单命中的 host 必须解密(否则请求级路径拦截永远看不到 path)。
        # 白名单豁免由调用方(_handle_connect 的 allow 分支)先行处理,与 scan 一致。
        if self._lookup(h, self.block_path_exact, self.block_path_suffix, self.block_path_regex) is not None:
            return True
        if self.scan_all:
            # 全量模式:bypass 名单永远盲隧道,其余全 MITM
            return not self._is_bypassed(h)
        if not (self.scan_exact or self.scan_suffix or self.scan_regex):
            return False
        return self._lookup(h, self.scan_exact, self.scan_suffix, self.scan_regex) is not None

    def _matching_scan_paths(self, h: str) -> list[str] | None:
        """收集 host 命中的所有扫描规则的 path_prefixes(exact+suffix祖先+regex)。
        返回 None＝该 host 不是扫描 host;返回非空 list(可能含 "")＝命中。"""
        paths: list[str] = []
        found = False
        r = self.scan_exact.get(h)
        if r is not None:
            found = True
            paths.extend(r.path_prefixes or ("",))
        if self.scan_suffix:
            labels = h.split(".")
            for i in range(len(labels)):
                cand = ".".join(labels[i:])
                r = self.scan_suffix.get(cand)
                if r is not None:
                    found = True
                    paths.extend(r.path_prefixes or ("",))
        for r in self.scan_regex:
            if domain_matches(r, h):
                found = True
                paths.extend(r.path_prefixes or ("",))
        return paths if found else None

    def should_scan_request(self, host: str, path: str) -> bool:
        """请求级判定:host 已解密后,这条 path 是否进入关键词扫描+注入。
        - 白名单(含临时放行)优先豁免 → False
        - scan_all 开:非 bypass 的 host 整域扫描(True);bypass → False
        - host 非扫描 host → False
        - 命中规则含整域("") → True
        - 否则 path(去 query)以任一前缀开头 → True;都不中 → False
        """
        h = (host or "").lower().strip(".")
        if not h:
            return False
        if self.is_allowed(h):
            return False
        if self.scan_all:
            return not self._is_bypassed(h)
        paths = self._matching_scan_paths(h)
        if not paths:
            return False
        if "" in paths:
            return True
        q = (path or "/").split("?", 1)[0]
        return any(q.startswith(p) for p in paths if p)

    def match_block_request(self, host: str, path: str) -> MatchResult:
        """请求级路径黑名单判定:host 已解密后,这条 path 是否命中「域名+路径前缀」黑名单。

        - 白名单优先(与 match_domain 一致)
        - path 去 query 后按前缀匹配;命中 → blocked,matched_pattern 带上路径便于审计展示
        """
        h = (host or "").lower().strip(".")
        if not h or not (self.block_path_exact or self.block_path_suffix or self.block_path_regex):
            return MatchResult(blocked=False)
        if self._lookup(h, self.allow_exact, self.allow_suffix, self.allow_regex) is not None:
            return MatchResult(blocked=False, reason="allow")
        q = (path or "/").split("?", 1)[0]

        def _check(rule: DomainRule | None) -> MatchResult | None:
            if rule is None:
                return None
            for pp in rule.path_prefixes:
                if pp and q.startswith(pp):
                    return MatchResult(
                        blocked=True,
                        matched_pattern=f"{rule.pattern}{pp}",
                        reason="block_rule",
                    )
            return None

        hit = _check(self.block_path_exact.get(h))
        if hit is not None:
            return hit
        if self.block_path_suffix:
            labels = h.split(".")
            for i in range(len(labels)):
                hit = _check(self.block_path_suffix.get(".".join(labels[i:])))
                if hit is not None:
                    return hit
        for rule in self.block_path_regex:
            if domain_matches(rule, h):
                hit = _check(rule)
                if hit is not None:
                    return hit
        return MatchResult(blocked=False)

    def block_paths_for_host(self, host: str) -> list[str]:
        """返回该 host 命中的所有路径黑名单前缀(非空,去重)。空列表＝该 host 无路径黑名单规则。

        供代理向 HTML 注入"路径哨兵"JS:SPA 前端路由切到被拦路径时不发新 HTTP 请求,
        服务端看不到 → 只有这段 JS 能在浏览器里察觉并跳拦截页。语义与 match_block_request 对齐。
        白名单(含临时放行)优先豁免 → []。
        """
        h = (host or "").lower().strip(".")
        if not h or self.is_allowed(h):
            return []
        out: list[str] = []

        def _collect(rule: DomainRule | None) -> None:
            if rule is None:
                return
            for pp in rule.path_prefixes:
                if pp and pp not in out:
                    out.append(pp)

        _collect(self.block_path_exact.get(h))
        if self.block_path_suffix:
            labels = h.split(".")
            for i in range(len(labels)):
                _collect(self.block_path_suffix.get(".".join(labels[i:])))
        for rule in self.block_path_regex:
            if domain_matches(rule, h):
                _collect(rule)
        return out

    def match_url_keyword(self, url: str) -> MatchResult:
        norm = normalize_text(url)
        for rule in self.kw_url:
            if keyword_matches(rule, "url", norm, pre_normalized=True):
                return MatchResult(blocked=True, matched_keyword=rule.keyword, reason="keyword")
        return MatchResult(blocked=False)

    def scan_url(self, url: str) -> ScanDecision:
        """高精度 URL 扫描(过滤追踪/历史残留参数, 支持 audit 影子模式与上下文片段)。"""
        return evaluate_url_rules(self.kw_url, url)

    def match_title_keyword(self, title: str) -> MatchResult:
        norm = normalize_text(title)
        for rule in self.kw_title:
            if keyword_matches(rule, "title", norm, pre_normalized=True):
                return MatchResult(blocked=True, matched_keyword=rule.keyword, reason="keyword")
        return MatchResult(blocked=False)

    def match_body_keyword(self, body_text: str) -> MatchResult:
        norm = normalize_text(body_text)
        for rule in self.kw_body:
            if keyword_matches(rule, "body", norm, pre_normalized=True):
                return MatchResult(blocked=True, matched_keyword=rule.keyword, reason="keyword")
        return MatchResult(blocked=False)

    def scan_html_document(
        self, host: str, path: str, html_text: str, title: str = "",
    ) -> ScanDecision:
        """高精度 HTML 分区扫描(剥离脚本/侧栏/热搜噪音 + 多信号加权评分)。"""
        return evaluate_html_zones(
            self.kw_title, self.kw_body, host=host, path=path,
            html_text=html_text, title_override=title,
        )

    # ------------------------------------------------------------------
    # 统计
    # ------------------------------------------------------------------
    def stats(self) -> dict:
        return {
            "version": self.version,
            "block_exact": len(self.block_exact),
            "block_suffix": len(self.block_suffix),
            "block_regex": len(self.block_regex),
            "block_path_exact": len(self.block_path_exact),
            "block_path_suffix": len(self.block_path_suffix),
            "block_path_regex": len(self.block_path_regex),
            "allow_exact": len(self.allow_exact),
            "allow_suffix": len(self.allow_suffix),
            "allow_regex": len(self.allow_regex),
            "scan_exact": len(self.scan_exact),
            "scan_suffix": len(self.scan_suffix),
            "scan_regex": len(self.scan_regex),
            "scan_all": self.scan_all,
            "bypass_suffix": len(self.bypass_suffix),
            "kw_url": len(self.kw_url),
            "kw_title": len(self.kw_title),
            "kw_body": len(self.kw_body),
        }

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    @staticmethod
    def _lookup(
        qname: str,
        exact: dict[str, DomainRule],
        suffix: dict[str, DomainRule],
        regex: list[DomainRule],
    ) -> DomainRule | None:
        # 1. 精确
        rule = exact.get(qname)
        if rule is not None:
            return rule
        # 2. 后缀(从长到短)
        if suffix:
            labels = qname.split(".")
            for i in range(len(labels)):
                candidate = ".".join(labels[i:])
                rule = suffix.get(candidate)
                if rule is not None:
                    return rule
        # 3. 正则
        for rule in regex:
            if domain_matches(rule, qname):
                return rule
        return None


# 空引擎(用于初始化或规则未加载时)
EMPTY_ENGINE = RuleEngine()
