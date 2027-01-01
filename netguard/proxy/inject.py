"""注入到 HTML 页面的高精度增量监控 JS 与 CSP Nonce 改写器。

核心改进
--------
1. 事件驱动增量扫描（MutationObserver + TreeWalker），彻底移除 innerText 轮询造成的重排卡顿；
2. 过滤噪音容器（nav/aside/footer/sidebar/hotsearch/recommend/advert）及 script/style/hidden；
3. 与服务端共享同一套词法规范：全角转半角、剥离零宽字符、ASCII 词边界、'+' 组合词、排除短语窗口；
4. 全场景 Hook SPA 路由（pushState/replaceState/popstate/hashchange）及表单提交；
5. 同源虚拟端点通信（/__netguard_report、/__netguard_blocked），天然免疫 Mixed Content / PNA；
6. CSP Nonce 精准复用/注入 + <head ...> 带属性标签精准插入。
"""
from __future__ import annotations

import html as _html
import json
import re
from typing import Any

_HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_HTML_OPEN_RE = re.compile(r"<html\b[^>]*>", re.IGNORECASE)
_CSP_NONCE_RE = re.compile(r"'nonce-([A-Za-z0-9+/=_-]+)'", re.IGNORECASE)

MONITOR_JS_TEMPLATE = r"""
(function(){
  if (window.__netguard_monitor_active) return;
  window.__netguard_monitor_active = true;
  var TITLE_KW = __TITLE_KEYWORDS__;
  var BODY_KW = __BODY_KEYWORDS__;
  var URL_KW = __URL_KEYWORDS__;
  var BLOCK_PATHS = __BLOCK_PATHS__;
  var REPORT = '__REPORT_URL__';
  var BLOCK = '__BLOCK_URL__';
  var sent = false;
  var auditSent = {};
  var NOISE_RE = /(?:^|[-_\s])(sidebar|side-bar|hotsearch|hot-search|hot_search|s-hotsearch|recommend|related|trending|advert|advertisement|ad-slot|ad_box|adbox|banner|footer|comment|comments|content_right|b_context|cr-offset|right-rail|right_rail|navbar|nav-bar|topbar|menu|breadcrumb|copyright)(?:$|[-_\s])/i;
  var SKIP_TAGS = {SCRIPT:1,STYLE:1,NOSCRIPT:1,TEMPLATE:1,SVG:1,TEXTAREA:1,CANVAS:1};
  var NOISE_TAGS = {NAV:1,ASIDE:1,FOOTER:1};
  var HEADING_TAGS = {H1:1,H2:1,H3:1};
  var NOISE_Q = {oq:1,bs:1,rsv_pq:1,rsv_t:1,rsv_bp:1,rsv_idx:1,rsv_enter:1,rsv_sug:1,rsv_n:1,rqlang:1,ei:1,ved:1,gs_lcrp:1,token:1,sig:1,signature:1,nonce:1,fbclid:1,gclid:1,msclkid:1,spm:1,ts:1,timestamp:1,_t:1};

  function norm(s){
    if (!s) return '';
    s = String(s).replace(/[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\u00ad]+/g, '');
    var out = '';
    for (var i = 0; i < s.length; i++){
      var c = s.charCodeAt(i);
      if (c === 0x3000) out += ' ';
      else if (c >= 0xFF01 && c <= 0xFF5E) out += String.fromCharCode(c - 0xFEE0);
      else out += s.charAt(i);
    }
    return out.toLowerCase().replace(/\s+/g, ' ').trim();
  }

  function isAlnum(ch){
    var c = ch.charCodeAt(0);
    return (c >= 97 && c <= 122) || (c >= 48 && c <= 57);
  }

  function countTermHits(text, term, wb, ex, maxHits){
    if (!text || !term) return {cnt:0, snip:''};
    var pos = 0, tlen = term.length, nlen = text.length, cnt = 0, snip = '';
    while (pos <= nlen - tlen && cnt < maxHits){
      var idx = text.indexOf(term, pos);
      if (idx < 0) break;
      pos = idx + tlen;
      if (wb){
        if (idx > 0 && isAlnum(text.charAt(idx - 1))) continue;
        if (idx + tlen < nlen && isAlnum(text.charAt(idx + tlen))) continue;
      }
      if (ex && ex.length){
        var w = text.substring(Math.max(0, idx - 20), Math.min(nlen, idx + tlen + 20));
        var excluded = false;
        for (var j = 0; j < ex.length; j++){
          if (ex[j] && w.indexOf(ex[j]) >= 0){ excluded = true; break; }
        }
        if (excluded) continue;
      }
      if (!snip) snip = text.substring(Math.max(0, idx - 18), Math.min(nlen, idx + tlen + 18));
      cnt++;
    }
    return {cnt:cnt, snip:snip};
  }

  function evalRule(normText, rawRule, maxHits){
    if (!normText || !rawRule) return null;
    var r = (typeof rawRule === 'string')
      ? {k:rawRule, t:[rawRule], w:/^[a-z0-9_.\-]+$/.test(rawRule), e:[], sev:'auto', th:100}
      : rawRule;
    var terms = r.t && r.t.length ? r.t : [r.k];
    var minCnt = 9999, firstSnip = '';
    for (var i = 0; i < terms.length; i++){
      var term = terms[i];
      if (!term) continue;
      var wb = r.t && r.t.length > 1 ? /^[a-z0-9_.\-]+$/.test(term) : !!r.w;
      var res = countTermHits(normText, term, wb, r.e, maxHits || 16);
      if (res.cnt <= 0) return null;
      if (res.cnt < minCnt) minCnt = res.cnt;
      if (!firstSnip) firstSnip = res.snip;
    }
    return minCnt < 9999 ? {rule:r, cnt:minCnt, snip:firstSnip} : null;
  }

  function sendAudit(scope, kw, score, snip, isAudit){
    try {
      var key = scope + ':' + kw;
      if (isAudit && auditSent[key]) return;
      if (isAudit) auditSent[key] = 1;
      var rep = REPORT + '?scope=' + encodeURIComponent(scope)
        + '&kw=' + encodeURIComponent(kw)
        + '&score=' + encodeURIComponent(String(score || 100))
        + (snip ? '&snippet=' + encodeURIComponent(snip.substring(0, 80)) : '')
        + (isAudit ? '&audit=1' : '')
        + '&url=' + encodeURIComponent(location.href) + '&t=' + Date.now();
      if (navigator.sendBeacon) { navigator.sendBeacon(rep); }
      else { var img = new Image(); img.src = rep; }
    } catch(e){}
  }

  function flag(scope, kw, score, snip, isAudit){
    if (isAudit){
      sendAudit(scope, kw, score, snip, true);
      return;
    }
    if (sent) return;
    sent = true;
    sendAudit(scope, kw, score, snip, false);
    try {
      window.location.replace(BLOCK + '?host=' + encodeURIComponent(location.hostname)
        + '&kw=' + encodeURIComponent(kw) + '&scope=' + encodeURIComponent(scope));
    } catch(e){
      try { window.location.href = BLOCK; } catch(e2){}
    }
  }

  function cleanUrlForScan(){
    try {
      var u = new URL(location.href);
      var kept = [];
      u.searchParams.forEach(function(v, k){
        var kl = k.toLowerCase();
        if (NOISE_Q[kl] || kl.indexOf('utm_') === 0) return;
        kept.push(k + '=' + v);
      });
      var p = u.pathname || '';
      try { p = decodeURIComponent(p); } catch(e){}
      return norm(u.hostname + ' ' + p + ' ' + kept.join('&') + ' ' + (u.hash || ''));
    } catch(e){
      return norm(location.href);
    }
  }

  function checkUrl(){
    if (!URL_KW.length || sent) return false;
    var u = cleanUrlForScan();
    for (var i = 0; i < URL_KW.length; i++){
      var h = evalRule(u, URL_KW[i], 4);
      if (h){
        flag('url', h.rule.k, 100, h.snip, h.rule.sev === 'audit');
        if (h.rule.sev !== 'audit') return true;
      }
    }
    return false;
  }

  function checkTitle(){
    if (sent) return false;
    var t = norm(document.title || '');
    if (!t) return false;
    for (var i = 0; i < TITLE_KW.length; i++){
      var h = evalRule(t, TITLE_KW[i], 4);
      if (h){
        if (h.rule.sev === 'audit'){
          flag('title', h.rule.k, 85, h.snip, true);
        } else if (h.rule.sev !== 'scored'){
          flag('title', h.rule.k, 100, h.snip, false);
          return true;
        }
      }
    }
    return false;
  }

  function isSkippedNode(el){
    var cur = el;
    while (cur && cur.nodeType === 1){
      var tag = cur.tagName;
      if (SKIP_TAGS[tag] || NOISE_TAGS[tag]) return true;
      if (cur.hasAttribute && (cur.hasAttribute('hidden') || cur.getAttribute('aria-hidden') === 'true')) return true;
      var role = cur.getAttribute ? (cur.getAttribute('role') || '') : '';
      if (role && /^(navigation|banner|contentinfo|complementary)$/i.test(role)) return true;
      var cls = (cur.id || '') + ' ' + (typeof cur.className === 'string' ? cur.className : '');
      if (cls.trim() && NOISE_RE.test(cls)) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  function isHeadingNode(el){
    var cur = el;
    while (cur && cur.nodeType === 1){
      if (HEADING_TAGS[cur.tagName]) return true;
      cur = cur.parentElement;
    }
    return false;
  }

  var serpMode = /(^|\.)(baidu\.com|bing\.com|google\.com|sogou\.com|so\.com|sm\.cn|duckduckgo\.com)$/i.test(location.hostname || '')
    && /^\/(s|search|web|sogou)?$/i.test(location.pathname || '/');
  var ruleCounts = {};
  var ruleHeadings = {};

  function scanRootElement(root){
    if (!BODY_KW.length || sent || !root) return;
    if (root.nodeType === 3) root = root.parentElement;
    if (!root || root.nodeType !== 1 || isSkippedNode(root)) return;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var headParts = [], mainParts = [];
    var n, budget = 180000, taken = 0;
    while ((n = walker.nextNode())){
      var txt = n.nodeValue;
      if (!txt || !txt.trim()) continue;
      var p = n.parentElement;
      if (!p || isSkippedNode(p)) continue;
      if (taken + txt.length > budget) break;
      taken += txt.length;
      if (isHeadingNode(p)) headParts.push(txt);
      else mainParts.push(txt);
    }
    var hText = norm(headParts.join(' '));
    var mText = norm(mainParts.join(' '));
    if (!hText && !mText) return;

    var totalScore = 0, topKw = '', topScope = '', topSnip = '', topScore = 0;
    for (var i = 0; i < BODY_KW.length; i++){
      var r = BODY_KW[i];
      var k = (typeof r === 'string') ? r : r.k;
      var sev = (typeof r === 'string') ? 'auto' : (r.sev || 'auto');
      var th = (typeof r === 'string') ? 100 : (r.th || 100);
      if (hText){
        var hh = evalRule(hText, r, 4);
        if (hh){
          if (sev === 'strict'){ flag('heading', k, 100, hh.snip, false); return; }
          if (sev === 'audit'){ flag('heading', k, 70, hh.snip, true); }
          else { ruleHeadings[k] = 1; if (!topSnip){ topSnip = hh.snip; } }
        }
      }
      if (mText){
        var mh = evalRule(mText, r, 16);
        if (mh){
          if (sev === 'strict' && !serpMode){ flag('main', k, 100, mh.snip, false); return; }
          if (sev === 'audit'){ flag('main', k, 25, mh.snip, true); }
          else { ruleCounts[k] = (ruleCounts[k] || 0) + mh.cnt; if (!topSnip){ topSnip = mh.snip; } }
        }
      }
      var c = ruleCounts[k] || 0;
      var rs = (ruleHeadings[k] ? 70 : 0);
      if (c > 0){
        var pts = serpMode ? Math.min(45, 12 + Math.floor(8 * Math.log2(c))) : Math.min(105, 25 + Math.floor(22 * Math.log2(c)));
        rs += pts;
      }
      if (rs > 0 && sev !== 'audit'){
        totalScore += rs;
        if (rs > topScore){ topScore = rs; topKw = k; topScope = ruleHeadings[k] ? 'heading' : 'main'; }
        if (rs >= th || totalScore >= th){
          flag(topScope || 'main', topKw || k, Math.max(rs, totalScore), topSnip, false);
          return;
        }
      }
    }
  }

  function pathHit(){
    if (!BLOCK_PATHS.length) return null;
    var p = location.pathname || '/';
    for (var i = 0; i < BLOCK_PATHS.length; i++){
      var pp = BLOCK_PATHS[i];
      if (pp && p.indexOf(pp) === 0) return pp;
    }
    return null;
  }
  function checkPath(){
    try { var pp = pathHit(); if (pp) flagPath(pp); } catch(e){}
  }
  function flagPath(pp){
    if (sent) return;
    sent = true;
    try {
      var rep = REPORT + '?scope=path&path=' + encodeURIComponent(pp)
        + '&url=' + encodeURIComponent(location.href) + '&t=' + Date.now();
      if (navigator.sendBeacon) { navigator.sendBeacon(rep); }
      else { var img = new Image(); img.src = rep; }
    } catch(e){}
    try {
      window.location.replace(BLOCK + '?host=' + encodeURIComponent(location.hostname)
        + '&path=' + encodeURIComponent(pp) + '&scope=path');
    } catch(e){
      try { window.location.href = BLOCK; } catch(e2){}
    }
  }

  if (BLOCK_PATHS.length || URL_KW.length){
    try {
      var _ps = history.pushState, _rs = history.replaceState;
      history.pushState = function(){ var r = _ps.apply(this, arguments); setTimeout(function(){ checkPath(); checkUrl(); }, 0); return r; };
      history.replaceState = function(){ var r = _rs.apply(this, arguments); setTimeout(function(){ checkPath(); checkUrl(); }, 0); return r; };
    } catch(e){}
    window.addEventListener('popstate', function(){ checkPath(); checkUrl(); });
    window.addEventListener('hashchange', function(){ checkPath(); checkUrl(); });
    if (BLOCK_PATHS.length){
      checkPath();
      setInterval(checkPath, 1000);
    }
    if (URL_KW.length){
      checkUrl();
      document.addEventListener('submit', function(ev){
        try {
          var f = ev && ev.target;
          if (!f || !f.querySelectorAll) return;
          var ins = f.querySelectorAll('input[type="search"],input[type="text"],input:not([type])');
          for (var i = 0; i < ins.length; i++){
            var val = norm(ins[i].value || '');
            if (!val) continue;
            for (var j = 0; j < URL_KW.length; j++){
              var h = evalRule(val, URL_KW[j], 4);
              if (h && h.rule.sev !== 'audit'){
                try { ev.preventDefault(); } catch(e){}
                flag('url', h.rule.k, 100, h.snip, false);
                return;
              }
            }
          }
        } catch(e){}
      }, true);
    }
  }

  if (TITLE_KW.length || BODY_KW.length){
    var pendingRoots = [];
    var flushTimer = null;
    function scheduleFlush(){
      if (flushTimer || sent) return;
      flushTimer = setTimeout(function(){
        flushTimer = null;
        var batch = pendingRoots.splice(0, pendingRoots.length);
        var run = function(){
          for (var i = 0; i < batch.length; i++){
            if (sent) break;
            scanRootElement(batch[i]);
          }
        };
        if (window.requestIdleCallback) window.requestIdleCallback(run, {timeout: 300});
        else run();
      }, 150);
    }
    function startObservers(){
      checkTitle();
      if (BODY_KW.length && document.body) scanRootElement(document.body);
      try {
        var titleEl = document.querySelector('title');
        if (titleEl && TITLE_KW.length){
          new MutationObserver(function(){ checkTitle(); }).observe(titleEl, {childList:true, subtree:true, characterData:true});
        }
        if ((TITLE_KW.length || BODY_KW.length) && document.documentElement){
          new MutationObserver(function(muts){
            if (sent) return;
            var needTitle = false;
            for (var i = 0; i < muts.length; i++){
              var m = muts[i];
              if (m.target && m.target.nodeName === 'TITLE') needTitle = true;
              if (BODY_KW.length && m.addedNodes){
                for (var j = 0; j < m.addedNodes.length; j++){
                  var nd = m.addedNodes[j];
                  if (nd && (nd.nodeType === 1 || nd.nodeType === 3)) pendingRoots.push(nd);
                }
              }
              if (BODY_KW.length && m.type === 'characterData' && m.target) pendingRoots.push(m.target);
            }
            if (needTitle) checkTitle();
            if (pendingRoots.length) scheduleFlush();
          }).observe(document.documentElement, {childList:true, subtree:true, characterData:true});
        }
      } catch(e){}
    }
    if (document.readyState === 'loading'){
      document.addEventListener('DOMContentLoaded', startObservers, {once:true});
    } else {
      startObservers();
    }
    setTimeout(checkTitle, 350);
    setTimeout(checkTitle, 1200);
  }
})();
""".strip()


