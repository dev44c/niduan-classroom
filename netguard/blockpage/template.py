"""拦截页 HTML 模板(支持教师自定义文案 + 4 种拦截动作)

设计:浅色 + 课堂网络管理品牌靛蓝(#5865f2),克制中性语气,与学生端整体视觉一致。
完全自包含(内联 CSS + 内联 SVG,无任何外链字体/CDN/图片)—— 拦截页正是在断网时显示,
外部资源一定加载不出来。经 ``str.format`` 渲染:CSS 的 ``{}`` 单独放在 _BLOCK_PAGE_CSS 里
用 ``{css}`` 整体替换,_PAGE_TEMPLATE 内只保留具名占位符、不出现裸 ``{ }``(SVG 无花括号)。
"""
from __future__ import annotations

import html as _html
import re

from ..config import BlockAction

_BLOCK_PAGE_CSS = """
*{box-sizing:border-box}
body{margin:0;color:#1d2536;
  font-family:"Microsoft YaHei UI","Microsoft YaHei",-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;
  background:radial-gradient(1100px 620px at 50% -8%, rgba(88,101,242,.12), transparent 60%), #eef1f8;
  min-height:100vh;display:flex;align-items:center;justify-content:center;padding:32px;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
.card{position:relative;width:100%;max-width:520px;background:#fff;border:1px solid rgba(88,101,242,.16);
  border-radius:20px;padding:46px 46px 30px;text-align:center;
  box-shadow:0 1px 0 rgba(255,255,255,.6) inset, 0 30px 70px -34px rgba(40,52,90,.45);
  animation:rise .5s cubic-bezier(.2,.75,.25,1) both}
.card::before{content:"";position:absolute;left:24px;right:24px;top:0;height:2px;border-radius:2px;
  background:linear-gradient(90deg,transparent,#5865f2,transparent);opacity:.6}
.badge{display:inline-flex;align-items:center;gap:7px;font-size:12px;letter-spacing:.14em;color:#5d6678;margin-bottom:22px}
.badge .dot{width:6px;height:6px;border-radius:50%;background:#5865f2;box-shadow:0 0 0 4px rgba(88,101,242,.18)}
.crest{width:78px;height:78px;margin:0 auto 22px;position:relative;display:grid;place-items:center;
  animation:pop .5s cubic-bezier(.2,.75,.25,1) .06s both}
.crest::after{content:"";position:absolute;inset:-10px;border-radius:50%;
  background:radial-gradient(circle at 50% 45%, rgba(88,101,242,.28), transparent 68%);filter:blur(2px);z-index:0}
.crest svg{position:relative;z-index:1;display:block}
h1{margin:2px 0 10px;font-size:27px;line-height:1.25;font-weight:700;letter-spacing:.01em;text-wrap:balance}
.lede{margin:0 auto;max-width:40ch;color:#5d6678;font-size:15px;line-height:1.7;text-wrap:pretty}
.target{margin:24px 0 6px;display:flex;flex-direction:column;gap:8px;background:#f4f6fc;
  border:1px solid rgba(20,28,48,.08);border-radius:12px;padding:14px 16px;text-align:left}
.target .k{font-size:11px;letter-spacing:.12em;color:#9aa3b5}
.target .v{font-family:Consolas,"Cascadia Code",ui-monospace,Menlo,monospace;font-size:14px;color:#1d2536;
  word-break:break-all;line-height:1.5}
.reason{margin-top:14px;display:inline-flex;align-items:center;gap:8px;font-size:13px;color:#5d6678}
.reason b{color:#1d2536;font-weight:600}
.reason .pip{width:7px;height:7px;border-radius:2px;background:#5865f2}
.foot{margin-top:26px;padding-top:18px;border-top:1px solid rgba(20,28,48,.08);color:#9aa3b5;
  font-size:12.5px;line-height:1.6;text-wrap:pretty}
@keyframes rise{from{opacity:0;transform:translateY(14px) scale(.985)}to{opacity:1;transform:none}}
@keyframes pop{from{opacity:0;transform:scale(.8)}to{opacity:1;transform:none}}
@media (prefers-reduced-motion:reduce){.card,.crest{animation:none}}
"""

# 内联盾牌图标(管控/受保护意象,非惩罚性)。纯几何,无花括号,可安全放进 format 模板。
_SHIELD_SVG = (
    '<svg width="78" height="78" viewBox="0 0 78 78" fill="none" aria-hidden="true">'
    '<defs><linearGradient id="sg" x1="39" y1="8" x2="39" y2="70" gradientUnits="userSpaceOnUse">'
    '<stop stop-color="#7c84ff"/><stop offset="1" stop-color="#5865f2"/></linearGradient></defs>'
    '<path d="M39 7.5 60.5 15.5 V37 C60.5 52 50.5 62.5 39 67.5 C27.5 62.5 17.5 52 17.5 37 V15.5 Z" fill="url(#sg)"/>'
    '<path d="M39 7.5 60.5 15.5 V37 C60.5 52 50.5 62.5 39 67.5 C27.5 62.5 17.5 52 17.5 37 V15.5 Z" fill="rgba(255,255,255,.10)"/>'
    '<rect x="29" y="35.5" width="20" height="6" rx="3" fill="#fff" fill-opacity=".95"/>'
    '</svg>'
)

