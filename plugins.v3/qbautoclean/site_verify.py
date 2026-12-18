"""站点单种详情页 H&R 识别与满期前站方 H&R 状态核验（fail-closed / 零额外依赖）。

能力边界与安全原则：
1. 严格同站与防 Cookie 外泄：
   - 目标 URL 必须归属可信站点域名（绝不把输入 page_url 自身主机加入允许列表）；
   - 校验 scheme/host/port 并禁止跨站重定向（手动最多跟随 3 跳严格同站重定向，响应 final_url 二次核验）；
2. 入库单种详情页核验（`verify_detail_page`）：
   - 仅在 `DownloadAdded` 时按需请求 1 次事件自带的 `page_url`（如 `details.php?id=...`），绝不扫列表；
   - 严格隔离主体区域（H1 + 基本信息/下载/H&R/副标题/标签行），排除顶部导航栏 `H&R:` 链接和简介 NFO；
   - 精确识别 `H&R: 5day` / `3day`、任意元素的 `circle-text`（`h3`/`h5`/`hr`）及标准 NexusPHP `img.hitandrun` / `H&R` 行；
   - 遇到登录页、CF/反爬挑战页、跨站跳转、超时、非 200 或非种子页一律返回 `error`（fail-closed）；
3. 满期清理前站方 H&R 状态核验（`verify_before_clean`）：
   - 仅在本地 `seeding_time` 已满足要求+安全缓冲、准备删除前触发，站级缓存按 `(origin, mode, cred_fingerprint)` 隔离并加锁；
   - `myhr.php` 对 `hrtype=1`（考核中）与 `hrtype=2`（已达标）均执行有界分页，只要 `hrtype=1` 未完整覆盖一律阻断；
   - `hnr.php` 仅在页面明确包含站方“无 H&R”文案（且无未解析表格数据行）或合法 H&R 表格完整覆盖且无后续分页时才可判定清白；
   - 缺少 `torrent_id`、页面异常、分页未覆盖或解析不确定时一律返回 `blocked`（fail-closed）。
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import threading
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

from .hr_rules import (
    domain_matches,
    extract_hostname,
    normalize_pattern,
    parse_duration_hours,
)

# 站方 H&R 状态页查询结果缓存时长（秒）：30 分钟内同站同账号共用 1 次请求
SITE_HR_CACHE_TTL_SECONDS = 1800.0
# 详情页与状态页单次请求超时（秒）
DEFAULT_HTTP_TIMEOUT_SECONDS = 15.0
# myhr.php 考核中/已达标页最多跟随翻页数（礼貌限频，超出仍有分页则 fail-closed）
MAX_MYHR_PAGES = 3
# 手动跟随同站重定向最大跳数
MAX_SAME_ORIGIN_REDIRECTS = 3

_VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

_ANTI_BOT_MARKERS = (
    "just a moment",
    "cf-browser-verification",
    "challenge-platform",
    "attention required! | cloudflare",
    "cf-turnstile",
    "checking your browser",
    "verify you are human",
)

_LOGIN_TEXT_MARKERS = (
    "您还未登录",
    "请先登录",
    "not logged in",
    "login required",
)

_DETAIL_META_ROWHEADS = (
    "基本信息",
    "basic info",
    "h&r",
    "hr",
    "考核",
    "下载",
    "download",
    "副标题",
    "subtitle",
    "small description",
    "标签",
    "tags",
    "促销",
)

_NEGATIVE_HR_VALUES = {
    "无", "否", "不", "不考核", "关闭", "免", "免费", "免hr", "免h&r",
    "no", "none", "false", "0", "0day", "0d", "0h", "off", "-", "--", "n/a",
}

_HNR_EMPTY_EXPLICIT_MARKERS = (
    "no hit and runs",
    "当前没有h&r",
    "当前没有 h&r",
    "没有h&r",
    "暂无h&r",
    "森马都没有找到",
    "什么都没有找到",
)

_HNR_TABLE_HEADERS = ("种子", "种子名称", "torrent", "做种", "保种", "状态", "剩余", "hr编号", "h&r")

_DETAIL_ID_RE = re.compile(r"(?:^|/)details\.php\?[^#]*\bid=(\d+)", re.IGNORECASE)
_HNR_LINK_RE = re.compile(r"(?:^|/)(hnr|myhr)\.php(?:\?[^#\"']*)?", re.IGNORECASE)
_HR_KEYVAL_RE = re.compile(
    r"(?i)(?:^|[\s\u00a0|｜;；])H\s*&?\s*R\s*[:：]\s*([^\s\u00a0<|｜;；]{1,30})"
)
_HR_BADGE_DAY_RE = re.compile(r"(?i)^h(\d{1,2})$")
_NEXT_PAGE_TEXTS = ("下一页", "next", "»", ">>")


@dataclass
class _DomNode:
    tag: str
    attrs: Dict[str, str] = field(default_factory=dict)
    contents: List[Any] = field(default_factory=list)  # 严格按文档顺序混排 _DomNode 与 str
    parent: Optional["_DomNode"] = None

    @property
    def children(self) -> List["_DomNode"]:
        return [item for item in self.contents if isinstance(item, _DomNode)]

    @property
    def classes(self) -> Set[str]:
        raw = self.attrs.get("class") or ""
        return {part.strip().lower() for part in raw.split() if part.strip()}

    def get_text(self, sep: str = " ") -> str:
        parts: List[str] = []

        def _collect(node: _DomNode) -> None:
            for item in node.contents:
                if isinstance(item, str):
                    cleaned = item.strip()
                    if cleaned:
                        parts.append(cleaned)
                elif isinstance(item, _DomNode):
                    if item.tag in ("script", "style"):
                        continue
                    _collect(item)

        _collect(self)
        return sep.join(parts)

    def walk(self) -> Iterable["_DomNode"]:
        yield self
        for item in self.contents:
            if isinstance(item, _DomNode):
                yield from item.walk()


class _MiniDOMBuilder(HTMLParser):
    """零依赖轻量 HTML DOM 构建器，容忍 PT 站点常见的非严格嵌套标签并严格保留文档顺序。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _DomNode(tag="#document")
        self._stack: List[_DomNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        node = _DomNode(tag=tag_l, attrs=attr_map, parent=self._stack[-1])
        self._stack[-1].contents.append(node)
        if tag_l not in _VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        node = _DomNode(tag=tag_l, attrs=attr_map, parent=self._stack[-1])
        self._stack[-1].contents.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag_l:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].contents.append(data)


