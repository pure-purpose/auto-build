import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build
import release
import resolve
from common import save, sha


class PipelineTests(unittest.TestCase):
    def test_release_with_windows_binary(self):
        def llvm(version, assets, preview=False):
            return dict(tag_name=version, prerelease=preview, draft=False,
                        assets=[dict(name=name, browser_download_url=name) for name in assets])
        versions = [llvm("new", []), llvm("rc", ["LLVM-22.0-win64.exe"], True),
                    llvm("old", ["LLVM-21.0-win64.msi"])]
        self.assertEqual(resolve.asset_for("clang-cl", versions, "latest")["version"], "old")
        with self.assertRaises(ValueError):
            resolve.asset_for("clang-cl", versions, "new")

    def test_fixed_vs(self):
        url = "https://download.visualstudio.microsoft.com/download/pr/x/" + "a"*64 + "/vs_BuildTools.exe"
        row = f'<tr><td>Current</td><td>17.14.1</td><td>Date</td><td><a href="{url}">Build</a></td><td>17.14.123.1</td></tr>'
        self.assertEqual(resolve.visual_studio(row, "latest")["build"], "17.14.123.1")
        with self.assertRaises(ValueError):
            resolve.visual_studio(row, "17.14.2")

    @patch.dict(os.environ, GITHUB_SHA="sha", GITHUB_RUN_ID="123", SCHEDULE="false")
    @patch("resolve.source", return_value=("6.10.2", {}))
    @patch("resolve.resolve", return_value={"version": "fixed"})
    def test_matrix(self, provider, source):
        plan = resolve.plan("qt", {"msvc_version": "17.14.1"})
        self.assertEqual(len(plan["targets"]), 4)
        self.assertEqual(provider.call_count, 4)
        provider.assert_any_call("msvc", "17.14.1")
        self.assertIn("qtdeclarative", plan["modules"])
        self.assertTrue(plan["lto"])
        one = resolve.plan("qt", {"toolchain": "clang-cl", "lto": False})
        self.assertEqual(set(one["tools"]), {"msvc", "clang-cl"})
        self.assertFalse(one["lto"])

    @patch.dict(os.environ, SCHEDULE="true")
    @patch("resolve.capture", side_effect=["abc refs/tags/v4.9.0\nxyz refs/tags/v4.10.0\nxyz refs/tags/v5.0.0-rc",
                                           "skiasharp/v4.10.0"])
    def test_skip_scheduled_release(self, cmd):
        self.assertIsNone(resolve.plan("skiasharp", {}))

    def test_optimizations(self):
        for t, opt in [("clang-cl", "-flto=thin"), ("msvc", "/GL"),
                       ("mingw-gcc", "-flto"), ("llvm-mingw", "-flto=thin")]:
            self.assertIn(opt, " ".join(build.cmake_flags(t, True)))
            self.assertNotIn(opt, " ".join(build.cmake_flags(t, False)))
        self.assertIn("-fuse-ld=lld", " ".join(build.cmake_flags("llvm-mingw", True)))

    @patch.dict(os.environ, GITHUB_REPOSITORY="owner/repo")
    def test_workflow_origin(self):
        meta = dict(head_branch="main", event="workflow_dispatch", path=".github/workflows/qt.yml",
                    head_repository={"full_name": "owner/repo"}, conclusion="success")
        self.assertEqual(release.validate_run(meta, "main", False), "qt")
        for key, val in [("head_branch", "dev"), ("event", "pull_request"), ("conclusion", "failure")]:
            with self.assertRaises(ValueError):
                release.validate_run({**meta, key: val}, "main", False)

    def test_release_integrity(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            sdk = folder / "sdk-msvc"
            sdk.mkdir()
            out = folder / "publish"
            out.mkdir()
            plan = dict(targets=["msvc"], tools={"msvc": {"version": "1"}})
            asset = sdk / "example.7z"
            asset.write_bytes(b"verified")
            report = dict(**plan, target="msvc", assets={asset.name: sha(asset)})
            save(sdk / "msvc.json", report)
            with patch.object(release, "OUT", out):
                asset.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    release.collect(plan, folder)
                asset.write_bytes(b"verified")
                release.collect(plan, folder)
                self.assertEqual(json.loads((out / "manifest.json").read_text()), [report])
                self.assertIn("example.7z", (out / "SHA256SUMS").read_text())
