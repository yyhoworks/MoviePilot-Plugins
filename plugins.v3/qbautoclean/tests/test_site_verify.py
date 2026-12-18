"""site_verify.py 与 v1.3.0 单种详情页 H&R 核验 / 满期前站方 H&R 核验单元测试。"""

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
import qbautoclean_pkg.site_verify as site_verify  # noqa: E402


CUSTOM_HR_5DAY_HTML = """<!DOCTYPE html><html><head><title>DemoPT :: 种子详情</title></head><body>
<table id="info_block"><tr><td><a href="hnr.php?id=99999"><font class="color_bonus">H&amp;R:</font></a> 0</td></tr></table>
<table id="outer"><tr><td>
<h1 align="center" id="top">Demo.Movie.2011.2160p.REMUX-CHD</h1>
<table>
  <tr><td class="rowhead">下载</td><td class="rowfollow"><a href="download.php?id=161164">demo.torrent</a></td></tr>
  <tr><td class="rowhead">副标题</td><td class="rowfollow">演示影片</td></tr>
  <tr><td class="rowhead">基本信息</td><td class="rowfollow"><b>大小：</b>73.31 GB&nbsp;&nbsp;<b>类型:</b> Movies&nbsp;&nbsp;<b>H&amp;R: </b>5day</td></tr>
</table>
</td></tr></table></body></html>"""

CUSTOM_NON_HR_HTML = """<!DOCTYPE html><html><head><title>DemoPT :: 种子详情</title></head><body>
<table id="info_block"><tr><td><a href="hnr.php?id=99999"><font class="color_bonus">H&amp;R:</font></a> 0</td></tr></table>
<table id="outer"><tr><td>
<h1 align="center" id="top">Jade.Dynasty.S04.2026.2160p-CHDWEB</h1>
<table>
  <tr><td class="rowhead">下载</td><td class="rowfollow"><a href="download.php?id=610125">jade.torrent</a></td></tr>
  <tr><td class="rowhead">副标题</td><td class="rowfollow">演示动画</td></tr>
  <tr><td class="rowhead">基本信息</td><td class="rowfollow"><b>大小：</b>12.4 GB&nbsp;&nbsp;<b>类型:</b> Animations&nbsp;&nbsp;<b>分辨率:</b> 4K</td></tr>
  <tr><td class="rowhead">简介</td><td class="rowfollow"><div id="kdescr">普通文本里顺带提到了 H&amp;R: 3day 和 HR 字样，绝不能误判！</div></td></tr>
</table>
</td></tr></table></body></html>"""

NEXUSPHP_ICON_HR_HTML = """<!DOCTYPE html><html><head><title>NexusPT :: 详情</title></head><body>
<table id="info_block"><tr><td><a href="myhr.php">H&amp;R</a></td></tr></table>
<table id="outer"><tr><td>
<h1 id="top">Standard.Movie.2026 <img class="hitandrun" alt="H&amp;R" title="H&amp;R 72小时" src="pic/trans.gif"/></h1>
<table>
  <tr><td class="rowhead">下载</td><td class="rowfollow"><a href="download.php?id=88001">std.torrent</a></td></tr>
  <tr><td class="rowhead">基本信息</td><td class="rowfollow"><b>大小：</b>20 GB</td></tr>
</table>
</td></tr></table></body></html>"""

NEXUSPHP_NO_HR_ROW_HTML = """<!DOCTYPE html><html><head><title>NexusPT :: 详情</title></head><body>
<table id="outer"><tr><td>
<h1 id="top">NoHR.Movie.2026</h1>
<table>
  <tr><td class="rowhead">下载</td><td class="rowfollow"><a href="download.php?id=88002">nohr.torrent</a></td></tr>
  <tr><td class="rowhead">H&amp;R</td><td class="rowfollow">无</td></tr>
  <tr><td class="rowhead">基本信息</td><td class="rowfollow"><b>大小：</b>10 GB</td></tr>
</table>
</td></tr></table></body></html>"""

MYHR_INSPECTING_WITH_ID = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
<table id="outer"><tr><td>
<table>
  <tr><td class="colhead">HR编号</td><td class="colhead">种子名称</td><td class="colhead">还需做种时间</td></tr>
  <tr><td>1</td><td><a href="details.php?id=88001">Standard.Movie.2026</a></td><td>12小时</td></tr>