def _parse_html(html: str) -> _DomNode:
    builder = _MiniDOMBuilder()
    builder.feed(html or "")
    builder.close()
    return builder.root


@dataclass(frozen=True)
class DetailHRResult:
    """单种详情页 H&R 核验结果。"""

    status: str  # "hr" | "non_hr" | "error"
    is_hr: Optional[bool]
    seed_hours: Optional[float] = None
    marker: str = ""
    reason: str = ""
    hr_page_mode: str = ""  # "hnr" | "myhr" | ""（仅保存查询模式，绝不持久化含 userid 的原始 href）


@dataclass(frozen=True)
class SiteHRCheckResult:
    """清理前站方 H&R 状态页核验结果。"""

    status: str  # "passed" | "inspecting" | "unconfirmed" | "error"
    allow_delete: bool
    reason: str = ""


@dataclass
class _CachedSiteHRPage:
    fetched_at: float
    mode: str  # "myhr" | "hnr" | "error"
    inspecting_ids: Set[str] = field(default_factory=set)
    passed_ids: Set[str] = field(default_factory=set)
    inspecting_has_more: bool = False
    passed_has_more: bool = False
    error_reason: str = ""


def extract_torrent_id_from_url(page_url: str) -> str:
    """从种子详情页 URL 提取纯数字 torrent_id（如 details.php?id=161164 -> '161164'）。"""
    text = str(page_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text)
    except ValueError:
        return ""
    if "userdetails.php" in (parsed.path or "").lower():
        return ""
    qs = parse_qs(parsed.query)
    raw_ids = qs.get("id") or []
    for raw in raw_ids:
        val = str(raw or "").strip()
        if val.isdigit():
            return val
    return ""


def sanitize_detail_page_url(page_url: str) -> str:
    """脱敏种子详情页 URL：仅保留 scheme://netloc/details.php?id=<tid>，去除 passkey/userid 等多余参数。"""
    origin = extract_site_origin(page_url)
    tid = extract_torrent_id_from_url(page_url)
    if not origin or not tid:
        return ""
    try:
        parsed = urlparse(page_url)
    except ValueError:
        return ""
    path = parsed.path or "/details.php"
    if not path.startswith("/"):
        path = "/" + path
    return f"{origin}{path}?id={tid}"


def _normalized_port(scheme: str, port: Optional[int]) -> Optional[int]:
    if port is not None:
        return port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def extract_site_origin(url: str) -> str:
    """提取合法的公网 http(s) 站点 origin（拒绝非 http(s)、非法端口与回环/内网地址）。"""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parsed = urlparse(text)
        port = parsed.port
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "127.0.0.1", "::1"):
        return ""
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return ""
    except ValueError:
        pass
    if not parsed.netloc or parsed.username or parsed.password:
        return ""
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def is_safe_same_site_url(
    url: str,
    allowed_domains: Sequence[str],
    *,
    expected_scheme: str = "",
    expected_port: Optional[int] = None,
) -> bool:
    """严格校验目标 URL 为公网 http(s) 且主机/协议/端口归属可信站点（防 SSRF/跨站泄漏 Cookie）。"""
    origin = extract_site_origin(url)
    if not origin:
        return False
    try:
        parsed = urlparse(url)
        port = _normalized_port(parsed.scheme.lower(), parsed.port)
    except ValueError:
        return False
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False

    if expected_scheme and scheme != expected_scheme.lower():
        return False
    if expected_port is not None:
        if port != expected_port:
            return False
    else:
        # 未明确配置自定义端口时，只允许标准 HTTP/HTTPS 端口
        if port not in (80, 443):
            return False

    cleaned = [normalize_pattern(d) for d in allowed_domains if normalize_pattern(d)]
    if not cleaned:
        return False
    return any(domain_matches(host, dom) for dom in cleaned)


