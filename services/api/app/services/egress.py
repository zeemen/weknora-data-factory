"""出网判定：这一次调用落在「本机/内网」还是「公网」。

部署形态决定了成本与合规边界——每个数据团队在自己机器上跑 OCR 与视觉模型，
只有加工好的正文需要上云。所以每个出网点在发请求之前必须先回答两件事：

1. **这个地址是本地的吗？** 本地地址不能走代理。部署机常设 HTTP_PROXY，
   代理又够不到 127.0.0.1 或局域网 GPU 机器，最后表现成「模型明明起着，
   却一直报连接失败」——这种问题让客户自己查环境变量是不合理的。
2. **部署要求「只本地」时，这个地址还能不能调？** 不能就不发请求、如实说明，
   而不是悄悄退回云端：那样同时打破成本约束与「原件不出内网」两条底线。

这个模块只做判断，不碰网络。判定刻意偏保守——认不出来的域名一律当公网，
宁可多问一句，也不要把内部资料送出去。
"""

from __future__ import annotations

from urllib.parse import urlsplit

# 回环与常见内网域名后缀。Docker Compose 里的服务名（ollama、vllm）属于
# 不带点的单段主机名，由 is_local_host 的兜底规则覆盖。
LOOPBACK_HOSTS = {"localhost", "localhost.localdomain", "::1", "0.0.0.0"}
INTERNAL_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa", ".localhost", ".svc")


def host_of(url: str | None) -> str:
    """取出主机名。允许调用方只写 ``127.0.0.1:8080/v1`` 这种省略协议的写法。"""
    if not url:
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        if "://" not in raw:
            raw = f"http://{raw}"
        return (urlsplit(raw).hostname or "").strip("[]").lower()
    except ValueError:
        return ""


def _is_private_ipv4(host: str) -> bool:
    parts = host.split(".")
    if len(parts) != 4 or not all(part.isdigit() for part in parts):
        return False
    octets = [int(part) for part in parts]
    if any(octet > 255 for octet in octets):
        return False
    first, second = octets[0], octets[1]
    return (
        first in (10, 127)
        or (first == 192 and second == 168)
        or (first == 172 and 16 <= second <= 31)
        # 169.254/16 链路本地；100.64/10 运营商 NAT 与 Tailscale 组网段。
        or (first == 169 and second == 254)
        or (first == 100 and 64 <= second <= 127)
    )


def is_local_host(host: str) -> bool:
    if not host:
        return False
    if host in LOOPBACK_HOSTS:
        return True
    if host.endswith(INTERNAL_SUFFIXES):
        return True
    if _is_private_ipv4(host):
        return True
    if ":" in host:
        # IPv6：fe80::/10 链路本地、fc00::/7 唯一本地地址。
        return host.startswith(("fe80", "fc", "fd"))
    # 不带点的单段主机名：Docker 服务名、局域网主机名（ollama、gpu-node-1）。
    return "." not in host


def is_local_endpoint(url: str | None) -> bool:
    """整个地址是否指向本机或内网。空地址不算本地（未配置就是未配置）。"""
    host = host_of(url)
    return bool(host) and is_local_host(host)


def location_of(url: str | None) -> str:
    """能力接口用的位置标签：``local`` / ``cloud`` / ``unset``。"""
    if not (url or "").strip():
        return "unset"
    return "local" if is_local_endpoint(url) else "cloud"


def blocked(url: str | None, *, local_only: bool) -> bool:
    """``LOCAL_ONLY=true`` 时，公网地址一律不发请求。

    未配置地址不在这里拦——那是「没开这个能力」，与「不许出网」是两件事，
    调用方要给出不同的说明。
    """
    return local_only and location_of(url) == "cloud"
