"""QBAutoClean 插件端到端流程与 Codex 审查 12 项安全回归测试。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from tests.stubs import (
    FakeDownloaderHelper,
    FakeEvent,
    FakeQBClient,
    FakeSitesHelper,
    FakeTorrent,
    load_plugin_package,
    logger,
)

pkg = load_plugin_package()
QBAutoClean = pkg.QBAutoClean


@pytest.fixture(autouse=True)
def _reset_env():
    FakeDownloaderHelper.reset()
    FakeSitesHelper.reset()
    logger.clear()
    yield
    FakeDownloaderHelper.reset()
    FakeSitesHelper.reset()


def _make_plugin(config: dict) -> QBAutoClean:
    plugin = QBAutoClean()
    plugin.init_plugin(config)
    return plugin


def _hr_download_event(
    torrent_hash: str,
    *,
    hit_and_run: bool = True,
    site_name: str = "测试PT站",
    page_url: str = "https://pt.example.com/details.php?id=99",
    title: str = "Test.Movie.2026",
    downloader: str = "QB",
) -> FakeEvent:
    ctx = SimpleNamespace(
        torrent_info=SimpleNamespace(
            hit_and_run=hit_and_run,
            site_name=site_name,
            page_url=page_url,
            enclosure="",
            title=title,
            labels=[],
        )
    )
    return FakeEvent({
        "hash": torrent_hash,
        "context": ctx,
        "downloader": downloader,
    })


class TestDownloadAddedAndAutoTag:
    def test_mp3_download_added_records_hr_and_auto_tags_qb(self):
        now = int(time.time())
        t_hr = FakeTorrent(
            hash="hr001",
            name="HR.Movie.2026",
            completion_on=now - 7200,
            seeding_time=3600,
            tags="MOVIEPILOT",
            tracker="https://tracker.other.example/announce",
        )
        client = FakeQBClient([t_hr])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": True,
            "hr_default_seed_hours": 72,
            "hr_buffer_hours": 6,
            "delay_minutes": 30,
        })

        plugin.on_download_added(_hr_download_event("hr001", title="HR.Movie.2026"))

        assert "H&R" in t_hr.tags.split(",")
        records = plugin.get_data("hr_records")
        assert "qb::hr001" in records
        assert records["qb::hr001"]["tagged"] is True

        summary, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert len(client.torrents) == 1
        assert "H&R保护 1" in summary
        watchlist_data = plugin.get_data("hr_watchlist")
        assert watchlist_data["total"] == 1
        assert watchlist_data["items"][0]["name"] == "HR.Movie.2026"

        # 满足 72 + 6 = 78h 后自动删任务、保留文件
        t_hr.seeding_time = 78 * 3600
        summary2, deleted2 = plugin._run_clean(dry_run=False)
        assert deleted2 == ["HR.Movie.2026"]
        assert client.deleted_calls == [(False, ["hr001"])]
        assert len(client.torrents) == 0
        assert "H&R 满期 1" in summary2
        assert "qb::hr001" not in (plugin.get_data("hr_records") or {})
        assert plugin.get_data("hr_watchlist")["total"] == 0

    def test_lazy_auto_tag_retries_after_qb5_indexing_delay(self):
        now = int(time.time())
        t_hr = FakeTorrent(
            hash="hr002",
            name="Delayed.Index.Movie",
            completion_on=now - 7200,
            seeding_time=1000,
            tags="MOVIEPILOT",
        )
        client = FakeQBClient([t_hr], unindexed_hashes={"hr002"})
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": True,
            "hr_default_seed_hours": 72,
            "hr_buffer_hours": 6,
        })

        plugin.on_download_added(_hr_download_event("hr002"))
        assert plugin.get_data("hr_records")["qb::hr002"]["tagged"] is False
        assert "H&R" not in t_hr.tags

        client.unindexed_hashes.clear()
        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert "H&R" in t_hr.tags.split(",")
        assert plugin.get_data("hr_records")["qb::hr002"]["tagged"] is True

    def test_dry_run_does_not_mutate_qb_tags_or_delete(self):
        now = int(time.time())
        t_hr = FakeTorrent(
            hash="hr003",
            name="DryRun.HR",
            completion_on=now - 7200,
            seeding_time=200 * 3600,
            tags="MOVIEPILOT",
        )
        client = FakeQBClient([t_hr])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "dry_run": True,
            "hr_enabled": True,
            "hr_auto_tag": True,
            "hr_default_seed_hours": 72,
            "hr_buffer_hours": 6,
        })

        plugin.on_download_added(_hr_download_event("hr003"))
        assert client.tag_calls == []
        summary, deleted = plugin._run_clean(dry_run=True)
        assert deleted == []
        assert client.deleted_calls == []
        assert client.tag_calls == []
        assert "演练候选 1" in summary


class TestCodexSecurityRegressions:
    def test_codex1_hr_enabled_false_still_protects_hr_torrents(self):
        now = int(time.time())
        t_hr = FakeTorrent(
            hash="c1",
            name="Protected.When.Disabled",
            completion_on=now - 7200,
            seeding_time=0,
            tags="MOVIEPILOT,H&R",
        )
        t_normal = FakeTorrent(
            hash="c1n",
            name="Normal.Can.Clean",
            completion_on=now - 7200,
            seeding_time=0,
            tags="MOVIEPILOT",
        )
        client = FakeQBClient([t_hr, t_normal])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": False,  # 关闭满期自动清理，但绝不能解除 H&R 保护
            "exclude_tags": "保留",
            "delay_minutes": 30,
        })

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == ["Normal.Can.Clean"]
        assert [t.hash for t in client.torrents] == ["c1"]

    def test_codex3_concurrent_download_added_during_scan_blocks_deletion(self):
        now = int(time.time())
        t_race = FakeTorrent(
            hash="race1",
            name="Race.HR.Movie",
            completion_on=now - 7200,
            seeding_time=0,
            tags="MOVIEPILOT",
        )
        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": False,  # 关闭自动打标，使事件记录成为唯一保护依据
            "hr_default_seed_hours": 72,
            "delay_minutes": 30,
        })

        # 模拟 get_torrents() 执行中途收到该任务的 DownloadAdded H&R 事件
        def _inject_concurrent_event():
            plugin.on_download_added(_hr_download_event("race1", title="Race.HR.Movie", downloader="QB"))

        client = FakeQBClient([t_race], on_get_torrents=_inject_concurrent_event)
        FakeDownloaderHelper.register("QB", client)

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert client.deleted_calls == []
        assert len(client.torrents) == 1
        assert "qb::race1" in plugin.get_data("hr_records")

    def test_codex4_same_hash_across_two_downloaders_isolated(self):
        now = int(time.time())
        t_a = FakeTorrent(
            hash="samehash",
            name="Cross.Movie",
            completion_on=now - 200 * 3600,
            seeding_time=100 * 3600,  # A 已满期（72+6=78h）
            tags="MOVIEPILOT",
        )
        t_b = FakeTorrent(
            hash="samehash",
            name="Cross.Movie",
            completion_on=now - 7200,
            seeding_time=0,  # B 刚完成，做种为 0
            tags="MOVIEPILOT",
        )
        client_a = FakeQBClient([t_a])
        client_b = FakeQBClient([t_b])
        FakeDownloaderHelper.register("QB-A", client_a)
        FakeDownloaderHelper.register("QB-B", client_b)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": False,
            "hr_default_seed_hours": 72,
            "hr_buffer_hours": 6,
            "delay_minutes": 30,
        })

        plugin.on_download_added(_hr_download_event("samehash", downloader="QB-A"))
        plugin.on_download_added(_hr_download_event("samehash", downloader="QB-B"))

        # 第一轮：A 满期删除，B 保留且 B 的记录完好
        _, del1 = plugin._run_clean(dry_run=False)
        assert del1 == ["Cross.Movie"]
        assert len(client_a.torrents) == 0
        assert len(client_b.torrents) == 1
        recs = plugin.get_data("hr_records")
        assert "qb-a::samehash" not in recs
        assert "qb-b::samehash" in recs

        # 第二轮：B 依然受保护绝不误删
        _, del2 = plugin._run_clean(dry_run=False)
        assert del2 == []
        assert len(client_b.torrents) == 1

    def test_codex5_no_silent_eviction_above_2000_hr_records(self):
        now = int(time.time())
        t_oldest = FakeTorrent(
            hash="h0000",
            name="Oldest.Active.HR",
            completion_on=now - 7200,
            seeding_time=0,
            tags="MOVIEPILOT",
        )
        client = FakeQBClient([t_oldest])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": False,
            "hr_default_seed_hours": 72,
            "delay_minutes": 30,
        })

        # 预填 2005 条记录，其中 h0000 最旧但仍活跃
        bulk = {}
        for i in range(2005):
            h = f"h{i:04d}"
            bulk[f"qb::{h}"] = {
                "hash": h,
                "name": f"Movie.{i}",
                "downloader": "QB",
                "detected_at": now - (3000 - i),
                "last_seen_at": now - (3000 - i),
                "tagged": False,
            }
        plugin.save_data("hr_records", bulk)

        # 新捕获第 2006 条记录，绝不能淘汰 h0000
        plugin.on_download_added(_hr_download_event("h9999", downloader="QB"))
        assert "qb::h0000" in plugin.get_data("hr_records")

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert len(client.torrents) == 1

    def test_codex6_partial_downloader_scan_never_prunes_unscanned_downloader(self):
        now = int(time.time())
        client_a = FakeQBClient([])
        client_b = FakeQBClient([
            FakeTorrent(hash="b_hr", name="B.Movie", completion_on=now - 7200, seeding_time=0, tags="MOVIEPILOT")
        ])
        FakeDownloaderHelper.register("QB-A", client_a)
        FakeDownloaderHelper.register("QB-B", client_b)

        plugin = _make_plugin({
            "enabled": True,
            "downloaders": ["QB-A"],  # 仅扫描 QB-A
            "hr_enabled": True,
            "hr_auto_tag": False,
        })
        old_ts = now - 30 * 86400
        plugin.save_data("hr_records", {
            "qb-b::b_hr": {
                "hash": "b_hr",
                "name": "B.Movie",
                "downloader": "QB-B",
                "detected_at": old_ts,
                "last_seen_at": old_ts,
                "tagged": False,
            }
        })

        plugin._run_clean(dry_run=True)
        # QB-B 未参与扫描，其记录绝不能被清理
        assert "qb-b::b_hr" in plugin.get_data("hr_records")

    def test_codex9_site_name_rule_captures_even_when_hit_and_run_false(self):
        now = int(time.time())
        t = FakeTorrent(
            hash="sn1",
            name="NamedSite.Movie",
            completion_on=now - 7200,
            seeding_time=0,
            tags="MOVIEPILOT",
            tracker="https://unrelated-domain.example/announce",
        )
        client = FakeQBClient([t])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": False,
            "hr_site_rules": "DemoSite | 240",
            "delay_minutes": 30,
        })

        # MP3 索引器未标 hit_and_run，但站名命中 DemoSite 规则
        plugin.on_download_added(
            _hr_download_event(
                "sn1",
                hit_and_run=False,
                site_name="DemoSite",
                page_url="https://unrelated-domain.example/details.php?id=1",
                downloader="QB",
            )
        )
        assert "qb::sn1" in plugin.get_data("hr_records")

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert len(client.torrents) == 1

    def test_codex10_multi_tracker_secondary_hr_and_bad_tracker_blocked(self):
        now = int(time.time())
        # 主 Tracker 是普通站，次级 Tracker 是 H&R 站
        t_multi = FakeTorrent(
            hash="mt1",
            name="MultiTracker.HR",
            completion_on=now - 7200,
            seeding_time=100,
            tags="MOVIEPILOT",
            tracker="https://public.example.com/announce",
            _trackers_rpc=[
                {"tier": 0, "url": "https://public.example.com/announce"},
                {"tier": 1, "url": "https://hr-site.example.org/announce"},
            ],
        )
        # 坏 URL `http://` 无主机名
        t_bad_tr = FakeTorrent(
            hash="mt2",
            name="BadTracker.Movie",
            completion_on=now - 7200,
            seeding_time=500 * 3600,
            tags="MOVIEPILOT",
            tracker="http://",
        )
        client = FakeQBClient([t_multi, t_bad_tr])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_site_rules": "hr-site.example.org | 120",
            "delay_minutes": 30,
        })

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert {t.hash for t in client.torrents} == {"mt1", "mt2"}

    def test_codex11_missing_tags_field_fails_closed(self):
        now = int(time.time())
        t_none_tags = FakeTorrent(
            hash="ntags1",
            name="NoneTags.Movie",
            completion_on=now - 7200,
            seeding_time=None,
            tags=None,
        )
        client = FakeQBClient([t_none_tags])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "exclude_tags": "保留",
            "delay_minutes": 30,
        })

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert len(client.torrents) == 1

    def test_codex12_watchlist_tracks_true_total_and_prioritizes_protected_over_passed(self):
        now = int(time.time())
        torrents = []
        # 55 个已达标但演练模式未删的 H&R 任务 + 2 个保护中/异常任务
        for i in range(55):
            torrents.append(
                FakeTorrent(
                    hash=f"p{i:03d}",
                    name=f"Passed.{i}",
                    completion_on=now - 200 * 3600,
                    seeding_time=200 * 3600,
                    tags="H&R",
                )
            )
        torrents.append(
            FakeTorrent(
                hash="prot1",
                name="StillSeeding.HR",
                completion_on=now - 10 * 3600,
                seeding_time=10 * 3600,
                tags="H&R",
            )
        )
        torrents.append(
            FakeTorrent(
                hash="err1",
                name="MissingSeed.HR",
                completion_on=now - 10 * 3600,
                seeding_time=None,
                tags="H&R",
            )
        )
        client = FakeQBClient(torrents)
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "dry_run": True,
            "hr_enabled": True,
            "hr_default_seed_hours": 72,
            "hr_buffer_hours": 6,
        })
        plugin._run_clean(dry_run=True)

        wl = plugin.get_data("hr_watchlist")
        assert wl["total"] == 57
        assert len(wl["items"]) == 50
        # 异常保护与仍在保护中的任务必须排在已达标之前，绝不被挤掉
        assert wl["items"][0]["name"] == "MissingSeed.HR"
        assert wl["items"][1]["name"] == "StillSeeding.HR"

        st = plugin.status_api()
        assert st["data"]["watchlist"]["total"] == 57
        assert len(st["data"]["watchlist"]["items"]) == 50

        import qbautoclean_pkg.views as views_mod
        page = views_mod.build_page(plugin.get_data("last_run") or {}, wl)
        card = next(c for c in page if c["component"] == "VCard")
        title_text = card["content"][0]["text"]
        assert "共 57 个任务，展示前 50 条" in title_text


class TestSafetyAndUpgradeCompatibility:
    def test_upgrade_from_v1_preserves_permanent_exclusions_and_warns(self):
        now = int(time.time())
        t_old_hr = FakeTorrent(
            hash="old1",
            name="Legacy.HR",
            completion_on=now - 300 * 3600,
            seeding_time=300 * 3600,
            tags="MOVIEPILOT,H&R",
            tracker="https://pt.example.com/announce",
        )
        client = FakeQBClient([t_old_hr])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "cron": "*/15 * * * *",
            "delay_minutes": 30,
            "exclude_tags": "H&R,保留",
            "exclude_domains": "pt.example.com",
            "skip_paused": True,
            "max_delete_per_run": 50,
            "dry_run": False,
        })

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert len(client.torrents) == 1
        assert any("同时位于永久豁免标签与 H&R 标签" in w for w in plugin._config_warnings)

    def test_qb5_stoppedup_and_unsafe_states_are_skipped(self):
        now = int(time.time())
        t_stopped = FakeTorrent(hash="st1", name="Stopped.QB5", completion_on=now - 7200, seeding_time=5000, state="stoppedUP")
        t_checking = FakeTorrent(hash="chk1", name="Checking.Movie", completion_on=now - 7200, seeding_time=5000, state="checkingUP")
        t_normal = FakeTorrent(hash="ok1", name="Ready.Movie", completion_on=now - 7200, seeding_time=5000, state="uploading")
        client = FakeQBClient([t_stopped, t_checking, t_normal])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "skip_paused": True,
            "exclude_tags": "保留",
            "exclude_domains": "",
        })

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == ["Ready.Movie"]
        assert {t.hash for t in client.torrents} == {"st1", "chk1"}

    def test_delay_minutes_zero_is_respected(self):
        now = int(time.time())
        t_just_done = FakeTorrent(hash="z1", name="JustDone", completion_on=now - 5, seeding_time=5)
        client = FakeQBClient([t_just_done])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({"enabled": True, "delay_minutes": 0, "exclude_tags": "保留"})
        assert plugin._delay_minutes == 0
        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == ["JustDone"]

    def test_unhealthy_downloader_never_prunes_hr_records(self):
        client_down = FakeQBClient([], inactive=True)
        FakeDownloaderHelper.register("QB", client_down)

        plugin = _make_plugin({"enabled": True, "hr_enabled": True})
        old_ts = time.time() - 30 * 86400
        plugin.save_data("hr_records", {
            "qb::ancient_hr": {
                "hash": "ancient_hr",
                "name": "Ancient",
                "downloader": "QB",
                "detected_at": old_ts,
                "last_seen_at": old_ts,
                "tagged": True,
            }
        })

        plugin._run_clean(dry_run=False)
        assert "qb::ancient_hr" in plugin.get_data("hr_records")

    def test_command_dry_and_run_and_views_render(self):
        now = int(time.time())
        t_hr = FakeTorrent(hash="cmd1", name="Cmd.HR", completion_on=now - 100 * 3600, seeding_time=10 * 3600, tags="H&R")
        t_ok = FakeTorrent(hash="cmd2", name="Cmd.Normal", completion_on=now - 7200, seeding_time=7200, tags="MOVIEPILOT")
        client = FakeQBClient([t_hr, t_ok])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "exclude_tags": "保留",
            "hr_enabled": True,
            "hr_default_seed_hours": 72,
            "hr_buffer_hours": 6,
        })

        plugin.handle_command(FakeEvent({"action": "qbautoclean", "arg_str": "dry", "channel": "tg", "user": "u1"}))
        assert len(client.torrents) == 2
        assert "预览" in plugin.sent_messages[0]["title"]

        assert plugin.get_render_mode() == ("vue", "dist/assets")
        form, default_cfg = plugin.get_form()
        assert form == []
        assert default_cfg["hr_enabled"] is True
        page = plugin.get_page()
        assert page == []

        api_paths = {item["path"] for item in plugin.get_api()}
        assert {"/status", "/dry_run", "/run_now", "/refresh_site_cache"}.issubset(api_paths)

        # 验证 /status 与 /dry_run 接口不删任务且返回完整结构化数据
        st_before = plugin.status_api()
        assert st_before["code"] == 0
        assert st_before["data"]["watchlist"]["total"] >= 1
        assert st_before["data"]["watchlist"]["items"][0]["progress_pct"] >= 0

        dry_res = plugin.dry_run_api()
        assert dry_res["code"] == 0
        assert dry_res["data"]["candidate_count"] == 1
        assert dry_res["data"]["candidates"][0]["name"] == "Cmd.Normal"
        assert len(client.torrents) == 2

        plugin.handle_command(FakeEvent({"action": "qbautoclean", "arg_str": "run", "channel": "tg", "user": "u1"}))
        assert [t.hash for t in client.torrents] == ["cmd1"]

        # 真实清理应落盘 clean_history，演练不写
        st_after = plugin.status_api()
        assert st_after["data"]["clean_history"][0]["name"] == "Cmd.Normal"

        # 刷新站方缓存接口返回正常且不删除保护中任务
        ref_res = plugin.refresh_site_cache_api()
        assert ref_res["code"] == 0
        assert [t.hash for t in client.torrents] == ["cmd1"]

        # P1 回归：共享 _run_lock 持有期间 /qbclean 命令必须跳过而不并发重叠
        assert plugin._get_run_lock().acquire(blocking=False) is True
        try:
            prev_msgs = len(plugin.sent_messages)
            plugin.handle_command(FakeEvent({"action": "qbautoclean", "arg_str": "run", "channel": "tg", "user": "u1"}))
            assert len(plugin.sent_messages) == prev_msgs + 1
            assert "正在运行" in plugin.sent_messages[-1]["text"]
        finally:
            plugin._get_run_lock().release()


class TestSiteTaggingAndUnusedTags:
    def test_sites_helper_enables_chinese_site_name_hr_rule_for_legacy_and_multitracker(self):
        now = int(time.time())
        FakeSitesHelper.register("legacy-hr.example.com", "老站中文名")
        FakeSitesHelper.register("secondary-hr.example.org", "次级中文站")

        # 1. 升级前存量老种子：无 hr_records、无 H&R 标签，仅 Tracker 域名反查出中文站名
        t_legacy = FakeTorrent(
            hash="leg1",
            name="Legacy.Chinese.HR",
            completion_on=now - 100 * 3600,
            seeding_time=50 * 3600,
            tags="MOVIEPILOT",
            tracker="https://tracker.legacy-hr.example.com/announce",
        )
        # 2. 多 Tracker 种子：主 Tracker 为普通站，次级 Tracker 反查出中文 H&R 站名
        t_multi = FakeTorrent(
            hash="leg2",
            name="Multi.Chinese.HR",
            completion_on=now - 100 * 3600,
            seeding_time=10 * 3600,
            tags="MOVIEPILOT",
            tracker="https://public.example.net/announce",
            _trackers_rpc=[
                {"tier": 0, "url": "https://public.example.net/announce"},
                {"tier": 1, "url": "https://ipv6.secondary-hr.example.org/announce"},
            ],
        )
        client = FakeQBClient([t_legacy, t_multi])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "hr_enabled": True,
            "hr_buffer_hours": 6,
            "hr_site_rules": "老站中文名 | 120\n次级中文站 | 72",
        })

        _, deleted = plugin._run_clean(dry_run=False)
        assert deleted == []
        assert {t.hash for t in client.torrents} == {"leg1", "leg2"}
        wl = plugin.get_data("hr_watchlist")
        assert wl["total"] == 2
        assert {item["site"] for item in wl["items"]} == {"老站中文名", "次级中文站"}

    def test_download_added_merges_hr_and_site_tags_in_single_rpc(self):
        now = int(time.time())
        t_hr = FakeTorrent(hash="mhr1", name="HR.SiteTag", completion_on=now - 7200, seeding_time=0, tags="MOVIEPILOT")
        t_norm = FakeTorrent(hash="mnorm1", name="Norm.SiteTag", completion_on=now - 7200, seeding_time=0, tags="MOVIEPILOT")
        client = FakeQBClient([t_hr, t_norm])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "hr_enabled": True,
            "hr_auto_tag": True,
            "site_tag_enabled": True,
            "site_tag_prefix": "站:",
        })

        # H&R 任务合并为单次 RPC 同时打 H&R 与站点标签
        plugin.on_download_added(_hr_download_event("mhr1", hit_and_run=True, site_name="极光站", downloader="QB"))
        assert len(client.tag_calls) == 1
        assert client.tag_calls[0] == ("mhr1", ["H&R", "站:极光站"])
        assert set(t_hr.tags.split(",")) >= {"H&R", "站:极光站"}

        # 非 H&R 任务同样实时打站点标签，但不写 hr_records
        plugin.on_download_added(_hr_download_event("mnorm1", hit_and_run=False, site_name="普通站", downloader="QB"))
        assert len(client.tag_calls) == 2
        assert client.tag_calls[1] == ("mnorm1", ["站:普通站"])
        assert "qb::mnorm1" not in (plugin.get_data("hr_records") or {})

    def test_scheduled_site_tag_backfill_skips_deleted_torrents_and_respects_dry_run(self):
        now = int(time.time())
        FakeSitesHelper.register("keep.example.com", "保留站")
        FakeSitesHelper.register("drop.example.com", "待删站")

        t_keep = FakeTorrent(
            hash="sk1",
            name="Keep.Seeding",
            completion_on=now - 7200,
            seeding_time=100,
            tags="MOVIEPILOT,H&R",
            tracker="https://tracker.keep.example.com/announce",
        )
        t_drop = FakeTorrent(
            hash="sd1",
            name="Drop.Normal",
            completion_on=now - 7200,
            seeding_time=7200,
            tags="MOVIEPILOT",
            tracker="https://tracker.drop.example.com/announce",
        )
        client = FakeQBClient([t_keep, t_drop])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "hr_enabled": True,
            "hr_default_seed_hours": 72,
            "site_tag_enabled": True,
            "site_tag_prefix": "",
        })

        # 演练模式不写任何标签也不删任务
        plugin._run_clean(dry_run=True)
        assert client.tag_calls == []
        assert len(client.torrents) == 2

        # 正式执行：删除 t_drop，只给留下的 t_keep 补打站点标签，不为待删任务白打标
        summary, deleted = plugin._run_clean(dry_run=False)
        assert deleted == ["Drop.Normal"]
        assert client.tag_calls == [("sk1", ["保留站"])]
        assert "保留站" in t_keep.tags.split(",")
        assert "站标 1" in summary

    def test_clean_unused_tags_removes_orphans_and_protects_system_and_active_tags(self):
        now = int(time.time())
        t_keep = FakeTorrent(
            hash="u_keep",
            name="Keep.HR",
            completion_on=now - 7200,
            seeding_time=100,
            tags="MOVIEPILOT,H&R,在用站",
        )
        t_del = FakeTorrent(
            hash="u_del",
            name="Del.OldSite",
            completion_on=now - 7200,
            seeding_time=7200,
            tags="MOVIEPILOT,已清空旧站",
        )
        client = FakeQBClient(
            [t_keep, t_del],
            global_tags=["MOVIEPILOT", "H&R", "保留", "自定义保留", "在用站", "已清空旧站", "僵尸剧名"],
        )
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "exclude_tags": "保留,自定义保留",
            "hr_enabled": True,
            "hr_default_seed_hours": 72,
            "clean_unused_tags": True,
        })

        # 演练模式只报数量，不调删除标签接口
        dry_summary, _ = plugin._run_clean(dry_run=True)
        assert client.deleted_tag_calls == []
        assert "演练清孤儿标 1" in dry_summary  # 演练时 t_del 未删，仅“僵尸剧名”为孤儿

        # 正式执行：删除 t_del 后，“已清空旧站”和“僵尸剧名”均成孤儿被清理；受保护标签完好
        summary, deleted = plugin._run_clean(dry_run=False)
        assert deleted == ["Del.OldSite"]
        assert len(client.deleted_tag_calls) == 1
        ids_arg, tags_arg = client.deleted_tag_calls[0]
        assert ids_arg is None
        assert set(tags_arg) == {"已清空旧站", "僵尸剧名"}
        assert set(client.global_tags) == {"MOVIEPILOT", "H&R", "保留", "自定义保留", "在用站"}
        assert "清孤儿标 2" in summary

    def test_clean_unused_tags_skips_when_any_torrent_has_missing_tags_or_empty_list(self):
        now = int(time.time())
        t_bad = FakeTorrent(hash="b1", name="MissingTags", completion_on=now - 10, seeding_time=0, tags=None)
        client = FakeQBClient([t_bad], global_tags=["孤儿旧标"])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "clean_unused_tags": True,
        })
        plugin._run_clean(dry_run=False)
        assert client.deleted_tag_calls == []
        assert client.global_tags == ["孤儿旧标"]

        # 下载器全空时也不清全局标签（防瞬时空响应误清）
        client_empty = FakeQBClient([], global_tags=["孤儿旧标"])
        FakeDownloaderHelper.register("QB", client_empty)
        plugin._run_clean(dry_run=False)
        assert client_empty.deleted_tag_calls == []
        assert client_empty.global_tags == ["孤儿旧标"]

    def test_v12_codex1_site_lookup_exception_fails_closed_even_when_hr_disabled(self):
        now = int(time.time())
        FakeSitesHelper.register("demo-hr.example.com", "DemoHR")
        t_hr = FakeTorrent(
            hash="sl1",
            name="SiteLookup.HR",
            completion_on=now - 100 * 3600,
            seeding_time=10 * 3600,
            tags="MOVIEPILOT",
            tracker="https://tracker.demo-hr.example.com/announce",
        )
        client = FakeQBClient([t_hr])
        FakeDownloaderHelper.register("QB", client)

        for hr_enabled_val in (True, False):
            plugin = _make_plugin({
                "enabled": True,
                "delay_minutes": 30,
                "hr_enabled": hr_enabled_val,
                "hr_site_rules": "DemoHR | 120",
            })
            # 第一轮正常反查保护
            FakeSitesHelper.raise_on_lookup = False
            _, del1 = plugin._run_clean(dry_run=False)
            assert del1 == []
            assert len(client.torrents) == 1

            # 第二轮 SitesHelper 抛异常：绝不能放行删除
            FakeSitesHelper.raise_on_lookup = True
            _, del2 = plugin._run_clean(dry_run=False)
            assert del2 == []
            assert len(client.torrents) == 1

    def test_v12_codex2_concurrent_download_added_tag_not_deleted_by_unused_tag_cleanup(self):
        now = int(time.time())
        t_keep = FakeTorrent(hash="k1", name="Keep.HR", completion_on=now - 7200, seeding_time=100, tags="MOVIEPILOT,H&R")
        t_new = FakeTorrent(hash="new1", name="BrandNew.Movie", completion_on=0, progress=0.1, seeding_time=0, tags="MOVIEPILOT")

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "hr_enabled": True,
            "site_tag_enabled": True,
            "clean_unused_tags": True,
        })

        # 即使在巡检刚拿完任务列表前/期间新任务通过 DownloadAdded 获得 DemoSite 标签，
        # 近期打标保护集合与标签锁保证 DemoSite 不会被空标签清理删掉
        client = FakeQBClient([t_keep, t_new], global_tags=["MOVIEPILOT", "H&R", "DemoSite", "真孤儿标"])
        FakeDownloaderHelper.register("QB", client)

        plugin.on_download_added(_hr_download_event("new1", hit_and_run=False, site_name="DemoSite", downloader="QB"))
        # 模拟回读快照里尚不包含 t_new 的 DemoSite 标签（例如 qB 索引延迟）
        t_new.tags = "MOVIEPILOT"
        plugin._run_clean(dry_run=False)

        assert "DemoSite" in client.global_tags
        assert "真孤儿标" not in client.global_tags

    def test_v12_codex3_non_hr_pending_site_tag_persists_across_qb5_indexing_delay(self):
        now = int(time.time())
        t_norm = FakeTorrent(
            hash="pnorm1",
            name="Delayed.Normal.Movie",
            completion_on=0,
            progress=0.5,
            seeding_time=0,
            tags="MOVIEPILOT",
            # Tracker 域名无法通过 SitesHelper 反查，完全依赖事件里的 site_name
            tracker="https://cdn-unrelated.example.net/announce",
        )
        client = FakeQBClient([t_norm], unindexed_hashes={"pnorm1"})
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "site_tag_enabled": True,
            "site_tag_prefix": "站:",
        })

        # 事件触发时 qB 5.x 尚未索引，立即打标跳过，但待补站点标签应持久化（且不写进 hr_records）
        plugin.on_download_added(
            _hr_download_event(
                "pnorm1",
                hit_and_run=False,
                site_name="独有站名",
                page_url="https://web.example.com/t/1",
                downloader="QB",
            )
        )
        assert "qb::pnorm1" not in (plugin.get_data("hr_records") or {})
        assert "qb::pnorm1" in (plugin.get_data("pending_site_tags") or {})

        # 恢复索引后巡检成功补打站点标签，并清理 pending_site_tags
        client.unindexed_hashes.clear()
        plugin._run_clean(dry_run=False)
        assert "站:独有站名" in t_norm.tags.split(",")
        assert "qb::pnorm1" not in (plugin.get_data("pending_site_tags") or {})

    def test_v12_codex4_secondary_tracker_site_name_is_also_backfill_tagged(self):
        now = int(time.time())
        FakeSitesHelper.register("sec-site.example.org", "次级站")
        t_multi = FakeTorrent(
            hash="sec1",
            name="Secondary.SiteTag.Movie",
            completion_on=now - 100 * 3600,
            seeding_time=10 * 3600,
            tags="MOVIEPILOT",
            tracker="https://unregistered-primary.example.com/announce",
            _trackers_rpc=[
                {"tier": 0, "url": "https://unregistered-primary.example.com/announce"},
                {"tier": 1, "url": "https://tracker.sec-site.example.org/announce"},
            ],
        )
        client = FakeQBClient([t_multi])
        FakeDownloaderHelper.register("QB", client)

        plugin = _make_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "hr_enabled": True,
            "hr_site_rules": "次级站 | 120",
            "site_tag_enabled": True,
        })

        plugin._run_clean(dry_run=False)
        assert len(client.torrents) == 1
        assert "次级站" in t_multi.tags.split(",")