def _detect_invalid_page(status_code: int, final_url: str, html: str) -> Optional[str]:
    """检测登录跳转、CF/反爬挑战页或非 200 响应，返回错误原因或 None。"""
    if status_code != 200:
        return f"站点返回 HTTP {status_code}"
    text = (html or "").strip()
    if len(text) < 200:
        return "站点返回页面过短"

    final_low = str(final_url or "").lower()
    if any(k in final_low for k in ("login.php", "takelogin.php", "/login")):
        return "Cookie 已失效（跳转登录页）"

    sample_low = text[:8000].lower()
    for marker in _ANTI_BOT_MARKERS:
        if marker in sample_low:
            return "触发站点反爬/验证页面，保守跳过"

    if 'name="username"' in sample_low and 'name="password"' in sample_low and "details.php" not in sample_low:
        return "站点返回登录表单（Cookie 可能失效）"
    for marker in _LOGIN_TEXT_MARKERS:
        if marker in sample_low:
            return "站点提示未登录"
    return None


def _detect_hr_page_mode(doc: _DomNode) -> str:
    """从页面导航栏探测站点 H&R 页面类型（仅返回 'hnr' 或 'myhr'，绝不返回带 userid 的原始链接）。"""
    found_myhr = False
    for node in doc.walk():
        if node.tag != "a":
            continue
        href = (node.attrs.get("href") or "").strip()
        if not href:
            continue
        match = _HNR_LINK_RE.search(href)
        if not match:
            continue
        kind = match.group(1).lower()
        if kind == "hnr":
            return "hnr"
        if kind == "myhr":
            found_myhr = True
    return "myhr" if found_myhr else ""


def _is_descendant_of_nav(node: _DomNode) -> bool:
    """判断节点是否位于顶部用户信息栏/导航菜单内（避免误把导航栏 'H&R:' 当成种子 H&R）。"""
    cur = node.parent
    while cur is not None:
        node_id = (cur.attrs.get("id") or "").lower()
        if node_id in ("info_block", "nav", "menu", "mainmenu"):
            return True
        if cur.classes & {"head", "menu", "mainmenu"}:
            return True
        cur = cur.parent
    return False


def _parse_hr_value_hours(val: str) -> Tuple[bool, Optional[float]]:
    """解析详情页 `H&R: <value>` 字段，返回 `(is_hr, seed_hours)`。"""
    cleaned = str(val or "").strip()
    if not cleaned:
        return False, None
    low = cleaned.lower().strip("()[]（）【】")
    if low in _NEGATIVE_HR_VALUES:
        return False, None
    hours = parse_duration_hours(low)
    if hours is not None:
        if hours <= 0:
            return False, None
        return True, hours
    badge_m = _HR_BADGE_DAY_RE.match(low)
    if badge_m:
        days = int(badge_m.group(1))
        if days > 0:
            return True, float(days * 24)
    dur_m = re.search(r"(\d+(?:\.\d+)?)\s*(day|days|d|天|hour|hours|hr|hrs|h|小时)", low, re.IGNORECASE)
    if dur_m:
        hours2 = parse_duration_hours(dur_m.group(0))
        if hours2 is not None and hours2 > 0:
            return True, hours2
    return True, None


def _check_node_for_hr_marker(node: _DomNode) -> Optional[Tuple[str, Optional[float]]]:
    """检查单个详情主体节点（非导航栏）是否包含明确 H&R 标记（不限定标签名）。"""
    for el in node.walk():
        if el.tag == "img":
            cls = el.classes
            alt = (el.attrs.get("alt") or "").strip().lower()
            title = (el.attrs.get("title") or "").strip().lower()
            src = (el.attrs.get("src") or "").strip().lower()
            if (
                any("hitandrun" in c or c in ("hr", "h_r", "hnr") for c in cls)
                or "hit and run" in alt
                or "hitandrun" in alt
                or alt in ("h&r", "hr")
                or "h&r" in title
                or "hit and run" in title
                or "hitandrun" in src
            ):
                dur_m = re.search(r"(\d+(?:\.\d+)?)\s*(day|days|d|天|hour|hours|hr|hrs|h|小时)", title + " " + alt, re.I)
                hrs = parse_duration_hours(dur_m.group(0)) if dur_m else None
                return f"图标({title or alt or 'hitandrun'})", hrs

        if el.tag not in ("#document", "script", "style", "table", "tr", "td", "tbody"):
            cls = el.classes
            el_text = el.get_text(" ").strip()
            el_low = el_text.lower()
            if "circle-text" in cls:
                m_badge = _HR_BADGE_DAY_RE.match(el_low)
                if m_badge:
                    days = int(m_badge.group(1))
                    return f"徽章({el_text})", float(days * 24) if days > 0 else None
                if el_low in ("hr", "h&r"):
                    return f"徽章({el_text})", None
            if any(c in ("hitandrun", "tag-hr", "hr-tag", "badge-hr") or "hitandrun" in c for c in cls):
                if el_low not in _NEGATIVE_HR_VALUES:
                    _, hrs = _parse_hr_value_hours(el_text)
                    return f"标签({el_text or 'H&R'})", hrs
    return None


