"""H&R 种子识别、站点规则解析、站点名反查与满期放行判定（纯逻辑模块）。

设计原则（安全优先 / fail-closed）：
1. 永久豁免（exclude_tags / exclude_domains）优先级永远高于 H&R 到期清理；
2. H&R 身份识别与保护始终开启；关闭「启用 H&R 满期清理」只关闭自动到期放行，绝不解除 H&R 保护；
3. H&R 识别合并三路来源：MoviePilot DownloadAdded 事件（torrent_info.hit_and_run / labels / 站名或站点域名命中站点规则）、
   qBittorrent 任务标签（hr_tags）、站点 H&R 规则（hr_site_rules，支持经 SitesHelper 反查存量种子中文站名）；
4. 多条站点规则同时命中时要求**全部满足**，绝不靠排序丢弃任何一条约束；
5. H&R 满期判定严格依赖 qBittorrent 真实累计做种时长（seeding_time），绝不拿 `now - completion_on` 替代；
   缺失 seeding_time / 缺失 tags / Tracker 无法解析出有效主机名 / RPC 拉取完整 Tracker 失败 / 规则行有误时一律保守拒绝删除；
6. 所有时长考核自动叠加安全缓冲（hr_buffer_hours）；分享率提前过关时额外要求至少做种满 1 小时确认 Tracker 汇报。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qs, urlparse

# qBittorrent 4.x 与 5.x 全部暂停/停止状态（5.x 起 pausedUP/pausedDL 更名为 stoppedUP/stoppedDL）
PAUSED_STATES: Set[str] = {
    "paused",
    "pauseddl",
    "pausedup",
    "stopped",
    "stoppeddl",
    "stoppedup",
}

# 正在下载、校验、移动或异常中的状态：无论 progress 如何都绝不清理
UNSAFE_STATES: Set[str] = {
    "allocating",
    "checkingdl",
    "checkingup",
    "checkingresumedata",
    "downloading",
    "forceddl",
    "metadl",
    "moving",
    "queueddl",
    "stalleddl",
    "error",
    "missingfiles",
    "unknown",
}

# 孤儿空标签清理的内置保护标签（即使当前 0 任务使用也不删全局定义）
BUILTIN_PROTECTED_TAGS: Set[str] = {
    "moviepilot",
    "已整理",
    "h&r",
    "hr",
    "保留",
    "保种",
}

# 常见二级公共后缀，避免反查站点时裁成公共后缀本身
_COMMON_MULTI_TLDS: Set[str] = {
    "co.uk", "org.uk", "ac.uk", "com.cn", "net.cn", "org.cn", "gov.cn",
    "com.hk", "com.tw", "co.jp", "ne.jp", "com.au", "co.nz", "com.sg",
}

# 分享率提前达标时的最低真实做种时长（秒），确保至少经历正常 Tracker 汇报周期
DEFAULT_RATIO_MIN_SEEDING_SECONDS = 3600

# 仅在对应下载器完成健康全量扫描且任务连续 7 天未出现时，才清理历史 H&R 记录
HR_RECORD_PRUNE_GRACE_SECONDS = 7 * 86400

# 持久化 H&R 记录体量告警阈值（只告警，绝不静默淘汰活跃保护记录）
HR_RECORD_WARN_THRESHOLD = 2000

_DURATION_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|小时|d|day|days|天|m|min|mins|分钟)?\s*$",
    re.IGNORECASE,
)

_TRUE_STRINGS = {"true", "1", "yes", "y", "on"}
_FALSE_STRINGS = {"false", "0", "no", "n", "off"}
_MISSING = object()


@dataclass(frozen=True)
class HRRule:
    """单条站点 H&R 考核规则。"""

    pattern: str
    min_seed_hours: float
    target_ratio: Optional[float] = None
    mode: str = "time"  # "time" | "or" | "and"
    raw_line: str = ""

    def label(self, buffer_hours: float = 0.0) -> str:
        """生成面向日志和状态页的简洁规则标签。"""
        base_hours = format_hours(self.min_seed_hours)
        if buffer_hours > 0:
            time_part = f"{base_hours}+{format_hours(buffer_hours)}h"
        else:
            time_part = f"{base_hours}h"
        if self.target_ratio is not None and self.target_ratio > 0 and self.mode != "time":
            joiner = "且" if self.mode == "and" else "或"
            return f"{self.pattern}({time_part}{joiner}分享率≥{self.target_ratio:g})"
        return f"{self.pattern}({time_part})"


@dataclass(frozen=True)
class HRConfig:
    """H&R 识别与放行判定配置快照。"""

    enabled: bool = True  # True=允许H&R满期清理；False=仍识别并永久保护H&R，不自动清理
    auto_tag: bool = True
    tags: Tuple[str, ...] = ("H&R", "HR")
    default_seed_hours: float = 168.0
    buffer_hours: float = 6.0
    default_ratio: float = 0.0
    ratio_mode: str = "or"  # "or" | "and"
    unknown_site_policy: str = "default_rule"  # "default_rule" | "never_delete"
    site_rules: Tuple[HRRule, ...] = ()
    invalid_patterns: Tuple[str, ...] = ()
    has_unscoped_invalid_rules: bool = False
    ratio_min_seeding_seconds: int = DEFAULT_RATIO_MIN_SEEDING_SECONDS

    @property
    def primary_tag(self) -> str:
        return self.tags[0] if self.tags else "H&R"

    @property
    def tags_lower(self) -> Set[str]:
        return {tag.casefold() for tag in self.tags if tag}

    @property
    def has_site_constraints(self) -> bool:
        return bool(self.site_rules or self.invalid_patterns or self.has_unscoped_invalid_rules)

    @property
    def has_site_name_rules(self) -> bool:
        """是否存在不带点号（依赖站点名称匹配）的站点规则或异常规则。"""
        return any("." not in r.pattern for r in self.site_rules) or any(
            "." not in p for p in self.invalid_patterns
        )


@dataclass(frozen=True)
class HRDecision:
    """单个任务的 H&R 判定结果。"""

    is_hr: bool
    allow_delete: bool
    status: str
    sources: Tuple[str, ...] = ()
    rule_label: str = ""
    seeding_seconds: Optional[int] = None
    required_seeding_seconds: Optional[float] = None
    remaining_seconds: Optional[float] = None
    ratio: Optional[float] = None
    target_ratio: Optional[float] = None
    passed_by: str = ""
    reason: str = ""
    site_display: str = ""


def _domain_lookup_candidates(host: str) -> List[str]:
    """生成从完整主机名到主域名的反查候选序列（如 tracker.sub.example.com -> ... -> example.com）。"""
    clean = str(host or "").strip().lower().rstrip(".")
    if not clean or "." not in clean:
        return []
    labels = [p for p in clean.split(".") if p]
    if len(labels) < 2:
        return []
    # 纯 IPv4 地址不做截断
    if all(part.isdigit() for part in labels):
        return [clean]
    candidates: List[str] = []
    for i in range(0, len(labels) - 1):
        cand = ".".join(labels[i:])
        if i > 0 and cand in _COMMON_MULTI_TLDS:
            break
        candidates.append(cand)
    return candidates


class SiteNameResolver:
    """基于 MoviePilot SitesHelper 的只读站点名反查器（单轮缓存，区分未命中与查询异常）。"""

    def __init__(self, sites_helper: Any = None, *, init_failed: bool = False) -> None:
        self._helper = sites_helper
        self.init_failed = bool(init_failed)
        self._cache: Dict[str, str] = {}
        self.last_error: Optional[str] = None

    def lookup_host_with_status(self, host: str) -> Tuple[str, bool]:
        """按单个主机名（及其父域）反查索引器站名，返回 `(site_name, failed)`。

        查询抛异常或初始化失败时返回 `("", True)` 且绝不将异常结果缓存为“确定未命中”。
        """
        if self.init_failed:
            return "", True
        if self._helper is None or not host:
            return "", False
        clean = str(host).strip().lower().rstrip(".")
        if not clean:
            return "", False
        if clean in self._cache:
            return self._cache[clean], False

        resolved = ""
        had_error = False
        for candidate in _domain_lookup_candidates(clean):
            if candidate in self._cache and self._cache[candidate]:
                resolved = self._cache[candidate]
                break
            try:
                info = self._helper.get_indexer(candidate)
            except Exception as err:
                had_error = True
                self.last_error = str(err)
                continue
            name = ""
            if isinstance(info, dict):
                name = str(info.get("name") or "").strip()
            elif info is not None:
                name = str(getattr(info, "name", "") or "").strip()
            if name:
                resolved = name
                self._cache[candidate] = name
                break

        if resolved:
            self._cache[clean] = resolved
            return resolved, False
        if had_error:
            return "", True
        self._cache[clean] = ""
        return "", False

    def lookup_host(self, host: str) -> str:
        """兼容接口：返回站名，未命中或异常返回空串。"""
        name, _ = self.lookup_host_with_status(host)
        return name

    def resolve_all_with_status(self, hosts: Sequence[str], site_domain: str = "") -> Tuple[List[str], bool]:
        """反查一组主机名对应的全部去重站名，同时返回是否发生过反查异常。"""
        if self.init_failed:
            return [], True
        names: List[str] = []
        seen: Set[str] = set()
        any_failed = False
        candidates = list(hosts)
        if site_domain:
            candidates.append(site_domain)
        for host in candidates:
            name, failed = self.lookup_host_with_status(host)
            if failed:
                any_failed = True
            if name and name.casefold() not in seen:
                seen.add(name.casefold())
                names.append(name)
        return names, any_failed

    def resolve_all(self, hosts: Sequence[str], site_domain: str = "") -> List[str]:
        """兼容接口：反查全部去重站名。"""
        names, _ = self.resolve_all_with_status(hosts, site_domain=site_domain)
        return names


def format_site_tag(site_name: str, prefix: str = "") -> str:
    """将站点名格式化为合法 qBittorrent 标签（去除逗号，避免 qB 拆分多个标签）。"""
    clean_name = str(site_name or "").replace(",", "").replace("，", "").strip()
    if not clean_name:
        return ""
    clean_prefix = str(prefix or "").replace(",", "").replace("，", "").strip()
    return f"{clean_prefix}{clean_name}"


def normalize_bool(value: Any, default: bool = False) -> bool:
    """严格归一化布尔值，避免 'False' 字符串按真值误判。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return default
        return value != 0
    text = str(value).strip().lower()
    if text in _TRUE_STRINGS:
        return True
    if text in _FALSE_STRINGS:
        return False
    return default


