"""QB 自动清理插件：静默删除 qBittorrent 中已完成的任务（仅删任务、保留数据文件），支持 H&R 自动识别与满期清理、站点打标与孤儿空标签回收。

核心规则（安全优先 / fail-closed）：
- 仅处理「已完成」（progress >= 1）、非校验/移动/错误状态、且完成时间超过 delay_minutes 的任务；
- 永久豁免（exclude_tags / exclude_domains）优先级最高，命中后永不删除；
- H&R 识别与保护始终开启，综合三路来源：
  1. MoviePilot v3 DownloadAdded 事件（torrent_info.hit_and_run、种子 labels 或站名/站点域名命中站点规则），先落盘保护再按需补打 qB 标签；
  2. qBittorrent 任务标签（hr_tags）；
  3. 站点 H&R 考核规则（hr_site_rules），支持通过 MP3 SitesHelper 反查存量任务中文站名；多条规则同时命中须全部满足；
- 关闭「启用 H&R 满期清理」时，已识别的 H&R 任务保持永久保护、不自动删除；
- 开启满期清理后，严格以 qB 真实累计做种时长（seeding_time）+ 安全缓冲（hr_buffer_hours）判定满期，
  可选配合分享率及 Tracker 汇报保底时长；
- 缺失 seeding_time / 缺失 tags / Tracker 未知或完整 Tracker 拉取失败 / 规则行有误时一律保守跳过；
- H&R 记录按 `(downloader, hash)` 实例隔离；删除前二次校验最新记录，防止巡检期间并发事件竞态；
- 可选「自动打站点标签」（实时 + 存量巡检补打，不对本轮待删任务无效打标）与「清理孤儿空标签」（二次回读 qB 全量任务，跳过内置及已配置的受保护标签，演练模式绝不删除）；
- skip_paused=true 时跳过暂停/停止状态（兼容 qB 4.x paused* 与 5.x stopped*）；
- 删除仅移除任务本身（delete_file=False），绝不删除数据文件；
- 静默运行：定时执行仅写插件日志与详情页摘要，不主动推送消息；
- 支持 /qbclean 命令手动执行（dry=仅预览，run=强制执行）。
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

from apscheduler.triggers.cron import CronTrigger

from app.plugins import _PluginBase
from app.schemas.types import EventType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.network import SitesHelper
from app.sdk.services import DownloaderHelper

from .hr_rules import (
    DEFAULT_RATIO_MIN_SEEDING_SECONDS,
    HR_RECORD_PRUNE_GRACE_SECONDS,
    HR_RECORD_WARN_THRESHOLD,
    PAUSED_STATES,
    UNSAFE_STATES,
    HRConfig,
    HRDecision,
    SiteNameResolver,
    compute_unused_tags,
    evaluate_hr_status,
    extract_download_added_hr_info,
    extract_download_added_metadata,
    extract_tags,
    extract_tracker_urls,
    find_config_overlaps,
    format_duration,
    format_site_tag,
    matches_exclude_domains,
    normalize_bool,
    parse_hr_rules,
    parse_non_negative_float,
    parse_non_negative_int,
    should_verify_detail_page,
    split_csv_tokens,
)
from .site_verify import (
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    SiteHRVerifier,
    extract_torrent_id_from_url,
    sanitize_detail_page_url,
)
from .views import DEFAULT_CONFIG, build_form, build_page


def _make_record_key(downloader: str, torrent_hash: str) -> str:
    """构造按下载器实例隔离的 H&R 记录键。"""
    dl = str(downloader or "").strip().casefold()
    h = str(torrent_hash or "").strip().lower()
    return f"{dl}::{h}" if dl else f"::{h}"


def _parse_record_key(key: str, record: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
    """解析记录键为 (downloader_norm, hash_lower)，兼容旧版裸 hash 键。"""
    raw_key = str(key or "").strip()
    if "::" in raw_key:
        dl, h = raw_key.split("::", 1)
        return dl.strip().casefold(), h.strip().lower()
    dl_from_rec = str((record or {}).get("downloader") or "").strip().casefold()
    return dl_from_rec, raw_key.lower()


def _lookup_hr_record(
    records: Dict[str, Dict[str, Any]],
    downloader: str,
    torrent_hash: str,
) -> Optional[Dict[str, Any]]:
    """按下载器实例精确查找 H&R 记录，并兼容无下载器通配记录。"""
    if not torrent_hash:
        return None
    h = torrent_hash.lower()
    dl = str(downloader or "").strip().casefold()
    exact = records.get(f"{dl}::{h}") if dl else None
    wildcard = records.get(f"::{h}")
    if exact and wildcard:
        merged = dict(wildcard)
        merged.update({k: v for k, v in exact.items() if v not in (None, "")})
        merged["tagged"] = bool(exact.get("tagged"))
        return merged
    return exact or wildcard


class QBAutoClean(_PluginBase):
    """QB 自动清理插件（支持 H&R 自动识别与满期清理、站点打标与孤儿空标签回收）。"""

    # 插件名称
    plugin_name = "QB 任务管家"
    # 插件描述
    plugin_desc = (
        "qBittorrent 一体化任务管家：自动打站点标签、自动识别 H&R 种子并在分享期满后安全清理（仅删任务、保留数据文件）、"
        "顺手回收孤儿空标签；静默运行不推送消息。"
    )
    # 插件图标
    plugin_icon = "https://raw.githubusercontent.com/yyhoworks/MoviePilot-Plugins/main/icons/qbautoclean.png"
    # 插件版本
    plugin_version = "1.4.2"
    # 插件作者
    plugin_author = "Felix Yang"
    # 作者主页
    author_url = "https://github.com/yyhoworks"
    # 插件配置项ID前缀
    plugin_config_prefix = "qbautoclean_"
    # 加载顺序
    plugin_order = 20
    # 可使用的用户级别
    auth_level = 1

    # 私有属性（运行时配置）
    _enabled = False
    _cron = "*/15 * * * *"
    _delay_minutes = 30
    _downloaders: List[str] = []
    _mponly = False
    _exclude_tags = "保留"
    _exclude_domains = ""
    _skip_paused = True
    _max_delete_per_run = 50
    _dry_run = False
    _hr_config: HRConfig = HRConfig()
    _hr_site_rules_text = ""
    _site_tag_enabled = False
    _site_tag_prefix = ""
    _clean_unused_tags = False
    _hr_detail_verify_enabled = False
    _hr_detail_verify_domains: Tuple[str, ...] = ()
    _hr_site_verify_before_clean = False
    _config_warnings: List[str] = []
    _records_lock: Optional[threading.Lock] = None
    _tag_ops_lock: Optional[threading.Lock] = None
    _recent_tag_timestamps: Optional[Dict[str, float]] = None
    _site_verifier: Optional[SiteHRVerifier] = None

    # 近期通过本插件写入 qB 的标签在 10 分钟内绝不被孤儿空标签清理误删
    _RECENT_TAG_PROTECT_SECONDS = 600.0
    # 非 H&R 新任务待补站点标签的保留上限（24 小时）
    _PENDING_SITE_TAG_TTL_SECONDS = 86400.0
    # 最近清理历史最大保留条数
    _MAX_CLEAN_HISTORY = 50

    def _get_run_lock(self) -> threading.Lock:
        """原子获取实例级清理执行锁，防止定时巡检、远程命令与手动按钮并发重叠执行。"""
        return self.__dict__.setdefault("_run_lock", threading.Lock())

    def _get_records_lock(self) -> threading.Lock:
        """原子获取实例级记录锁，防止并发事件/定时任务覆写持久化记录。"""
        return self.__dict__.setdefault("_records_lock", threading.Lock())

    def _get_tag_ops_lock(self) -> threading.Lock:
        """原子获取实例级标签操作锁，串行化并发事件打标与孤儿空标签清理（绝不与 _records_lock 嵌套）。"""
        return self.__dict__.setdefault("_tag_ops_lock", threading.Lock())

    def _get_recent_tag_map(self) -> Dict[str, float]:
        """获取实例级近期打标保护表（调用方需持有 _tag_ops_lock）。"""
        mapping = self.__dict__.get("_recent_tag_timestamps")
        if mapping is None:
            mapping = {}
            self._recent_tag_timestamps = mapping
        return mapping

    def _mark_recent_tags_unlocked(self, tags: List[str], now: Optional[float] = None) -> None:
        """在持有 _tag_ops_lock 时登记近期写入的标签，防止并发空标签清理误删。"""
        ts = time.time() if now is None else now
        recent = self._get_recent_tag_map()
        for tag in tags:
            clean = str(tag or "").strip()
            if clean:
                recent[clean.casefold()] = ts

    def _active_recent_tags_unlocked(self, now: Optional[float] = None) -> Set[str]:
        """在持有 _tag_ops_lock 时返回仍在保护窗口内的近期标签集合，并清理过期项。"""
        ts = time.time() if now is None else now
        recent = self._get_recent_tag_map()
        active: Set[str] = set()
        for key in list(recent.keys()):
            if (ts - recent[key]) <= self._RECENT_TAG_PROTECT_SECONDS:
                active.add(key)
            else:
                recent.pop(key, None)
        return active

    @staticmethod
    def _create_site_resolver() -> SiteNameResolver:
        """构造只读 SitesHelper 反查器（初始化异常显式标记 init_failed=True 以便按站名规则保守拦截）。"""
        try:
            return SiteNameResolver(SitesHelper(), init_failed=False)
        except Exception as err:
            logger.warning(f"QB 自动清理：初始化 SitesHelper 失败，站名反查不可用：{err}")
            return SiteNameResolver(None, init_failed=True)

    @staticmethod
    def _load_mp_site_creds(site_domain: str, site_name: str) -> Optional[Dict[str, Any]]:
        """从 MoviePilot SiteOper 读取站点 Cookie/UA/代理（凭据仅留内存，绝不落盘或打印）。"""
        try:
            from app.db.oper.site import SiteOper
        except Exception:
            return None
        try:
            oper = SiteOper()
            site = None
            if site_domain:
                site = oper.get_by_domain(site_domain)
                if not site and "." in site_domain:
                    parts = site_domain.split(".")
                    if len(parts) > 2:
                        site = oper.get_by_domain(".".join(parts[-2:]))
            if not site and site_name:
                site = oper.get_by_name(site_name)
            if not site:
                return None
            return {
                "url": str(getattr(site, "url", "") or "").strip(),
                "cookie": str(getattr(site, "cookie", "") or "").strip(),
                "ua": str(getattr(site, "ua", "") or "").strip(),
                "proxy": bool(getattr(site, "proxy", False)),
            }
        except Exception as err:
            logger.debug(f"QB 自动清理：读取站点 [{site_name or site_domain}] 配置失败：{err}")
            return None

    @staticmethod
    def _http_get_site_page(url: str, creds: Dict[str, Any]) -> Tuple[int, str, str]:
        """复用 MoviePilot RequestUtils 与系统代理执行只读 GET 请求（禁自动重定向防跨站泄漏 Cookie）。"""
        from app.sdk.config import settings
        from app.sdk.network import RequestUtils

        proxies = getattr(settings, "PROXY", None) if creds.get("proxy") else None
        req = RequestUtils(
            ua=creds.get("ua") or None,
            cookies=creds.get("cookie") or None,
            proxies=proxies,
            timeout=DEFAULT_HTTP_TIMEOUT_SECONDS,
        )
        resp = req.get_res(url, allow_redirects=False)
        if resp is None:
            raise RuntimeError("站点无响应或连接超时")
        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code in (301, 302, 303, 307, 308):
            headers = getattr(resp, "headers", None) or {}
            location = str(headers.get("Location") or headers.get("location") or "").strip()
            return status_code, location, str(getattr(resp, "text", "") or "")
        final_url = str(getattr(resp, "url", "") or url)
        return status_code, final_url, str(getattr(resp, "text", "") or "")

    def _get_site_verifier(self) -> SiteHRVerifier:
        """获取实例级站点 H&R 核验器（保留跨轮 30 分钟站级状态页缓存）。"""
        verifier = self.__dict__.get("_site_verifier")
        if verifier is None:
            verifier = SiteHRVerifier(
                site_loader=self._load_mp_site_creds,
                http_get=self._http_get_site_page,
            )
            self._site_verifier = verifier
        return verifier

    def init_plugin(self, config: Optional[Dict[str, Any]] = None) -> None:
        """读取配置并初始化插件运行状态。"""
        self.stop_service()
        self._get_run_lock()
        self._get_records_lock()
        self._get_tag_ops_lock()
        # 配置重载时清理旧的站方状态页缓存，避免沿用旧站点配置/凭据快照
        old_verifier = self.__dict__.get("_site_verifier")
        if old_verifier is not None and hasattr(old_verifier, "clear_cache"):
            old_verifier.clear_cache()
        self._site_verifier = None
        config = config or {}

        self._enabled = normalize_bool(config.get("enabled"), default=False)
        self._cron = str(config.get("cron") or "*/15 * * * *").strip() or "*/15 * * * *"

        delay_val = parse_non_negative_int(config.get("delay_minutes"))
        self._delay_minutes = 30 if delay_val is None else delay_val

        raw_downloaders = config.get("downloaders")
        self._downloaders = (
            [str(item) for item in raw_downloaders if item]
            if isinstance(raw_downloaders, list)
            else []
        )
        self._mponly = normalize_bool(config.get("mponly"), default=False)

        if "exclude_tags" in config:
            self._exclude_tags = str(config.get("exclude_tags") or "")
        else:
            self._exclude_tags = "保留"
        if "exclude_domains" in config:
            self._exclude_domains = str(config.get("exclude_domains") or "")
        else:
            self._exclude_domains = ""

        self._skip_paused = normalize_bool(config.get("skip_paused"), default=True)
        max_del = parse_non_negative_int(config.get("max_delete_per_run"))
        self._max_delete_per_run = max(1, 50 if max_del is None else max_del)
        self._dry_run = normalize_bool(config.get("dry_run"), default=False)

        # 轻量站点标签与空标签回收
        self._site_tag_enabled = normalize_bool(config.get("site_tag_enabled"), default=False)
        self._site_tag_prefix = str(config.get("site_tag_prefix") or "").strip()
        self._clean_unused_tags = normalize_bool(config.get("clean_unused_tags"), default=False)

        # 单种详情页 H&R 精准核验与满期前站方 H&R 状态核验
        self._hr_detail_verify_enabled = normalize_bool(config.get("hr_detail_verify_enabled"), default=False)
        self._hr_detail_verify_domains = tuple(split_csv_tokens(config.get("hr_detail_verify_domains")))
        self._hr_site_verify_before_clean = normalize_bool(config.get("hr_site_verify_before_clean"), default=False)

        # H&R 配置（老版本升级缺少新键时默认启用保护，且尊重已有永久豁免不产生意外删除）
        hr_enabled = normalize_bool(config.get("hr_enabled"), default=True)
        hr_auto_tag = normalize_bool(config.get("hr_auto_tag"), default=True)
        if "hr_tags" in config:
            hr_tags = tuple(split_csv_tokens(config.get("hr_tags")))
        else:
            hr_tags = ("H&R", "HR")

        default_seed_hours = parse_non_negative_float(config.get("hr_default_seed_hours"))
        if default_seed_hours is None:
            default_seed_hours = 168.0
        buffer_hours = parse_non_negative_float(config.get("hr_buffer_hours"))
        if buffer_hours is None:
            buffer_hours = 6.0
        default_ratio = parse_non_negative_float(config.get("hr_default_ratio"))
        if default_ratio is None:
            default_ratio = 0.0

        raw_ratio_mode = str(config.get("hr_ratio_mode") or "or").strip().lower()
        hr_ratio_mode = "and" if raw_ratio_mode == "and" else "or"

        raw_unknown_policy = str(config.get("hr_unknown_site_policy") or "default_rule").strip().lower()
        hr_unknown_site_policy = (
            "never_delete" if raw_unknown_policy == "never_delete" else "default_rule"
        )

        self._hr_site_rules_text = str(config.get("hr_site_rules") or "")
        site_rules, invalid_patterns, rule_warnings, has_unscoped_invalid = parse_hr_rules(
            self._hr_site_rules_text,
            default_ratio_mode=hr_ratio_mode,
        )

        self._hr_config = HRConfig(
            enabled=hr_enabled,
            auto_tag=hr_auto_tag,
            tags=hr_tags,
            default_seed_hours=default_seed_hours,
            buffer_hours=buffer_hours,
            default_ratio=default_ratio,
            ratio_mode=hr_ratio_mode,
            unknown_site_policy=hr_unknown_site_policy,
            site_rules=tuple(site_rules),
            invalid_patterns=tuple(invalid_patterns),
            has_unscoped_invalid_rules=has_unscoped_invalid,
            ratio_min_seeding_seconds=DEFAULT_RATIO_MIN_SEEDING_SECONDS,
        )

        overlap_warnings = find_config_overlaps(
            split_csv_tokens(self._exclude_tags),
            split_csv_tokens(self._exclude_domains),
            self._hr_config,
        )
        self._config_warnings = [*rule_warnings, *overlap_warnings]

        if self._enabled:
            logger.info(
                f"QB 自动清理已启用：周期[{self._cron}] 等待{self._delay_minutes}分钟 "
                f"下载器{self._downloaders or '全部qBittorrent'} 演练模式[{self._dry_run}] "
                f"H&R满期清理[{self._hr_config.enabled} 默认{self._hr_config.default_seed_hours:g}h+"
                f"{self._hr_config.buffer_hours:g}h 站点规则{len(self._hr_config.site_rules)}条] "
                f"详情页核验[{self._hr_detail_verify_enabled}] 删前站方核验[{self._hr_site_verify_before_clean}] "
                f"站点标签[{self._site_tag_enabled}] 空标签清理[{self._clean_unused_tags}]"
            )
            for warn in self._config_warnings:
                logger.warning(f"QB 自动清理配置提示：{warn}")

    def get_state(self) -> bool:
        """获取插件启用状态。"""
        return self._enabled

    @staticmethod
    def get_command() -> Optional[List[Dict[str, Any]]]:
        """注册 /qbclean 远程命令（dry=仅预览，run=强制执行）。"""
        return [
            {
                'cmd': '/qbclean',
                'event': EventType.PluginAction,
                'desc': 'QB 自动清理（dry=预览，run=强制执行）',
                'category': '',
                'data': {
                    'action': 'qbautoclean'
                }
            }
        ]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        """声明插件使用 Vue 3 联邦组件渲染配置与监控页面。"""
        return "vue", "dist/assets"

    def get_api(self) -> List[Dict[str, Any]]:
        """注册 Vue 联邦工作台所需的只读与操作 API。"""
        return [
            {
                "path": "/status",
                "endpoint": self.status_api,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "获取 QB 任务管家实时状态、保护队列、历史与站点清单",
            },
            {
                "path": "/dry_run",
                "endpoint": self.dry_run_api,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "执行一次模拟演练预览（不修改标签、不删除任务）",
            },
            {
                "path": "/run_now",
                "endpoint": self.run_now_api,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "立即执行一次清理（严格遵守 H&R 与站方核验规则，仅删任务保文件）",
            },
            {
                "path": "/refresh_site_cache",
                "endpoint": self.refresh_site_cache_api,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "清空站方 H&R 状态页缓存并立即演练复核一次",
            },
        ]

    @staticmethod
    def _list_qb_downloaders() -> List[Dict[str, str]]:
        """获取 MoviePilot 中已配置的 qBittorrent 下载器选项。"""
        options: List[Dict[str, str]] = []
        try:
            configs = DownloaderHelper().get_configs() or {}
            for item in configs.values():
                if str(getattr(item, "type", "") or "").lower() == "qbittorrent":
                    name = str(getattr(item, "name", "") or "").strip()
                    if name:
                        options.append({"title": name, "value": name})
        except Exception as err:
            logger.debug(f"QB 自动清理获取下载器列表失败：{err}")
        return options

    @staticmethod
    def _list_safe_mp_sites() -> List[Dict[str, Any]]:
        """读取 MoviePilot 已启用站点的脱敏基础信息（严禁返回 Cookie/Token/UA/RSS 等敏感字段）。"""
        sites_out: List[Dict[str, Any]] = []
        try:
            from app.db.oper.site import SiteOper
        except Exception:
            return sites_out
        try:
            active_sites = SiteOper().list_active() or []
        except Exception as err:
            logger.debug(f"QB 自动清理读取启用站点列表失败：{err}")
            return sites_out

        helper = None
        try:
            helper = SitesHelper()
        except Exception:
            helper = None

        seen_domains: Set[str] = set()
        for site in active_sites:
            domain = str(getattr(site, "domain", "") or "").strip().lower()
            name = str(getattr(site, "name", "") or "").strip()
            if not domain or domain in seen_domains:
                continue
            seen_domains.add(domain)
            is_public = bool(getattr(site, "public", False))
            is_render = bool(getattr(site, "render", False))
            schema = ""
            if helper is not None:
                try:
                    idx = helper.get_indexer(domain)
                    if isinstance(idx, dict):
                        schema = str(idx.get("schema") or "").strip()
                        if not is_public and idx.get("public"):
                            is_public = True
                    elif idx is not None:
                        schema = str(getattr(idx, "schema", "") or "").strip()
                except Exception:
                    schema = ""

            schema_low = schema.lower()
            if is_public:
                is_nexusphp = False
                arch_label = "公开站"
            elif schema_low:
                is_nexusphp = ("nexus" in schema_low) and ("rabbit" not in schema_low)
                arch_label = "NexusPHP" if is_nexusphp else schema
            else:
                is_nexusphp = not is_render
                arch_label = "SPA" if is_render else "NexusPHP"

            sites_out.append({
                "name": name or domain,
                "domain": domain,
                "is_public": is_public,
                "is_nexusphp": is_nexusphp,
                "arch": arch_label,
            })

        sites_out.sort(key=lambda s: (0 if s["is_nexusphp"] else 1, s["name"]))
        return sites_out

    def _load_clean_history_unlocked(self) -> List[Dict[str, Any]]:
        """读取持久化清理历史列表（调用方需持有 _records_lock）。"""
        raw = self.get_data("clean_history")
        if isinstance(raw, list):
            return [dict(item) for item in raw if isinstance(item, dict)]
        return []

    def _append_clean_history(self, entries: List[Dict[str, Any]]) -> None:
        """向 clean_history 追加本次真实清理记录（上限 50 条）。"""
        if not entries:
            return
        with self._get_records_lock():
            history = self._load_clean_history_unlocked()
            merged = list(entries) + history
            self.save_data("clean_history", merged[: self._MAX_CLEAN_HISTORY])

    def status_api(self) -> Dict[str, Any]:
        """返回插件完整运行状态、H&R 监控队列、清理历史与脱敏站点列表。"""
        last_run = self.get_data("last_run")
        if not isinstance(last_run, dict):
            last_run = {}
        hr_watchlist = self.get_data("hr_watchlist")
        if isinstance(hr_watchlist, dict):
            items = list(hr_watchlist.get("items") or [])
            total = int(hr_watchlist.get("total") or len(items))
        elif isinstance(hr_watchlist, list):
            items = list(hr_watchlist)
            total = len(items)
        else:
            items = []
            total = 0

        with self._get_records_lock():
            clean_history = self._load_clean_history_unlocked()

        normalized_items: List[Dict[str, Any]] = []
        for raw_item in items:
            if not isinstance(raw_item, dict):
                continue
            item = dict(raw_item)
            if not item.get("status_key"):
                lbl = str(item.get("status_label") or "")
                clr = str(item.get("status_color") or "")
                if "站方" in lbl:
                    item["status_key"] = "site_block"
                elif clr == "success" or "已达标" in lbl:
                    item["status_key"] = "ready"
                elif clr == "error" or "异常" in lbl or "暂停" in lbl:
                    item["status_key"] = "error"
                elif "下载中" in lbl:
                    item["status_key"] = "downloading"
                elif "豁免" in lbl:
                    item["status_key"] = "exempt"
                else:
                    item["status_key"] = "seeding"
            if "progress_pct" not in item:
                item["progress_pct"] = 100 if item["status_key"] in ("ready", "site_block") else 0
            normalized_items.append(item)
        items = normalized_items

        site_blocked = sum(1 for it in items if it.get("status_key") == "site_block")
        ready_count = sum(1 for it in items if it.get("status_key") == "ready")
        seeding_count = sum(1 for it in items if it.get("status_key") in ("seeding", "downloading", "disabled"))
        error_count = sum(1 for it in items if it.get("status_key") == "error")

        sites = self._list_safe_mp_sites()
        verify_domains = list(self._hr_detail_verify_domains)
        if self._hr_detail_verify_enabled:
            if not verify_domains or "*" in verify_domains:
                verify_site_count = len(sites)
            else:
                verify_site_count = len(verify_domains)
        else:
            verify_site_count = 0

        return {
            "code": 0,
            "data": {
                "version": self.plugin_version,
                "enabled": bool(self._enabled),
                "dry_run": bool(self._dry_run),
                "cron": self._cron,
                "delay_minutes": self._delay_minutes,
                "hr_enabled": bool(self._hr_config.enabled),
                "hr_buffer_hours": self._hr_config.buffer_hours,
                "hr_default_seed_hours": self._hr_config.default_seed_hours,
                "hr_detail_verify_enabled": bool(self._hr_detail_verify_enabled),
                "hr_detail_verify_domains": verify_domains,
                "hr_site_verify_before_clean": bool(self._hr_site_verify_before_clean),
                "site_tag_enabled": bool(self._site_tag_enabled),
                "clean_unused_tags": bool(self._clean_unused_tags),
                "warnings": list(self._config_warnings),
                "last_run": last_run,
                "watchlist": {
                    "total": total,
                    "items": items,
                },
                "clean_history": clean_history[:30],
                "stats": {
                    "protected_total": total,
                    "seeding_count": seeding_count,
                    "site_blocked_count": site_blocked,
                    "ready_count": ready_count,
                    "error_count": error_count,
                    "recent_cleaned_count": len(clean_history),
                    "verify_site_count": verify_site_count,
                    "last_unused_tags_removed": int(last_run.get("unused_tags_removed") or 0),
                },
                "downloaders": self._list_qb_downloaders(),
                "sites": sites,
            },
        }

    def dry_run_api(self) -> Dict[str, Any]:
        """执行一次模拟演练，返回预计清理候选与保护统计（不写标签、不删任务）。"""
        lock = self._get_run_lock()
        if not lock.acquire(blocking=False):
            return {"code": 1, "msg": "已有清理或演练任务正在运行，请稍后重试"}
        try:
            summary, _ = self._run_clean(dry_run=True)
            preview = list(self.__dict__.get("_last_preview_candidates") or [])
            watchlist = self.get_data("hr_watchlist") or {"total": 0, "items": []}
            return {
                "code": 0,
                "msg": "模拟演练完成（未修改 qB）",
                "data": {
                    "summary": summary,
                    "candidates": preview,
                    "candidate_count": len(preview),
                    "watchlist": watchlist,
                },
            }
        except Exception as err:
            logger.error(f"QB 自动清理演练接口执行异常：{err}")
            return {"code": 1, "msg": f"模拟演练失败：{err}"}
        finally:
            lock.release()

    def run_now_api(self) -> Dict[str, Any]:
        """立即执行一次真实清理（仍严格遵守全部 H&R、安全缓冲与站方核验边界）。"""
        lock = self._get_run_lock()
        if not lock.acquire(blocking=False):
            return {"code": 1, "msg": "已有清理或演练任务正在运行，请稍后重试"}
        try:
            effective_dry = bool(self._dry_run)
            summary, deleted = self._run_clean(dry_run=effective_dry)
            preview = list(self.__dict__.get("_last_preview_candidates") or []) if effective_dry else []
            return {
                "code": 0,
                "msg": (
                    f"当前为演练模式，预计清理 {len(preview)} 个任务（未执行删除）"
                    if effective_dry
                    else f"清理执行完成：安全移除 {len(deleted)} 个任务（源文件已保留）"
                ),
                "data": {
                    "summary": summary,
                    "dry_run": effective_dry,
                    "deleted": deleted,
                    "deleted_count": len(deleted),
                    "candidates": preview,
                },
            }
        except Exception as err:
            logger.error(f"QB 自动清理手动执行接口异常：{err}")
            return {"code": 1, "msg": f"执行清理失败：{err}"}
        finally:
            lock.release()

    def refresh_site_cache_api(self) -> Dict[str, Any]:
        """清空站方 H&R 状态页缓存并触发一次演练复核。"""
        lock = self._get_run_lock()
        if not lock.acquire(blocking=False):
            return {"code": 1, "msg": "已有清理或演练任务正在运行，请稍后重试"}
        try:
            self._get_site_verifier().clear_cache()
            summary, _ = self._run_clean(dry_run=True)
            watchlist = self.get_data("hr_watchlist") or {"total": 0, "items": []}
            return {
                "code": 0,
                "msg": "已清空站方 H&R 缓存并完成实时复核",
                "data": {
                    "summary": summary,
                    "watchlist": watchlist,
                },
            }
        except Exception as err:
            logger.error(f"QB 自动清理刷新站方 H&R 缓存异常：{err}")
            return {"code": 1, "msg": f"刷新站方核验失败：{err}"}
        finally:
            lock.release()

    def get_service(self) -> Optional[List[Dict[str, Any]]]:
        """注册定时清理服务。"""
        if not self._enabled or not self._cron:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._cron)
        except Exception as err:
            logger.error(f"QB 自动清理执行周期无效：{self._cron}（{err}）")
            return []
        return [
            {
                'id': 'QBAutoClean',
                'name': 'QB 已完成任务清理',
                'trigger': trigger,
                'func': self.clean,
                'kwargs': {}
            }
        ]

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """Vue 模式：返回空表单和完整默认配置模型，由远程 Config.vue 渲染。"""
        return [], dict(DEFAULT_CONFIG)

    def get_page(self) -> Optional[List[dict]]:
        """Vue 模式：详情页由远程 Page.vue 组件渲染。"""
        return []

    @eventmanager.register(EventType.DownloadAdded)
    def on_download_added(self, event: Event = None) -> None:
        """监听 MoviePilot 下载入库事件：登记 H&R 保护记录，并按需合并补打 H&R 与站点标签。"""
        if not self._enabled:
            return
        if not event or not event.event_data:
            return

        site_resolver = self._create_site_resolver()
        meta = extract_download_added_metadata(event.event_data, site_resolver=site_resolver)
        if not meta:
            return

        hr_info = extract_download_added_hr_info(
            event.event_data,
            self._hr_config,
            site_resolver=site_resolver,
        )
        torrent_hash = meta["hash"]
        downloader = meta["downloader"]
        page_url = meta["page_url"]
        safe_page_url = sanitize_detail_page_url(page_url)
        torrent_id = extract_torrent_id_from_url(page_url)

        tags_to_add: List[str] = []
        rec_key = _make_record_key(downloader, torrent_hash)
        was_hr_tagged = False

        # 判断是否需要触发单种详情页 H&R 核验（入库仅查 1 次）
        domain_matches_detail_verify = bool(
            self._hr_detail_verify_enabled
            and should_verify_detail_page(meta["site_domain"], meta["site_name"], self._hr_detail_verify_domains)
        )
        has_explicit_detail_domains = bool(
            self._hr_detail_verify_domains and not any(d == "*" for d in self._hr_detail_verify_domains)
        )
        need_detail_verify = bool(domain_matches_detail_verify and page_url)

        # 显式指定了该站需要详情页核验，但事件缺失 page_url → fail-closed 保守保护
        if domain_matches_detail_verify and not page_url and has_explicit_detail_domains and hr_info is None:
            hr_info = {
                "hash": torrent_hash,
                "site_name": meta["site_name"],
                "site_domain": meta["site_domain"],
                "page_url": "",
                "name": meta["name"],
                "downloader": downloader,
                "source": "详情页核验缺失链接(保守保护)",
            }
            logger.warning(
                f"QB 自动清理：任务 [{meta['name'] or torrent_hash}] 命中详情页核验站点但缺少 page_url，保守按 H&R 保护"
            )

        # 1. 在任何可能阻塞的网络请求前先写入保护记录（含所有 need_detail_verify 路径的 detail_verifying=True 锁）
        verify_token = uuid.uuid4().hex if need_detail_verify else ""
        created_placeholder = False
        if hr_info is not None:
            now = time.time()
            with self._get_records_lock():
                records = self._load_hr_records_unlocked()
                existing = records.get(rec_key)
                detected_at = (
                    float(existing.get("detected_at"))
                    if isinstance(existing, dict) and existing.get("detected_at")
                    else now
                )
                was_hr_tagged = bool(existing.get("tagged")) if isinstance(existing, dict) else False
                rec_entry: Dict[str, Any] = {
                    "hash": torrent_hash,
                    "name": hr_info["name"] or (existing.get("name", "") if isinstance(existing, dict) else ""),
                    "site_name": hr_info["site_name"] or (existing.get("site_name", "") if isinstance(existing, dict) else ""),
                    "site_domain": hr_info["site_domain"] or (existing.get("site_domain", "") if isinstance(existing, dict) else ""),
                    "downloader": downloader or (existing.get("downloader", "") if isinstance(existing, dict) else ""),
                    "page_url": safe_page_url or (sanitize_detail_page_url(str(existing.get("page_url", ""))) if isinstance(existing, dict) else ""),
                    "torrent_id": torrent_id or (existing.get("torrent_id", "") if isinstance(existing, dict) else ""),
                    "source": hr_info["source"],
                    "detected_at": detected_at,
                    "last_seen_at": now,
                    "tagged": was_hr_tagged,
                    "detail_verifying": bool(need_detail_verify),
                }
                if need_detail_verify:
                    rec_entry["verify_token"] = verify_token
                    rec_entry["verify_started_at"] = now
                if isinstance(existing, dict):
                    for carry_key in ("required_seed_hours", "hr_page_mode", "detail_verified"):
                        if existing.get(carry_key) is not None and carry_key not in rec_entry:
                            rec_entry[carry_key] = existing[carry_key]
                records[rec_key] = rec_entry
                self._warn_if_records_large(records)
                self.save_data("hr_records", records)
        elif need_detail_verify:
            now = time.time()
            with self._get_records_lock():
                records = self._load_hr_records_unlocked()
                existing = records.get(rec_key)
                if isinstance(existing, dict):
                    existing["detail_verifying"] = True
                    existing["verify_token"] = verify_token
                    existing["verify_started_at"] = now
                    existing["last_seen_at"] = now
                    if safe_page_url and not existing.get("page_url"):
                        existing["page_url"] = safe_page_url
                    if torrent_id and not existing.get("torrent_id"):
                        existing["torrent_id"] = torrent_id
                    records[rec_key] = existing
                else:
                    created_placeholder = True
                    records[rec_key] = {
                        "hash": torrent_hash,
                        "name": meta["name"],
                        "site_name": meta["site_name"],
                        "site_domain": meta["site_domain"],
                        "downloader": downloader,
                        "page_url": safe_page_url,
                        "torrent_id": torrent_id,
                        "source": "详情页核验中",
                        "detected_at": now,
                        "last_seen_at": now,
                        "tagged": False,
                        "detail_verifying": True,
                        "verify_token": verify_token,
                        "verify_started_at": now,
                    }
                self.save_data("hr_records", records)

        # 1.5 按需执行单种详情页 H&R 核验（在锁外请求 HTTP，try/except/finally 保证不遗留永久锁）
        if need_detail_verify:
            finalized = False
            try:
                try:
                    detail_res = self._get_site_verifier().verify_detail_page(
                        page_url=page_url,
                        site_domain=meta["site_domain"],
                        site_name=meta["site_name"],
                        cookie=meta["site_cookie"],
                        ua=meta["site_ua"],
                        use_proxy=meta["site_proxy"],
                    )
                except Exception as err:
                    detail_res = None
                    unexpected_err = f"详情页核验发生未预期异常：{err}"
                else:
                    unexpected_err = ""

                now_after = time.time()
                if detail_res is not None and detail_res.status == "non_hr" and hr_info is None:
                    # 详情页确认有效且不含 H&R 标记 → 仅撤回本次新建的临时占位记录；已有记录仅解锁
                    with self._get_records_lock():
                        records = self._load_hr_records_unlocked()
                        cur = records.get(rec_key)
                        if isinstance(cur, dict) and cur.get("verify_token") == verify_token:
                            if created_placeholder and cur.get("source") == "详情页核验中":
                                records.pop(rec_key, None)
                            else:
                                cur["detail_verifying"] = False
                                cur.pop("verify_token", None)
                                cur.pop("verify_started_at", None)
                                if detail_res.hr_page_mode:
                                    cur["hr_page_mode"] = detail_res.hr_page_mode
                                records[rec_key] = cur
                            self.save_data("hr_records", records)
                    finalized = True
                    logger.info(
                        f"QB 自动清理：详情页核验确认非 H&R [{meta['name'] or torrent_hash}] "
                        f"站点[{meta['site_name'] or meta['site_domain'] or '未知'}]"
                    )
                elif detail_res is not None and detail_res.status == "hr":
                    marker_src = f"详情页核验({detail_res.marker or 'H&R'})"
                    if hr_info is None:
                        hr_info = {
                            "hash": torrent_hash,
                            "site_name": meta["site_name"],
                            "site_domain": meta["site_domain"],
                            "page_url": safe_page_url,
                            "name": meta["name"],
                            "downloader": downloader,
                            "source": marker_src,
                        }
                    elif marker_src not in hr_info["source"]:
                        hr_info["source"] = f"{hr_info['source']}+{marker_src}"
                    with self._get_records_lock():
                        records = self._load_hr_records_unlocked()
                        existing = records.get(rec_key) if isinstance(records.get(rec_key), dict) else {}
                        detected_at = float(existing.get("detected_at") or now_after)
                        was_hr_tagged = bool(existing.get("tagged"))
                        rec_payload: Dict[str, Any] = {
                            "hash": torrent_hash,
                            "name": hr_info["name"] or existing.get("name", ""),
                            "site_name": hr_info["site_name"] or existing.get("site_name", ""),
                            "site_domain": hr_info["site_domain"] or existing.get("site_domain", ""),
                            "downloader": downloader or existing.get("downloader", ""),
                            "page_url": safe_page_url or sanitize_detail_page_url(str(existing.get("page_url", ""))),
                            "torrent_id": torrent_id or existing.get("torrent_id", ""),
                            "source": hr_info["source"],
                            "detected_at": detected_at,
                            "last_seen_at": now_after,
                            "tagged": was_hr_tagged,
                            "detail_verifying": False,
                            "detail_verified": "hr",
                        }
                        if detail_res.seed_hours is not None and detail_res.seed_hours > 0:
                            rec_payload["required_seed_hours"] = detail_res.seed_hours
                        elif existing.get("required_seed_hours") is not None:
                            rec_payload["required_seed_hours"] = existing["required_seed_hours"]
                        if detail_res.hr_page_mode:
                            rec_payload["hr_page_mode"] = detail_res.hr_page_mode
                        elif existing.get("hr_page_mode"):
                            rec_payload["hr_page_mode"] = existing["hr_page_mode"]
                        records[rec_key] = rec_payload
                        self._warn_if_records_large(records)
                        self.save_data("hr_records", records)
                    finalized = True
                elif detail_res is not None and detail_res.status == "non_hr" and hr_info is not None:
                    # 已有 MP3/站点规则判定为 H&R，绝不解除已有 H&R 保护，仅解锁并补充 hr_page_mode
                    with self._get_records_lock():
                        records = self._load_hr_records_unlocked()
                        cur = records.get(rec_key)
                        if isinstance(cur, dict):
                            if cur.get("verify_token") == verify_token:
                                cur["detail_verifying"] = False
                                cur.pop("verify_token", None)
                                cur.pop("verify_started_at", None)
                            if detail_res.hr_page_mode:
                                cur["hr_page_mode"] = detail_res.hr_page_mode
                            cur["last_seen_at"] = now_after
                            records[rec_key] = cur
                            self.save_data("hr_records", records)
                    finalized = True
                else:
                    # detail_res.status == "error" 或未预期异常 → fail-closed 保守按 H&R 保护
                    err_reason = unexpected_err or (detail_res.reason if detail_res is not None else "详情页核验失败")
                    err_src = "详情页核验失败(保守保护)"
                    if hr_info is None:
                        hr_info = {
                            "hash": torrent_hash,
                            "site_name": meta["site_name"],
                            "site_domain": meta["site_domain"],
                            "page_url": safe_page_url,
                            "name": meta["name"],
                            "downloader": downloader,
                            "source": err_src,
                        }
                    with self._get_records_lock():
                        records = self._load_hr_records_unlocked()
                        existing = records.get(rec_key) if isinstance(records.get(rec_key), dict) else {}
                        detected_at = float(existing.get("detected_at") or now_after)
                        was_hr_tagged = bool(existing.get("tagged"))
                        rec_err: Dict[str, Any] = {
                            "hash": torrent_hash,
                            "name": hr_info["name"] or existing.get("name", ""),
                            "site_name": hr_info["site_name"] or existing.get("site_name", ""),
                            "site_domain": hr_info["site_domain"] or existing.get("site_domain", ""),
                            "downloader": downloader or existing.get("downloader", ""),
                            "page_url": safe_page_url or sanitize_detail_page_url(str(existing.get("page_url", ""))),
                            "torrent_id": torrent_id or existing.get("torrent_id", ""),
                            "source": hr_info["source"],
                            "detected_at": detected_at,
                            "last_seen_at": now_after,
                            "tagged": was_hr_tagged,
                            "detail_verifying": False,
                            "detail_verified": "error",
                        }
                        if existing.get("required_seed_hours") is not None:
                            rec_err["required_seed_hours"] = existing["required_seed_hours"]
                        if detail_res is not None and detail_res.hr_page_mode:
                            rec_err["hr_page_mode"] = detail_res.hr_page_mode
                        elif existing.get("hr_page_mode"):
                            rec_err["hr_page_mode"] = existing["hr_page_mode"]
                        records[rec_key] = rec_err
                        self._warn_if_records_large(records)
                        self.save_data("hr_records", records)
                    finalized = True
                    logger.warning(
                        f"QB 自动清理：详情页 H&R 核验失败 [{meta['name'] or torrent_hash}] "
                        f"站点[{meta['site_name'] or meta['site_domain'] or '未知'}] "
                        f"原因[{err_reason}]，已保守按 H&R 保护"
                    )
            finally:
                if not finalized and verify_token:
                    with self._get_records_lock():
                        records = self._load_hr_records_unlocked()
                        cur = records.get(rec_key)
                        if isinstance(cur, dict) and cur.get("verify_token") == verify_token:
                            cur["detail_verifying"] = False
                            cur["detail_verified"] = "error"
                            if cur.get("source") == "详情页核验中":
                                cur["source"] = "详情页核验失败(保守保护)"
                            cur.pop("verify_token", None)
                            cur.pop("verify_started_at", None)
                            records[rec_key] = cur
                            self.save_data("hr_records", records)

        if hr_info is not None and not was_hr_tagged and self._hr_config.auto_tag and self._hr_config.tags:
            tags_to_add.append(self._hr_config.primary_tag)

        # 2. 若启用自动站点标签，合并入同一批打标列表（避免重复 RPC）
        site_tag = ""
        if self._site_tag_enabled and meta["site_name"]:
            site_tag = format_site_tag(meta["site_name"], self._site_tag_prefix)
            if site_tag and site_tag.casefold() not in {t.casefold() for t in tags_to_add}:
                tags_to_add.append(site_tag)

        tagged_ok = False
        if tags_to_add and not self._dry_run:
            if not self._downloaders or not downloader or downloader in self._downloaders:
                with self._get_tag_ops_lock():
                    self._mark_recent_tags_unlocked(tags_to_add)
                    tagged_ok = self._try_tag_torrent(
                        torrent_hash=torrent_hash,
                        downloader_name=downloader,
                        tags=tags_to_add,
                    )
                if tagged_ok and hr_info is not None and not was_hr_tagged and self._hr_config.auto_tag and self._hr_config.tags:
                    with self._get_records_lock():
                        latest = self._load_hr_records_unlocked()
                        if rec_key in latest:
                            latest[rec_key]["tagged"] = True
                            self.save_data("hr_records", latest)

        # 3. 若开启自动站点标签但未能即时打标（如 qB 5.x 新任务索引延迟），单独落盘待补站点标签
        #    绝不写入 hr_records，避免给普通任务制造 H&R 假阳性
        if site_tag and not tagged_ok and not self._dry_run:
            if not self._downloaders or not downloader or downloader in self._downloaders:
                now_ts = time.time()
                with self._get_records_lock():
                    pending_map = self._load_pending_site_tags_unlocked()
                    pending_map[rec_key] = {
                        "hash": torrent_hash,
                        "downloader": downloader,
                        "site_name": meta["site_name"],
                        "site_tag": site_tag,
                        "created_at": now_ts,
                    }
                    self.save_data("pending_site_tags", pending_map)

        if hr_info is not None:
            logger.info(
                f"QB 自动清理：捕获 H&R 种子 [{hr_info['name'] or torrent_hash}] "
                f"下载器[{downloader or '未指定'}] "
                f"站点[{hr_info['site_name'] or hr_info['site_domain'] or '未知'}] "
                f"来源[{hr_info['source']}] 自动打标[{tagged_ok or was_hr_tagged}]"
            )
        elif site_tag and tagged_ok:
            logger.info(
                f"QB 自动清理：已为新任务 [{meta['name'] or torrent_hash}] 打站点标签 [{site_tag}]"
            )
        elif site_tag and not self._dry_run:
            logger.debug(
                f"QB 自动清理：新任务 [{meta['name'] or torrent_hash}] 暂未就绪，已登记待补站点标签 [{site_tag}]"
            )

    def _try_tag_torrent(self, torrent_hash: str, downloader_name: str, tags: List[str]) -> bool:
        """尝试向 qBittorrent 指定任务追加标签（失败时留待定时巡检补打）。"""
        clean_tags = [str(t).strip() for t in tags if str(t).strip()]
        if not torrent_hash or not clean_tags:
            return False
        try:
            helper = DownloaderHelper()
            configs = helper.get_configs() or {}
        except Exception as err:
            logger.debug(f"QB 自动清理：自动打标读取下载器配置失败：{err}")
            return False

        if downloader_name:
            target_names = [downloader_name]
        elif self._downloaders:
            target_names = list(self._downloaders)
        else:
            target_names = [
                name for name, conf in configs.items()
                if str(getattr(conf, "type", "") or "").lower() == "qbittorrent"
            ]

        for name in target_names:
            try:
                service = helper.get_service(name)
                if not service or not service.instance:
                    continue
                if not helper.is_downloader(service_type="qbittorrent", service=service):
                    continue
                client = service.instance
                if client.is_inactive():
                    client.reconnect()
                if client.is_inactive():
                    continue
                # 确认任务已可查询，避免 qB 5.x 新任务索引延迟导致假成功
                found, err = client.get_torrents(ids=torrent_hash)
                if err or not found:
                    continue
                if client.set_torrents_tag(ids=torrent_hash, tags=clean_tags):
                    return True
            except Exception as err:
                logger.debug(f"QB 自动清理：在下载器 {name} 为 {torrent_hash} 打标失败：{err}")
        return False

    def _load_hr_records_unlocked(self) -> Dict[str, Dict[str, Any]]:
        """读取并归一化持久化 H&R 记录（调用方需持有 _records_lock）。"""
        raw = self.get_data("hr_records")
        if not isinstance(raw, dict):
            return {}
        cleaned: Dict[str, Dict[str, Any]] = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(value, dict):
                continue
            dl_norm, h_lower = _parse_record_key(key, value)
            if not h_lower:
                continue
            norm_key = _make_record_key(dl_norm, h_lower)
            entry = dict(value)
            entry["hash"] = h_lower
            if dl_norm and not entry.get("downloader"):
                entry["downloader"] = dl_norm
            cleaned[norm_key] = entry
        return cleaned

    def _load_pending_site_tags_unlocked(self) -> Dict[str, Dict[str, Any]]:
        """读取待补站点标签记录（与 hr_records 完全隔离，调用方需持有 _records_lock）。"""
        raw = self.get_data("pending_site_tags")
        if not isinstance(raw, dict):
            return {}
        cleaned: Dict[str, Dict[str, Any]] = {}
        for key, value in raw.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(value, dict):
                continue
            dl_norm, h_lower = _parse_record_key(key, value)
            if not h_lower:
                continue
            norm_key = _make_record_key(dl_norm, h_lower)
            entry = dict(value)
            entry["hash"] = h_lower
            if dl_norm and not entry.get("downloader"):
                entry["downloader"] = dl_norm
            cleaned[norm_key] = entry
        return cleaned

    def _reconcile_pending_site_tags(
        self,
        *,
        resolved_keys: Set[Tuple[str, str]],
        deleted_entries: List[Tuple[str, str, float]],
        now: float,
    ) -> None:
        """在锁内清理已完成补标、已删除或超 24 小时过期的待补站点标签记录。"""
        with self._get_records_lock():
            pending_map = self._load_pending_site_tags_unlocked()
            if not pending_map:
                return
            changed = False
            for dl_name, h_lower in resolved_keys:
                if pending_map.pop(_make_record_key(dl_name, h_lower), None) is not None:
                    changed = True
                if pending_map.pop(_make_record_key("", h_lower), None) is not None:
                    changed = True
            for dl_name, h_lower, snapshot_ts in deleted_entries:
                rec_key = _make_record_key(dl_name, h_lower)
                rec = pending_map.get(rec_key)
                if rec is not None and float(rec.get("created_at") or 0) <= snapshot_ts:
                    pending_map.pop(rec_key, None)
                    changed = True
            for key in list(pending_map.keys()):
                created_at = float(pending_map[key].get("created_at") or 0)
                if created_at > 0 and (now - created_at) >= self._PENDING_SITE_TAG_TTL_SECONDS:
                    pending_map.pop(key, None)
                    changed = True
            if changed:
                self.save_data("pending_site_tags", pending_map)

    @staticmethod
    def _warn_if_records_large(records: Dict[str, Dict[str, Any]]) -> None:
        """记录数超阈值仅告警，绝不静默淘汰活跃保护记录。"""
        if len(records) > HR_RECORD_WARN_THRESHOLD:
            logger.warning(
                f"QB 自动清理：H&R 保护记录数量已达 {len(records)} 条（超过 {HR_RECORD_WARN_THRESHOLD}），"
                f"为确保不丢失保护不会自动裁剪，请确认下载器状态正常"
            )

    def _reconcile_hr_records(
        self,
        *,
        seen_by_downloader: Dict[str, Set[str]],
        newly_tagged_keys: Set[Tuple[str, str]],
        deleted_entries: List[Tuple[str, str, float]],
        healthy_downloaders: Set[str],
        scanned_all_configured: bool,
        now: float,
    ) -> None:
        """在锁内按下载器实例隔离更新 H&R 记录，绝不误删其他实例或巡检期间新入库的记录。"""
        healthy_norm = {d.strip().casefold() for d in healthy_downloaders if d}
        seen_norm: Dict[str, Set[str]] = {
            d.strip().casefold(): {h.lower() for h in hashes}
            for d, hashes in seen_by_downloader.items()
        }
        all_seen_hashes: Set[str] = set()
        for hashes in seen_norm.values():
            all_seen_hashes.update(hashes)

        with self._get_records_lock():
            records = self._load_hr_records_unlocked()
            changed = False

            # 1. 仅移除本次实际删掉且期间未被新事件重登的 (downloader, hash) 记录
            for dl_name, h_lower, snapshot_ts in deleted_entries:
                rec_key = _make_record_key(dl_name, h_lower)
                rec = records.get(rec_key)
                if rec is not None:
                    rec_ts = float(rec.get("last_seen_at") or rec.get("detected_at") or 0)
                    if rec_ts <= snapshot_ts:
                        records.pop(rec_key, None)
                        changed = True
                wild_key = _make_record_key("", h_lower)
                wild_rec = records.get(wild_key)
                if wild_rec is not None and scanned_all_configured:
                    other_still_has = any(
                        h_lower in hashes
                        for dl_k, hashes in seen_norm.items()
                        if dl_k != dl_name.strip().casefold()
                    )
                    wild_ts = float(wild_rec.get("last_seen_at") or wild_rec.get("detected_at") or 0)
                    if not other_still_has and wild_ts <= snapshot_ts:
                        records.pop(wild_key, None)
                        changed = True

            # 2. 更新本轮观测到的活跃任务 last_seen_at 与补打标签状态（只增不减，不回退并发新时间戳）
            for dl_k, hashes in seen_norm.items():
                for h_lower in hashes:
                    for key_candidate in (_make_record_key(dl_k, h_lower), _make_record_key("", h_lower)):
                        rec = records.get(key_candidate)
                        if rec is not None:
                            prev_ts = float(rec.get("last_seen_at") or 0)
                            if now > prev_ts:
                                rec["last_seen_at"] = now
                                changed = True

            for dl_name, h_lower in newly_tagged_keys:
                rec_key = _make_record_key(dl_name, h_lower)
                rec = records.get(rec_key)
                if rec is not None and not rec.get("tagged"):
                    rec["tagged"] = True
                    changed = True

            # 3. 仅针对本轮完成健康全量扫描的下载器清理 7 天未出现的历史残留记录
            for key in list(records.keys()):
                rec = records[key]
                dl_k, h_lower = _parse_record_key(key, rec)
                last_ts = float(rec.get("last_seen_at") or rec.get("detected_at") or 0)
                if last_ts <= 0 or (now - last_ts) < HR_RECORD_PRUNE_GRACE_SECONDS:
                    continue
                if dl_k:
                    if dl_k in healthy_norm and h_lower not in seen_norm.get(dl_k, set()):
                        records.pop(key, None)
                        changed = True
                else:
                    if scanned_all_configured and h_lower not in all_seen_hashes:
                        records.pop(key, None)
                        changed = True

            if changed:
                self._warn_if_records_large(records)
                self.save_data("hr_records", records)

    def clean(self) -> None:
        """定时服务入口：执行一次清理（静默，仅写日志与运行摘要）。"""
        lock = self._get_run_lock()
        if not lock.acquire(blocking=False):
            logger.info("QB 自动清理：上一轮清理或演练尚未结束，跳过本次定时触发")
            return
        try:
            summary, deleted = self._run_clean(dry_run=self._dry_run)
            logger.info(f"QB 自动清理执行完成：{summary}；删除 {len(deleted)} 个任务")
        except Exception as err:
            logger.error(f"QB 自动清理执行异常：{err}")
        finally:
            lock.release()

    @eventmanager.register(EventType.PluginAction)
    def handle_command(self, event: Event = None) -> None:
        """响应 /qbclean 命令：立即执行清理（dry=仅预览，run=强制执行）。"""
        if not event or not event.event_data:
            return
        event_data = event.event_data
        if event_data.get("action") != "qbautoclean":
            return
        arg = str(event_data.get("arg_str") or "").strip().lower()
        if arg == "dry":
            dry_run = True
        elif arg == "run":
            dry_run = False
        else:
            dry_run = self._dry_run
        lock = self._get_run_lock()
        if not lock.acquire(blocking=False):
            busy_msg = "已有清理或演练任务正在运行，请稍后重试"
            logger.info(f"QB 自动清理命令跳过：{busy_msg}")
            channel = event_data.get("channel")
            userid = event_data.get("user")
            if channel or userid:
                self.post_message(
                    channel=channel,
                    title="QB 自动清理（预览）" if dry_run else "QB 自动清理",
                    text=busy_msg,
                    userid=userid,
                )
            return
        try:
            summary, deleted = self._run_clean(dry_run=dry_run)
        except Exception as err:
            logger.error(f"QB 自动清理命令执行异常：{err}")
            summary, deleted = f"执行异常：{err}", []
        finally:
            lock.release()
        logger.info(
            f"QB 自动清理命令{'预览' if dry_run else '执行'}完成：{summary}；删除 {len(deleted)} 个任务"
        )
        channel = event_data.get("channel")
        userid = event_data.get("user")
        if channel or userid:
            result_text = summary if dry_run else f"{summary}；共删除 {len(deleted)} 个任务"
            self.post_message(
                channel=channel,
                title="QB 自动清理（预览）" if dry_run else "QB 自动清理",
                text=result_text,
                userid=userid
            )

    def _run_clean(self, dry_run: bool) -> Tuple[str, List[str]]:
        """执行清理：遍历目标下载器，返回（摘要文本, 本次删除的任务名列表）。"""
        try:
            helper = DownloaderHelper()
            configs = helper.get_configs() or {}
        except Exception as err:
            logger.error(f"QB 自动清理获取下载器配置失败：{err}")
            return f"获取下载器配置失败：{err}", []

        all_qb_names = [
            name for name, conf in configs.items()
            if str(getattr(conf, "type", "") or "").lower() == "qbittorrent"
        ]
        if self._downloaders:
            names = list(self._downloaders)
            targeted_all_qb = set(all_qb_names).issubset(set(names))
        else:
            names = list(all_qb_names)
            targeted_all_qb = True

        if not names:
            logger.warning("QB 自动清理未找到可用下载器，跳过本轮")
            return "未找到可用下载器", []

        with self._get_records_lock():
            hr_records_snapshot = self._load_hr_records_unlocked()
            pending_site_tags_snapshot = self._load_pending_site_tags_unlocked()
            snapshot_ts = time.time()

        site_resolver = self._create_site_resolver()
        now = time.time()
        parts: List[str] = []
        deleted: List[str] = []
        watchlist: List[Dict[str, Any]] = []
        seen_by_downloader: Dict[str, Set[str]] = {}
        newly_tagged_keys: Set[Tuple[str, str]] = set()
        resolved_site_tag_keys: Set[Tuple[str, str]] = set()
        deleted_entries: List[Tuple[str, str, float]] = []
        cleaned_history_entries: List[Dict[str, Any]] = []
        preview_candidates: List[Dict[str, Any]] = []
        total_unused_cleaned = 0
        healthy_downloaders: Set[str] = set()
        all_healthy = True

        for name in names:
            try:
                part, removed, one_meta = self._clean_one(
                    helper=helper,
                    name=name,
                    dry_run=dry_run,
                    hr_records=hr_records_snapshot,
                    pending_site_tags_store=pending_site_tags_snapshot,
                    site_resolver=site_resolver,
                    now=now,
                )
            except Exception as err:
                logger.error(f"QB 自动清理处理下载器 {name} 异常：{err}")
                part, removed = f"{name}：异常", []
                one_meta = {"healthy": False}
            parts.append(part)
            deleted.extend(removed)
            total_unused_cleaned += int(one_meta.get("unused_cleaned") or 0)
            cleaned_history_entries.extend(one_meta.get("cleaned_entries") or ())
            preview_candidates.extend(one_meta.get("preview_items") or ())
            if one_meta.get("healthy"):
                healthy_downloaders.add(name)
                seen_by_downloader[name] = set(one_meta.get("seen_hashes") or ())
            else:
                all_healthy = False
            for h in one_meta.get("newly_tagged_hashes") or ():
                newly_tagged_keys.add((name, h))
            for h in one_meta.get("resolved_site_tag_hashes") or ():
                resolved_site_tag_keys.add((name, h))
            for h in one_meta.get("deleted_hashes") or ():
                deleted_entries.append((name, h, snapshot_ts))
            watchlist.extend(one_meta.get("watchlist") or ())

        self._reconcile_hr_records(
            seen_by_downloader=seen_by_downloader,
            newly_tagged_keys=newly_tagged_keys,
            deleted_entries=deleted_entries,
            healthy_downloaders=healthy_downloaders,
            scanned_all_configured=bool(targeted_all_qb and all_healthy and len(healthy_downloaders) == len(names)),
            now=now,
        )
        self._reconcile_pending_site_tags(
            resolved_keys=resolved_site_tag_keys,
            deleted_entries=deleted_entries,
            now=now,
        )

        if not dry_run and cleaned_history_entries:
            self._append_clean_history(cleaned_history_entries)
        self._last_preview_candidates = preview_candidates if dry_run else []

        watchlist.sort(key=lambda item: (item.get("_sort_priority", 9), item.get("_sort_remaining", float("inf"))))
        total_watchlist = len(watchlist)
        clean_watchlist = [
            {k: v for k, v in item.items() if not k.startswith("_")}
            for item in watchlist[:50]
        ]

        summary = "；".join(parts)
        self.save_data("last_run", {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "summary": summary,
            "deleted": deleted,
            "dry_run": dry_run,
            "unused_tags_removed": total_unused_cleaned,
        })
        self.save_data("hr_watchlist", {
            "total": total_watchlist,
            "items": clean_watchlist,
        })
        return summary, deleted

    def _clean_one(
        self,
        helper: DownloaderHelper,
        name: str,
        dry_run: bool,
        hr_records: Optional[Dict[str, Dict[str, Any]]] = None,
        pending_site_tags_store: Optional[Dict[str, Dict[str, Any]]] = None,
        site_resolver: Optional[SiteNameResolver] = None,
        now: Optional[float] = None,
    ) -> Tuple[str, List[str], Dict[str, Any]]:
        """处理单个下载器：统计候选 -> 删前复核 -> 删除 -> 补打剩余任务站点标签 -> 回收孤儿空标签。"""
        now = time.time() if now is None else now
        hr_records = hr_records or {}
        pending_site_tags_store = pending_site_tags_store or {}
        site_resolver = site_resolver or SiteNameResolver(None)

        service = helper.get_service(name)
        if not service or not service.instance:
            logger.warning(f"QB 自动清理：下载器 {name} 未连接或实例不存在，跳过")
            return f"{name}：未连接", [], {"healthy": False}
        if not helper.is_downloader(service_type="qbittorrent", service=service):
            logger.warning(f"QB 自动清理：下载器 {name} 类型为 {service.type}，仅支持 qBittorrent，跳过")
            return f"{name}：非 qBittorrent", [], {"healthy": False}
        client = service.instance
        try:
            if client.is_inactive():
                client.reconnect()
            if client.is_inactive():
                logger.warning(f"QB 自动清理：下载器 {name} 连接不可用，跳过")
                return f"{name}：连接不可用", [], {"healthy": False}
            torrents, error = client.get_torrents()
        except Exception as err:
            logger.error(f"QB 自动清理：读取下载器 {name} 任务列表失败：{err}")
            return f"{name}：读取失败", [], {"healthy": False}
        if error or torrents is None:
            logger.error(f"QB 自动清理：读取下载器 {name} 任务列表失败")
            return f"{name}：读取失败", [], {"healthy": False}

        candidates, stats, meta = self._collect_candidates(
            torrents=torrents,
            downloader_name=name,
            client=client,
            hr_records=hr_records,
            pending_site_tags_store=pending_site_tags_store,
            site_resolver=site_resolver,
            dry_run=dry_run,
            now=now,
        )
        logger.info(
            f"QB 自动清理[{name}]：总数{stats['total']} 未完成{stats['not_completed']} "
            f"状态异常{stats['unsafe_state']} 未到时间{stats['too_new']} 永久豁免{stats['excluded']} "
            f"H&R保护{stats['hr_protected']} H&R满期{stats['hr_passed']} "
            f"非MP{stats['non_mp']} 暂停{stats['paused']} 候选{stats['candidates']}"
        )

        meta["healthy"] = True
        meta["deleted_hashes"] = set()
        deleted_names: List[str] = []
        deleted_set: Set[str] = set()
        hr_deleted_count = 0
        dry_candidate_count = 0
        delete_failed = False

        if candidates:
            to_delete = candidates[: self._max_delete_per_run]
            to_delete, newly_blocked = self._recheck_candidates_against_latest_records(
                to_delete=to_delete,
                downloader_name=name,
                delay_seconds=max(0, int(self._delay_minutes)) * 60,
            )
            if newly_blocked:
                stats["hr_protected"] += len(newly_blocked)
                blocked_hashes = {b.get("_hash") for b in newly_blocked}
                meta["watchlist"] = [
                    item for item in meta.get("watchlist", [])
                    if item.get("_hash") not in blocked_hashes
                ]
                meta["watchlist"].extend(newly_blocked)

            if to_delete and self._hr_site_verify_before_clean:
                to_delete, site_blocked = self._verify_hr_candidates_with_site_pages(
                    to_delete=to_delete,
                    downloader_name=name,
                    now=now,
                )
                if site_blocked:
                    stats["hr_protected"] += len(site_blocked)
                    stats["hr_passed"] = max(0, stats["hr_passed"] - len(site_blocked))
                    site_blocked_hashes = {b.get("_hash") for b in site_blocked}
                    meta["watchlist"] = [
                        item for item in meta.get("watchlist", [])
                        if item.get("_hash") not in site_blocked_hashes
                    ]
                    meta["watchlist"].extend(site_blocked)

            if to_delete:
                name_list = "、".join(
                    f"{item['name']}[H&R满期]" if item.get("is_hr") else item["name"]
                    for item in to_delete
                )
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                if dry_run:
                    dry_candidate_count = len(to_delete)
                    meta["preview_items"] = [
                        {
                            "name": item["name"],
                            "downloader": name,
                            "site": (
                                (item.get("resolved_site_names") or [""])[0]
                                or (item.get("tracker_hosts") or [""])[0]
                                or "未知站点"
                            ),
                            "is_hr": bool(item.get("is_hr")),
                            "reason": (
                                item.get("hr_reason")
                                if item.get("is_hr")
                                else f"已完成且超过 {self._delay_minutes} 分钟"
                            ),
                        }
                        for item in to_delete
                    ]
                    logger.info(
                        f"QB 自动清理[{name}]：演练模式，将删除 {len(to_delete)} 个任务（仅删任务、保留文件）：{name_list}"
                    )
                else:
                    ids = [item["hash"] for item in to_delete]
                    try:
                        ok = client.delete_torrents(delete_file=False, ids=ids)
                    except Exception as err:
                        logger.error(f"QB 自动清理[{name}]：删除任务失败：{err}")
                        ok = False
                    if not ok:
                        delete_failed = True
                        logger.error(f"QB 自动清理[{name}]：删除接口返回失败：{name_list}")
                    else:
                        deleted_set = {h.lower() for h in ids}
                        meta["deleted_hashes"] = deleted_set
                        meta["watchlist"] = [
                            item for item in meta.get("watchlist", [])
                            if item.get("_hash") not in deleted_set
                        ]
                        meta["cleaned_entries"] = [
                            {
                                "time": now_str,
                                "name": item["name"],
                                "downloader": name,
                                "site": (
                                    (item.get("resolved_site_names") or [""])[0]
                                    or (item.get("tracker_hosts") or [""])[0]
                                    or "未知站点"
                                ),
                                "is_hr": bool(item.get("is_hr")),
                                "reason": (
                                    item.get("hr_reason")
                                    if item.get("is_hr")
                                    else f"非 H&R · 完成超 {self._delay_minutes} 分钟"
                                ),
                            }
                            for item in to_delete
                        ]
                        deleted_names = [item["name"] for item in to_delete]
                        hr_deleted_count = sum(1 for item in to_delete if item.get("is_hr"))
                        hr_del_note = f"（含 H&R 满期 {hr_deleted_count}）" if hr_deleted_count else ""
                        logger.info(
                            f"QB 自动清理[{name}]：已删除 {len(ids)} 个任务{hr_del_note}（仅删任务、保留文件）：{name_list}"
                        )

        # 对本轮未被删除的剩余任务补打站点标签（演练模式不写入 qB；受 _tag_ops_lock 保护）
        site_tagged_count = 0
        recently_added_tags: Set[str] = set()
        resolved_site_tag_hashes: Set[str] = set(meta.get("resolved_site_tag_hashes") or ())
        if self._site_tag_enabled and not dry_run:
            pending_list = [
                (item_hash_raw, item_name, site_tag)
                for item_hash_raw, item_name, site_tag in (meta.get("pending_site_tags") or ())
                if item_hash_raw.lower() not in deleted_set
            ]
            if pending_list:
                with self._get_tag_ops_lock():
                    self._mark_recent_tags_unlocked([st for _, _, st in pending_list])
                    for item_hash_raw, item_name, site_tag in pending_list:
                        try:
                            if client.set_torrents_tag(ids=item_hash_raw, tags=[site_tag]):
                                site_tagged_count += 1
                                recently_added_tags.add(site_tag)
                                resolved_site_tag_hashes.add(item_hash_raw.lower())
                        except Exception as err:
                            logger.debug(
                                f"QB 自动清理[{name}]：补打站点标签 [{site_tag}] 失败 [{item_name}]：{err}"
                            )
            if site_tagged_count:
                logger.info(f"QB 自动清理[{name}]：已为 {site_tagged_count} 个存量任务补打站点标签")
        meta["resolved_site_tag_hashes"] = resolved_site_tag_hashes

        # 回收 qB 孤儿空标签（仅清理无任何任务使用的非保护标签）
        unused_cleaned = 0
        if self._clean_unused_tags:
            unused_cleaned = self._cleanup_unused_tags_for_client(
                client=client,
                downloader_name=name,
                dry_run=dry_run,
                recently_added_tags=recently_added_tags,
            )
        meta["unused_cleaned"] = unused_cleaned

        hr_note = f"，H&R保护 {stats['hr_protected']}" if stats["hr_protected"] else ""
        tag_notes: List[str] = []
        if site_tagged_count:
            tag_notes.append(f"站标 {site_tagged_count}")
        if unused_cleaned:
            tag_notes.append(f"{'演练清孤儿标' if dry_run else '清孤儿标'} {unused_cleaned}")
        extra_note = f"，{'，'.join(tag_notes)}" if tag_notes else ""

        if delete_failed:
            return f"{name}：删除失败{hr_note}{extra_note}", [], meta
        if dry_run and dry_candidate_count:
            return f"{name}：演练候选 {dry_candidate_count}{hr_note}{extra_note}", [], meta
        if deleted_names:
            hr_del_note = f"（含 H&R 满期 {hr_deleted_count}）" if hr_deleted_count else ""
            return f"{name}：删除 {len(deleted_names)} 个{hr_del_note}{hr_note}{extra_note}", deleted_names, meta
        return f"{name}：候选 0（总数 {stats['total']}{hr_note}{extra_note}）", [], meta

    def _cleanup_unused_tags_for_client(
        self,
        *,
        client: Any,
        downloader_name: str,
        dry_run: bool,
        recently_added_tags: Set[str],
    ) -> int:
        """安全清理 qB 全局未使用的孤儿标签（与事件打标串行协调，严防误删并发新任务标签）。"""
        qbc = getattr(client, "qbc", None)
        if qbc is None or not hasattr(qbc, "torrents_tags"):
            return 0

        # 先在 _records_lock 下读取受保护的记录站名与待补标，避免与 _tag_ops_lock 嵌套
        protected_base: Set[str] = set(split_csv_tokens(self._exclude_tags))
        protected_base.update(self._hr_config.tags)
        protected_base.update(recently_added_tags)
        with self._get_records_lock():
            latest_hr_records = self._load_hr_records_unlocked()
            latest_pending_site_tags = self._load_pending_site_tags_unlocked()
        for rec in latest_hr_records.values():
            sn = str(rec.get("site_name") or "").strip()
            if sn:
                protected_base.add(format_site_tag(sn, self._site_tag_prefix))
                protected_base.add(format_site_tag(sn, ""))
        for prec in latest_pending_site_tags.values():
            st = str(prec.get("site_tag") or "").strip()
            if st:
                protected_base.add(st)

        # 在 _tag_ops_lock 内串行执行：读取全局标签 -> 二次回读全量任务 -> 合并近期事件打标保护 -> 删除孤儿标签
        with self._get_tag_ops_lock():
            try:
                all_tags = qbc.torrents_tags()
            except Exception as err:
                logger.debug(f"QB 自动清理[{downloader_name}]：读取 qB 全局标签列表失败，跳过空标签清理：{err}")
                return 0
            if not all_tags:
                return 0

            try:
                fresh_torrents, err = client.get_torrents()
            except Exception as err_exc:
                logger.warning(f"QB 自动清理[{downloader_name}]：回读任务列表失败，跳过空标签清理：{err_exc}")
                return 0
            if err or not fresh_torrents:
                # 列表为空或查询报错时保守跳过，防瞬时异常误清全局标签
                return 0

            used_tags: Set[str] = set()
            for torrent in fresh_torrents:
                tags, tags_known = extract_tags(torrent)
                if not tags_known:
                    logger.warning(
                        f"QB 自动清理[{downloader_name}]：存在缺失 tags 字段的任务，为防误删在用标签，跳过本轮空标签清理"
                    )
                    return 0
                used_tags.update(tags)

            protected = set(protected_base)
            protected.update(self._active_recent_tags_unlocked())

            unused = compute_unused_tags(all_tags, used_tags, protected)
            if not unused:
                return 0

            if dry_run:
                logger.info(
                    f"QB 自动清理[{downloader_name}]：演练模式，发现 {len(unused)} 个孤儿空标签：{'、'.join(unused)}"
                )
                return len(unused)

            try:
                ok = client.delete_torrents_tag(ids=None, tag=unused)
            except Exception as err:
                logger.error(f"QB 自动清理[{downloader_name}]：删除孤儿空标签失败：{err}")
                return 0
            if not ok:
                logger.warning(f"QB 自动清理[{downloader_name}]：删除孤儿空标签接口返回失败：{'、'.join(unused)}")
                return 0
            logger.info(f"QB 自动清理[{downloader_name}]：已清理 {len(unused)} 个孤儿空标签：{'、'.join(unused)}")
            return len(unused)

    def _recheck_candidates_against_latest_records(
        self,
        *,
        to_delete: List[Dict[str, Any]],
        downloader_name: str,
        delay_seconds: int,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """在执行删除前重新读取最新 hr_records，拦截巡检期间刚入库的 H&R 任务。"""
        with self._get_records_lock():
            latest_records = self._load_hr_records_unlocked()

        exclude_domains = split_csv_tokens(self._exclude_domains)
        verified: List[Dict[str, Any]] = []
        blocked_watch_items: List[Dict[str, Any]] = []

        for item in to_delete:
            h_lower = item["hash"].lower()
            latest_rec = _lookup_hr_record(latest_records, downloader_name, h_lower)
            if latest_rec is None and not item.get("is_hr"):
                verified.append(item)
                continue

            site_domain = str((latest_rec or {}).get("site_domain") or "")
            if exclude_domains and matches_exclude_domains(
                item["tracker_urls"],
                item["tracker_hosts"],
                exclude_domains,
                site_domain=site_domain,
            ):
                logger.info(f"QB 自动清理[{downloader_name}]：删前复核命中永久豁免域名，拦截 [{item['name']}]")
                continue

            decision = evaluate_hr_status(
                item["torrent"],
                tags=item["tags"],
                tags_known=item["tags_known"],
                tracker_urls=item["tracker_urls"],
                tracker_hosts=item["tracker_hosts"],
                tracker_known=item["tracker_known"],
                tracker_rpc_failed=item["tracker_rpc_failed"],
                hr_record=latest_rec,
                hr_config=self._hr_config,
                delay_seconds=delay_seconds,
                resolved_site_names=item.get("resolved_site_names") or (),
                site_lookup_failed=bool(item.get("site_lookup_failed")),
            )
            if decision.is_hr and not decision.allow_delete:
                logger.warning(
                    f"QB 自动清理[{downloader_name}]：删前复核捕获并发 H&R 记录，已拦截删除 [{item['name']}] "
                    f"原因[{decision.reason}]"
                )
                blocked_watch_items.append(
                    self._build_watchlist_item(
                        torrent_hash=h_lower,
                        torrent_name=item["name"] or h_lower,
                        progress=1.0,
                        state_lower=item["state_lower"],
                        permanently_excluded=False,
                        decision=decision,
                    )
                )
                continue

            item["is_hr"] = bool(decision.is_hr)
            item["hr_reason"] = decision.reason if decision.is_hr else ""
            verified.append(item)

        return verified, blocked_watch_items

    def _verify_hr_candidates_with_site_pages(
        self,
        *,
        to_delete: List[Dict[str, Any]],
        downloader_name: str,
        now: float,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """满期清理前对已满足本地做种时长的 H&R 候选二次核验站方 myhr.php/hnr.php 状态页。"""
        with self._get_records_lock():
            latest_records = self._load_hr_records_unlocked()

        verifier = self._get_site_verifier()
        approved: List[Dict[str, Any]] = []
        blocked_watch: List[Dict[str, Any]] = []

        for item in to_delete:
            if not item.get("is_hr"):
                approved.append(item)
                continue

            h_lower = item["hash"].lower()
            rec = _lookup_hr_record(latest_records, downloader_name, h_lower) or {}
            torrent_id = str(rec.get("torrent_id") or "").strip() or extract_torrent_id_from_url(
                str(rec.get("page_url") or "")
            )
            site_domain = str(rec.get("site_domain") or "").strip() or (
                item["tracker_hosts"][0] if item.get("tracker_hosts") else ""
            )
            site_name = str(rec.get("site_name") or "").strip() or (
                item["resolved_site_names"][0] if item.get("resolved_site_names") else ""
            )
            hr_page_mode = str(rec.get("hr_page_mode") or "").strip().lower()
            if hr_page_mode not in ("hnr", "myhr"):
                legacy_href = str(rec.get("hnr_nav_href") or "").strip().lower()
                if "hnr.php" in legacy_href:
                    hr_page_mode = "hnr"
                elif "myhr.php" in legacy_href:
                    hr_page_mode = "myhr"
                else:
                    hr_page_mode = ""

            check = verifier.verify_before_clean(
                torrent_id=torrent_id,
                site_domain=site_domain,
                site_name=site_name,
                hr_page_mode=hr_page_mode,
                now=now,
            )
            if check.allow_delete:
                logger.info(
                    f"QB 自动清理[{downloader_name}]：站方 H&R 核验通过 [{item['name']}] {check.reason}"
                )
                approved.append(item)
                continue

            logger.warning(
                f"QB 自动清理[{downloader_name}]：站方 H&R 核验拦截 [{item['name']}] "
                f"状态[{check.status}] 原因[{check.reason}]"
            )
            status_label = "站方考核中" if check.status == "inspecting" else "站方核验拦截"
            status_color = "error" if check.status in ("inspecting", "error") else "warning"
            seeding_sec = parse_non_negative_int(getattr(item["torrent"], "seeding_time", None))
            ratio_val = parse_non_negative_float(getattr(item["torrent"], "ratio", None))
            blocked_watch.append({
                "_hash": h_lower,
                "_sort_priority": 0,
                "_sort_remaining": 0.0,
                "name": item["name"] or h_lower,
                "site": site_name or site_domain or "未知站点",
                "source": "站方核验",
                "rule": status_label,
                "progress_text": format_duration(seeding_sec) if seeding_sec is not None else "未知",
                "seeding_seconds": seeding_sec,
                "required_seconds": seeding_sec,
                "remaining_seconds": 0,
                "progress_pct": 100,
                "ratio_text": f"{ratio_val:.2f}" if ratio_val is not None else "-",
                "status_key": "site_block",
                "status_label": status_label,
                "status_color": status_color,
                "reason": check.reason,
            })

        return approved, blocked_watch

    def _collect_candidates(
        self,
        torrents: List[Any],
        downloader_name: str = "",
        client: Any = None,
        hr_records: Optional[Dict[str, Dict[str, Any]]] = None,
        pending_site_tags_store: Optional[Dict[str, Dict[str, Any]]] = None,
        site_resolver: Optional[SiteNameResolver] = None,
        dry_run: bool = False,
        now: Optional[float] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, int], Dict[str, Any]]:
        """按配置与 H&R 考核规则过滤全量任务，返回（候选列表, 统计信息, 监控与记录增量）。"""
        now = time.time() if now is None else now
        hr_records = hr_records or {}
        pending_site_tags_store = pending_site_tags_store or {}
        site_resolver = site_resolver or SiteNameResolver(None)
        delay_seconds = max(0, int(self._delay_minutes)) * 60
        exclude_tags_lower = {t.casefold() for t in split_csv_tokens(self._exclude_tags)}
        exclude_domains = split_csv_tokens(self._exclude_domains)
        hr_cfg = self._hr_config
        has_domain_rules = bool(exclude_domains or hr_cfg.has_site_constraints)

        stats: Dict[str, int] = {
            "total": len(torrents),
            "not_completed": 0,
            "unsafe_state": 0,
            "too_new": 0,
            "excluded": 0,
            "hr_protected": 0,
            "hr_passed": 0,
            "non_mp": 0,
            "paused": 0,
            "candidates": 0,
        }
        candidates: List[Dict[str, Any]] = []
        watchlist: List[Dict[str, Any]] = []
        seen_hashes: Set[str] = set()
        newly_tagged_hashes: Set[str] = set()
        resolved_site_tag_hashes: Set[str] = set()
        pending_site_tags_map: Dict[str, Tuple[str, str, str]] = {}

        def _queue_site_tag(
            h_raw: str,
            h_low: str,
            t_name: str,
            t_tags_lower: Set[str],
            t_tags_known: bool,
            t_hr_rec: Optional[Dict[str, Any]],
            t_pending_rec: Optional[Dict[str, Any]],
            t_resolved_names: List[str],
        ) -> None:
            if not self._site_tag_enabled or not t_tags_known or not h_raw:
                return
            desired_site_tag = ""
            if t_pending_rec is not None:
                desired_site_tag = str(t_pending_rec.get("site_tag") or "").strip()
                if not desired_site_tag and t_pending_rec.get("site_name"):
                    desired_site_tag = format_site_tag(str(t_pending_rec["site_name"]), self._site_tag_prefix)
            if not desired_site_tag:
                primary_site_name = str((t_hr_rec or {}).get("site_name") or "").strip() or (
                    t_resolved_names[0] if t_resolved_names else ""
                )
                desired_site_tag = format_site_tag(primary_site_name, self._site_tag_prefix)
            if not desired_site_tag:
                return
            if desired_site_tag.casefold() in t_tags_lower:
                if t_pending_rec is not None:
                    resolved_site_tag_hashes.add(h_low)
                pending_site_tags_map.pop(h_low, None)
            else:
                pending_site_tags_map[h_low] = (h_raw, t_name, desired_site_tag)

        for torrent in torrents:
            torrent_hash_raw = str(getattr(torrent, "hash", "") or "").strip()
            torrent_hash = torrent_hash_raw.lower()
            torrent_name = str(getattr(torrent, "name", "") or "").strip()
            if torrent_hash:
                seen_hashes.add(torrent_hash)

            try:
                progress = float(getattr(torrent, "progress", 0) or 0)
            except (TypeError, ValueError):
                progress = 0.0
            try:
                completed_at = int(getattr(torrent, "completion_on", 0) or 0)
            except (TypeError, ValueError):
                completed_at = 0

            state = str(getattr(torrent, "state", "") or "").strip()
            state_lower = state.lower()

            tags, tags_known = extract_tags(torrent)
            tags_lower = {t.casefold() for t in tags}

            hr_record = _lookup_hr_record(hr_records, downloader_name, torrent_hash) if torrent_hash else None
            pending_tag_rec = (
                _lookup_hr_record(pending_site_tags_store, downloader_name, torrent_hash)
                if torrent_hash
                else None
            )
            site_domain = str((hr_record or {}).get("site_domain") or "")

            # 第一阶段：零开销提取主 tracker 与 magnet_uri，并反查 SitesHelper 站名
            fetched_all_trackers = False
            tracker_urls, tracker_hosts, tracker_known, tracker_rpc_failed = extract_tracker_urls(
                torrent,
                client=client,
                fetch_all_trackers=False,
            )
            resolved_site_names, site_lookup_failed = site_resolver.resolve_all_with_status(
                tracker_hosts,
                site_domain=site_domain,
            )
            # 当启用自动站点标签且尚无已知站名（或主 tracker 未知）时，补查完整 Tracker 以便从次级 Tracker 反查站名
            has_known_site_for_tag = bool(
                (hr_record or {}).get("site_name")
                or (pending_tag_rec or {}).get("site_tag")
                or (pending_tag_rec or {}).get("site_name")
                or resolved_site_names
            )
            if self._site_tag_enabled and not has_known_site_for_tag and client is not None:
                fetched_all_trackers = True
                tracker_urls, tracker_hosts, tracker_known, tracker_rpc_failed = extract_tracker_urls(
                    torrent,
                    client=client,
                    fetch_all_trackers=True,
                )
                resolved_site_names, site_lookup_failed = site_resolver.resolve_all_with_status(
                    tracker_hosts,
                    site_domain=site_domain,
                )

            if site_lookup_failed and hr_cfg.has_site_name_rules:
                logger.warning(
                    f"QB 自动清理[{downloader_name}]：任务 [{torrent_name or torrent_hash}] 站点名反查异常"
                    f"（{site_resolver.last_error or 'SitesHelper 不可用'}），存在按站名配置的 H&R 规则，保守跳过"
                )

            # 1. 初评 H&R 与永久豁免
            hr_decision = evaluate_hr_status(
                torrent,
                tags=tags,
                tags_known=tags_known,
                tracker_urls=tracker_urls,
                tracker_hosts=tracker_hosts,
                tracker_known=tracker_known,
                tracker_rpc_failed=tracker_rpc_failed,
                hr_record=hr_record,
                hr_config=hr_cfg,
                delay_seconds=delay_seconds,
                resolved_site_names=resolved_site_names,
                site_lookup_failed=site_lookup_failed,
            )

            _queue_site_tag(
                torrent_hash_raw,
                torrent_hash,
                torrent_name,
                tags_lower,
                tags_known,
                hr_record,
                pending_tag_rec,
                resolved_site_names,
            )

            permanently_excluded = False
            if not tags_known and exclude_tags_lower:
                permanently_excluded = True
                logger.warning(
                    f"QB 自动清理：任务 [{torrent_name or torrent_hash}] 缺少有效 tags 字段，"
                    f"因配置了永久豁免标签，保守跳过"
                )
            elif tags_lower & exclude_tags_lower:
                permanently_excluded = True
            elif exclude_domains and matches_exclude_domains(
                tracker_urls, tracker_hosts, exclude_domains, site_domain=site_domain
            ):
                permanently_excluded = True

            # 2. 惰性补打 H&R 标签（针对 MP3 捕获但当时 qB 尚未索引成功的任务）
            if (
                hr_cfg.auto_tag
                and hr_record is not None
                and not hr_record.get("tagged")
                and hr_cfg.tags
                and torrent_hash_raw
            ):
                primary_tag = hr_cfg.primary_tag
                if tags_known and primary_tag.casefold() in tags_lower:
                    newly_tagged_hashes.add(torrent_hash)
                elif not dry_run and not hr_decision.allow_delete and client is not None:
                    try:
                        with self._get_tag_ops_lock():
                            self._mark_recent_tags_unlocked([primary_tag])
                            tag_applied = client.set_torrents_tag(ids=torrent_hash_raw, tags=[primary_tag])
                        if tag_applied:
                            newly_tagged_hashes.add(torrent_hash)
                            if tags_known:
                                tags.add(primary_tag)
                                tags_lower.add(primary_tag.casefold())
                            logger.info(f"QB 自动清理：已为 H&R 任务 [{torrent_name}] 补打标签 [{primary_tag}]")
                    except Exception as err:
                        logger.debug(f"QB 自动清理：补打标签失败 [{torrent_name}]：{err}")

            # 基础前置门槛
            if permanently_excluded:
                if hr_decision.is_hr:
                    watchlist.append(
                        self._build_watchlist_item(
                            torrent_hash=torrent_hash,
                            torrent_name=torrent_name or torrent_hash,
                            progress=progress,
                            state_lower=state_lower,
                            permanently_excluded=True,
                            decision=hr_decision,
                        )
                    )
                stats["excluded"] += 1
                continue

            if progress < 1:
                if hr_decision.is_hr:
                    watchlist.append(
                        self._build_watchlist_item(
                            torrent_hash=torrent_hash,
                            torrent_name=torrent_name or torrent_hash,
                            progress=progress,
                            state_lower=state_lower,
                            permanently_excluded=False,
                            decision=hr_decision,
                        )
                    )
                stats["not_completed"] += 1
                continue

            if state_lower in UNSAFE_STATES:
                if hr_decision.is_hr:
                    watchlist.append(
                        self._build_watchlist_item(
                            torrent_hash=torrent_hash,
                            torrent_name=torrent_name or torrent_hash,
                            progress=progress,
                            state_lower=state_lower,
                            permanently_excluded=False,
                            decision=hr_decision,
                        )
                    )
                stats["unsafe_state"] += 1
                logger.debug(f"QB 自动清理：跳过状态异常/处理中任务 [{torrent_name}] state={state}")
                continue

            if completed_at <= 0 or (now - completed_at) < delay_seconds:
                if hr_decision.is_hr:
                    watchlist.append(
                        self._build_watchlist_item(
                            torrent_hash=torrent_hash,
                            torrent_name=torrent_name or torrent_hash,
                            progress=progress,
                            state_lower=state_lower,
                            permanently_excluded=False,
                            decision=hr_decision,
                        )
                    )
                stats["too_new"] += 1
                continue

            if self._skip_paused and state_lower in PAUSED_STATES:
                if hr_decision.is_hr:
                    watchlist.append(
                        self._build_watchlist_item(
                            torrent_hash=torrent_hash,
                            torrent_name=torrent_name or torrent_hash,
                            progress=progress,
                            state_lower=state_lower,
                            permanently_excluded=False,
                            decision=hr_decision,
                        )
                    )
                stats["paused"] += 1
                continue

            if self._mponly and (not tags_known or "MOVIEPILOT" not in tags):
                if hr_decision.is_hr:
                    watchlist.append(
                        self._build_watchlist_item(
                            torrent_hash=torrent_hash,
                            torrent_name=torrent_name or torrent_hash,
                            progress=progress,
                            state_lower=state_lower,
                            permanently_excluded=False,
                            decision=hr_decision,
                        )
                    )
                stats["non_mp"] += 1
                continue

            if not torrent_hash_raw:
                logger.warning(f"QB 自动清理：跳过缺少 hash 的异常任务 [{torrent_name}]")
                continue

            # 第二阶段（按需全量 Tracker + 多站点名反查）：
            # 凡配置了域名/站点规则且初评准备放行或缺少有效主机名时，补查完整 Tracker 列表并重跑反查
            if has_domain_rules and not fetched_all_trackers and (hr_decision.allow_delete or not tracker_known):
                fetched_all_trackers = True
                tracker_urls, tracker_hosts, tracker_known, tracker_rpc_failed = extract_tracker_urls(
                    torrent,
                    client=client,
                    fetch_all_trackers=True,
                )
                resolved_site_names, site_lookup_failed = site_resolver.resolve_all_with_status(
                    tracker_hosts,
                    site_domain=site_domain,
                )
                if site_lookup_failed and hr_cfg.has_site_name_rules:
                    logger.warning(
                        f"QB 自动清理[{downloader_name}]：任务 [{torrent_name or torrent_hash}] 全量站名反查异常"
                        f"（{site_resolver.last_error or 'SitesHelper 不可用'}），保守跳过"
                    )
                if exclude_domains:
                    if matches_exclude_domains(
                        tracker_urls, tracker_hosts, exclude_domains, site_domain=site_domain
                    ):
                        permanently_excluded = True
                    elif (not tracker_known and not site_domain) or tracker_rpc_failed:
                        permanently_excluded = True
                        logger.warning(
                            f"QB 自动清理：任务 [{torrent_name or torrent_hash}] 无法获取完整 Tracker 域名，"
                            f"因配置了永久豁免域名，保守跳过"
                        )
                hr_decision = evaluate_hr_status(
                    torrent,
                    tags=tags,
                    tags_known=tags_known,
                    tracker_urls=tracker_urls,
                    tracker_hosts=tracker_hosts,
                    tracker_known=tracker_known,
                    tracker_rpc_failed=tracker_rpc_failed,
                    hr_record=hr_record,
                    hr_config=hr_cfg,
                    delay_seconds=delay_seconds,
                    resolved_site_names=resolved_site_names,
                    site_lookup_failed=site_lookup_failed,
                )
                # 同步用第二阶段拿到的完整站名刷新补标队列（修复次级 Tracker 漏打标问题）
                _queue_site_tag(
                    torrent_hash_raw,
                    torrent_hash,
                    torrent_name,
                    tags_lower,
                    tags_known,
                    hr_record,
                    pending_tag_rec,
                    resolved_site_names,
                )
                if permanently_excluded:
                    if hr_decision.is_hr:
                        watchlist.append(
                            self._build_watchlist_item(
                                torrent_hash=torrent_hash,
                                torrent_name=torrent_name or torrent_hash,
                                progress=progress,
                                state_lower=state_lower,
                                permanently_excluded=True,
                                decision=hr_decision,
                            )
                        )
                    stats["excluded"] += 1
                    continue

            if hr_decision.is_hr:
                watchlist.append(
                    self._build_watchlist_item(
                        torrent_hash=torrent_hash,
                        torrent_name=torrent_name or torrent_hash,
                        progress=progress,
                        state_lower=state_lower,
                        permanently_excluded=False,
                        decision=hr_decision,
                    )
                )

            # H&R 铁门：只要识别为 H&R，必须严格达标才允许进入清理候选
            if hr_decision.is_hr:
                if not hr_decision.allow_delete:
                    stats["hr_protected"] += 1
                    logger.info(
                        f"QB 自动清理：跳过 H&R 任务 [{torrent_name}] "
                        f"来源[{'/'.join(hr_decision.sources)}] 规则[{hr_decision.rule_label}] "
                        f"原因[{hr_decision.reason}]"
                    )
                    continue
                stats["hr_passed"] += 1
                logger.info(
                    f"QB 自动清理：H&R 任务已达标放行 [{torrent_name}] "
                    f"来源[{'/'.join(hr_decision.sources)}] {hr_decision.reason}"
                )

            candidates.append({
                "hash": torrent_hash_raw,
                "name": torrent_name,
                "completed_at": completed_at,
                "is_hr": bool(hr_decision.is_hr),
                "hr_reason": hr_decision.reason if hr_decision.is_hr else "",
                "torrent": torrent,
                "tags": tags,
                "tags_known": tags_known,
                "tracker_urls": tracker_urls,
                "tracker_hosts": tracker_hosts,
                "tracker_known": tracker_known,
                "tracker_rpc_failed": tracker_rpc_failed,
                "resolved_site_names": resolved_site_names,
                "site_lookup_failed": site_lookup_failed,
                "state_lower": state_lower,
            })

        candidates.sort(key=lambda item: item["completed_at"])
        stats["candidates"] = len(candidates)
        meta = {
            "watchlist": watchlist,
            "seen_hashes": seen_hashes,
            "newly_tagged_hashes": newly_tagged_hashes,
            "resolved_site_tag_hashes": resolved_site_tag_hashes,
            "pending_site_tags": list(pending_site_tags_map.values()),
        }
        return candidates, stats, meta

    @staticmethod
    def _build_watchlist_item(
        *,
        torrent_hash: str,
        torrent_name: str,
        progress: float,
        state_lower: str,
        permanently_excluded: bool,
        decision: HRDecision,
    ) -> Dict[str, Any]:
        """构造详情页展示的 H&R 任务状态行（异常与保护中任务优先展示）。"""
        if decision.seeding_seconds is not None and decision.required_seeding_seconds is not None:
            progress_text = (
                f"{format_duration(decision.seeding_seconds)} / "
                f"{format_duration(decision.required_seeding_seconds)}"
            )
        elif decision.seeding_seconds is not None:
            progress_text = format_duration(decision.seeding_seconds)
        else:
            progress_text = "做种时长未知"

        if decision.ratio is not None and decision.target_ratio is not None:
            ratio_text = f"{decision.ratio:.2f} / {decision.target_ratio:g}"
        elif decision.ratio is not None:
            ratio_text = f"{decision.ratio:.2f}"
        else:
            ratio_text = "-"

        if permanently_excluded:
            status_key, status_label, status_color, priority = "exempt", "永久豁免", "secondary", 5
        elif decision.status in (
            "blocked_invalid_rule",
            "blocked_no_seeding_time",
            "blocked_unknown_tracker",
            "blocked_unknown_tags",
            "blocked_site_lookup_failed",
            "blocked_detail_verifying",
        ):
            status_key, status_label, status_color, priority = "error", "保守保护(异常)", "error", 0
        elif decision.status == "blocked_hr_cleanup_disabled":
            status_key, status_label, status_color, priority = "disabled", "保护中(满期清理已关)", "info", 1
        elif decision.status == "blocked_unknown_site":
            status_key, status_label, status_color, priority = "seeding", "未配规则保护", "warning", 1
        elif progress < 1:
            status_key, status_label, status_color, priority = "downloading", f"下载中 {progress * 100:.0f}%", "info", 3
        elif not decision.allow_delete and state_lower in PAUSED_STATES:
            status_key, status_label, status_color, priority = "error", "已暂停(未计时)", "error", 0
        elif not decision.allow_delete:
            rem = format_duration(decision.remaining_seconds)
            status_key, status_label, status_color, priority = "seeding", f"保护中(剩{rem})", "warning", 2
        else:
            status_key, status_label, status_color, priority = "ready", "已达标(待清理)", "success", 4

        if decision.seeding_seconds is not None and decision.required_seeding_seconds and decision.required_seeding_seconds > 0:
            progress_pct = min(100, max(0, int(round((decision.seeding_seconds / decision.required_seeding_seconds) * 100))))
        elif status_key == "ready":
            progress_pct = 100
        else:
            progress_pct = 0

        return {
            "_hash": torrent_hash,
            "_sort_priority": priority,
            "_sort_remaining": decision.remaining_seconds if decision.remaining_seconds is not None else float("inf"),
            "name": torrent_name,
            "site": decision.site_display,
            "source": "/".join(decision.sources) or "H&R",
            "rule": decision.rule_label,
            "progress_text": progress_text,
            "seeding_seconds": decision.seeding_seconds,
            "required_seconds": decision.required_seeding_seconds,
            "remaining_seconds": decision.remaining_seconds,
            "progress_pct": progress_pct,
            "ratio_text": ratio_text,
            "status_key": status_key,
            "status_label": status_label,
            "status_color": status_color,
            "reason": decision.reason,
        }

    def stop_service(self) -> None:
        """停止插件服务（定时服务由宿主调度器托管，无需额外清理）。"""
        pass