def parse_detail_page_hr(
    html: str,
    *,
    status_code: int = 200,
    final_url: str = "",
    torrent_id: str = "",
) -> DetailHRResult:
    """解析 NexusPHP / 彩虹岛种子详情页 HTML，返回三态判定（hr / non_hr / error）。"""
    invalid_reason = _detect_invalid_page(status_code, final_url, html)
    if invalid_reason:
        return DetailHRResult(status="error", is_hr=None, reason=invalid_reason)

    doc = _parse_html(html)
    hr_page_mode = _detect_hr_page_mode(doc)

    outer = None
    for node in doc.walk():
        if node.tag == "table" and (node.attrs.get("id") or "").lower() == "outer":
            outer = node
            break
    scope = outer or doc

    has_download_link = False
    has_detail_rowhead = False
    h1_nodes: List[_DomNode] = []
    meta_rows: List[Tuple[str, _DomNode]] = []

    for node in scope.walk():
        if _is_descendant_of_nav(node):
            continue
        if node.tag == "h1":
            h1_nodes.append(node)
        elif node.tag == "a":
            href = (node.attrs.get("href") or "").lower()
            if "download.php?id=" in href:
                if not torrent_id or f"id={torrent_id}" in href:
                    has_download_link = True
        elif node.tag == "tr":
            direct_tds = [c for c in node.children if c.tag == "td"]
            if len(direct_tds) >= 2 and "rowhead" in direct_tds[0].classes and "rowfollow" in direct_tds[1].classes:
                head_text = direct_tds[0].get_text(" ").strip()
                head_low = head_text.lower()
                if any(k in head_low for k in ("基本信息", "basic info", "下载", "download", "副标题", "subtitle")):
                    has_detail_rowhead = True
                if any(k in head_low for k in _DETAIL_META_ROWHEADS):
                    meta_rows.append((head_text, direct_tds[1]))

    if not has_download_link and not has_detail_rowhead:
        return DetailHRResult(
            status="error",
            is_hr=None,
            reason="页面缺少种子详情结构（可能种子已删或非标准详情页）",
            hr_page_mode=hr_page_mode,
        )

    for h1 in h1_nodes:
        hit = _check_node_for_hr_marker(h1)
        if hit:
            marker, hrs = hit
            return DetailHRResult(
                status="hr",
                is_hr=True,
                seed_hours=hrs,
                marker=marker,
                reason=f"详情页标题命中 {marker}",
                hr_page_mode=hr_page_mode,
            )

    for head_text, rf_node in meta_rows:
        head_low = head_text.lower()

        if head_low in ("h&r", "hr", "h&r:", "hr:") or "h&r" in head_low:
            val_text = rf_node.get_text(" ").strip()
            is_hr_val, hrs = _parse_hr_value_hours(val_text)
            if is_hr_val:
                return DetailHRResult(
                    status="hr",
                    is_hr=True,
                    seed_hours=hrs,
                    marker=f"H&R行({val_text[:24]})",
                    reason=f"详情页[{head_text}]命中 {val_text[:24]}",
                    hr_page_mode=hr_page_mode,
                )
            continue

        hit = _check_node_for_hr_marker(rf_node)
        if hit:
            marker, hrs = hit
            return DetailHRResult(
                status="hr",
                is_hr=True,
                seed_hours=hrs,
                marker=marker,
                reason=f"详情页[{head_text}]命中 {marker}",
                hr_page_mode=hr_page_mode,
            )

        if any(k in head_low for k in ("基本信息", "basic info", "标签", "tags")):
            row_text = rf_node.get_text(" ")
            kv_match = _HR_KEYVAL_RE.search(row_text)
            if kv_match:
                raw_val = kv_match.group(1).strip()
                is_hr_val, hrs = _parse_hr_value_hours(raw_val)
                if is_hr_val:
                    return DetailHRResult(
                        status="hr",
                        is_hr=True,
                        seed_hours=hrs,
                        marker=f"H&R:{raw_val}",
                        reason=f"详情页[{head_text}]命中 H&R:{raw_val}",
                        hr_page_mode=hr_page_mode,
                    )

    return DetailHRResult(
        status="non_hr",
        is_hr=False,
        seed_hours=None,
        marker="",
        reason="详情页已核验无 H&R 标记",
        hr_page_mode=hr_page_mode,
    )


def _has_pagination_beyond(href: str, rel: str, link_text: str, current_page: int, page_kind: str) -> bool:
    """综合检测下一页链接（支持 rel=next、中文/英文文案及 page=/p= 数字分页）。"""
    href_low = href.lower()
    if rel.lower() == "next":
        return True
    txt_low = link_text.lower()
    if any(tok in txt_low for tok in _NEXT_PAGE_TEXTS) and (
        "myhr.php" in href_low or "hnr.php" in href_low or "page=" in href_low or "p=" in href_low
    ):
        return True
    if f"{page_kind}.php" in href_low or "page=" in href_low or "p=" in href_low:
        try:
            qs = parse_qs(urlparse(href).query)
        except ValueError:
            qs = {}
        for key in ("page", "p"):
            for raw in qs.get(key) or ():
                if str(raw).isdigit() and int(raw) > current_page:
                    return True
    return False


