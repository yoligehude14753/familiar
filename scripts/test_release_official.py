#!/usr/bin/env python3
# 验证正式发布器的 dry-run、正式渠道、包内 build 复核、翻页、转正开关、回执与禁止覆盖行为。
# 用法：python3 -m unittest discover -s scripts -p test_release_official.py
# 需要：Python 3.11+；全部使用临时文件与假 API，不访问远端。
import argparse
import contextlib
import io
import json
import os
import plistlib
import tempfile
import unittest
import urllib.parse
import zipfile
from pathlib import Path
from unittest.mock import patch

import release_official as release

VERSION = "0.4.0.5-ser.2"
BASE_VERSION = "0.4.0.5"
BUILD = 472000
SHA = "a" * 40


class FakeGitee:
    """假 Gitee：tag / 附件按 per_page+page 分页返回，记录创建与上传，不做任何网络调用。"""

    token = "fake-token"

    def __init__(self, tags=None, release_doc=None, assets=None):
        self.tags = list(tags or [])
        self.release = release_doc
        self.assets = list(assets or [])
        self.uploads = []
        self.create_bodies = []
        self.patches = []
        self.fail_upload = False

    def _page(self, items, path):
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        page = int(query.get("page", ["1"])[0])
        per_page = int(query.get("per_page", ["20"])[0])
        return items[(page - 1) * per_page: page * per_page]

    def api(self, path, body=None, method=None):
        route = urllib.parse.urlsplit(path).path
        if method is not None:
            self.patches.append((method, route, body))
            self.release.update(body or {})
            return self.release
        if route == "/tags":
            return self._page(self.tags, path)
        if route.startswith("/releases/tags/"):
            return self.release
        if route.endswith("/attach_files"):
            return self._page(self.assets, path)
        if route == "/releases" and body is not None:
            self.create_bodies.append(body)
            # 真实 Gitee 在创建 Release 时同时建 tag，这里照样补上，否则重跑会被判成「有 Release 无 tag」。
            self.tags.append({"name": body["tag_name"],
                              "commit": {"sha": body["target_commitish"]}})
            self.release = {"id": 123, "assets": [],
                            "prerelease": body.get("prerelease") == "true"}
            self.assets = []
            return self.release
        if route.startswith("/releases/"):
            return self.release
        raise AssertionError("假 Gitee 未实现：" + path)

    def upload(self, release_id, path):
        if self.fail_upload:
            raise ValueError(f"上传失败：{path.name}（curl 22）；可重跑")
        self.uploads.append(path.name)
        self.assets.append({"name": path.name, "size": path.stat().st_size})
        self.release["assets"].append({"name": path.name})


def make_profiles():
    profiles = {}
    for name, lang, android in [("official-cn", "zh", "cn"), ("official-global", "en", "global")]:
        profiles[name] = {
            "version_base": {lang: BASE_VERSION, android: BASE_VERSION},
            "version_suffix": {lang: "-ser.2", android: "-ser.2"},
            "android": {android: {"ota_channel": name}},
            "mac": {lang: {"ota_channel": "official-" + lang}},
            "windows": {lang: {"ota_channel": "official-" + lang}},
            "core": {"ota_channel": name},
        }
    return profiles


def artifact_names(profiles):
    names = [entry["file"] for entry in release.inventory(VERSION, profiles).values()]
    names += [f"web-official-{lang}-{VERSION}.tar.gz" for lang in ("zh", "en")]
    return names


@contextlib.contextmanager
def state_dir():
    """回执固定目录：用 PAM_STATE_DIR 指到临时目录，测试不碰 ~/.pam。"""
    with tempfile.TemporaryDirectory() as directory:
        with patch.dict(os.environ, {"PAM_STATE_DIR": directory}):
            yield Path(directory)


def fake_git(commit_time=1767225600 + BUILD * 60, sha=SHA):
    def git(*args):
        if args[0] == "show" and len(args) == 2:
            return args[1].split("/")[-1].removesuffix(".toml")
        if any(str(arg).startswith("--format=%ct") for arg in args):
            return str(commit_time)
        return sha
    return git


@contextlib.contextmanager
def prepare_env(profiles, *, commit_time=1767225600 + BUILD * 60, package_build=BUILD,
                verifier=None):
    verifier = verifier or (lambda path, **kwargs: f"PASS {path.name}")
    with patch.object(release, "git", side_effect=fake_git(commit_time)), \
         patch.object(release.tomllib, "loads", side_effect=lambda source: profiles[source]), \
         patch.object(release, "verify_desktop", side_effect=verifier), \
         patch.object(release, "packaged_build", return_value=package_build):
        yield