def _serialize_kw_items(items: list[Any] | None) -> list[Any]:
    out: list[Any] = []
    seen: set[str] = set()
    for item in (items or []):
        if isinstance(item, str):
            k = item.strip().lower()
            if k and k not in seen:
                seen.add(k)
                out.append(k)
            continue
        if isinstance(item, dict):
            k = str(item.get("k") or item.get("keyword") or "").strip().lower()
            if not k or k in seen:
                continue
            seen.add(k)
            out.append(item)
            continue
        # KeywordRule dataclass
        k = str(getattr(item, "keyword", "") or "").strip().lower()
        if not k or k in seen:
            continue
        seen.add(k)
        terms = list(getattr(item, "terms", ()) or (k,))
        out.append({
            "k": k,
            "t": terms,
            "w": bool(getattr(item, "ascii_word_boundary", False)),
            "e": list(getattr(item, "exclude_words", ()) or ()),
            "sev": str(getattr(item, "severity", "auto") or "auto"),
            "th": int(getattr(item, "threshold", 100) or 100),
        })
    return out


def render_monitor_script(
    title_keywords: list[Any],
    body_keywords: list[Any] | None = None,
    report_url: str = "/__netguard_report",
    block_url: str = "/__netguard_blocked",
    block_paths: list[str] | None = None,
    url_keywords: list[Any] | None = None,
) -> str:
    """渲染高精度增量监控 <script> 标签内容。"""
    title_json = json.dumps(_serialize_kw_items(title_keywords), ensure_ascii=False)
    body_json = json.dumps(_serialize_kw_items(body_keywords), ensure_ascii=False)
    url_json = json.dumps(_serialize_kw_items(url_keywords), ensure_ascii=False)
    paths_json = json.dumps([p for p in (block_paths or []) if p], ensure_ascii=False)
    body = (
        MONITOR_JS_TEMPLATE
        .replace("__TITLE_KEYWORDS__", title_json)
        .replace("__BODY_KEYWORDS__", body_json)
        .replace("__URL_KEYWORDS__", url_json)
        .replace("__BLOCK_PATHS__", paths_json)
        .replace("__REPORT_URL__", report_url)
        .replace("__BLOCK_URL__", block_url)
    )
    return f"<script>{body}</script>"


