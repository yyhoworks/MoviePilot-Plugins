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
    split_csv_tokens,
)
from .views import build_form, build_page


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
    plugin_version = "1.2.0"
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
    _config_warnings: List[str] = []
    _records_lock: Optional[threading.Lock] = None
    _tag_ops_lock: Optional[threading.Lock] = None
    _recent_tag_timestamps: Optional[Dict[str, float]] = None

    # 近期通过本插件写入 qB 的标签在 10 分钟内绝不被孤儿空标签清理误删
    _RECENT_TAG_PROTECT_SECONDS = 600.0
    # 非 H&R 新任务待补站点标签的保留上限（24 小时）
    _PENDING_SITE_TAG_TTL_SECONDS = 86400.0

    def _get_records_lock(self) -> threading.Lock:
        """惰性初始化实例级记录锁，防止并发事件/定时任务覆写持久化记录。"""
        lock = self.__dict__.get("_records_lock")
        if lock is None:
            lock = threading.Lock()
            self._records_lock = lock
        return lock

    def _get_tag_ops_lock(self) -> threading.Lock:
        """惰性初始化实例级标签操作锁，串行化并发事件打标与孤儿空标签清理（绝不与 _records_lock 嵌套）。"""
        lock = self.__dict__.get("_tag_ops_lock")
        if lock is None:
            lock = threading.Lock()
            self._tag_ops_lock = lock
        return lock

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

    def init_plugin(self, config: Optional[Dict[str, Any]] = None) -> None:
        """读取配置并初始化插件运行状态。"""
        self.stop_service()
        self._get_records_lock()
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

    def get_api(self) -> List[Dict[str, Any]]:
        """本插件不注册 API。"""
        return []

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
        """拼装插件配置页面与默认配置。"""
        downloader_options: List[Dict[str, str]] = []
        try:
            downloader_options = [
                {'title': str(item.name), 'value': str(item.name)}
                for item in DownloaderHelper().get_configs().values()
            ]
        except Exception as err:
            logger.error(f"QB 自动清理获取下载器列表失败：{err}")
        return build_form(downloader_options, warnings=self._config_warnings)

    def get_page(self) -> Optional[List[dict]]:
        """拼装插件详情页面，展示最近运行摘要与 H&R 做种保护监控。"""
        if not self._enabled:
            return None
        last_run = self.get_data("last_run") or {}
        if not isinstance(last_run, dict):
            last_run = {}
        hr_watchlist = self.get_data("hr_watchlist")
        if hr_watchlist is None:
            hr_watchlist = {"total": 0, "items": []}
        return build_page(last_run, hr_watchlist, warnings=self._config_warnings)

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

        tags_to_add: List[str] = []
        rec_key = _make_record_key(downloader, torrent_hash)
        was_hr_tagged = False

        # 1. 若命中 H&R，先落盘保护，避免后续 RPC 阻塞期间并发巡检把任务当普通任务误删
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
                records[rec_key] = {
                    "hash": torrent_hash,
                    "name": hr_info["name"] or (existing.get("name", "") if isinstance(existing, dict) else ""),
                    "site_name": hr_info["site_name"] or (existing.get("site_name", "") if isinstance(existing, dict) else ""),
                    "site_domain": hr_info["site_domain"] or (existing.get("site_domain", "") if isinstance(existing, dict) else ""),
                    "downloader": downloader or (existing.get("downloader", "") if isinstance(existing, dict) else ""),
                    "source": hr_info["source"],
                    "detected_at": detected_at,
                    "last_seen_at": now,
                    "tagged": was_hr_tagged,
                }
                self._warn_if_records_large(records)
                self.save_data("hr_records", records)

            if not was_hr_tagged and self._hr_config.auto_tag and self._hr_config.tags:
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
        try:
            summary, deleted = self._run_clean(dry_run=self._dry_run)
            logger.info(f"QB 自动清理执行完成：{summary}；删除 {len(deleted)} 个任务")
        except Exception as err:
            logger.error(f"QB 自动清理执行异常：{err}")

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
        try:
            summary, deleted = self._run_clean(dry_run=dry_run)
        except Exception as err:
            logger.error(f"QB 自动清理命令执行异常：{err}")
            summary, deleted = f"执行异常：{err}", []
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
                for blocked_item in newly_blocked:
                    meta["watchlist"].append(blocked_item)

            if to_delete:
                name_list = "、".join(
                    f"{item['name']}[H&R满期]" if item.get("is_hr") else item["name"]
                    for item in to_delete
                )
                if dry_run:
                    dry_candidate_count = len(to_delete)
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
            status_label, status_color, priority = "永久豁免", "secondary", 5
        elif decision.status in (
            "blocked_invalid_rule",
            "blocked_no_seeding_time",
            "blocked_unknown_tracker",
            "blocked_unknown_tags",
            "blocked_site_lookup_failed",
        ):
            status_label, status_color, priority = "保守保护(异常)", "error", 0
        elif decision.status == "blocked_hr_cleanup_disabled":
            status_label, status_color, priority = "保护中(满期清理已关)", "info", 1
        elif decision.status == "blocked_unknown_site":
            status_label, status_color, priority = "未配规则保护", "warning", 1
        elif progress < 1:
            status_label, status_color, priority = f"下载中 {progress * 100:.0f}%", "info", 3
        elif not decision.allow_delete and state_lower in PAUSED_STATES:
            status_label, status_color, priority = "已暂停(未计时)", "error", 0
        elif not decision.allow_delete:
            rem = format_duration(decision.remaining_seconds)
            status_label, status_color, priority = f"保护中(剩{rem})", "warning", 2
        else:
            status_label, status_color, priority = "已达标(待清理)", "success", 4

        return {
            "_hash": torrent_hash,
            "_sort_priority": priority,
            "_sort_remaining": decision.remaining_seconds if decision.remaining_seconds is not None else float("inf"),
            "name": torrent_name,
            "site": decision.site_display,
            "source": "/".join(decision.sources) or "H&R",
            "rule": decision.rule_label,
            "progress_text": progress_text,
            "ratio_text": ratio_text,
            "status_label": status_label,
            "status_color": status_color,
            "reason": decision.reason,
        }

    def stop_service(self) -> None:
        """停止插件服务（定时服务由宿主调度器托管，无需额外清理）。"""
        pass