def make_args(folder, *, prepare=False, apply=False):
    return argparse.Namespace(version=VERSION, ref="HEAD", artifacts=folder,
                              prepare=prepare, apply=apply, notes="fixed")


class PrepareTests(unittest.TestCase):
    def test_ser1_is_protected_without_even_resolving_git(self):
        args = argparse.Namespace(version="0.4.0.5-ser.1")
        with patch.object(release, "git") as git:
            with self.assertRaisesRegex(ValueError, "禁止覆盖"):
                release.prepare(args)
            git.assert_not_called()

    def test_new_base_version_may_start_at_ser1(self):
        args = argparse.Namespace(version="0.4.0.9-ser.1", ref="HEAD")
        with patch.object(release, "git", side_effect=RuntimeError("version gate passed")):
            with self.assertRaisesRegex(RuntimeError, "version gate passed"):
                release.prepare(args)

    def test_ser0_is_rejected(self):
        args = argparse.Namespace(version="0.4.0.9-ser.0")
        with patch.object(release, "git") as git:
            with self.assertRaisesRegex(ValueError, "禁止覆盖"):
                release.prepare(args)
            git.assert_not_called()

    def test_non_official_channel_is_rejected(self):
        profiles = make_profiles()
        profiles["official-cn"]["mac"]["zh"]["ota_channel"] = "beta-zh"
        with self.assertRaisesRegex(ValueError, "拒绝非正式更新渠道"):
            release.inventory(VERSION, profiles)

    def test_android_variant_follows_language_keys_in_version_tables(self):
        # 真实档里 [version_base] / [version_suffix] 只有 zh / en 键；cn / global 变体必须按语言键取。
        profiles = make_profiles()
        profiles["official-cn"]["version_base"].pop("cn")
        profiles["official-cn"]["version_suffix"].pop("cn")
        profiles["official-global"]["version_base"].pop("global")
        profiles["official-global"]["version_suffix"].pop("global")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            with prepare_env(profiles):
                with self.assertRaisesRegex(ValueError, "缺少非空产物"):
                    release.prepare(make_args(folder))
            for name in artifact_names(profiles):
                (folder / name).write_bytes(b"package")
            with prepare_env(profiles):
                release.prepare(make_args(folder, prepare=True))
            manifest = json.loads((folder / "ota-manifest-official.json").read_text())
            self.assertEqual(manifest["android-official-cn"]["version"], VERSION)
            self.assertEqual(manifest["android-official-global"]["version"], VERSION)

    def test_build_must_stay_above_ser1(self):
        profiles = make_profiles()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in artifact_names(profiles):
                (folder / name).write_bytes(b"package")
            with prepare_env(profiles, commit_time=1767225600 + 100 * 60):
                with self.assertRaisesRegex(ValueError, "必须高于 ser.1"):
                    release.prepare(make_args(folder))

    def test_dry_run_writes_nothing_and_prepare_writes_only_metadata(self):
        profiles = make_profiles()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            names = artifact_names(profiles)
            for name in names:
                (folder / name).write_bytes(b"package")
            args = make_args(folder)
            with prepare_env(profiles):
                _, uploads = release.prepare(args)
                self.assertEqual(uploads, [])
                self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted(names))
                args.prepare = True
                _, uploads = release.prepare(args)
            manifest = json.loads((folder / "ota-manifest-official.json").read_text())
            self.assertEqual(len(manifest), 8)
            self.assertIn("core-official-cn", manifest)
            self.assertIn("core-official-global", manifest)
            self.assertTrue(all("official" in key for key in manifest))
            self.assertTrue(all(entry["build"] == BUILD for entry in manifest.values()))
            self.assertTrue(manifest["windows-official-zh"]["file"].endswith(".exe"))
            self.assertFalse(any(p.suffix == ".exe" for p in uploads))
            self.assertTrue(any(".part-aa" in p.name for p in uploads))

    def test_each_desktop_package_is_verified_with_its_profile_and_variant(self):
        profiles = make_profiles()
        seen = []
        def verifier(path, **kwargs):
            seen.append((path.name, kwargs))
            return f"PASS {path.name}"
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in artifact_names(profiles):
                (folder / name).write_bytes(b"package")
            with prepare_env(profiles, verifier=verifier):
                release.prepare(make_args(folder))
        self.assertEqual(sorted((name, kw["profile"], kw["variant"], kw["base_version"], kw["ref"])
                                for name, kw in seen), sorted([
            (f"FamiliarOfficial-Setup-zh-{VERSION}.exe", "official-cn", "zh", BASE_VERSION, SHA),
            (f"FamiliarOfficialGlobal-Setup-en-{VERSION}.exe", "official-global", "en", BASE_VERSION, SHA),
            (f"Familiar-official-zh-{VERSION}.app.zip", "official-cn", "zh", BASE_VERSION, SHA),
            (f"Familiar-official-en-{VERSION}.app.zip", "official-global", "en", BASE_VERSION, SHA),
        ]))

    def test_verifier_failure_blocks_manifest(self):
        profiles = make_profiles()
        def verifier(path, **kwargs):
            raise release.verify_desktop_artifact.VerificationError("Core SHA mismatch")
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in artifact_names(profiles):
                (folder / name).write_bytes(b"package")
            with prepare_env(profiles, verifier=verifier):
                with self.assertRaisesRegex(ValueError, "校验未通过.*不生成清单"):
                    release.prepare(make_args(folder, prepare=True))
            self.assertFalse((folder / "ota-manifest-official.json").exists())

    def test_package_build_must_match_manifest_build(self):
        profiles = make_profiles()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in artifact_names(profiles):
                (folder / name).write_bytes(b"package")
            with prepare_env(profiles, package_build=BUILD - 1):
                with self.assertRaisesRegex(ValueError, "包内 build 为 471999.*不一致；不生成清单"):
                    release.prepare(make_args(folder, prepare=True))
            self.assertFalse((folder / "ota-manifest-official.json").exists())

    def test_oversized_non_exe_attachment_is_rejected_with_name_and_size(self):
        profiles = make_profiles()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for name in artifact_names(profiles):
                (folder / name).write_bytes(b"package")
            oversized = folder / f"Familiar-official-zh-{VERSION}.app.zip"
            oversized.write_bytes(b"x" * 64)
            with prepare_env(profiles), patch.object(release, "MAX_ATTACHMENT", 32):
                with self.assertRaises(ValueError) as caught:
                    release.prepare(make_args(folder, prepare=True))
            message = str(caught.exception)
            self.assertIn("超过上限 32 字节（不分卷）", message)
            self.assertIn(oversized.name, message)
            self.assertIn("64 字节", message)
            self.assertFalse((folder / "ota-manifest-official.json").exists())


