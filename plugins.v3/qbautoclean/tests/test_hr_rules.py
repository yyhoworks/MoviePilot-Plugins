"""hr_rules.py 单元测试：规则解析、Tracker/Tags 提取、H&R 识别与全部 fail-closed 边界。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.stubs import FakeQBClient, FakeTorrent, load_plugin_package

pkg = load_plugin_package()
import qbautoclean_pkg.hr_rules as hr_rules  # noqa: E402


class TestRuleParsing:
    def test_parse_valid_formats_and_units(self):
        raw = """
        # 注释行应忽略
        tracker.example.com | 72
        tracker.example.org | 7d | 2.0
        https://sub.example.net/announce | 120h | 1.5 | and
        example.edu = 48, 0
        演示站点 | 90m | 1.0 | or # 行尾注释
        """
        rules, invalid, warnings, unscoped = hr_rules.parse_hr_rules(raw, default_ratio_mode="or")
        assert invalid == []
        assert warnings == []
        assert unscoped is False
        assert len(rules) == 5

        assert rules[0].pattern == "tracker.example.com"
        assert rules[0].min_seed_hours == 72.0
        assert rules[0].target_ratio is None
        assert rules[0].mode == "time"

        assert rules[1].pattern == "tracker.example.org"
        assert rules[1].min_seed_hours == 168.0
        assert rules[1].target_ratio == 2.0
        assert rules[1].mode == "or"

        assert rules[2].pattern == "sub.example.net"
        assert rules[2].min_seed_hours == 120.0
        assert rules[2].target_ratio == 1.5
        assert rules[2].mode == "and"

        assert rules[3].pattern == "example.edu"
        assert rules[3].min_seed_hours == 48.0
        assert rules[3].target_ratio is None
        assert rules[3].mode == "time"

        assert rules[4].pattern == "演示站点"
        assert rules[4].min_seed_hours == pytest.approx(1.5)
        assert rules[4].target_ratio == 1.0
        assert rules[4].mode == "or"

    def test_malformed_lines_fail_closed_scoped_and_unscoped(self):
        # 可识别站点的格式错误（含多余列与空列）→ 进入 invalid_patterns，绝不静默降级
        raw_scoped = """
        bad1.example.com | abc
        bad2.example.com
        bad3.example.com | 72 | -1
        bad4.example.com | 72 | 1.5 | xor
        bad5.example.com | 72 | 1 | | and
        bad6.example.com | 72 | | and
        good.example.com | 72
        """
        rules, invalid, warnings, unscoped = hr_rules.parse_hr_rules(raw_scoped)
        assert unscoped is False
        assert [r.pattern for r in rules] == ["good.example.com"]
        assert set(invalid) == {
            "bad1.example.com",
            "bad2.example.com",
            "bad3.example.com",
            "bad4.example.com",
            "bad5.example.com",
            "bad6.example.com",
        }
        assert len(warnings) == 6

        # 空格分隔导致无法确定站点作用域 → unscoped=True，全局暂停删除
        rules2, invalid2, warnings2, unscoped2 = hr_rules.parse_hr_rules("example.com 72")
        assert rules2 == []
        assert invalid2 == []
        assert unscoped2 is True
        assert len(warnings2) == 1


class TestTrackerAndTagsExtraction:
    def test_extracts_from_tracker_and_magnet_without_rpc(self):
        t = FakeTorrent(
            hash="h1",
            name="demo",
            tracker="",
            magnet_uri="magnet:?xt=urn:btih:123&tr=https%3A%2F%2Ftracker.example.org%2Fannounce",
        )
        client = FakeQBClient([t])
        urls, hosts, known, rpc_failed = hr_rules.extract_tracker_urls(
            t, client=client, fetch_all_trackers=False
        )
        assert known is True
        assert rpc_failed is False
        assert urls == ["https://tracker.example.org/announce"]
        assert hosts == ["tracker.example.org"]
        assert client.tracker_rpc_calls == []

    def test_invalid_tracker_url_without_hostname_is_not_known(self):
        t = FakeTorrent(hash="h_bad", name="bad_tr", tracker="http://", magnet_uri="")
        urls, hosts, known, rpc_failed = hr_rules.extract_tracker_urls(t, fetch_all_trackers=False)
        assert urls == ["http://"]
        assert hosts == []
        assert known is False
        assert rpc_failed is False

    def test_fetch_all_trackers_merges_secondary_trackers_and_reports_rpc_error(self):
        t = FakeTorrent(
            hash="h2",
            name="multi_tr",
            tracker="https://public.example.com/announce",
            _trackers_rpc=[
                {"tier": -1, "url": "** [DHT] **"},
                {"tier": 0, "url": "https://public.example.com/announce"},
                {"tier": 1, "url": "https://hr.example.net/announce?passkey=abc"},
            ],
        )
        client = FakeQBClient([t])
        urls, hosts, known, rpc_failed = hr_rules.extract_tracker_urls(
            t, client=client, fetch_all_trackers=True
        )
        assert known is True
        assert rpc_failed is False
        assert "hr.example.net" in hosts
        assert client.tracker_rpc_calls == ["h2"]

        client_err = FakeQBClient([t], tracker_rpc_error=True)
        _, _, _, failed = hr_rules.extract_tracker_urls(
            t, client=client_err, fetch_all_trackers=True
        )
        assert failed is True

    def test_extract_tags_distinguishes_empty_string_from_none_or_missing(self):
        tags_empty, known_empty = hr_rules.extract_tags(FakeTorrent(hash="t1", name="n", tags=""))
        assert tags_empty == set()
        assert known_empty is True

        tags_none, known_none = hr_rules.extract_tags(FakeTorrent(hash="t2", name="n", tags=None))
        assert tags_none == set()
        assert known_none is False

        tags_missing, known_missing = hr_rules.extract_tags(SimpleNamespace(hash="t3", name="n"))
        assert tags_missing == set()
        assert known_missing is False


class TestEvaluateHRStatus:
    def _base_config(self, **overrides) -> hr_rules.HRConfig:
        params = dict(
            enabled=True,
            auto_tag=True,
            tags=("H&R", "HR"),
            default_seed_hours=72.0,
            buffer_hours=6.0,
            default_ratio=0.0,
            ratio_mode="or",
            unknown_site_policy="default_rule",
            site_rules=(),
            invalid_patterns=(),
            has_unscoped_invalid_rules=False,
            ratio_min_seeding_seconds=3600,
        )
        params.update(overrides)
        return hr_rules.HRConfig(**params)

    def test_non_hr_torrent_allowed(self):
        t = FakeTorrent(hash="a1", name="normal", seeding_time=100, tags="MOVIEPILOT")
        d = hr_rules.evaluate_hr_status(
            t,
            tags={"MOVIEPILOT"},
            tags_known=True,
            tracker_urls=[t.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=self._base_config(),
        )
        assert d.is_hr is False
        assert d.allow_delete is True
        assert d.status == "non_hr"

    def test_hr_enabled_false_keeps_hr_torrents_protected(self):
        cfg = self._base_config(enabled=False)
        t = FakeTorrent(hash="dis1", name="hr_keep", seeding_time=999 * 3600, tags="H&R")
        d = hr_rules.evaluate_hr_status(
            t,
            tags={"H&R"},
            tags_known=True,
            tracker_urls=[t.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d.is_hr is True
        assert d.allow_delete is False
        assert d.status == "blocked_hr_cleanup_disabled"

    def test_hr_requires_real_seeding_time_plus_buffer(self):
        cfg = self._base_config(default_seed_hours=72.0, buffer_hours=6.0)
        t_short = FakeTorrent(hash="a2", name="hr1", seeding_time=78 * 3600 - 1, tags="H&R")
        d_short = hr_rules.evaluate_hr_status(
            t_short,
            tags={"H&R"},
            tags_known=True,
            tracker_urls=[t_short.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d_short.is_hr is True
        assert d_short.allow_delete is False
        assert d_short.status == "seeding"

        t_ok = FakeTorrent(hash="a2", name="hr1", seeding_time=78 * 3600, tags="H&R")
        d_ok = hr_rules.evaluate_hr_status(
            t_ok,
            tags={"H&R"},
            tags_known=True,
            tracker_urls=[t_ok.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d_ok.is_hr is True
        assert d_ok.allow_delete is True
        assert d_ok.status == "passed"

    def test_tagged_hr_with_unknown_tracker_still_blocks_when_site_rules_exist(self):
        # 复现 Codex #2：站点规则 240h，默认 72h+6h，Tracker 为空但有 H&R 标签，做种 80h 绝不能放行
        rule = hr_rules.HRRule(pattern="site240.example.com", min_seed_hours=240.0)
        cfg = self._base_config(default_seed_hours=72.0, buffer_hours=6.0, site_rules=(rule,))
        t = FakeTorrent(hash="u_tr", name="hr_empty_tracker", seeding_time=80 * 3600, tags="H&R", tracker="")
        d = hr_rules.evaluate_hr_status(
            t,
            tags={"H&R"},
            tags_known=True,
            tracker_urls=[],
            tracker_hosts=[],
            tracker_known=False,
            hr_record=None,
            hr_config=cfg,
        )
        assert d.is_hr is True
        assert d.allow_delete is False
        assert d.status == "blocked_unknown_tracker"

    def test_multiple_matching_rules_must_all_pass(self):
        # 复现 Codex #7：同域名同时配 72h AND ratio>=2 与 120h OR ratio>=1，做种 1h + ratio=1 绝不能放行
        r1 = hr_rules.HRRule(pattern="example.com", min_seed_hours=72.0, target_ratio=2.0, mode="and")
        r2 = hr_rules.HRRule(pattern="example.com", min_seed_hours=120.0, target_ratio=1.0, mode="or")
        cfg = self._base_config(site_rules=(r1, r2), buffer_hours=0.0)

        t_weak = FakeTorrent(hash="m1", name="combo1", seeding_time=3600, ratio=1.0)
        d1 = hr_rules.evaluate_hr_status(
            t_weak,
            tags=set(),
            tags_known=True,
            tracker_urls=["https://tracker.example.com/announce"],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d1.allow_delete is False

        # 做种 72h 且 ratio=2.0，此时 r1 通过且 r2(ratio>=1 & seeding>=1h) 也通过 → 放行
        t_ok = FakeTorrent(hash="m2", name="combo2", seeding_time=72 * 3600, ratio=2.0)
        d2 = hr_rules.evaluate_hr_status(
            t_ok,
            tags=set(),
            tags_known=True,
            tracker_urls=["https://tracker.example.com/announce"],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d2.allow_delete is True

    def test_missing_seeding_time_or_unknown_tags_or_unscoped_rule_fail_closed(self):
        t_no_seed = FakeTorrent(hash="a3", name="hr_no_seed", seeding_time=None, tags="H&R")
        d1 = hr_rules.evaluate_hr_status(
            t_no_seed,
            tags={"H&R"},
            tags_known=True,
            tracker_urls=[t_no_seed.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=self._base_config(),
        )
        assert d1.allow_delete is False
        assert d1.status == "blocked_no_seeding_time"

        # tags=None（字段缺失）→ 保守拦截
        t_no_tags = FakeTorrent(hash="a4", name="no_tags", seeding_time=None, tags=None)
        d2 = hr_rules.evaluate_hr_status(
            t_no_tags,
            tags=set(),
            tags_known=False,
            tracker_urls=[t_no_tags.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=self._base_config(),
        )
        assert d2.allow_delete is False
        assert d2.status == "blocked_unknown_tags"

        # unscoped 畸形规则行 → 全局拦截
        t_any = FakeTorrent(hash="a5", name="any", seeding_time=999 * 3600, tags="MOVIEPILOT")
        d3 = hr_rules.evaluate_hr_status(
            t_any,
            tags={"MOVIEPILOT"},
            tags_known=True,
            tracker_urls=[t_any.tracker],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=self._base_config(has_unscoped_invalid_rules=True),
        )
        assert d3.allow_delete is False
        assert d3.status == "blocked_invalid_rule"

    def test_ratio_or_mode_enforces_announce_floor(self):
        rule = hr_rules.HRRule(pattern="example.com", min_seed_hours=120.0, target_ratio=2.0, mode="or")
        cfg = self._base_config(site_rules=(rule,), buffer_hours=6.0, ratio_min_seeding_seconds=3600)

        t_early = FakeTorrent(hash="r1", name="ratio_early", seeding_time=600, ratio=2.5)
        d_early = hr_rules.evaluate_hr_status(
            t_early,
            tags=set(),
            tags_known=True,
            tracker_urls=["https://tracker.example.com/announce"],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d_early.allow_delete is False
        assert "Tracker 汇报" in d_early.reason

        t_safe = FakeTorrent(hash="r1", name="ratio_safe", seeding_time=3600, ratio=2.0)
        d_safe = hr_rules.evaluate_hr_status(
            t_safe,
            tags=set(),
            tags_known=True,
            tracker_urls=["https://tracker.example.com/announce"],
            tracker_hosts=["tracker.example.com"],
            tracker_known=True,
            hr_record=None,
            hr_config=cfg,
        )
        assert d_safe.allow_delete is True
        assert d_safe.passed_by == "ratio"

    def test_ratio_and_mode_requires_both_time_and_ratio(self):
        rule = hr_rules.HRRule(pattern="example.com", min_seed_hours=48.0, target_ratio=1.5, mode="and")
        cfg = self._base_config(site_rules=(rule,), buffer_hours=2.0)

        for seed_h, ratio, expect in [(50, 1.2, False), (49, 2.0, False), (50, 1.5, True)]:
            t = FakeTorrent(hash="r2", name="and", seeding_time=seed_h * 3600, ratio=ratio)
            d = hr_rules.evaluate_hr_status(
                t,
                tags=set(),
                tags_known=True,
                tracker_urls=["https://tracker.example.com/announce"],
                tracker_hosts=["tracker.example.com"],
                tracker_known=True,
                hr_record=None,
                hr_config=cfg,
            )
            assert d.allow_delete is expect

    def test_unknown_site_never_delete_policy(self):
        cfg = self._base_config(unknown_site_policy="never_delete")
        t = FakeTorrent(hash="u1", name="unknown_hr", seeding_time=999 * 3600, ratio=10.0)
        d = hr_rules.evaluate_hr_status(
            t,
            tags={"H&R"},
            tags_known=True,
            tracker_urls=["https://unlisted.example.org/announce"],
            tracker_hosts=["unlisted.example.org"],
            tracker_known=True,
            hr_record={"hash": "u1", "site_name": "未知站"},
            hr_config=cfg,
        )
        assert d.allow_delete is False
        assert d.status == "blocked_unknown_site"

    def test_extract_download_added_hr_info_supports_hit_and_run_labels_and_site_name(self):
        cfg = self._base_config(
            site_rules=(hr_rules.HRRule(pattern="demosite", min_seed_hours=240.0),)
        )
        # 1. hit_and_run=True
        ctx_obj = SimpleNamespace(
            torrent_info=SimpleNamespace(
                hit_and_run=True,
                site_name="演示站",
                page_url="https://pt.example.com/details.php?id=1",
                enclosure="",
                title="Movie.2026",
                labels=[],
            )
        )
        info = hr_rules.extract_download_added_hr_info(
            {"hash": "ABC123", "context": ctx_obj, "downloader": "QB"},
            cfg,
        )
        assert info is not None
        assert info["hash"] == "abc123"
        assert info["site_domain"] == "pt.example.com"

        # 2. hit_and_run="False" 且无匹配规则 → None
        ctx_false = {
            "torrent_info": {
                "hit_and_run": "False",
                "site_name": "普通站",
                "labels": ["官方"],
            }
        }
        assert hr_rules.extract_download_added_hr_info({"hash": "def456", "context": ctx_false}, cfg) is None

        # 3. hit_and_run=False 但站点名命中站点 H&R 规则（Codex #9 回归）
        ctx_site_name = {
            "torrent_info": {
                "hit_and_run": False,
                "site_name": "DemoSite",
                "page_url": "https://unrelated.example.org/t/1",
                "labels": [],
            }
        }
        info_site = hr_rules.extract_download_added_hr_info(
            {"hash": "site789", "context": ctx_site_name, "downloader": "QB"},
            cfg,
        )
        assert info_site is not None
        assert "MP3站点规则" in info_site["source"]
        assert info_site["site_name"] == "DemoSite"

    def test_find_config_overlaps(self):
        rule = hr_rules.HRRule(pattern="tracker.example.com", min_seed_hours=72.0)
        cfg = self._base_config(tags=("H&R", "HR"), site_rules=(rule,))
        overlaps = hr_rules.find_config_overlaps(["H&R", "保留"], ["example.com"], cfg)
        assert len(overlaps) == 2


class TestSiteResolverAndUnusedTags:
    def test_site_name_resolver_walks_parent_domain_and_caches(self):
        from tests.stubs import FakeSitesHelper

        FakeSitesHelper.reset()
        FakeSitesHelper.register("example.com", "示例站A")
        FakeSitesHelper.register("site.co.uk", "英伦站")
        resolver = hr_rules.SiteNameResolver(FakeSitesHelper())

        assert resolver.lookup_host("ipv6.tracker.example.com") == "示例站A"
        assert resolver.lookup_host("sub.site.co.uk") == "英伦站"
        assert resolver.lookup_host("unknown.co.uk") == ""
        # 不应查询公共后缀 co.uk 本身
        assert "co.uk" not in FakeSitesHelper.calls

        # 二次命中缓存不重复查 SitesHelper
        prev_calls = len(FakeSitesHelper.calls)
        assert resolver.lookup_host("ipv6.tracker.example.com") == "示例站A"
        assert len(FakeSitesHelper.calls) == prev_calls

        # resolve_all 返回多 Tracker 的全部去重站名
        names = resolver.resolve_all(["ipv6.tracker.example.com", "sub.site.co.uk"])
        assert names == ["示例站A", "英伦站"]

    def test_format_site_tag_sanitizes_commas(self):
        assert hr_rules.format_site_tag("测试,站点", "站点:") == "站点:测试站点"
        assert hr_rules.format_site_tag("   ", "站点:") == ""

    def test_compute_unused_tags_protects_builtin_and_configured_tags(self):
        all_tags = ["MOVIEPILOT", "H&R", "保留", "自定义豁免", "在用站点", "孤儿站点A", "孤儿剧名B"]
        used = ["在用站点"]
        protected = ["自定义豁免"]
        unused = hr_rules.compute_unused_tags(all_tags, used, protected)
        assert unused == ["孤儿站点A", "孤儿剧名B"]