</table>
</td></tr></table></body></html>"""

MYHR_EMPTY_TABLE = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
<table id="outer"><tr><td>
<table>
  <tr><td class="colhead">HR编号</td><td class="colhead">种子名称</td><td class="colhead">还需做种时间</td></tr>
  <tr><td colspan="3">什么都没有找到</td></tr>
</table>
</td></tr></table></body></html>"""

MYHR_PASSED_WITH_ID = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
<table id="outer"><tr><td>
<table>
  <tr><td class="colhead">HR编号</td><td class="colhead">种子名称</td><td class="colhead">剩余达标时间</td></tr>
  <tr><td>1</td><td><a href="details.php?id=88001">Standard.Movie.2026</a></td><td>已达标</td></tr>
</table>
</td></tr></table></body></html>"""

ACTIVE_HNR_CLEAR_HTML = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
<table id="outer"><tr><td>
<div>规则：三级置顶，标有H3、H5字样的种子均为HR种子。No Hit And Runs 非常好！当前没有H&amp;R.</div>
</td></tr></table></body></html>"""

ACTIVE_HNR_LIST_HTML = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
<table id="outer"><tr><td>
<div>规则：标有H3、H5字样的种子均为HR种子。</div>
<table>
  <tr><td class="colhead">种子</td><td class="colhead">状态</td></tr>
  <tr><td><a href="details.php?id=161164">Demo.Movie</a></td><td>考核中</td></tr>
</table>
</td></tr></table></body></html>"""

ACTIVE_HNR_PAGINATED_HTML = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
<table id="outer"><tr><td>
<div>规则：标有H3、H5字样的种子均为HR种子。</div>
<table>
  <tr><td class="colhead">种子</td><td class="colhead">状态</td></tr>
  <tr><td><a href="details.php?id=999999">Other.Movie</a></td><td>考核中</td></tr>
</table>
<a href="hnr.php?page=1">下一页</a>
</td></tr></table></body></html>"""


@pytest.fixture(autouse=True)
def _reset_env():
    FakeDownloaderHelper.reset()
    FakeSitesHelper.reset()
    logger.clear()
    yield
    FakeDownloaderHelper.reset()
    FakeSitesHelper.reset()