def parse_non_negative_int(value: Any) -> Optional[int]:
    """解析非负整数（拒绝 bool / NaN / inf / 负数）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return int(num)


def parse_non_negative_float(value: Any) -> Optional[float]:
    """解析非负浮点数（拒绝 bool / NaN / inf / 负数）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num) or num < 0:
        return None
    return num


def split_csv_tokens(raw: Any) -> List[str]:
    """按英文/中文逗号拆分为去重且保序的非空词条。"""
    if raw is None:
        return []
    text = str(raw).replace("，", ",")
    seen: Set[str] = set()
    result: List[str] = []
    for part in text.split(","):
        token = part.strip()
        if not token:
            continue
        key = token.casefold()
        if key not in seen:
            seen.add(key)
            result.append(token)
    return result


def normalize_pattern(raw: str) -> str:
    """将站点域名/URL/站名模式归一化为干净的小写形式；含非法空白返回空串。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    if any(ch.isspace() for ch in text):
        return ""
    if "://" in text or "/" in text:
        host = extract_hostname(text)
        return host
    cleaned = text.strip().lower()
    if cleaned.startswith("*."):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip(".")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return ""
    return cleaned


def extract_hostname(url: str) -> str:
    """从 URL 中提取有效小写主机名，解析失败或无主机名返回空串。"""
    text = str(url or "").strip()
    if not text or text.startswith("**"):
        return ""
    candidate = text if "://" in text else f"http://{text}"
    try:
        parsed = urlparse(candidate)
    except ValueError:
        return ""
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host or any(ch.isspace() for ch in host):
        return ""
    return host


def parse_duration_hours(raw: str) -> Optional[float]:
    """解析时长字符串为小时数（支持 72 / 72h / 3d / 7天 / 90m）。"""
    text = str(raw or "").strip()
    if not text:
        return None
    match = _DURATION_RE.match(text)
    if not match:
        return None
    amount = parse_non_negative_float(match.group(1))
    if amount is None:
        return None
    unit = (match.group(2) or "h").lower()
    if unit in {"d", "day", "days", "天"}:
        return amount * 24.0
    if unit in {"m", "min", "mins", "分钟"}:
        return amount / 60.0
    return amount


def format_hours(hours: float) -> str:
    """将小时数格式化为简洁文本（整数不带 .0）。"""
    if abs(hours - round(hours)) < 1e-6:
        return str(int(round(hours)))
    return f"{hours:.1f}"


def format_duration(seconds: Optional[float]) -> str:
    """将秒数格式化为可读的中文时长（如 '3天4.5小时' 或 '12.5小时'）。"""
    if seconds is None or not math.isfinite(seconds):
        return "未知"
    sec = max(0.0, float(seconds))
    hours = sec / 3600.0
    if hours >= 48:
        days = int(hours // 24)
        rem_h = hours - days * 24
        if rem_h < 0.05:
            return f"{days}天"
        return f"{days}天{rem_h:.1f}小时"
    if hours >= 1:
        return f"{hours:.1f}小时"
    minutes = int(round(sec / 60.0))
    return f"{minutes}分钟"


def parse_hr_rules(
    raw_text: Any,
    default_ratio_mode: str = "or",
) -> Tuple[List[HRRule], List[str], List[str], bool]:
    """解析多行站点 H&R 规则。

    每行支持格式（最多 4 列）：
    - `域名或站名 | 最少做种小时 [| 达标分享率 [| or/and/time]]`
    - 兼容 `,` / `，` 分隔，以及 `域名=小时` 简写；`#` 开头为注释。

    返回 `(rules, invalid_patterns, warnings, has_unscoped_invalid)`：
    - 若错误行的首字段可明确解析为站点模式，记入 `invalid_patterns` 仅拦截该站；
    - 若错误行连站点模式都无法确定（例如用空格分隔 `example.com 72` 或首列为空），
      置 `has_unscoped_invalid = True`，触发全局保守拦截，防止写错规则导致漏保。
    """
    ratio_mode_default = "and" if str(default_ratio_mode).strip().lower() == "and" else "or"
    rules: List[HRRule] = []
    invalid_patterns: List[str] = []
    warnings: List[str] = []
    has_unscoped_invalid = False
    if not raw_text:
        return rules, invalid_patterns, warnings, has_unscoped_invalid

    for lineno, raw_line in enumerate(str(raw_text).splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if " #" in stripped:
            stripped = stripped.split(" #", 1)[0].strip()
        if not stripped:
            continue

        if "|" in stripped:
            parts = [p.strip() for p in stripped.split("|")]
        elif "=" in stripped:
            left, right = stripped.split("=", 1)
            right_parts = [p.strip() for p in right.replace("，", ",").split(",")]
            parts = [left.strip(), *right_parts]
        else:
            parts = [p.strip() for p in stripped.replace("，", ",").split(",")]

        raw_first = parts[0] if parts else ""
        pattern = normalize_pattern(raw_first)
        if not pattern:
            warnings.append(
                f"第 {lineno} 行站点模式无效（无法确定作用站点，已全局暂停自动删除直至修正）：{raw_line.strip()}"
            )
            has_unscoped_invalid = True
            continue

        if len(parts) > 4:
            warnings.append(
                f"第 {lineno} 行列数过多（最多 4 列，已保守保护 {pattern}）：{raw_line.strip()}"
            )
            invalid_patterns.append(pattern)
            continue

        if len(parts) < 2 or not parts[1]:
            warnings.append(f"第 {lineno} 行缺少最少做种时长（已保守保护 {pattern}）：{raw_line.strip()}")
            invalid_patterns.append(pattern)
            continue

        min_seed_hours = parse_duration_hours(parts[1])
        if min_seed_hours is None:
            warnings.append(
                f"第 {lineno} 行做种时长「{parts[1]}」无效（已保守保护 {pattern}）：{raw_line.strip()}"
            )
            invalid_patterns.append(pattern)
            continue

        if len(parts) == 4 and not parts[3]:
            warnings.append(
                f"第 {lineno} 行第 4 列判定模式为空（已保守保护 {pattern}）：{raw_line.strip()}"
            )
            invalid_patterns.append(pattern)
            continue

        target_ratio: Optional[float] = None
        if len(parts) >= 3:
            if not parts[2]:
                warnings.append(
                    f"第 {lineno} 行第 3 列分享率为空（不需要请省略或填 0，已保守保护 {pattern}）：{raw_line.strip()}"
                )
                invalid_patterns.append(pattern)
                continue
            parsed_ratio = parse_non_negative_float(parts[2])
            if parsed_ratio is None:
                warnings.append(
                    f"第 {lineno} 行分享率「{parts[2]}」无效（已保守保护 {pattern}）：{raw_line.strip()}"
                )
                invalid_patterns.append(pattern)
                continue
            target_ratio = parsed_ratio if parsed_ratio > 0 else None

        if len(parts) == 4:
            raw_mode = parts[3].strip().lower()
            if raw_mode in {"or", "或"}:
                mode = "or"
            elif raw_mode in {"and", "且"}:
                mode = "and"
            elif raw_mode in {"time", "仅时长"}:
                mode = "time"
                target_ratio = None
            else:
                warnings.append(
                    f"第 {lineno} 行判定模式「{parts[3]}」无效，应为 or/and/time（已保守保护 {pattern}）"
                )
                invalid_patterns.append(pattern)
                continue
        else:
            mode = ratio_mode_default if target_ratio is not None else "time"

        rules.append(
            HRRule(
                pattern=pattern,
                min_seed_hours=min_seed_hours,
                target_ratio=target_ratio,
                mode=mode,
                raw_line=raw_line.strip(),
            )
        )

    dedup_invalid: List[str] = []
    seen_invalid: Set[str] = set()
    for pat in invalid_patterns:
        if pat not in seen_invalid:
            seen_invalid.add(pat)
            dedup_invalid.append(pat)
    return rules, dedup_invalid, warnings, has_unscoped_invalid


def extract_tags(torrent: Any) -> Tuple[Set[str], bool]:
    """严格提取任务标签集合，区分「明确为空字符串」与「字段缺失/None/类型异常」。"""
    raw = _read_field_strict(torrent, "tags")
    if raw is _MISSING or raw is None:
        return set(), False
    if isinstance(raw, str):
        return {part.strip() for part in raw.split(",") if part.strip()}, True
    if isinstance(raw, (list, tuple, set)):
        tags: Set[str] = set()
        for item in raw:
            if item is None:
                continue
            token = str(item).strip()
            if token:
                tags.add(token)
        return tags, True
    return set(), False


def extract_tracker_urls(
    torrent: Any,
    client: Any = None,
    *,
    fetch_all_trackers: bool = False,
) -> Tuple[List[str], List[str], bool, bool]:
    """提取任务关联的 Tracker URL 与有效主机名。

    - 先读取零开销字段 `torrent.tracker` + `torrent.magnet_uri` 的 `tr=` 参数；
    - 当 `fetch_all_trackers=True` 且存在 qB RPC 时，查询完整 Tracker 列表，防止多 Tracker 遗漏。

    返回 `(urls, hosts, has_valid_host, rpc_failed)`。
    """
    urls: List[str] = []
    seen_urls: Set[str] = set()
    hosts: List[str] = []
    seen_hosts: Set[str] = set()

    def _add(raw_url: Any) -> None:
        text = str(raw_url or "").strip()
        if not text or text.startswith("**"):
            return
        key = text.lower()
        if key not in seen_urls:
            seen_urls.add(key)
            urls.append(text)
        host = extract_hostname(text)
        if host and host not in seen_hosts:
            seen_hosts.add(host)
            hosts.append(host)

    _add(_read_field(torrent, "tracker"))

    magnet_uri = str(_read_field(torrent, "magnet_uri") or "").strip()
    if magnet_uri and "tr=" in magnet_uri:
        try:
            query = parse_qs(urlparse(magnet_uri).query)
            for tr in query.get("tr", []):
                _add(tr)
        except ValueError:
            pass

    rpc_failed = False
    if fetch_all_trackers:
        torrent_hash = str(_read_field(torrent, "hash") or "").strip()
        qbc = getattr(client, "qbc", None) if client is not None else None
        raw_trackers: Any = None
        if torrent_hash and qbc is not None and hasattr(qbc, "torrents_trackers"):
            try:
                raw_trackers = qbc.torrents_trackers(torrent_hash=torrent_hash)
            except Exception:
                rpc_failed = True
                raw_trackers = None
        elif hasattr(torrent, "trackers"):
            try:
                raw_trackers = getattr(torrent, "trackers")
                if callable(raw_trackers):
                    raw_trackers = raw_trackers()
            except Exception:
                rpc_failed = True
                raw_trackers = None
        if isinstance(raw_trackers, (list, tuple)):
            for entry in raw_trackers:
                tier = _read_field(entry, "tier")
                url_val = str(_read_field(entry, "url") or "").strip()
                if not url_val or url_val.startswith("**"):
                    continue
                if isinstance(tier, int) and tier < 0 and "://" not in url_val:
                    continue
                _add(url_val)

    return urls, hosts, len(hosts) > 0, rpc_failed


def domain_matches(host: str, pattern: str) -> bool:
    """主机名精确或子域名后缀匹配。"""
    if not host or not pattern:
        return False
    return host == pattern or host.endswith(f".{pattern}")


def matches_exclude_domains(
    tracker_urls: Sequence[str],
    tracker_hosts: Sequence[str],
    exclude_domains: Sequence[str],
    site_domain: str = "",
) -> bool:
    """检查任务是否命中永久豁免域名（兼容 v1.0.0 子串行为并补齐主机名匹配）。"""
    if not exclude_domains:
        return False
    hosts = list(tracker_hosts)
    if site_domain:
        hosts.append(site_domain.lower())
    lower_urls = [u.lower() for u in tracker_urls]
    for raw_domain in exclude_domains:
        pat = normalize_pattern(raw_domain)
        raw_low = raw_domain.strip().lower()
        if not pat and not raw_low:
            continue
        if pat and any(domain_matches(h, pat) for h in hosts):
            return True
        if raw_low and any(raw_low in u for u in lower_urls):
            return True
    return False


def pattern_matches_torrent(
    pattern: str,
    hosts: Sequence[str],
    tracker_urls: Sequence[str],
    site_names: Sequence[str],
    site_domain: str,
) -> bool:
    """判断单条 H&R 规则模式是否匹配目标任务（支持多站点名与多主机名）。"""
    if not pattern:
        return False
    all_hosts = list(hosts)
    if site_domain:
        all_hosts.append(site_domain.lower())

    if "." in pattern:
        if any(domain_matches(h, pattern) for h in all_hosts):
            return True
        if not all_hosts and any(pattern in u.lower() for u in tracker_urls):
            return True
        return False

    # 无点号模式（例如中文站名或简称）：匹配所有已知站名（MP3记录 + SitesHelper反查）或主机名标签段
    for name in site_names:
        if name and pattern in name.casefold():
            return True
    for host in all_hosts:
        if pattern in host.split("."):
            return True
    return False


def find_config_overlaps(
    exclude_tags: Sequence[str],
    exclude_domains: Sequence[str],
    hr_config: HRConfig,
) -> List[str]:
    """检测永久豁免与 H&R 到期清理配置的重叠项，给出明确提示。"""
    if not hr_config.enabled:
        return []
    messages: List[str] = []

    ex_tags_map = {t.casefold(): t for t in exclude_tags if t}
    tag_overlaps = [ex_tags_map[t.casefold()] for t in hr_config.tags if t.casefold() in ex_tags_map]
    if tag_overlaps:
        messages.append(
            f"标签「{'、'.join(tag_overlaps)}」同时位于永久豁免标签与 H&R 标签"
        )

    ex_domains_norm = [normalize_pattern(d) for d in exclude_domains if normalize_pattern(d)]
    domain_overlaps: List[str] = []
    for rule in hr_config.site_rules:
        if any(
            domain_matches(rule.pattern, ex) or domain_matches(ex, rule.pattern)
            for ex in ex_domains_norm
        ):
            if rule.pattern not in domain_overlaps:
                domain_overlaps.append(rule.pattern)
    if domain_overlaps:
        messages.append(
            f"域名「{'、'.join(domain_overlaps)}」同时位于永久豁免域名与站点 H&R 规则"
        )

    return messages


def should_verify_detail_page(
    site_domain: str,
    site_name: str,
    domains_filter: Sequence[str],
) -> bool:
    """判断给定站点是否命中详情页 H&R 核验范围（留空或含 * 表示全部站点）。"""
    cleaned = [str(d or "").strip() for d in domains_filter if str(d or "").strip()]
    if not cleaned or any(d == "*" for d in cleaned):
        return True
    hosts = [site_domain.lower()] if site_domain else []
    names = [site_name] if site_name else []
    for raw in cleaned:
        pat = normalize_pattern(raw)
        if pat and pattern_matches_torrent(pat, hosts, [], names, site_domain):
            return True
    return False


def extract_download_added_metadata(
    event_data: Dict[str, Any],
    site_resolver: Optional[SiteNameResolver] = None,
) -> Optional[Dict[str, Any]]:
    """从 MoviePilot DownloadAdded 事件中提取通用下载与站点元数据（无论是否 H&R）。"""
    if not isinstance(event_data, dict):
        return None
    torrent_hash = str(event_data.get("hash") or "").strip().lower()
    if not torrent_hash:
        return None

    context = event_data.get("context")
    if context is None:
        return None
    torrent_info = _read_field(context, "torrent_info")
    if torrent_info is None:
        return None

    page_url = str(_read_field(torrent_info, "page_url") or "").strip()
    enclosure = str(_read_field(torrent_info, "enclosure") or "").strip()
    site_domain = extract_hostname(page_url) or extract_hostname(enclosure)
    site_name = str(_read_field(torrent_info, "site_name") or "").strip()
    if not site_name and site_domain and site_resolver is not None:
        site_name = site_resolver.lookup_host(site_domain)
    title = str(_read_field(torrent_info, "title") or "").strip()
    downloader = str(event_data.get("downloader") or "").strip()
    raw_hr = _read_field(torrent_info, "hit_and_run")
    raw_labels = _read_field(torrent_info, "labels")
    raw_proxy = _read_field_strict(torrent_info, "site_proxy")

    return {
        "hash": torrent_hash,
        "site_name": site_name,
        "site_domain": site_domain,
        "page_url": page_url,
        "name": title,
        "downloader": downloader,
        "hit_and_run": normalize_bool(raw_hr, default=False),
        "labels": list(raw_labels) if isinstance(raw_labels, (list, tuple, set)) else [],
        # 凭据仅在内存中用于当次详情页核验，绝不落盘或打印
        "site_cookie": str(_read_field(torrent_info, "site_cookie") or "").strip(),
        "site_ua": str(_read_field(torrent_info, "site_ua") or "").strip(),
        "site_proxy": None if raw_proxy is _MISSING or raw_proxy is None else normalize_bool(raw_proxy, default=False),
    }


def extract_download_added_hr_info(
    event_data: Dict[str, Any],
    hr_config: HRConfig,
    site_resolver: Optional[SiteNameResolver] = None,
) -> Optional[Dict[str, Any]]:
    """从 MoviePilot DownloadAdded 事件中提取 H&R 元数据；非 H&R 返回 None。"""
    meta = extract_download_added_metadata(event_data, site_resolver=site_resolver)
    if not meta:
        return None

    sources: List[str] = []
    if meta["hit_and_run"]:
        sources.append("MP3(hit_and_run)")

    for label in meta["labels"]:
        label_str = str(label or "").strip()
        if label_str and label_str.casefold() in hr_config.tags_lower:
            sources.append(f"MP3标签({label_str})")
            break

    site_name = meta["site_name"]
    site_domain = meta["site_domain"]
    if site_name or site_domain:
        site_hosts = [site_domain] if site_domain else []
        site_names = [site_name] if site_name else []
        matched_site_rule = any(
            pattern_matches_torrent(rule.pattern, site_hosts, [], site_names, site_domain)
            for rule in hr_config.site_rules
        )
        matched_invalid_rule = any(
            pattern_matches_torrent(pat, site_hosts, [], site_names, site_domain)
            for pat in hr_config.invalid_patterns
        )
        if matched_site_rule or matched_invalid_rule:
            sources.append("MP3站点规则")

    if not sources:
        return None

    return {
        "hash": meta["hash"],
        "site_name": site_name,
        "site_domain": site_domain,
        "page_url": meta["page_url"],
        "name": meta["name"],
        "downloader": meta["downloader"],
        "source": "+".join(sources),
    }


def compute_unused_tags(
    all_tags: Iterable[str],
    used_tags: Iterable[str],
    protected_tags: Iterable[str],
) -> List[str]:
    """计算可安全删除的 qB 孤儿空标签（绝不删除在用标签或受保护标签）。"""
    used_lower = {str(t).strip().casefold() for t in used_tags if str(t).strip()}
    protected_lower = {str(t).strip().casefold() for t in protected_tags if str(t).strip()}
    protected_lower.update(BUILTIN_PROTECTED_TAGS)

    unused: List[str] = []
    seen: Set[str] = set()
    for raw in all_tags:
        tag = str(raw or "").strip()
        if not tag:
            continue
        key = tag.casefold()
        if key in seen or key in used_lower or key in protected_lower:
            continue
        seen.add(key)
        unused.append(tag)
    return unused


def _evaluate_single_rule(
    rule: HRRule,
    *,
    seeding_seconds: int,
    ratio: Optional[float],
    buffer_hours: float,
    ratio_min_seeding_seconds: int,
) -> Tuple[bool, str, float, float, Optional[float], str]:
    """对单条 H&R 规则做严格判定，返回 (passed, passed_by, required_sec, remaining_sec, target_ratio, reason)。"""
    required_sec = max(0.0, (rule.min_seed_hours + max(0.0, buffer_hours)) * 3600.0)
    time_passed = seeding_seconds >= required_sec
    remaining_sec = max(0.0, required_sec - seeding_seconds)
    target_ratio = rule.target_ratio if (rule.target_ratio is not None and rule.target_ratio > 0) else None
    ratio_reached = target_ratio is not None and ratio is not None and ratio >= target_ratio
    ratio_announce_safe = seeding_seconds >= ratio_min_seeding_seconds
    rule_label = rule.label(buffer_hours)

    if target_ratio is None or rule.mode == "time":
        if time_passed:
            return True, "seeding_time", required_sec, 0.0, None, f"已做种 {format_duration(seeding_seconds)}，满足 {rule_label}"
        return (
            False,
            "",
            required_sec,
            remaining_sec,
            None,
            f"H&R 保护中：已做种 {format_duration(seeding_seconds)} / "
            f"需 {format_duration(required_sec)}（剩余 {format_duration(remaining_sec)}）",
        )

    if rule.mode == "and":
        if time_passed and ratio_reached:
            return (
                True,
                "seeding_time+ratio",
                required_sec,
                0.0,
                target_ratio,
                f"已做种 {format_duration(seeding_seconds)} 且分享率 {ratio:.2f}≥{target_ratio:g}，满足 {rule_label}",
            )
        missing: List[str] = []
        if not time_passed:
            missing.append(f"剩余做种 {format_duration(remaining_sec)}")
        if not ratio_reached:
            ratio_text = f"{ratio:.2f}" if ratio is not None else "未知"
            missing.append(f"分享率 {ratio_text}/{target_ratio:g}")
        return False, "", required_sec, remaining_sec, target_ratio, f"H&R 保护中（{rule.pattern}）：{'，'.join(missing)}"

    # mode == "or"
    if time_passed:
        return True, "seeding_time", required_sec, 0.0, target_ratio, f"已做种 {format_duration(seeding_seconds)}，满足 {rule_label}"
    if ratio_reached and ratio_announce_safe:
        return (
            True,
            "ratio",
            required_sec,
            0.0,
            target_ratio,
            f"分享率 {ratio:.2f}≥{target_ratio:g} 且已做种 {format_duration(seeding_seconds)}，满足 {rule_label}",
        )
    if ratio_reached and not ratio_announce_safe:
        wait_sec = max(0.0, ratio_min_seeding_seconds - seeding_seconds)
        return (
            False,
            "",
            required_sec,
            wait_sec,
            target_ratio,
            f"分享率已达 {ratio:.2f}≥{target_ratio:g}，等待做种满 "
            f"{format_duration(ratio_min_seeding_seconds)} 确认 Tracker 汇报（剩 {format_duration(wait_sec)}）",
        )
    ratio_text = f"{ratio:.2f}" if ratio is not None else "未知"
    return (
        False,
        "",
        required_sec,
        remaining_sec,
        target_ratio,
        f"H&R 保护中（{rule.pattern}）：剩余做种 {format_duration(remaining_sec)}，分享率 {ratio_text}/{target_ratio:g}",
    )


def evaluate_hr_status(
    torrent: Any,
    *,
    tags: Set[str],
    tags_known: bool = True,
    tracker_urls: Sequence[str],
    tracker_hosts: Sequence[str],
    tracker_known: bool,
    tracker_rpc_failed: bool = False,
    hr_record: Optional[Dict[str, Any]],
    hr_config: HRConfig,
    delay_seconds: int = 0,
    resolved_site_names: Sequence[str] = (),
    site_lookup_failed: bool = False,
) -> HRDecision:
    """判定单个任务是否为 H&R 以及是否已严格过关可放行清理。"""
    hosts = list(tracker_hosts)
    record_site_name = str((hr_record or {}).get("site_name") or "").strip()
    site_domain = str((hr_record or {}).get("site_domain") or "").strip().lower()

    site_names: List[str] = []
    seen_sn: Set[str] = set()
    for name in [record_site_name, *resolved_site_names]:
        cleaned = str(name or "").strip()
        if cleaned and cleaned.casefold() not in seen_sn:
            seen_sn.add(cleaned.casefold())
            site_names.append(cleaned)

    site_display = (site_names[0] if site_names else "") or (hosts[0] if hosts else site_domain) or "未知站点"
    seeding_seconds = parse_non_negative_int(_read_field(torrent, "seeding_time"))
    ratio = parse_non_negative_float(_read_field(torrent, "ratio"))

    # 0. 存在无法确定作用域的畸形规则行 → 全局保守保护（绝不放行任何自动删除）
    if hr_config.has_unscoped_invalid_rules:
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_invalid_rule",
            sources=("规则配置异常",),
            rule_label="存在无法解析的规则行",
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason="站点 H&R 规则存在无法确定站点的格式错误，已全局暂停自动删除直至修正",
            site_display=site_display,
        )

    # 1. 合并三路 H&R 识别信号（不受 hr_config.enabled 开关影响，识别始终开启）
    sources: List[str] = []
    if hr_record:
        sources.append("MP3识别")
    tags_lower = {t.casefold() for t in tags if t}
    if tags_known and (tags_lower & hr_config.tags_lower):
        sources.append("HR标签")

    matched_invalid = [
        pat for pat in hr_config.invalid_patterns
        if pattern_matches_torrent(pat, hosts, tracker_urls, site_names, site_domain)
    ]
    matched_rules = [
        rule for rule in hr_config.site_rules
        if pattern_matches_torrent(rule.pattern, hosts, tracker_urls, site_names, site_domain)
    ]

    if matched_invalid:
        sources.append("站点规则(异常)")
    elif matched_rules:
        sources.append("站点规则")

    # 2. qB 未返回有效 tags 字段且配置了 H&R 标签 → 无法排除是否带 H&R 标签，保守拦截
    if not tags_known and hr_config.tags_lower:
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_unknown_tags",
            sources=tuple(sources) or ("标签未知",),
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason="qB 未返回有效 tags 字段，无法确认是否带 H&R 标签，保守跳过",
            site_display=site_display,
        )

    # 3. 存在站点 H&R 规则但 Tracker 未知或 RPC 拉取完整列表失败 → 无论是否已有其他 H&R 信号都必须保守拦截
    if hr_config.has_site_constraints and (not tracker_known or tracker_rpc_failed):
        reason = (
            "获取任务完整 Tracker 列表失败，存在站点 H&R 规则，保守跳过"
            if tracker_rpc_failed
            else "无法解析有效 Tracker 域名，存在站点 H&R 规则，保守跳过"
        )
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_unknown_tracker",
            sources=tuple(sources) or ("Tracker未知",),
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason=reason,
            site_display=site_display,
        )

    # 3.5 存在依赖站点名称匹配的规则且 SitesHelper 反查异常 → 绝不降级为普通任务或宽松默认规则
    if hr_config.has_site_name_rules and site_lookup_failed:
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_site_lookup_failed",
            sources=tuple(sources) or ("站名反查异常",),
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason="SitesHelper 站点名反查异常，存在按站名配置的 H&R 规则，保守跳过",
            site_display=site_display,
        )

    if not sources:
        return HRDecision(
            is_hr=False,
            allow_delete=True,
            status="non_hr",
            site_display=site_display,
        )

    # 4. 命中的站点规则本身存在格式错误 → 强制保守跳过
    if matched_invalid:
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_invalid_rule",
            sources=tuple(sources),
            rule_label=f"{matched_invalid[0]}(规则格式错误)",
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason=f"站点 {matched_invalid[0]} 的 H&R 规则格式有误，保守跳过",
            site_display=site_display,
        )

    # 4.5 正在异步/并发核验详情页 H&R 的临时保护态 → 绝不放行
    if hr_record and hr_record.get("detail_verifying"):
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_detail_verifying",
            sources=tuple(sources) or ("详情页核验中",),
            rule_label="正在核验详情页",
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason="正在核验种子详情页 H&R 标记，暂缓清理",
            site_display=site_display,
        )

    # 5. 若用户关闭了「启用 H&R 满期清理」，已识别的 H&R 任务保持永久保护（绝不当普通任务删掉）
    if not hr_config.enabled:
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_hr_cleanup_disabled",
            sources=tuple(sources),
            rule_label="满期清理已关闭",
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            reason="已关闭 H&R 满期自动清理，保持保护不删除",
            site_display=site_display,
        )

    # 6. 解析生效考核规则集合（支持单种详情页精确时长 + 命中多条站点规则须全部通过）
    per_torrent_hours = parse_non_negative_float((hr_record or {}).get("required_seed_hours"))
    per_torrent_rule = (
        HRRule(pattern="单种详情", min_seed_hours=per_torrent_hours, target_ratio=None, mode="time")
        if per_torrent_hours is not None and per_torrent_hours > 0
        else None
    )

    active_rules: List[HRRule] = []
    if per_torrent_rule is not None:
        active_rules.append(per_torrent_rule)
    if matched_rules:
        active_rules.extend(matched_rules)

    if not active_rules:
        if hr_config.unknown_site_policy == "never_delete":
            return HRDecision(
                is_hr=True,
                allow_delete=False,
                status="blocked_unknown_site",
                sources=tuple(sources),
                rule_label="未配置站点规则",
                seeding_seconds=seeding_seconds,
                ratio=ratio,
                reason=f"站点 {site_display} 未配置单站 H&R 规则（策略：永不自动清理）",
                site_display=site_display,
            )
        default_ratio = hr_config.default_ratio if hr_config.default_ratio > 0 else None
        default_mode = hr_config.ratio_mode if default_ratio is not None else "time"
        active_rules = [
            HRRule(
                pattern="全局默认",
                min_seed_hours=max(0.0, hr_config.default_seed_hours),
                target_ratio=default_ratio,
                mode=default_mode,
            )
        ]

    rule_label = " + ".join(r.label(hr_config.buffer_hours) for r in active_rules)
    max_required_sec = max(
        max(0.0, (r.min_seed_hours + max(0.0, hr_config.buffer_hours)) * 3600.0)
        for r in active_rules
    )
    target_ratios = [r.target_ratio for r in active_rules if r.target_ratio is not None and r.target_ratio > 0]
    display_target_ratio = max(target_ratios) if target_ratios else None

    # 7. 严格校验 qB 真实累计做种时长，绝不用完成时间兜底
    if seeding_seconds is None:
        return HRDecision(
            is_hr=True,
            allow_delete=False,
            status="blocked_no_seeding_time",
            sources=tuple(sources),
            rule_label=rule_label,
            seeding_seconds=None,
            required_seeding_seconds=max_required_sec,
            remaining_seconds=max_required_sec,
            ratio=ratio,
            target_ratio=display_target_ratio,
            reason="qB 未返回真实做种时长(seeding_time)，保守跳过",
            site_display=site_display,
        )

    ratio_min_seed = max(int(delay_seconds), int(hr_config.ratio_min_seeding_seconds))
    eval_results = [
        _evaluate_single_rule(
            rule,
            seeding_seconds=seeding_seconds,
            ratio=ratio,
            buffer_hours=hr_config.buffer_hours,
            ratio_min_seeding_seconds=ratio_min_seed,
        )
        for rule in active_rules
    ]

    all_passed = all(res[0] for res in eval_results)
    if all_passed:
        passed_modes = {res[1] for res in eval_results if res[1]}
        passed_by = "+".join(sorted(passed_modes)) if passed_modes else "seeding_time"
        reason = eval_results[0][5] if len(eval_results) == 1 else f"已满足全部 {len(eval_results)} 条 H&R 规则：{rule_label}"
        return HRDecision(
            is_hr=True,
            allow_delete=True,
            status="passed",
            sources=tuple(sources),
            rule_label=rule_label,
            seeding_seconds=seeding_seconds,
            required_seeding_seconds=max_required_sec,
            remaining_seconds=0.0,
            ratio=ratio,
            target_ratio=display_target_ratio,
            passed_by=passed_by,
            reason=reason,
            site_display=site_display,
        )

    failing = [res for res in eval_results if not res[0]]
    worst = max(failing, key=lambda res: res[3])
    reason = worst[5] if len(failing) == 1 else "；".join(res[5] for res in failing)
    return HRDecision(
        is_hr=True,
        allow_delete=False,
        status="seeding",
        sources=tuple(sources),
        rule_label=rule_label,
        seeding_seconds=seeding_seconds,
        required_seeding_seconds=max_required_sec,
        remaining_seconds=worst[3],
        ratio=ratio,
        target_ratio=display_target_ratio,
        passed_by="",
        reason=reason,
        site_display=site_display,
    )


def _read_field(obj: Any, key: str) -> Any:
    """兼容 dict 与对象属性读取，缺失返回 None。"""
    val = _read_field_strict(obj, key)
    return None if val is _MISSING else val


def _read_field_strict(obj: Any, key: str) -> Any:
    """严格读取字段，区分缺失(_MISSING)与显式 None/空值。"""
    if obj is None:
        return _MISSING
    if isinstance(obj, dict):
        return obj.get(key, _MISSING)
    return getattr(obj, key, _MISSING)
