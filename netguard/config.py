"""netguard v2 全局常量与路径配置"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# 数据目录
# ---------------------------------------------------------------------------
# 优先使用 %PROGRAMDATA%\NetGuard(Windows),降级到项目目录 .netguard_data/
_PROGRAMDATA = os.getenv("PROGRAMDATA", "")
if _PROGRAMDATA:
    APP_DIR = Path(_PROGRAMDATA) / "NetGuard"
else:
    APP_DIR = Path(__file__).resolve().parent.parent / ".netguard_data"

DB_PATH = APP_DIR / "netguard.sqlite"
CERT_DIR = APP_DIR / "certs"
CA_CERT_PATH = CERT_DIR / "netguard-ca.crt"
CA_KEY_PATH = CERT_DIR / "netguard-ca.key"
LEAF_CERT_DIR = CERT_DIR / "leaf"

# 拦截页模板
BLOCK_PAGE_DIR = Path(__file__).resolve().parent / "blockpage" / "templates"

# ---------------------------------------------------------------------------
# 监听端口
# ---------------------------------------------------------------------------
DNS_LISTEN_HOST = "127.0.0.1"
DNS_LISTEN_PORT = 53

PROXY_LISTEN_HOST = "127.0.0.1"
PROXY_LISTEN_PORT = 8899

BLOCK_PAGE_HOST = "127.0.0.1"
BLOCK_PAGE_PORT = 80
BLOCK_PAGE_HTTPS_PORT = 443

# ---------------------------------------------------------------------------
# DNS 上游(默认 DoH 两家并发 + UDP 兜底)
# 注意: 这里列出的 DoH 主机不能再出现在 WFP_DOH_BLOCK_HOSTS, 否则我们自己会被防
# 火墙拦掉 (block 优先级高于 allow)。把 Cloudflare 从我们上游里去掉, 换得 WFP 能
# 把 cloudflare-dns.com 列入 block 名单, 阻止学生用浏览器 DoH 绕过。
# ---------------------------------------------------------------------------
DEFAULT_DOH_UPSTREAMS = [
    "https://dns.alidns.com/dns-query",
    "https://doh.pub/dns-query",
]
DEFAULT_UDP_UPSTREAMS = [
    ("223.5.5.5", 53),   # 阿里 DNS
    ("119.29.29.29", 53),  # 腾讯 DNS
]
UPSTREAM_TIMEOUT_SEC = 3.0  # 单上游超时
UPSTREAM_PARALLEL_CHOOSE_FIRST = True  # fastest-first 策略

# DoH 上游主机 → 固定 IP(打破 getaddrinfo 递归死锁)。
# 致命链路:系统代理开启后,代理对每条连接都做 getaddrinfo(host)→127.0.0.1:53→DNS 服务→
# DoH 上游;而 DoH(httpx)连 dns.alidns.com 又要 getaddrinfo(dns.alidns.com)→127.0.0.1:53。
# 默认线程池(~min(32,cpu+4))被隧道 getaddrinfo 占满时,DoH 主机解析排不进去 → DNS 服务
# 拿不到上游应答 → 隧道 getaddrinfo 永远不返回 → 线程池死锁、DNS 变黑、全机断网。
# 把 DoH 主机直接钉到 IP,httpx 按 IP 连接(SNI/证书仍按主机名校验),DNS 服务解析自身上游
# 不再依赖 getaddrinfo,彻底断开递归。IP 与 BOOTSTRAP_HOSTS 保持一致。
DOH_HOST_IP_PINS = {
    "dns.alidns.com": "223.5.5.5",
    "doh.pub": "1.12.12.12",
}

# WFP 封外部 DNS(UDP/TCP 53)时**放行**这些上游 IP —— 我们 DNS 服务自身要用它们做
# 快速异步 UDP 上游解析。否则只能靠 DoH 单条路径:DoH 一旦抖动/限速,新域名全解析不了,
# 且 getaddrinfo 线程池被代理隧道占满时会反复断网。放行上游后 UDP 上游(异步、纯数字 IP、
# 不走线程池)成为快速主路径,DoH 退为兜底。其它任意外部 DNS(如 8.8.8.8)仍被封 → 学生
# 改系统 DNS 绕过依旧无效(系统 DNS 还会被守护循环拉回 127.0.0.1)。
DNS_UPSTREAM_ALLOW_IPS = [
    "223.5.5.5", "223.6.6.6",   # 阿里
    "119.29.29.29",             # 腾讯
    "1.12.12.12", "120.53.53.53",  # doh.pub(443,顺带放行 53 无害)
]

# ---------------------------------------------------------------------------
# 选择性 MITM —— 扫描域名(scan domains)
# ---------------------------------------------------------------------------
# 关键词内容扫描需要 MITM 解密;对全网做 MITM 会破坏证书锁定应用 / 系统服务 / WebSocket,
# 进而"无法上网"。改为选择性 MITM:**默认对所有 HTTPS 盲隧道直穿(不解密)**,只对下面这组
# "扫描域名"做 MITM 解密 + 关键词扫描。关键词最需要的场景是搜索引擎,故默认集合即主流搜索。
# 教师可在 WebUI 增删;服务端下发的 scan 列表会覆盖此默认值。空集合 → 全隧道(最安全降级)。
DEFAULT_SCAN_DOMAINS = [
    "baidu.com",
    "google.com",
    "google.com.hk",
    "bing.com",
    "cn.bing.com",
    "sogou.com",
    "so.com",
    "sm.cn",
    "duckduckgo.com",
    "yandex.com",
]

# ---------------------------------------------------------------------------
# 全量扫描模式(scan_all)的内置 bypass 名单(锁定/关键域名,永远不 MITM)
# ---------------------------------------------------------------------------
# `scan_all` 实验开关打开后,代理会对**所有** HTTPS 站做 MITM 解密扫描——但这些域名(及其
# 子域)**永远走盲隧道、绝不解密**:它们要么强证书锁定(MITM 即连不上),要么是 OS 关键通道
# (连通性检测/更新/激活/吊销校验),要么是支付银行(敏感且强锁定)。写死在代码里=教师删不掉
# 的安全网;教师若想**额外**放过某站,加白名单(allow 规则)即可——白名单在 should_mitm 之前
# 就盲隧道。注意:bypass 名单里的站**不会被关键词扫描**(代价就是这些站不可控,换取不破网)。
# ⚠ 这是权威源。WebUI 只读展示用的镜像在 server/routers/netguard.py::_SCAN_BYPASS_DOMAINS_DISPLAY
# (服务端打包不含本包,无法 import),改这里要同步那份,否则 WebUI 显示与客户端实际行为不一致。
DEFAULT_SCAN_BYPASS_DOMAINS = [
    # Windows 连通性检测(不放过 → 系统误判"无 Internet 访问")
    "msftconnecttest.com", "msftncsi.com",
    # 系统 / 更新 / 激活 / 商店 / 遥测(强锁定,MITM 即更新/激活/商店失败)
    "microsoft.com", "windows.com", "windowsupdate.com", "update.microsoft.com",
    "live.com", "office.com", "officecdn.microsoft.com", "delivery.mp.microsoft.com",
    # Apple(原生 App / iCloud 强锁定)
    "apple.com", "icloud.com", "mzstatic.com", "push.apple.com",
    # 浏览器自身服务(更新 / 同步常锁定)
    "mozilla.org", "mozilla.net", "firefox.com",
    # 证书吊销 / OCSP / CRL(MITM 会破坏吊销校验,导致大面积证书报错)
    "ocsp.digicert.com", "ocsp.pki.goog", "crl.microsoft.com",
    # 支付 / 银行(强锁定 + 高敏感,绝不该解密)
    "alipay.com", "alipayobjects.com", "tenpay.com", "unionpay.com", "95516.com",
    "paypal.com",
    # 杀软 / 安全(更新通道锁定)
    "360safe.com", "kaspersky.com", "huorong.cn",
]

# ---------------------------------------------------------------------------
# 性能硬约束(吸取旧版教训)
# ---------------------------------------------------------------------------
# DNS 查询缓存
DNS_CACHE_MAX_ENTRIES = 20000
DNS_CACHE_DEFAULT_TTL = 300

# HTTPS 代理
HTTP_CLIENT_TIMEOUT_SEC = 10.0       # 上游连接 / 首字节(状态行+头)超时(比旧版 30s 短)
# 流式响应**块间**空闲超时:SSE / AI 对话首 token 常隔数秒~数十秒,长轮询更久。
# 若沿用 10s 连接超时,会把这些合法的慢流当成卡死切断 → 浏览器"请求失败"。
# 仅用于已开始的响应体逐块读取,不影响"连不上/源站不回头"的快速失败。
STREAM_IDLE_TIMEOUT_SEC = 300.0      # 响应体块间空闲超时(SSE/长轮询/慢流)
# 并发上限:选择性 MITM 后绝大多数连接是长生命周期的盲隧道(整个连接期间占用一个槽),
# 单个普通网页就有几十条连接,200 太紧会卡死;提到 512。
MAX_CONCURRENT_CONNECTIONS = 512     # 代理最大并发连接
HTML_SCAN_MAX_BYTES = 512 * 1024     # HTML 扫描上限
NON_HTML_STREAM_CHUNK = 32 * 1024    # 非 HTML 流式块大小
# MITM 浏览器↔代理连接 keep-alive:扫描域名以前每个子资源都强制 Connection: close,浏览器
# 被迫为每个资源重开 CONNECT + 重做双 TLS 握手 → 扫描域名明显变慢。改为在同一 MITM TLS 连接
# 上 keep-alive 复用多请求(响应自带 Content-Length/chunked 边界时才续用,EOF 定界则收尾)。
PROXY_KEEPALIVE_IDLE_SEC = 60.0      # 两次请求之间的空闲等待上限(超时即正常收尾该连接)
PROXY_KEEPALIVE_MAX_REQUESTS = 1000  # 单连接最多复用次数(防极端单连接长占,到顶即收尾)
# 上游连接池(代理↔真实服务器 HTTP/1.1 keep-alive 复用):扫描域名 felt 慢的大头是**每个
# 子资源都对真实服务器重做一次互联网 TLS 握手**(几十~上百毫秒 RTT)。复用热连接即消掉这些
# 握手。仅对**幂等安全方法**(GET/HEAD/OPTIONS/TRACE)复用;非幂等(POST/PUT/...)始终新建+
# 关闭,杜绝复用竞争下的重复提交。出问题置 False 一键回退到"每请求新建+关闭"的旧行为。
PROXY_UPSTREAM_POOL_ENABLED = True
PROXY_UPSTREAM_POOL_MAX_PER_HOST = 6     # 每 (host,port,tls) 最多缓存的空闲连接
PROXY_UPSTREAM_POOL_MAX_TOTAL = 200      # 全局空闲连接上限(护 FD)
# 空闲连接存活:**短于**多数服务器的 keep-alive 超时(常 60~115s),避免取到已被服务端悄悄
# 关闭的连接而频繁触发陈旧重试。
PROXY_UPSTREAM_POOL_IDLE_TTL_SEC = 10.0
PROXY_UPSTREAM_POOL_SWEEP_SEC = 5.0      # 后台清扫过期空闲连接的间隔
TITLE_CACHE_MAX_ENTRIES = 10000      # 有界 LRU
TITLE_CACHE_TTL_SEC = 120

# 诊断:逐条 INFO 记录每个 CONNECT 的 host + 是否 MITM(否则盲隧道决策只在 DEBUG)。
# 用于实机判断"浏览器流量到底有没有到代理"——若搜索时日志里完全没有目标域名的 CONNECT
# 行,基本就是 QUIC/HTTP3 绕过。调试期默认开;噪音偏大时改 False。
PROXY_VERBOSE_CONNECT = False

# DNS 上游并发上限:海量浏览器查询(尤其每个新 CDN 主机)会瞬间炸出几千并发 resolve,
# 每个又起 DoH+UDP 任务,把事件循环 + httpx 连接池压垮,连本地 bootstrap 查询都饿死 → 断网。
# 超过即在信号量上排队(缓存命中不占额度),把活跃上游任务数钳在可控范围。
MAX_INFLIGHT_UPSTREAM = 64

# 规则热加载
RULE_RELOAD_INTERVAL_SEC = 5
# 规则引擎只在数据库版本号变更时重载

# ---------------------------------------------------------------------------
# 审计日志
# ---------------------------------------------------------------------------
AUDIT_LOG_RETENTION_DAYS = 7           # 保留 1 周
AUDIT_FLUSH_BATCH_SIZE = 128           # 批量写入批大小
AUDIT_FLUSH_INTERVAL_SEC = 2.0         # 刷新间隔

# ---------------------------------------------------------------------------
# WFP 防绕过
# ---------------------------------------------------------------------------
WFP_DEFAULT_ENABLED = True
# 阻断的端口(阻止客户端绕过本地 DNS 代理)
WFP_BLOCK_PORTS_UDP = [53, 853]        # UDP DNS / DoT
WFP_BLOCK_PORTS_TCP = [53, 853, 443]   # TCP DNS / DoT / DoH(需配 host 名单)
# QUIC (HTTP/3) over UDP/443:浏览器对大站(baidu/google 等)优先走 HTTP/3 → UDP/443
# **直连真实服务器,完全绕过 8899 TCP 代理** → MITM 关键词扫描全失效(实测:自检经代理
# 必拦,浏览器实机却照常访问,因为 www.baidu.com 走的是 QUIC 直连,代理根本看不到)。
# 仅靠组策略 QuicAllowed=0 不够:**已在运行的浏览器要重启才读策略**,期间照样用 QUIC。
# 所以必须用防火墙硬封出向 UDP/443,逼浏览器立刻回退 TCP/443 经 8899。之前关掉它是担心
# 断网,但断网真凶是 getaddrinfo 死锁(已修),与 QUIC 封锁无关。封 UDP/443 只影响 QUIC,
# 浏览器会自动回退 TCP,网站照常打开;副作用仅是个别强依赖 UDP/443 的应用(教室可接受)。
WFP_BLOCK_QUIC = True
# 用防火墙硬封 QUIC(UDP/443)。**默认开** —— 不开则浏览器走 QUIC 绕过代理,关键词/域名
# MITM 拦截在浏览器侧形同虚设(自检却能拦,因为自检强制走代理)。
WFP_BLOCK_QUIC_FIREWALL = True
WFP_DOH_BLOCK_HOSTS = [
    "dns.google",
    "cloudflare-dns.com",
    "mozilla.cloudflare-dns.com",  # Firefox 默认 DoH
    "doh.opendns.com",
    "dns.quad9.net",
    "dns.nextdns.io",
    "doh.cleanbrowsing.org",
    "dns.adguard-dns.com",
    "doh.dns.sb",
    # 注意: 切勿把 DEFAULT_DOH_UPSTREAMS 中的主机放进来, 否则我们自己 DoH 也会被拦。
]


# ---------------------------------------------------------------------------
# 拦截动作枚举(服务端下发配置使用)
# ---------------------------------------------------------------------------
class BlockAction:
    CLOSE_TAB = "close_tab"         # 注入 JS window.close()
    CLOSE_BROWSER = "close_browser"  # 客户端监听事件后 taskkill 浏览器
    SHOW_PAGE = "show_page"          # 显示拦截页(文字提示可自定义)
    REDIRECT = "redirect"            # 302 到教师指定 URL

    ALL = (CLOSE_TAB, CLOSE_BROWSER, SHOW_PAGE, REDIRECT)
    DEFAULT = SHOW_PAGE


# ---------------------------------------------------------------------------
# 帮手
# ---------------------------------------------------------------------------
def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def ensure_dirs() -> None:
    """创建数据目录(缺失即建)。"""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    LEAF_CERT_DIR.mkdir(parents=True, exist_ok=True)