def _extract_table_torrent_ids_and_paging(
    doc: _DomNode,
    page_kind: str,
    *,
    current_page: int = 0,
) -> Tuple[bool, Set[str], bool]:
    """严格解析 myhr.php 或 hnr.php 的 `(page_valid, torrent_ids, has_next_page)`。

    对 `hnr` 页面采取严格证明原则：
    - 若存在明确 H&R 表格且至少解析出 1 个种子 ID，视为有效活跃列表；
    - 若无种子 ID，必须同时满足「命中明确站方无 H&R 声明」且「不存在含未解析数据行的 H&R 表格」，否则视为无效/未确认。
    """
    outer = None
    for node in doc.walk():
        if node.tag == "table" and (node.attrs.get("id") or "").lower() == "outer":
            outer = node
            break
    scope = outer or doc

    ids: Set[str] = set()
    has_next = False
    for node in scope.walk():
        if _is_descendant_of_nav(node):
            continue
        if node.tag == "a":
            href = (node.attrs.get("href") or "").strip()
            rel = (node.attrs.get("rel") or "").strip()
            txt = node.get_text(" ").strip()
            if href:
                m_det = _DETAIL_ID_RE.search(href)
                if m_det:
                    ids.add(m_det.group(1))
                if _has_pagination_beyond(href, rel, txt, current_page, page_kind):
                    has_next = True

    scope_text = scope.get_text(" ")
    scope_low = scope_text.lower()

    if page_kind == "myhr":
        has_myhr_header = any(k in scope_text for k in ("HR编号", "还需做种时间", "剩余达标时间", "种子名称"))
        page_valid = bool(has_myhr_header or ids)
        return page_valid, ids, has_next

    # page_kind == "hnr"
    has_explicit_empty = any(marker in scope_low for marker in _HNR_EMPTY_EXPLICIT_MARKERS)

    # 检查是否存在含数据行的 H&R 表格（若有表有数据行但未提取出任何 details.php?id=，必须 fail-closed）
    has_hr_table = False
    has_unparsed_data_rows = False
    for tbl in scope.walk():
        if tbl.tag != "table" or tbl is outer or _is_descendant_of_nav(tbl):
            continue
        direct_rows: List[_DomNode] = []
        for child in tbl.children:
            if child.tag == "tr":
                direct_rows.append(child)
            elif child.tag in ("thead", "tbody"):
                direct_rows.extend([r for r in child.children if r.tag == "tr"])
        if not direct_rows:
            continue
        header_cells = [c.get_text(" ").strip().lower() for c in direct_rows[0].children if c.tag in ("td", "th")]
        if len(header_cells) >= 2 and any(
            any(tok in cell for tok in _HNR_TABLE_HEADERS) for cell in header_cells
        ):
            has_hr_table = True
            for data_row in direct_rows[1:]:
                row_text = data_row.get_text(" ").strip().lower()
                if not row_text or any(m in row_text for m in _HNR_EMPTY_EXPLICIT_MARKERS):
                    continue
                row_has_id = any(
                    el.tag == "a" and _DETAIL_ID_RE.search(el.attrs.get("href") or "")
                    for el in data_row.walk()
                )
                if not row_has_id:
                    has_unparsed_data_rows = True

    if has_unparsed_data_rows:
        return False, ids, has_next
    if ids:
        return True, ids, has_next
    if has_explicit_empty:
        return True, ids, has_next
    if has_hr_table:
        # 只有空表头但既无 ID 也无站方明确的“无 H&R”声明 → 不确定，fail-closed
        return False, ids, has_next
    return False, ids, has_next


def _cred_fingerprint(creds: Dict[str, Any]) -> str:
    raw = f"{creds.get('cookie') or ''}|{creds.get('ua') or ''}|{bool(creds.get('proxy'))}"
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]


def _extract_hnr_id_href(doc: _DomNode) -> str:
    """仅在内存态从同站导航栏提取纯数字参数的 hnr.php?id=<digits>（绝不落盘或打印）。"""
    for node in doc.walk():
        if node.tag != "a":
            continue
        href = (node.attrs.get("href") or "").strip()
        if re.fullmatch(r"/?hnr\.php\?id=\d+", href, re.I):
            return href
    return ""