class TestDetailPageParser:
    def test_parses_custom_5day_and_3day_and_ignores_navbar_and_nfo(self):
        res_hr = site_verify.parse_detail_page_hr(CUSTOM_HR_5DAY_HTML, torrent_id="161164")
        assert res_hr.status == "hr"
        assert res_hr.is_hr is True
        assert res_hr.seed_hours == 120.0
        assert "5day" in res_hr.marker
        assert res_hr.hr_page_mode == "hnr"

        res_3d = site_verify.parse_detail_page_hr(
            CUSTOM_HR_5DAY_HTML.replace("5day", "3day"),
            torrent_id="161164",
        )
        assert res_3d.status == "hr"
        assert res_3d.seed_hours == 72.0

        # 非 H&R 种子：导航栏含 H&R: 且简介 NFO 含 H&R: 3day，绝不能误判
        res_non = site_verify.parse_detail_page_hr(CUSTOM_NON_HR_HTML, torrent_id="610125")
        assert res_non.status == "non_hr"
        assert res_non.is_hr is False
        assert res_non.seed_hours is None

    def test_parses_standard_nexusphp_icon_and_negative_hr_row(self):
        res_icon = site_verify.parse_detail_page_hr(NEXUSPHP_ICON_HR_HTML, torrent_id="88001")
        assert res_icon.status == "hr"
        assert res_icon.is_hr is True
        assert res_icon.seed_hours == 72.0
        assert res_icon.hr_page_mode == "myhr"

        res_no = site_verify.parse_detail_page_hr(NEXUSPHP_NO_HR_ROW_HTML, torrent_id="88002")
        assert res_no.status == "non_hr"
        assert res_no.is_hr is False

    def test_invalid_pages_and_antibot_fail_closed(self):
        # CF 挑战页
        cf_html = "<html><head><title>Just a moment...</title></head><body>cf-turnstile " + ("x" * 300) + "</body></html>"
        r1 = site_verify.parse_detail_page_hr(cf_html, status_code=200)
        assert r1.status == "error"
        assert r1.is_hr is None

        # 登录跳转
        r2 = site_verify.parse_detail_page_hr(CUSTOM_NON_HR_HTML, status_code=200, final_url="https://pt.example.com/login.php")
        assert r2.status == "error"

        # 非 200
        r3 = site_verify.parse_detail_page_hr(CUSTOM_NON_HR_HTML, status_code=503)
        assert r3.status == "error"

        # 有效 HTML 但不含种子详情结构（例如“没有该ID的种子”）
        deleted_html = "<html><body><table id='outer'><tr><td>错误：没有该ID的种子！" + ("a" * 300) + "</td></tr></table></body></html>"
        r4 = site_verify.parse_detail_page_hr(deleted_html, status_code=200)
        assert r4.status == "error"

    def test_parses_circle_text_on_heading_or_link_elements(self):
        h3_html = CUSTOM_NON_HR_HTML.replace(
            "<h1 align=\"center\" id=\"top\">Jade.Dynasty.S04.2026.2160p-CHDWEB</h1>",
            "<h1 align=\"center\" id=\"top\">Movie.2026 <h3 class=\"circle-text\">h5</h3></h1>",
        )
        r_h5 = site_verify.parse_detail_page_hr(h3_html, torrent_id="610125")
        assert r_h5.status == "hr"
        assert r_h5.seed_hours == 120.0

        a_html = CUSTOM_NON_HR_HTML.replace(
            "<b>分辨率:</b> 4K",
            "<b>分辨率:</b> 4K <a class=\"circle-text\">h3</a>",
        )
        r_h3 = site_verify.parse_detail_page_hr(a_html, torrent_id="610125")
        assert r_h3.status == "hr"
        assert r_h3.seed_hours == 72.0

    def test_rejects_private_or_loopback_urls(self):
        assert site_verify.is_safe_same_site_url("https://pt.example.com/details.php?id=1", ["example.com"]) is True
        assert site_verify.is_safe_same_site_url(
            "https://pt.example.com:8443/details.php?id=1",
            ["example.com"],
            expected_scheme="https",
            expected_port=443,
        ) is False
        assert site_verify.is_safe_same_site_url("http://127.0.0.1:8080/details.php?id=1", ["127.0.0.1"]) is False
        assert site_verify.is_safe_same_site_url("http://192.168.1.10/details.php?id=1", ["192.168.1.10"]) is False
        assert site_verify.is_safe_same_site_url("file:///etc/passwd", ["example.com"]) is False