class VerifierAdapterTests(unittest.TestCase):
    def test_adapter_calls_the_offline_verifier_with_its_own_signature(self):
        # 只调用 verify_desktop_artifact.verify，不改它：这里钉住位置参数顺序。
        with patch.object(release.verify_desktop_artifact, "verify",
                          return_value="PASS x.exe") as verifier:
            message = release.verify_desktop(Path("x.exe"), ref=SHA, profile="official-cn",
                                             base_version=BASE_VERSION, variant="zh")
        self.assertEqual(message, "PASS x.exe")
        verifier.assert_called_once_with(Path("x.exe"), SHA, "official-cn", BASE_VERSION, "zh")


class PackagedBuildTests(unittest.TestCase):
    def test_reads_macos_info_plist_cfbuildversion(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            plist = folder / "Contents" / "Info.plist"
            plist.parent.mkdir(parents=True)
            plist.write_bytes(plistlib.dumps({"CFBundleVersion": str(BUILD),
                                              "CFBundleShortVersionString": VERSION}))
            zipped = folder / "Familiar.app.zip"
            with zipfile.ZipFile(zipped, "w") as archive:
                archive.write(plist, "Familiar.app/Contents/Info.plist")
            self.assertEqual(release.packaged_build(zipped, "macos"), BUILD)

    def test_missing_build_number_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            zipped = folder / "bad.app.zip"
            with zipfile.ZipFile(zipped, "w") as archive:
                archive.writestr("Familiar.app/Contents/Info.plist",
                                 plistlib.dumps({"CFBundleShortVersionString": VERSION}))
            with self.assertRaisesRegex(ValueError, "不是整数"):
                release.packaged_build(zipped, "macos")

    def test_reads_windows_build_info(self):
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / f"FamiliarOfficial-Setup-zh-{VERSION}.exe"
            exe.write_bytes(b"MZ")
            good = {"resources/build-info.json": json.dumps({"build": BUILD}).encode()}
            with patch.object(release.verify_desktop_artifact, "artifact_files", return_value=good):
                self.assertEqual(release.packaged_build(exe, "windows"), BUILD)
            bad = {"resources/build-info.json": json.dumps({"version": VERSION}).encode()}
            with patch.object(release.verify_desktop_artifact, "artifact_files", return_value=bad):
                with self.assertRaisesRegex(ValueError, "不是整数"):
                    release.packaged_build(exe, "windows")
            with patch.object(release.verify_desktop_artifact, "artifact_files", return_value={}):
                with self.assertRaisesRegex(ValueError, "读不出包内 build"):
                    release.packaged_build(exe, "windows")


class PublishTests(unittest.TestCase):
    def test_same_release_rerun_does_not_upload_twice(self):
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"signed package")
            api = FakeGitee()
            release.publish(api, VERSION, SHA, [path], "notes")
            release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [path.name])

    def test_different_tag_target_is_never_overwritten(self):
        api = FakeGitee(tags=[{"name": "v" + VERSION, "commit": {"sha": "b" * 40}}])
        with state_dir():
            with self.assertRaisesRegex(ValueError, "不同提交"):
                release.publish(api, VERSION, SHA, [], "notes")
        self.assertEqual(api.uploads, [])
        self.assertEqual(api.create_bodies, [])

    def test_changed_existing_file_is_not_skipped_by_equal_size(self):
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            api = FakeGitee()
            release.publish(api, VERSION, SHA, [path], "notes")
            # 同尺寸、不同内容：旧实现只比 size 会当成已上传跳过。
            path.write_bytes(b"third")
            with self.assertRaisesRegex(ValueError, "不覆盖"):
                release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [path.name])

    def test_existing_asset_without_receipt_is_compared_by_sha256(self):
        with state_dir() as state, tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            api = FakeGitee()
            release.publish(api, VERSION, SHA, [path], "notes")
            for stale in state.iterdir():
                stale.unlink()
            for asset in api.assets:
                asset["browser_download_url"] = (
                    "https://gitee.com/yoligehude/familiar123/attach_files/" + asset["name"])
            with patch.object(release, "asset_digest", return_value=release.digest(path)) as digest:
                release.publish(api, VERSION, SHA, [path], "notes")
            digest.assert_called_once()
            for stale in state.iterdir():
                stale.unlink()
            with patch.object(release, "asset_digest", return_value="0" * 64):
                with self.assertRaisesRegex(ValueError, "已有附件与本地内容不同"):
                    release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [path.name])

    def test_existing_asset_without_receipt_and_without_gitee_url_stops(self):
        api = FakeGitee(tags=[{"name": "v" + VERSION, "commit": {"sha": SHA}}],
                        release_doc={"id": 7, "assets": [{"name": "official.zip"}],
                                     "prerelease": True},
                        assets=[{"name": "official.zip"}])
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            with self.assertRaisesRegex(ValueError, "不属于 Gitee"):
                release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [])

    def test_release_without_confirmed_tag_stops(self):
        api = FakeGitee(tags=[],
                        release_doc={"id": 7, "assets": [], "prerelease": True})
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            with self.assertRaisesRegex(ValueError, "未能确认 tag 对应提交"):
                release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [])

    def test_tag_lookup_pages_past_first_hundred(self):
        filler = [{"name": f"v0.0.{index}", "commit": {"sha": "c" * 40}} for index in range(120)]
        api = FakeGitee(tags=filler + [{"name": "v" + VERSION, "commit": {"sha": SHA}}],
                        release_doc={"id": 7, "assets": [], "prerelease": True})
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [path.name])
            # 第 2 页的 tag 指向别的提交也必须被看到，而不是当成「没有 tag」。
            api.tags[-1]["commit"]["sha"] = "b" * 40
            api2 = FakeGitee(tags=api.tags, release_doc={"id": 8, "assets": [], "prerelease": True})
            with self.assertRaisesRegex(ValueError, "不同提交"):
                release.publish(api2, VERSION, SHA, [], "notes")

    def test_stuck_pagination_does_not_loop_or_hide_tags(self):
        # 有的接口忽略 page 参数：一直返回同一页。这里不能死循环，也不能把第 2 页的 tag 漏掉。
        stuck = {"pages": []}
        api = FakeGitee(tags=[{"name": "v" + VERSION, "commit": {"sha": SHA}}],
                        release_doc={"id": 7, "assets": [],
                                     "prerelease": True, "name": "Familiar"})
        def stuck_page(items, path):
            stuck["pages"].append(path)
            return items[:2]  # 永远只有前 2 条
        api._page = stuck_page
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            with patch.object(release, "PAGE_SIZE", 2):
                release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [path.name])
        self.assertLessEqual(len(stuck["pages"]), 6)

    def test_assets_on_later_pages_are_not_uploaded_again(self):
        names = [f"old-{index:03d}.zip" for index in range(120)] + ["official.zip"]
        # Release 自带列表被截断成一页；完整清单只能靠 attach_files 翻页拿到。
        api = FakeGitee(tags=[{"name": "v" + VERSION, "commit": {"sha": SHA}}],
                        release_doc={"id": 7, "assets": [{"name": n} for n in names[:100]],
                                     "prerelease": True},
                        assets=[{"name": n} for n in names])
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            with patch.object(release, "asset_digest", return_value=release.digest(path)):
                release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [])

    def test_upload_failure_stops_and_rerun_succeeds(self):
        with state_dir() as state, tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            api = FakeGitee()
            api.fail_upload = True
            with self.assertRaisesRegex(ValueError, "上传失败"):
                release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [])
            self.assertEqual(list(state.iterdir()), [])  # 失败的上传不写回执
            api.fail_upload = False
            release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual(api.uploads, [path.name])

    def test_incomplete_asset_list_after_upload_stops(self):
        api = FakeGitee()
        api.api("/releases", {"tag_name": "v" + VERSION, "target_commitish": SHA,
                              "prerelease": "true", "name": "x", "body": "y"})
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            def dropping_upload(release_id, item):
                api.uploads.append(item.name)  # 上传返回成功但清单里没有它
            with patch.object(api, "upload", side_effect=dropping_upload):
                with self.assertRaisesRegex(ValueError, "附件清单不完整.*可重跑"):
                    release.publish(api, VERSION, SHA, [path], "notes")

    def test_receipt_lives_outside_artifacts_and_is_replaced_atomically(self):
        with state_dir() as state, tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            path = folder / "official.zip"
            path.write_bytes(b"first")
            api = FakeGitee()
            release.publish(api, VERSION, SHA, [path], "notes")
            self.assertEqual([p.name for p in folder.iterdir()], ["official.zip"])
            files = sorted(p.name for p in state.iterdir())
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].startswith(f"gitee-upload-state-v{release.STATE_VERSION}-"))
            self.assertIn(VERSION, files[0])
            receipt = json.loads((state / files[0]).read_text())
            self.assertEqual(receipt["uploaded"][path.name]["sha256"], release.digest(path))

    def test_unreadable_receipt_is_treated_as_missing(self):
        with state_dir() as state, tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            state.mkdir(parents=True, exist_ok=True)
            api = FakeGitee()
            release.publish(api, VERSION, SHA, [path], "notes")  # 先建出 Release 与 tag
            for receipt_file in state.iterdir():
                receipt_file.write_text("{not json")
            with patch.object(release, "asset_digest", return_value=release.digest(path)) as by_sha:
                release.publish(api, VERSION, SHA, [path], "notes")
            by_sha.assert_called_once()
            self.assertEqual(api.uploads, [path.name])

    def test_size_only_helper_is_gone(self):
        # 回执丢掉时只比大小会漏判「同尺寸不同内容」，这个分支已删除。
        self.assertFalse(hasattr(release, "asset_size"))

    def test_new_release_is_prerelease_by_default(self):
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            default = FakeGitee()
            release.publish(default, VERSION, SHA, [path], "notes")
            self.assertEqual(default.create_bodies[0]["prerelease"], "true")
            promoted = FakeGitee()
            release.publish(promoted, VERSION, SHA, [path], "notes", prerelease=False)
            self.assertEqual(promoted.create_bodies[0]["prerelease"], "false")

    def test_promotion_needs_explicit_flag_and_is_not_reverted_by_rerun(self):
        api = FakeGitee(tags=[{"name": "v" + VERSION, "commit": {"sha": SHA}}],
                        release_doc={"id": 7, "assets": [], "prerelease": True})
        with state_dir():
            release.publish(api, VERSION, SHA, [], "notes")  # 未指定：沿用远端，不改动
            release.publish(api, VERSION, SHA, [], "notes", prerelease=True)  # 与远端一致
            self.assertEqual(api.patches, [])
            release.publish(api, VERSION, SHA, [], "notes", prerelease=False)  # 显式转正
            self.assertEqual(api.patches, [("PATCH", "/releases/7", {"prerelease": "false"})])
            release.publish(api, VERSION, SHA, [], "notes", prerelease=False)  # 幂等
            self.assertEqual(len(api.patches), 1)
            # 转正后不带开关重跑，不能把状态改回 prerelease。
            release.publish(api, VERSION, SHA, [], "notes")
            self.assertEqual(len(api.patches), 1)

    def test_string_prerelease_from_api_is_understood(self):
        # Gitee 有的响应把 prerelease 回成字符串；不能因此把已转正的 Release 当成 prerelease。
        api = FakeGitee(tags=[{"name": "v" + VERSION, "commit": {"sha": SHA}}],
                        release_doc={"id": 7, "assets": [], "prerelease": "false"})
        out = io.StringIO()
        with state_dir(), contextlib.redirect_stdout(out):
            release.publish(api, VERSION, SHA, [], "notes", prerelease=False)
        self.assertEqual(api.patches, [])  # 已经是正式，不需要改
        self.assertIn("正式（非 prerelease）", out.getvalue())

    def test_final_line_reports_release_state(self):
        with state_dir(), tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "official.zip"
            path.write_bytes(b"first")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                release.publish(FakeGitee(), VERSION, SHA, [path], "notes")
                release.publish(FakeGitee(), VERSION, SHA, [path], "notes", prerelease=False)
                release.publish(FakeGitee(), VERSION, SHA, [path], "notes")
            lines = [line for line in out.getvalue().splitlines() if "附件齐备" in line]
            self.assertIn("prerelease（预发布）", lines[0])
            self.assertIn("正式（非 prerelease）", lines[1])
            self.assertIn("prerelease（预发布）", lines[2])  # 未指定 + 远端未标 = 仍报真实状态