class SiteHRVerifier:
    """站点 H&R 核验器（严格同站校验、无跨站重定向、按凭据指纹隔离的线程安全缓存）。"""

    def __init__(
        self,
        *,
        site_loader: Optional[Callable[[str, str], Optional[Dict[str, Any]]]] = None,
        http_get: Optional[Callable[[str, Dict[str, Any]], Tuple[int, str, str]]] = None,
        cache_ttl_seconds: float = SITE_HR_CACHE_TTL_SECONDS,
    ) -> None:
        self._site_loader = site_loader
        self._http_get = http_get
        self._cache_ttl = max(60.0, float(cache_ttl_seconds))
        self._status_cache: Dict[Tuple[str, str, str], _CachedSiteHRPage] = {}
        self._cache_lock = threading.Lock()

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._status_cache.clear()

    def _trusted_site_scope(
        self,
        *,
        site_domain: str,
        site_name: str,
        cookie: str = "",
        ua: str = "",
        use_proxy: Optional[bool] = None,
    ) -> Tuple[Optional[Dict[str, Any]], List[str], str, Optional[int]]:
        """解析可信站点凭据与严格同站校验约束 `(creds, allowed_domains, expected_scheme, expected_port)`。"""
        creds = self._resolve_credentials(
            site_domain=site_domain,
            site_name=site_name,
            cookie=cookie,
            ua=ua,
            use_proxy=use_proxy,
        )
        if not creds or not creds.get("cookie"):
            return None, [], "", None

        allowed: List[str] = []
        expected_scheme = ""
        expected_port: Optional[int] = None

        trusted_url = str(creds.get("url") or "").strip()
        if trusted_url:
            trusted_origin = extract_site_origin(trusted_url)
            if trusted_origin:
                p = urlparse(trusted_origin)
                expected_scheme = p.scheme.lower()
                expected_port = _normalized_port(expected_scheme, p.port)
                if p.hostname:
                    allowed.append(p.hostname.lower())

        dom_norm = normalize_pattern(site_domain)
        if dom_norm and dom_norm not in allowed:
            allowed.append(dom_norm)

        return creds, allowed, expected_scheme, expected_port

    def verify_detail_page(
        self,
        *,
        page_url: str,
        site_domain: str,
        site_name: str = "",
        cookie: str = "",
        ua: str = "",
        use_proxy: Optional[bool] = None,
    ) -> DetailHRResult:
        """核验单颗种子的详情页是否带 H&R 标记（严格同站校验 + 响应 final_url 二次核验）。"""
        if not page_url:
            return DetailHRResult(status="error", is_hr=None, reason="缺少种子详情页链接(page_url)")

        creds, allowed, expected_scheme, expected_port = self._trusted_site_scope(
            site_domain=site_domain,
            site_name=site_name,
            cookie=cookie,
            ua=ua,
            use_proxy=use_proxy,
        )
        if not creds:
            return DetailHRResult(status="error", is_hr=None, reason="未获取到该站有效 Cookie，保守跳过")

        # 绝不把 page_url 自身主机塞进 allowed；必须归属可信站点域名
        if not allowed or not is_safe_same_site_url(
            page_url,
            allowed,
            expected_scheme=expected_scheme,
            expected_port=expected_port,
        ):
            return DetailHRResult(status="error", is_hr=None, reason="详情页 URL 不归属可信站点域名或端口异常，已拒绝发送 Cookie")

        torrent_id = extract_torrent_id_from_url(page_url)
        try:
            status_code, final_url, html = self._do_same_site_get(
                page_url,
                creds,
                allowed_domains=allowed,
                expected_scheme=expected_scheme,
                expected_port=expected_port,
            )
        except Exception as err:
            return DetailHRResult(status="error", is_hr=None, reason=f"请求种子详情页失败：{err}")

        if not is_safe_same_site_url(
            final_url or page_url,
            allowed,
            expected_scheme=expected_scheme,
            expected_port=expected_port,
        ):
            return DetailHRResult(status="error", is_hr=None, reason="详情页发生跨站跳转，保守跳过")

        return parse_detail_page_hr(
            html,
            status_code=status_code,
            final_url=final_url,
            torrent_id=torrent_id,
        )

    def verify_before_clean(
        self,
        *,
        torrent_id: str,
        site_domain: str,
        site_name: str = "",
        hr_page_mode: str = "",
        now: Optional[float] = None,
    ) -> SiteHRCheckResult:
        """满期清理前核验站方 H&R 状态页（线程安全、按凭据指纹隔离缓存、严格同站与分页阻断）。"""
        tid = str(torrent_id or "").strip()
        if not tid or not tid.isdigit():
            return SiteHRCheckResult(
                status="unconfirmed",
                allow_delete=False,
                reason="缺少种子 ID（torrent_id），无法核验站方 H&R 状态，保守跳过",
            )

        domain_key = normalize_pattern(site_domain)
        creds, allowed, expected_scheme, expected_port = self._trusted_site_scope(
            site_domain=domain_key,
            site_name=site_name,
        )
        if not creds:
            return SiteHRCheckResult(
                status="error",
                allow_delete=False,
                reason="未获取到该站 Cookie/配置，无法核验站方 H&R 状态",
            )

        origin = extract_site_origin(str(creds.get("url") or (f"https://{domain_key}" if domain_key else "")))
        if not origin or not allowed:
            return SiteHRCheckResult(
                status="error",
                allow_delete=False,
                reason="站点 URL 无效，无法核验站方 H&R 状态",
            )

        mode_hint = str(hr_page_mode or "").strip().lower()
        if mode_hint not in ("hnr", "myhr"):
            mode_hint = "auto"
        cache_key = (origin, mode_hint, _cred_fingerprint(creds))
        now_ts = time.time() if now is None else now

        with self._cache_lock:
            cached = self._status_cache.get(cache_key)
            if cached is not None and (now_ts - cached.fetched_at) >= self._cache_ttl:
                cached = None

        if cached is None:
            fetched = self._fetch_site_hr_page(
                origin=origin,
                creds=creds,
                allowed_domains=allowed,
                expected_scheme=expected_scheme,
                expected_port=expected_port,
                mode_hint=mode_hint,
                now=now_ts,
            )
            with self._cache_lock:
                self._status_cache[cache_key] = fetched
            cached = fetched

        if cached.mode == "error":
            return SiteHRCheckResult(
                status="error",
                allow_delete=False,
                reason=f"站方 H&R 状态页核验失败：{cached.error_reason}",
            )

        if tid in cached.inspecting_ids:
            return SiteHRCheckResult(
                status="inspecting",
                allow_delete=False,
                reason=f"站方 H&R 状态页显示种子 #{tid} 仍在考核中，拦截删除",
            )

        if cached.inspecting_has_more:
            return SiteHRCheckResult(
                status="unconfirmed",
                allow_delete=False,
                reason="站方 H&R 考核中列表存在未覆盖的后续分页，无法确认种子已结束考核，保守跳过",
            )

        if cached.mode == "myhr":
            if tid in cached.passed_ids:
                return SiteHRCheckResult(
                    status="passed",
                    allow_delete=True,
                    reason=f"站方 myhr.php 已确认种子 #{tid} 达标",
                )
            return SiteHRCheckResult(
                status="unconfirmed",
                allow_delete=False,
                reason=f"站方 myhr.php 已达标列表未确认到种子 #{tid}，保守跳过",
            )

        return SiteHRCheckResult(
            status="passed",
            allow_delete=True,
            reason=f"站方 hnr.php 有效返回且种子 #{tid} 不在活跃未达标列表中（已满足本地做种时长）",
        )

    def _fetch_site_hr_page(
        self,
        *,
        origin: str,
        creds: Dict[str, Any],
        allowed_domains: Sequence[str],
        expected_scheme: str,
        expected_port: Optional[int],
        mode_hint: str,
        now: float,
    ) -> _CachedSiteHRPage:
        """探测并抓取站方 H&R 状态页（myhr.php 双列表完整分页，或 hnr.php 严格校验）。"""
        if mode_hint == "hnr":
            return self._fetch_hnr_active_page(
                f"{origin}/hnr.php",
                creds=creds,
                allowed_domains=allowed_domains,
                expected_scheme=expected_scheme,
                expected_port=expected_port,
                now=now,
            )

        # 1. 抓取 myhr.php?hrtype=1（考核中列表，有界分页遍历）
        inspecting_ids: Set[str] = set()
        has_more1 = False
        for page_idx in range(MAX_MYHR_PAGES):
            url1 = f"{origin}/myhr.php?hrtype=1" if page_idx == 0 else f"{origin}/myhr.php?hrtype=1&page={page_idx}"
            try:
                code1, final1, html1 = self._do_same_site_get(
                    url1,
                    creds,
                    allowed_domains=allowed_domains,
                    expected_scheme=expected_scheme,
                    expected_port=expected_port,
                )
            except Exception as err:
                if page_idx == 0:
                    return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason=str(err))
                has_more1 = True
                break

            if page_idx == 0 and code1 == 404:
                return self._fetch_hnr_active_page(
                    f"{origin}/hnr.php",
                    creds=creds,
                    allowed_domains=allowed_domains,
                    expected_scheme=expected_scheme,
                    expected_port=expected_port,
                    now=now,
                )

            if not is_safe_same_site_url(
                final1 or url1,
                allowed_domains,
                expected_scheme=expected_scheme,
                expected_port=expected_port,
            ):
                return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason="myhr.php 发生跨站跳转")

            inv1 = _detect_invalid_page(code1, final1, html1)
            if inv1:
                if page_idx == 0:
                    return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason=inv1)
                has_more1 = True
                break

            doc1 = _parse_html(html1)
            valid1, page_ids1, next1 = _extract_table_torrent_ids_and_paging(doc1, "myhr", current_page=page_idx)
            if not valid1:
                if page_idx == 0:
                    if _detect_hr_page_mode(doc1) == "hnr":
                        return self._fetch_hnr_active_page(
                            f"{origin}/hnr.php",
                            creds=creds,
                            allowed_domains=allowed_domains,
                            expected_scheme=expected_scheme,
                            expected_port=expected_port,
                            now=now,
                        )
                    return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason="myhr.php 页面结构无法识别")
                has_more1 = True
                break

            inspecting_ids.update(page_ids1)
            has_more1 = next1
            if not next1:
                break

        # 2. 抓取 myhr.php?hrtype=2（已达标列表，最多查 MAX_MYHR_PAGES 页）
        passed_ids: Set[str] = set()
        has_more2 = False
        for page_idx in range(MAX_MYHR_PAGES):
            url2 = f"{origin}/myhr.php?hrtype=2" if page_idx == 0 else f"{origin}/myhr.php?hrtype=2&page={page_idx}"
            try:
                code2, final2, html2 = self._do_same_site_get(
                    url2,
                    creds,
                    allowed_domains=allowed_domains,
                    expected_scheme=expected_scheme,
                    expected_port=expected_port,
                )
            except Exception as err:
                if page_idx == 0:
                    return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason=str(err))
                has_more2 = True
                break

            if not is_safe_same_site_url(
                final2 or url2,
                allowed_domains,
                expected_scheme=expected_scheme,
                expected_port=expected_port,
            ):
                return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason="myhr.php(已达标)发生跨站跳转")

            inv2 = _detect_invalid_page(code2, final2, html2)
            if inv2:
                if page_idx == 0:
                    return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason=inv2)
                has_more2 = True
                break

            doc2 = _parse_html(html2)
            valid2, page_ids2, next2 = _extract_table_torrent_ids_and_paging(doc2, "myhr", current_page=page_idx)
            if not valid2:
                if page_idx == 0:
                    return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason="myhr.php(已达标)结构无法识别")
                has_more2 = True
                break

            passed_ids.update(page_ids2)
            has_more2 = next2
            if not next2:
                break

        return _CachedSiteHRPage(
            fetched_at=now,
            mode="myhr",
            inspecting_ids=inspecting_ids,
            passed_ids=passed_ids,
            inspecting_has_more=has_more1,
            passed_has_more=has_more2,
        )

    def _fetch_hnr_active_page(
        self,
        url: str,
        *,
        creds: Dict[str, Any],
        allowed_domains: Sequence[str],
        expected_scheme: str,
        expected_port: Optional[int],
        now: float,
        _allow_nav_retry: bool = True,
    ) -> _CachedSiteHRPage:
        try:
            code, final, html = self._do_same_site_get(
                url,
                creds,
                allowed_domains=allowed_domains,
                expected_scheme=expected_scheme,
                expected_port=expected_port,
            )
        except Exception as err:
            return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason=str(err))

        if not is_safe_same_site_url(
            final or url,
            allowed_domains,
            expected_scheme=expected_scheme,
            expected_port=expected_port,
        ):
            return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason="hnr.php 发生跨站跳转")

        inv = _detect_invalid_page(code, final, html)
        if inv:
            return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason=inv)

        doc = _parse_html(html)
        valid, active_ids, has_more = _extract_table_torrent_ids_and_paging(doc, "hnr", current_page=0)
        if not valid:
            # 部分站点无参访问 /hnr.php 会提示“您无权访问此页面”，需携带导航栏中的 hnr.php?id=<digits>；
            # 仅在当前内存会话内跟随 1 次同站链接，绝不落盘或记录用户 ID。
            if _allow_nav_retry:
                nav_href = _extract_hnr_id_href(doc)
                if nav_href:
                    retry_url = urljoin(final or url, nav_href)
                    if retry_url != url and is_safe_same_site_url(
                        retry_url,
                        allowed_domains,
                        expected_scheme=expected_scheme,
                        expected_port=expected_port,
                    ):
                        return self._fetch_hnr_active_page(
                            retry_url,
                            creds=creds,
                            allowed_domains=allowed_domains,
                            expected_scheme=expected_scheme,
                            expected_port=expected_port,
                            now=now,
                            _allow_nav_retry=False,
                        )
            return _CachedSiteHRPage(fetched_at=now, mode="error", error_reason="hnr.php 页面结构无法确认")
        return _CachedSiteHRPage(
            fetched_at=now,
            mode="hnr",
            inspecting_ids=active_ids,
            inspecting_has_more=has_more,
        )

    def _resolve_credentials(
        self,
        *,
        site_domain: str,
        site_name: str = "",
        cookie: str = "",
        ua: str = "",
        use_proxy: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """优先读取 MP3 SiteOper 可信站点配置，合并事件内存凭据（绝不落盘）。"""
        loaded: Optional[Dict[str, Any]] = None
        if self._site_loader is not None:
            try:
                loaded = self._site_loader(site_domain, site_name)
            except Exception:
                loaded = None

        if loaded:
            return {
                "url": str(loaded.get("url") or (f"https://{site_domain}" if site_domain else "")).strip(),
                "cookie": str(cookie or "").strip() or str(loaded.get("cookie") or "").strip(),
                "ua": str(ua or "").strip() or str(loaded.get("ua") or "").strip(),
                "proxy": bool(use_proxy) if use_proxy is not None else bool(loaded.get("proxy")),
            }

        clean_cookie = str(cookie or "").strip()
        if not clean_cookie or not site_domain:
            return None
        return {
            "url": f"https://{site_domain}",
            "cookie": clean_cookie,
            "ua": str(ua or "").strip(),
            "proxy": bool(use_proxy) if use_proxy is not None else False,
        }

    def _do_same_site_get(
        self,
        url: str,
        creds: Dict[str, Any],
        *,
        allowed_domains: Sequence[str],
        expected_scheme: str,
        expected_port: Optional[int],
    ) -> Tuple[int, str, str]:
        """执行单次 GET 并手动处理最多 3 跳严格同站重定向（跨站重定向立即拒绝，绝不外泄 Cookie）。"""
        if self._http_get is None:
            raise RuntimeError("未配置 HTTP 请求器")
        current_url = url
        for _ in range(MAX_SAME_ORIGIN_REDIRECTS + 1):
            result = self._http_get(current_url, creds)
            if not isinstance(result, tuple) or len(result) != 3:
                raise RuntimeError("HTTP 请求器返回值格式异常")
            status_code = int(result[0])
            raw_location = str(result[1] or "").strip()
            html = str(result[2] or "")
            if status_code in (301, 302, 303, 307, 308):
                if not raw_location:
                    raise RuntimeError("重定向响应缺少 Location 目标")
                next_url = urljoin(current_url, raw_location)
                if not is_safe_same_site_url(
                    next_url,
                    allowed_domains,
                    expected_scheme=expected_scheme,
                    expected_port=expected_port,
                ):
                    raise RuntimeError("拒绝跨站重定向（防止 Cookie 外泄）")
                current_url = next_url
                continue
            final_url = raw_location or current_url
            return status_code, final_url, html
        raise RuntimeError("同站重定向次数超限")
