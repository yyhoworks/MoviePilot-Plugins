"""MoviePilot v3 运行时桩件：在无宿主环境下加载并测试 QBAutoClean 插件包。"""

from __future__ import annotations

import copy
import importlib.util
import sys
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]


class RecordingLogger:
    """记录全部日志调用，便于断言跳过原因与告警信息。"""

    def __init__(self) -> None:
        self.records: List[Tuple[str, str]] = []

    def _log(self, level: str, msg: Any, *args: Any, **kwargs: Any) -> None:
        text = str(msg)
        if args:
            try:
                text = text % args
            except (TypeError, ValueError):
                pass
        self.records.append((level, text))

    def info(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        self._log("info", msg, *args, **kwargs)

    def warning(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        self._log("warning", msg, *args, **kwargs)

    def error(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        self._log("error", msg, *args, **kwargs)

    def debug(self, msg: Any, *args: Any, **kwargs: Any) -> None:
        self._log("debug", msg, *args, **kwargs)

    def messages(self, level: Optional[str] = None) -> List[str]:
        return [m for lv, m in self.records if level is None or lv == level]

    def clear(self) -> None:
        self.records.clear()


logger = RecordingLogger()


class EventType:
    PluginAction = "PluginAction"
    DownloadAdded = "DownloadAdded"


class FakeEvent:
    def __init__(self, event_data: Any = None) -> None:
        self.event_data = event_data


class FakeEventManager:
    def __init__(self) -> None:
        self.registered: List[Tuple[str, str]] = []

    def register(self, event_type: str):
        def _decorator(func):
            self.registered.append((event_type, func.__name__))
            return func
        return _decorator


eventmanager = FakeEventManager()


class FakeCronTrigger:
    def __init__(self, expr: str) -> None:
        self.expr = expr

    @classmethod
    def from_crontab(cls, expr: str) -> "FakeCronTrigger":
        parts = str(expr or "").strip().split()
        if len(parts) != 5:
            raise ValueError(f"invalid cron: {expr}")
        return cls(expr)


class FakePluginBase:
    """模拟 _PluginBase 的持久化存储（深拷贝返回）与消息记录。"""

    def __init__(self) -> None:
        self._store: Dict[str, Any] = {}
        self.sent_messages: List[Dict[str, Any]] = []

    def get_data(self, key: str) -> Any:
        return copy.deepcopy(self._store.get(key))

    def save_data(self, key: str, value: Any) -> None:
        self._store[key] = copy.deepcopy(value)

    def post_message(self, **kwargs: Any) -> None:
        self.sent_messages.append(dict(kwargs))


@dataclass
class FakeTorrent:
    hash: str
    name: str
    progress: float = 1.0
    completion_on: int = 1_700_000_000
    state: str = "uploading"
    tags: Any = "MOVIEPILOT"
    tracker: str = "https://tracker.example.com/announce"
    magnet_uri: str = ""
    seeding_time: Optional[int] = 0
    ratio: Optional[float] = 0.0
    _trackers_rpc: Optional[List[Dict[str, Any]]] = None


class FakeQbc:
    def __init__(self, client: "FakeQBClient") -> None:
        self._client = client

    def torrents_trackers(self, torrent_hash: str) -> List[Dict[str, Any]]:
        self._client.tracker_rpc_calls.append(torrent_hash)
        if self._client._tracker_rpc_error:
            raise RuntimeError("tracker RPC failed")
        for t in self._client.torrents:
            if t.hash.lower() == torrent_hash.lower():
                return list(t._trackers_rpc or [])
        return []


class FakeQBClient:
    def __init__(
        self,
        torrents: Optional[List[FakeTorrent]] = None,
        *,
        inactive: bool = False,
        get_error: bool = False,
        delete_ok: bool = True,
        tag_ok: bool = True,
        tracker_rpc_error: bool = False,
        unindexed_hashes: Optional[set] = None,
        on_get_torrents: Optional[Callable[[], None]] = None,
    ) -> None:
        self.torrents: List[FakeTorrent] = list(torrents or [])
        self._inactive = inactive
        self._get_error = get_error
        self._delete_ok = delete_ok
        self._tag_ok = tag_ok
        self._tracker_rpc_error = tracker_rpc_error
        self.unindexed_hashes = set(unindexed_hashes or set())
        self.on_get_torrents = on_get_torrents
        self.deleted_calls: List[Tuple[bool, List[str]]] = []
        self.tag_calls: List[Tuple[Any, List[str]]] = []
        self.tracker_rpc_calls: List[str] = []
        self.qbc = FakeQbc(self)

    def is_inactive(self) -> bool:
        return self._inactive

    def reconnect(self) -> None:
        pass

    def get_torrents(self, ids: Any = None, status: Any = None, tags: Any = None) -> Tuple[List[FakeTorrent], bool]:
        if ids is None and self.on_get_torrents is not None:
            cb = self.on_get_torrents
            self.on_get_torrents = None
            cb()
        if self._get_error:
            return [], True
        if ids is not None:
            want = {ids.lower()} if isinstance(ids, str) else {str(i).lower() for i in ids}
            matched = [
                copy.copy(t) for t in self.torrents
                if t.hash.lower() in want and t.hash.lower() not in self.unindexed_hashes
            ]
            return matched, False
        # 返回快照拷贝，更贴近真实 RPC 语义
        return [copy.copy(t) for t in self.torrents], False

    def set_torrents_tag(self, ids: Any, tags: List[str]) -> bool:
        self.tag_calls.append((ids, list(tags)))
        if not self._tag_ok:
            return False
        want = {ids.lower()} if isinstance(ids, str) else {str(i).lower() for i in ids}
        for t in self.torrents:
            if t.hash.lower() in want:
                existing = [p.strip() for p in str(t.tags or "").split(",") if p.strip()]
                for tag in tags:
                    if tag not in existing:
                        existing.append(tag)
                t.tags = ",".join(existing)
        return True

    def delete_torrents(self, delete_file: bool, ids: List[str]) -> bool:
        self.deleted_calls.append((delete_file, list(ids)))
        if not self._delete_ok:
            return False
        drop = {i.lower() for i in ids}
        self.torrents = [t for t in self.torrents if t.hash.lower() not in drop]
        return True


@dataclass
class FakeDownloaderConf:
    name: str
    type: str = "qbittorrent"


@dataclass
class FakeServiceInfo:
    name: str
    type: str
    instance: Any


class FakeDownloaderHelper:
    configs: Dict[str, FakeDownloaderConf] = {}
    services: Dict[str, FakeServiceInfo] = {}

    @classmethod
    def reset(cls) -> None:
        cls.configs = {}
        cls.services = {}

    @classmethod
    def register(cls, name: str, client: Any, dtype: str = "qbittorrent") -> None:
        cls.configs[name] = FakeDownloaderConf(name=name, type=dtype)
        cls.services[name] = FakeServiceInfo(name=name, type=dtype, instance=client)

    def get_configs(self) -> Dict[str, FakeDownloaderConf]:
        return dict(self.configs)

    def get_service(self, name: str) -> Optional[FakeServiceInfo]:
        return self.services.get(name)

    @staticmethod
    def is_downloader(service_type: str, service: FakeServiceInfo) -> bool:
        return str(service.type).lower() == str(service_type).lower()


def install_stubs() -> None:
    """将 app.* 与 apscheduler 桩件注入 sys.modules。"""
    def _ensure_mod(name: str, is_pkg: bool = False) -> types.ModuleType:
        mod = types.ModuleType(name)
        if is_pkg:
            mod.__path__ = []  # type: ignore[attr-defined]
        sys.modules[name] = mod
        return mod

    apscheduler = _ensure_mod("apscheduler", is_pkg=True)
    triggers = _ensure_mod("apscheduler.triggers", is_pkg=True)
    cron_mod = _ensure_mod("apscheduler.triggers.cron")
    cron_mod.CronTrigger = FakeCronTrigger  # type: ignore[attr-defined]
    triggers.cron = cron_mod  # type: ignore[attr-defined]
    apscheduler.triggers = triggers  # type: ignore[attr-defined]

    app_mod = _ensure_mod("app", is_pkg=True)
    plugins_mod = _ensure_mod("app.plugins", is_pkg=True)
    plugins_mod._PluginBase = FakePluginBase  # type: ignore[attr-defined]

    schemas_mod = _ensure_mod("app.schemas", is_pkg=True)
    types_mod = _ensure_mod("app.schemas.types")
    types_mod.EventType = EventType  # type: ignore[attr-defined]
    schemas_mod.types = types_mod  # type: ignore[attr-defined]

    sdk_mod = _ensure_mod("app.sdk", is_pkg=True)
    events_mod = _ensure_mod("app.sdk.events")
    events_mod.Event = FakeEvent  # type: ignore[attr-defined]
    events_mod.eventmanager = eventmanager  # type: ignore[attr-defined]

    logging_mod = _ensure_mod("app.sdk.logging")
    logging_mod.logger = logger  # type: ignore[attr-defined]

    services_mod = _ensure_mod("app.sdk.services")
    services_mod.DownloaderHelper = FakeDownloaderHelper  # type: ignore[attr-defined]

    sdk_mod.events = events_mod  # type: ignore[attr-defined]
    sdk_mod.logging = logging_mod  # type: ignore[attr-defined]
    sdk_mod.services = services_mod  # type: ignore[attr-defined]

    app_mod.plugins = plugins_mod  # type: ignore[attr-defined]
    app_mod.schemas = schemas_mod  # type: ignore[attr-defined]
    app_mod.sdk = sdk_mod  # type: ignore[attr-defined]


def load_plugin_package():
    """以真实包名加载 plugins.v3/qbautoclean，确保相对导入生效。"""
    install_stubs()
    pkg_name = "qbautoclean_pkg"
    for key in list(sys.modules.keys()):
        if key == pkg_name or key.startswith(f"{pkg_name}."):
            sys.modules.pop(key, None)

    spec = importlib.util.spec_from_file_location(
        pkg_name,
        ROOT / "__init__.py",
        submodule_search_locations=[str(ROOT)],
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = mod
    spec.loader.exec_module(mod)
    return mod