class CliTests(unittest.TestCase):
    def test_apply_requires_token_file_before_touching_git(self):
        with patch.object(release, "git") as git, \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = release.main(["--version", VERSION, "--ref", "HEAD",
                                 "--artifacts", "/nonexistent", "--apply"])
            self.assertEqual(code, 1)
            git.assert_not_called()
            self.assertIn("--apply 必须指定 --token-file", stderr.getvalue())

    def test_blank_token_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            token = Path(directory) / "token"
            token.write_text("\n")
            with self.assertRaisesRegex(ValueError, "凭证文件为空或包含换行"):
                release.Gitee("yoligehude/familiar123", token)
            token.write_text("abc\ndef\n")
            with self.assertRaisesRegex(ValueError, "凭证文件为空或包含换行"):
                release.Gitee("yoligehude/familiar123", token)
            with self.assertRaisesRegex(ValueError, "仓库应为 owner/repo"):
                release.Gitee("not-a-repo", token)

    def test_cli_defaults_to_prerelease_and_release_switches_it(self):
        calls = []
        def fake_publish(api, version, sha, uploads, notes, **kwargs):
            calls.append(kwargs)
        base = ["--version", VERSION, "--ref", "HEAD", "--artifacts", "/nonexistent",
                "--apply", "--token-file", "/nonexistent-token"]
        with patch.object(release, "prepare", return_value=(SHA, [])), \
                patch.object(release, "Gitee", return_value=object()), \
                patch.object(release, "publish", side_effect=fake_publish):
            self.assertEqual(release.main(base), 0)
            self.assertEqual(release.main(base + ["--release"]), 0)
            self.assertEqual(release.main(base + ["--prerelease"]), 0)
        # 缺省是「不表态」（None），新建时按 prerelease 处理；显式开关才转成 True / False。
        self.assertEqual([call["prerelease"] for call in calls], [None, False, True])
        self.assertEqual([call["repo"] for call in calls], ["yoligehude/familiar123"] * 3)

    def test_cli_reports_prerelease_state_without_apply(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}), \
                patch.object(release, "prepare", return_value=(SHA, [])), \
                contextlib.redirect_stdout(out):
            release.main(["--version", VERSION, "--ref", "HEAD", "--artifacts", directory])
            release.main(["--version", VERSION, "--ref", "HEAD", "--artifacts", directory,
                          "--release"])
        text = out.getvalue()
        self.assertIn("Gitee Release 状态：未指定（新建为 prerelease，已有沿用远端状态）", text)
        self.assertIn("Gitee Release 状态：正式（非 prerelease）", text)


if __name__ == "__main__":
    unittest.main()