class TestSiteHRVerifier:
    def test_myhr_inspecting_blocks_and_passed_allows_with_cache(self):
        calls = []

        def fake_get(url, creds):
            calls.append(url)
            if "hrtype=1" in url:
                return 200, url, MYHR_INSPECTING_WITH_ID
            return 200, url, MYHR_EMPTY_TABLE

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://pt.example.com", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=fake_get,
            cache_ttl_seconds=1800,
        )

        # 在考核中 → 拦截，且第二次命中 30 分钟缓存不再发请求
        c1 = verifier.verify_before_clean(torrent_id="88001", site_domain="pt.example.com", now=1000.0)
        assert c1.allow_delete is False
        assert c1.status == "inspecting"
        prev_calls = len(calls)
        c2 = verifier.verify_before_clean(torrent_id="88001", site_domain="pt.example.com", now=1200.0)
        assert c2.allow_delete is False
        assert len(calls) == prev_calls

        # 30 分钟后缓存过期，站方已移入 hrtype=2 已达标列表 → 放行
        def fake_get_passed(url, creds):
            calls.append(url)
            if "hrtype=1" in url:
                return 200, url, MYHR_EMPTY_TABLE
            return 200, url, MYHR_PASSED_WITH_ID

        verifier._http_get = fake_get_passed
        c3 = verifier.verify_before_clean(torrent_id="88001", site_domain="pt.example.com", now=3000.0)
        assert c3.allow_delete is True
        assert c3.status == "passed"

        # 不在 hrtype=1 也不在 hrtype=2 的未确认种子 → fail-closed 拦截
        c4 = verifier.verify_before_clean(torrent_id="99999", site_domain="pt.example.com", now=3100.0)
        assert c4.allow_delete is False
        assert c4.status == "unconfirmed"

    def test_hnr_active_page_blocks_when_present_or_paginated_and_passes_when_clear(self):
        pages = {"html": ACTIVE_HNR_LIST_HTML}

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://demoisland.example", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=lambda url, creds: (200, url, pages["html"]),
            cache_ttl_seconds=60,
        )

        r_active = verifier.verify_before_clean(
            torrent_id="161164",
            site_domain="demoisland.example",
            hr_page_mode="hnr",
            now=100.0,
        )
        assert r_active.allow_delete is False
        assert r_active.status == "inspecting"

        pages["html"] = ACTIVE_HNR_PAGINATED_HTML
        r_paged = verifier.verify_before_clean(
            torrent_id="161164",
            site_domain="demoisland.example",
            hr_page_mode="hnr",
            now=200.0,
        )
        assert r_paged.allow_delete is False
        assert r_paged.status == "unconfirmed"

        pages["html"] = ACTIVE_HNR_CLEAR_HTML
        r_clear = verifier.verify_before_clean(
            torrent_id="161164",
            site_domain="demoisland.example",
            hr_page_mode="hnr",
            now=300.0,
        )
        assert r_clear.allow_delete is True
        assert r_clear.status == "passed"

    def test_rejects_untrusted_page_url_and_cross_site_redirect_without_leaking_cookie(self):
        called_urls = []

        def fake_get(url, creds):
            called_urls.append(url)
            if "redir" in url:
                return 302, "https://evil.example.net/steal", ""
            return 200, "https://evil.example.net/final", CUSTOM_NON_HR_HTML

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://demoisland.example", "cookie": "secret=1", "ua": "UA", "proxy": False},
            http_get=fake_get,
        )

        # P0-1: untrusted page_url host MUST be rejected BEFORE http_get is ever called
        r_host = verifier.verify_detail_page(
            page_url="https://attacker.example.net/details.php?id=161164",
            site_domain="demoisland.example",
        )
        assert r_host.status == "error"
        assert called_urls == []

        # P0-1: unexpected port MUST be rejected BEFORE http_get is called
        r_port = verifier.verify_detail_page(
            page_url="https://demoisland.example:8443/details.php?id=161164",
            site_domain="demoisland.example",
        )
        assert r_port.status == "error"
        assert called_urls == []

        # P0-2: 302 cross-site redirect MUST be blocked before following to evil host
        r_302 = verifier.verify_detail_page(
            page_url="https://demoisland.example/details.php?id=161164&redir=1",
            site_domain="demoisland.example",
        )
        assert r_302.status == "error"
        assert len(called_urls) == 1
        assert all("evil.example.net" not in u for u in called_urls)

        # P0-2: cross-site final_url MUST fail closed
        r_final = verifier.verify_detail_page(
            page_url="https://demoisland.example/details.php?id=161164",
            site_domain="demoisland.example",
        )
        assert r_final.status == "error"

    def test_hnr_page_generic_text_without_clear_marker_fails_closed(self):
        # P1-4: 页面含 "Hit And Runs" 文案但无明确空状态短语、且存在未解析行 → 绝不放行
        ambiguous_html = """<!DOCTYPE html><html><head><title>DemoPT</title></head><body>
        <table id="outer"><tr><td>
        <div>Hit And Runs 规则说明</div>
        <table>
          <tr><td class="colhead">种子</td><td class="colhead">状态</td></tr>
          <tr><td>未知结构无 details 链接</td><td>考核中</td></tr>
        </table>
        </td></tr></table></body></html>"""

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://demoisland.example", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=lambda url, creds: (200, url, ambiguous_html),
        )
        res = verifier.verify_before_clean(
            torrent_id="161164",
            site_domain="demoisland.example",
            hr_page_mode="hnr",
            now=100.0,
        )
        assert res.allow_delete is False
        assert res.status == "error"

    def test_myhr_inspecting_pagination_truncation_blocks_even_if_in_passed(self):
        # P1-5: hrtype=1 超过 MAX_MYHR_PAGES 且仍有下一页 → inspecting_has_more=True，必须拦截
        paged_inspecting = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
        <table id="outer"><tr><td>
        <table>
          <tr><td class="colhead">HR编号</td><td class="colhead">种子名称</td><td class="colhead">还需做种时间</td></tr>
          <tr><td>1</td><td><a href="details.php?id=11111">Other</a></td><td>5小时</td></tr>
        </table>
        <a rel="next" href="myhr.php?hrtype=1&amp;page=99">Next</a>
        </td></tr></table></body></html>"""

        def fake_get(url, creds):
            if "hrtype=1" in url:
                return 200, url, paged_inspecting
            return 200, url, MYHR_PASSED_WITH_ID

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://pt.example.com", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=fake_get,
        )
        res = verifier.verify_before_clean(
            torrent_id="88001",
            site_domain="pt.example.com",
            now=100.0,
        )
        assert res.allow_delete is False
        assert res.status == "unconfirmed"

    def test_cache_isolated_by_credentials_fingerprint(self):
        # P1-6: Cookie 变更后不得复用旧凭据缓存
        state = {"cookie": "c=old", "calls": 0}

        def fake_get(url, creds):
            state["calls"] += 1
            if "hrtype=1" in url:
                return 200, url, MYHR_EMPTY_TABLE
            return 200, url, MYHR_PASSED_WITH_ID

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://pt.example.com", "cookie": state["cookie"], "ua": "UA", "proxy": False},
            http_get=fake_get,
            cache_ttl_seconds=1800,
        )
        r1 = verifier.verify_before_clean(torrent_id="88001", site_domain="pt.example.com", now=100.0)
        assert r1.allow_delete is True
        calls_after_1 = state["calls"]

        # 相同凭据命中缓存
        r2 = verifier.verify_before_clean(torrent_id="88001", site_domain="pt.example.com", now=200.0)
        assert r2.allow_delete is True
        assert state["calls"] == calls_after_1

        # 更换 Cookie 后必须重新请求
        state["cookie"] = "c=new"
        r3 = verifier.verify_before_clean(torrent_id="88001", site_domain="pt.example.com", now=210.0)
        assert r3.allow_delete is True
        assert state["calls"] > calls_after_1

    def test_hnr_discovers_userid_link_in_memory_without_persisting_when_bare_hnr_denied(self):
        denied_with_nav = """<!DOCTYPE html><html><head><title>DemoPT :: H&amp;R</title></head><body>
        <table id="info_block"><tr><td><a href="hnr.php?id=54321">H&amp;R:</a> 0</td></tr></table>
        <table id="outer"><tr><td>错误 您无权访问此页面。</td></tr></table></body></html>"""

        requested = []

        def fake_get(url, creds):
            requested.append(url)
            if url.endswith("/hnr.php"):
                return 200, url, denied_with_nav
            if url.endswith("/hnr.php?id=54321"):
                return 200, url, ACTIVE_HNR_CLEAR_HTML
            raise AssertionError(f"unexpected url: {url}")

        verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://demoisland.example", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=fake_get,
        )
        res = verifier.verify_before_clean(
            torrent_id="161164",
            site_domain="demoisland.example",
            hr_page_mode="hnr",
            now=100.0,
        )
        assert res.allow_delete is True
        assert res.status == "passed"
        assert requested == [
            "https://demoisland.example/hnr.php",
            "https://demoisland.example/hnr.php?id=54321",
        ]


class TestPluginV130EndToEnd:
    def _event(self, h: str, title: str, page_url: str, *, hit_and_run: bool = False):
        ctx = SimpleNamespace(
            torrent_info=SimpleNamespace(
                hit_and_run=hit_and_run,
                site_name="演示岛",
                site_cookie="c=1",
                site_ua="UA",
                site_proxy=False,
                page_url=page_url,
                enclosure="",
                title=title,
                labels=[],
            )
        )
        return FakeEvent({"hash": h, "context": ctx, "downloader": "QB"})

    def test_distinguishes_true_hr_5day_vs_non_hr_on_same_site_and_verifies_before_clean(self):
        now = int(time.time())
        t_hr = FakeTorrent(
            hash="chd_hr",
            name="Tinker.CHD",
            completion_on=now - 7200,
            seeding_time=10 * 3600,
            tags="MOVIEPILOT",
            tracker="https://tracker.demoisland.example/announce",
        )
        t_non = FakeTorrent(
            hash="chd_non",
            name="Jade.NonHR",
            completion_on=now - 7200,
            seeding_time=7200,
            tags="MOVIEPILOT",
            tracker="https://tracker.demoisland.example/announce",
        )
        client = FakeQBClient([t_hr, t_non])
        FakeDownloaderHelper.register("QB", client)

        site_pages = {
            "https://demoisland.example/details.php?id=161164&hit=1&passkey=secret": (
                200,
                "https://demoisland.example/details.php?id=161164",
                CUSTOM_HR_5DAY_HTML,
            ),
            "https://demoisland.example/details.php?id=610125": (
                200,
                "https://demoisland.example/details.php?id=610125",
                CUSTOM_NON_HR_HTML,
            ),
            "https://demoisland.example/hnr.php": (
                200,
                "https://demoisland.example/hnr.php",
                ACTIVE_HNR_LIST_HTML,
            ),
        }

        plugin = QBAutoClean()
        plugin.init_plugin({
            "enabled": True,
            "delay_minutes": 30,
            "hr_enabled": True,
            "hr_auto_tag": True,
            "hr_default_seed_hours": 168,
            "hr_buffer_hours": 6,
            "hr_detail_verify_enabled": True,
            "hr_detail_verify_domains": "demoisland.example",
            "hr_site_verify_before_clean": True,
            "site_tag_enabled": True,
        })
        plugin._site_verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://demoisland.example", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=lambda url, creds: site_pages[url],
            cache_ttl_seconds=60,
        )

        # 1. 入库两颗同站种子（MP3 均传 hit_and_run=False）：精准区分真 H&R(5day) vs 非 H&R，且不落盘敏感参数
        plugin.on_download_added(
            self._event("chd_hr", "Tinker.CHD", "https://demoisland.example/details.php?id=161164&hit=1&passkey=secret")
        )
        plugin.on_download_added(self._event("chd_non", "Jade.NonHR", "https://demoisland.example/details.php?id=610125"))

        assert "H&R" in t_hr.tags.split(",")
        assert "演示岛" in t_hr.tags.split(",")
        assert "H&R" not in t_non.tags.split(",")
        assert "演示岛" in t_non.tags.split(",")

        recs = plugin.get_data("hr_records")
        assert "qb::chd_hr" in recs
        assert recs["qb::chd_hr"]["required_seed_hours"] == 120.0
        assert recs["qb::chd_hr"]["torrent_id"] == "161164"
        assert recs["qb::chd_hr"]["hr_page_mode"] == "hnr"
        assert "hnr_nav_href" not in recs["qb::chd_hr"]
        assert "passkey" not in recs["qb::chd_hr"]["page_url"]
        assert recs["qb::chd_hr"]["page_url"] == "https://demoisland.example/details.php?id=161164"
        assert "qb::chd_non" not in recs

        # 2. 第一轮清理：非 H&R 的 Jade.NonHR 自动清理；真 H&R 的 Tinker.CHD 做种仅 10h 受保护
        _, del1 = plugin._run_clean(dry_run=False)
        assert del1 == ["Jade.NonHR"]
        assert [t.hash for t in client.torrents] == ["chd_hr"]

        # 3. 做种满 120 + 6 = 126h（无需傻等默认 168h），但站方 hnr.php 仍显示考核中 → 拦截不删！
        t_hr.seeding_time = 126 * 3600
        _, del2 = plugin._run_clean(dry_run=False)
        assert del2 == []
        assert [t.hash for t in client.torrents] == ["chd_hr"]
        assert plugin.get_data("hr_watchlist")["items"][0]["status_label"] == "站方考核中"

        # 4. 站方 hnr.php 确认清除且缓存刷新后 → 放行安全清理！
        site_pages["https://demoisland.example/hnr.php"] = (
            200,
            "https://demoisland.example/hnr.php",
            ACTIVE_HNR_CLEAR_HTML,
        )
        plugin._site_verifier.clear_cache()
        _, del3 = plugin._run_clean(dry_run=False)
        assert del3 == ["Tinker.CHD"]
        assert client.deleted_calls[-1] == (False, ["chd_hr"])

    def test_detail_verify_error_and_in_flight_scan_fail_closed(self):
        now = int(time.time())
        t_err = FakeTorrent(
            hash="chd_err",
            name="Timeout.Movie",
            completion_on=now - 7200,
            seeding_time=500 * 3600,
            tags="MOVIEPILOT",
        )
        client = FakeQBClient([t_err])
        FakeDownloaderHelper.register("QB", client)

        plugin = QBAutoClean()
        plugin.init_plugin({
            "enabled": True,
            "delay_minutes": 0,
            "hr_enabled": False,
            "hr_auto_tag": True,
            "hr_detail_verify_enabled": True,
            "hr_detail_verify_domains": "demoisland.example",
        })

        # 模拟详情页 HTTP 请求期间并发触发了一次清理扫描，且最终详情页请求超时
        def slow_failing_get(url, creds):
            _, mid_deleted = plugin._run_clean(dry_run=False)
            assert mid_deleted == []  # 核验进行中必须拦截，绝不误删
            raise RuntimeError("Read timed out")

        plugin._site_verifier = site_verify.SiteHRVerifier(
            site_loader=lambda d, n: {"url": "https://demoisland.example", "cookie": "c=1", "ua": "UA", "proxy": False},
            http_get=slow_failing_get,
        )

        plugin.on_download_added(self._event("chd_err", "Timeout.Movie", "https://demoisland.example/details.php?id=777"))
        assert "H&R" in t_err.tags.split(",")
        assert "qb::chd_err" in plugin.get_data("hr_records")
        assert plugin.get_data("hr_records")["qb::chd_err"]["detail_verified"] == "error"

        # 后续巡检同样保持保护不删
        _, del_after = plugin._run_clean(dry_run=False)
        assert del_after == []
        assert len(client.torrents) == 1

    def test_existing_hr_info_locks_during_verify_and_unexpected_exception_clears_lock(self):
        # P1-2 & P1-3: 已有 hr_info（如 hit_and_run=True）触发详情页核验时也必须先上锁 detail_verifying=True，
        # 且 verify_detail_page 抛出未预期异常时 try/finally 必须清掉锁并保守记录为 error。
        now = int(time.time())
        t_hr = FakeTorrent(
            hash="chd_lock",
            name="Lock.Movie",
            completion_on=now - 7200,
            seeding_time=500 * 3600,
            tags="MOVIEPILOT",
        )
        client = FakeQBClient([t_hr])
        FakeDownloaderHelper.register("QB", client)

        plugin = QBAutoClean()
        plugin.init_plugin({
            "enabled": True,
            "delay_minutes": 0,
            "hr_enabled": True,
            "hr_default_seed_hours": 1,
            "hr_buffer_hours": 0,
            "hr_auto_tag": True,
            "hr_detail_verify_enabled": True,
            "hr_detail_verify_domains": "demoisland.example",
        })

        observed_verifying = []

        class BoomVerifier:
            def verify_detail_page(self, **kwargs):
                rec = plugin.get_data("hr_records")["qb::chd_lock"]
                observed_verifying.append(bool(rec.get("detail_verifying")))
                # 即使 seeding_time 已远超默认规则，核验进行中也必须拦截
                _, mid_del = plugin._run_clean(dry_run=False)
                assert mid_del == []
                raise ValueError("unexpected parser crash")

            def clear_cache(self):
                pass

        plugin._site_verifier = BoomVerifier()
        plugin.on_download_added(
            self._event("chd_lock", "Lock.Movie", "https://demoisland.example/details.php?id=555", hit_and_run=True)
        )

        assert observed_verifying == [True]
        rec_after = plugin.get_data("hr_records")["qb::chd_lock"]
        assert rec_after["detail_verifying"] is False
        assert rec_after["detail_verified"] == "error"
        assert "verify_token" not in rec_after

        # P1-6: init_plugin 重新加载配置会重置 _site_verifier
        plugin.init_plugin({"enabled": True, "hr_detail_verify_enabled": True})
        assert plugin.__dict__.get("_site_verifier") is None