def rewrite_csp_header(csp_value: str, fallback_nonce: str) -> tuple[str, str]:
    """解析并温和改写 Content-Security-Policy，保证注入的监控脚本可执行。

    返回 (new_csp, active_nonce)：
    - 若原策略已为 script-src（或回落 default-src）定义 'nonce-...'，直接复用该 nonce，不改动头；
    - 若原策略未含 'unsafe-inline'（或包含 'strict-dynamic'）且限制了脚本执行，则仅向 script-src 追加 'nonce-<fallback_nonce>'。
    """
    raw = (csp_value or "").strip()
    if not raw:
        return csp_value, ""

    directives = [d.strip() for d in raw.split(";") if d.strip()]
    script_idx = -1
    default_idx = -1
    for i, d in enumerate(directives):
        name = d.split(None, 1)[0].lower()
        if name == "script-src":
            script_idx = i
        elif name == "default-src":
            default_idx = i

    target_idx = script_idx if script_idx >= 0 else default_idx
    if target_idx < 0:
        return csp_value, ""

    target_dir = directives[target_idx]
    m = _CSP_NONCE_RE.search(target_dir)
    if m:
        return csp_value, m.group(1)

    low = target_dir.lower()
    if "'unsafe-inline'" in low and "'strict-dynamic'" not in low:
        return csp_value, ""

    nonce_token = f"'nonce-{fallback_nonce}'"
    if script_idx >= 0:
        directives[script_idx] = f"{directives[script_idx]} {nonce_token}"
    else:
        # default-src 存在但无 script-src：基于 default-src 派生 script-src，避免破坏 style-src
        rest = target_dir[len("default-src"):].strip()
        directives.append(f"script-src {rest} {nonce_token}".strip())
    return "; ".join(directives), fallback_nonce


def inject_into_html(
    html_bytes: bytes,
    script_tag: str,
    charset: str = "utf-8",
    nonce: str = "",
) -> bytes:
    """将 script_tag 精准注入到 HTML 的 <head ...> 之后（带属性也匹配），失败则降级注入。"""
    if nonce and script_tag.startswith("<script>"):
        safe_nonce = _html.escape(nonce, quote=True)
        script_tag = f'<script nonce="{safe_nonce}">' + script_tag[len("<script>"):]
    try:
        text = html_bytes.decode(charset, errors="replace")
    except Exception:
        return html_bytes

    m = _HEAD_OPEN_RE.search(text)
    if m:
        insert_at = m.end()
        new_text = text[:insert_at] + script_tag + text[insert_at:]
        return new_text.encode(charset, errors="replace")

    m_html = _HTML_OPEN_RE.search(text)
    if m_html:
        insert_at = m_html.end()
        new_text = text[:insert_at] + script_tag + text[insert_at:]
        return new_text.encode(charset, errors="replace")

    return (script_tag + text).encode(charset, errors="replace")