_PAGE_TEMPLATE = (
    "<!doctype html>\n"
    '<html lang="zh-CN">\n'
    "<head>\n"
    '<meta charset="utf-8" />\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1" />\n'
    "<title>{title}</title>\n"
    "<style>{css}</style>\n"
    "</head>\n"
    "<body>\n"
    '<main class="card">\n'
    '<span class="badge"><span class="dot"></span>{badge}</span>\n'
    '<div class="crest">{crest}</div>\n'
    "<h1>{heading}</h1>\n"
    '<p class="lede">{message}</p>\n'
    '<div class="target"><span class="k">目标地址</span><span class="v">{target}</span></div>\n'
    "{reason_html}"
    '<p class="foot">{hint}</p>\n'
    "</main>\n"
    "{extra_script}\n"
    "</body>\n"
    "</html>\n"
)

_CLOSE_TAB_SCRIPT = "<script>setTimeout(function(){try{window.close()}catch(e){};history.back();}, 1200);</script>"

# 拦截原因代码 → 中文展示
_REASON_LABELS = {
    "domain": "黑名单域名",
    "domain_rule": "黑名单域名",
    "path": "黑名单网址路径",
    "url_keyword": "网址命中关键词",
    "title_keyword": "页面标题含关键词",
    "body_keyword": "页面内容含关键词",
    "keyword": "命中关键词",
}


def reason_display(reason: str = "", keyword: str = "") -> str:
    """把拦截原因代码 + 关键词组合成可展示文案。空 reason → 空串(不显示原因行)。"""
    label = _REASON_LABELS.get((reason or "").strip().lower(), (reason or "").strip())
    if not label:
        return ""
    kw = (keyword or "").strip()
    if kw and "关键词" in label:
        return f"{label}「{kw}」"
    return label


def render_block_page(
    action: str = BlockAction.SHOW_PAGE,
    target: str = "",
    message: str = "根据课堂网络管理策略，该网站当前已被限制访问。",
    heading: str = "此网站已被拦截",
    hint: str = "本设备由课堂网络管理统一管控　如需访问，请联系任课老师。",
    title: str = "访问受限",
    redirect_url: str = "",
    custom_html: str = "",
    host: str = "",
    url: str = "",
    reason: str = "",
    brand_badge: str = "",
    brand_hint: str = "",
    brand_accent: str = "",
    brand_logo_url: str = "",
    brand_school: str = "",
    brand_contact: str = "",
) -> tuple[int, dict[str, str], bytes]:
    """根据拦截动作返回 (status_code, headers, body_bytes)。

    - close_tab: 返回 HTML + JS window.close()
    - close_browser: 返回 HTML + JS 触发 /__netguard/close_browser, 客户端模块监听后 taskkill
    - show_page: 默认,显示拦截页
    - redirect: 302 到 redirect_url
    ``reason``: 已组合好的拦截原因文案(见 reason_display),非空时在页面显示一行"拦截原因"。
    """
    act = (action or BlockAction.SHOW_PAGE).strip().lower()
    if act == BlockAction.REDIRECT and redirect_url:
        return 302, {"Location": redirect_url, "Content-Length": "0"}, b""

    # 自定义拦截页(仅 show_page):非空时直接渲染,绕过默认模板。
    # 支持 {{url}} / {{host}} 占位符,用安全字符串替换,不影响 CSS 的 { }。
    if act == BlockAction.SHOW_PAGE and custom_html and custom_html.strip():
        page = custom_html.replace("{{url}}", url or target or "").replace("{{host}}", host or "")
        body = page.encode("utf-8")
        headers = {
            "Content-Type": "text/html; charset=utf-8",
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
        }
        return 200, headers, body

    if act == BlockAction.CLOSE_TAB:
        extra = _CLOSE_TAB_SCRIPT
    elif act == BlockAction.CLOSE_BROWSER:
        extra = (
            "<script>"
            "try{var img=new Image();img.src='http://127.0.0.1/__netguard/close_browser?t='+Date.now();}catch(e){}"
            "setTimeout(function(){try{window.close()}catch(e){};}, 800);"
            "</script>"
        )
    else:
        extra = ""

    # 网络数据(host/keyword)务必 HTML 转义,防止构造畸形域名注入页面
    safe_target = _html.escape(target or "(未知)")
    reason_txt = (reason or "").strip()
    reason_html = ""
    if reason_txt:
        reason_html = (
            '<div class="reason"><span class="pip"></span>拦截原因 ·&nbsp;'
            f"<b>{_html.escape(reason_txt)}</b></div>\n"
        )

    accent = brand_accent if re.fullmatch(r"#[0-9a-fA-F]{6}", brand_accent or "") else "#5865f2"
    rgb = ','.join(str(int(accent[i:i+2], 16)) for i in (1, 3, 5))
    crest = _SHIELD_SVG.replace('#5865f2', accent)
    # Only a local endpoint or internally encoded PNG can appear on this offline page.
    if brand_logo_url == '/__brand_logo__' or re.fullmatch(r'data:image/png;base64,[A-Za-z0-9+/=]+', brand_logo_url or ''):
        crest = f'<img src="{brand_logo_url}" width="78" height="78" style="object-fit:contain;position:relative;z-index:1" alt="校徽">'
    footer = brand_hint or hint
    if brand_school or brand_contact:
        footer += ' · ' + ' '.join(v for v in (brand_school, brand_contact) if v)
    html = _PAGE_TEMPLATE.format(
        title=_html.escape(title),
        css=_BLOCK_PAGE_CSS.replace('#5865f2', accent).replace('88,101,242', rgb),
        badge=_html.escape(brand_badge or '课堂网络管理'),
        crest=crest,
        heading=_html.escape(heading),
        message=_html.escape(message),
        target=safe_target,
        reason_html=reason_html,
        hint=_html.escape(footer),
        extra_script=extra,
    )
    body = html.encode("utf-8")
    headers = {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Length": str(len(body)),
        "Cache-Control": "no-store",
    }
    return 200, headers, body
