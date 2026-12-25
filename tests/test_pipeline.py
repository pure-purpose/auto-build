import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build
import install
import qt_source
import release
import resolve
from common import save, sha


class PipelineTests(unittest.TestCase):
    def test_gcc_guard_scope(self):
        names = ["vmovapd", "vmovaps", "vmovdqa", "vmovdqa32", "vmovdqa64"]
        source = "asm(\n" + "".join(f'".macro {name} args:vararg\\n.endm\\n"\n' for name in names) + ");"
        with tempfile.TemporaryDirectory() as t:
            header = Path(t) / "qtbase/src/corelib/global/qsimd_p.h"
            header.parent.mkdir(parents=True)
            header.write_text(source)
            for target, lto in (("mingw-gcc", False), ("llvm-mingw", True), ("msvc", True)):
                self.assertEqual(qt_source.prepare_sources(Path(t), ["qtbase"], target, lto), [])
            changes = qt_source.prepare_sources(Path(t), ["qtbase"], "mingw-gcc", True)
            self.assertEqual(changes[0]["sha256"], sha(header))
            result = header.read_text()
            self.assertIn(".ifndef qt_win_avx_defined", result)
            self.assertEqual(result.count(".endm"), 5)
            self.assertEqual(qt_source.guard_gcc_avx(result), result)
        with self.assertRaises(ValueError):
            qt_source.guard_gcc_avx(source.replace("vmovaps", "different"))

    def test_tool_selection(self):
        cmake = "add_subdirectory(lib)\n  add_subdirectory(designer)\nadd_subdirectory(components)"
        trimmed = qt_source.skip_directories(cmake, {"designer"})
        self.assertEqual([l for l in trimmed.splitlines() if not l.startswith("#")],
                         ["add_subdirectory(lib)", "add_subdirectory(components)"])
        with tempfile.TemporaryDirectory() as t:
            sdk = Path(t)
            (sdk / "bin").mkdir()
            for app in ("moc", "rcc", "uic"):
                (sdk / "bin" / (app + ".exe")).touch()
            qt_source.verify_tools(sdk, ["qtbase"])
            with self.assertRaisesRegex(ValueError, "qmlcachegen"):
                qt_source.verify_tools(sdk, ["qtbase", "qtdeclarative"])
            (sdk / "bin/assistant.exe").touch()
            with self.assertRaisesRegex(ValueError, "assistant"):
                qt_source.verify_tools(sdk, ["qtbase"])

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
        row = f'<tr><td>Stable</td><td>18.13.2</td><td>Date</td><td><a href="{url}">Build</a></td><td>12514.329</td></tr>'
        html = row.replace("Stable", "Insiders").replace("18.13.2", "18.14.0") + row
        self.assertEqual(resolve.visual_studio(html, "latest")["build"], "18.13.12514.329")
        self.assertEqual(resolve.visual_studio(html, "18.13.2")["url"], url)
        with self.assertRaises(ValueError):
            resolve.visual_studio(row, "17.14.2")

    @patch("install.subprocess.run")
    def test_linker_banner(self, run):
        banner = "Microsoft (R) Incremental Linker Version 14.52.37035.0"
        for code in (0, 1100):
            run.return_value = subprocess.CompletedProcess([], code, banner + "\nUsage")
            self.assertEqual(install.linker_version("link.exe"), banner)
        run.return_value = subprocess.CompletedProcess([], 1100, "invalid output")
        with self.assertRaises(ValueError):
            install.linker_version("link.exe")
        run.return_value = subprocess.CompletedProcess([], 1, banner)
        with self.assertRaises(subprocess.CalledProcessError):
            install.linker_version("link.exe")

    @patch("resolve.capture", return_value="a"*64 + "  qt-everywhere-src-6.12.1.zip")
    def test_qt_zip(self, capture):
        _, spec = resolve.source("qt", "6.12.1", {})
        self.assertTrue(spec["url"].endswith("/6.12/6.12.1/single/qt-everywhere-src-6.12.1.zip"))
        self.assertEqual(capture.call_args.args[-1], spec["url"] + ".sha256")
        self.assertEqual(spec["sha256"], "a"*64)

    @unittest.skipUnless(os.getenv("TEST_7ZIP"), "Set TEST_7ZIP=1 to run 7-Zip integration")
    def test_qt_extraction(self):
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "qt-everywhere-src-6.12.1.zip"
            src = Path(temp) / "src"
            with zipfile.ZipFile(archive, "w") as z:
                for name in ("configure.bat", "qtbase/CMakeLists.txt", "qtwebengine/file", "qtquick3d/file"):
                    z.writestr(f"{archive.stem}/{name}", "test")
            build.extract_qt(archive, src, ["qtbase"])
            self.assertTrue((src / "configure.bat").is_file())
            self.assertFalse((src / "qtwebengine").exists())
            self.assertFalse((src / "qtquick3d").exists())

    @patch.dict(os.environ, GITHUB_SHA="sha", GITHUB_RUN_ID="123", SCHEDULE="false")
    @patch("resolve.source", return_value=("6.10.2", {}))
    @patch("resolve.resolve", return_value={"version": "fixed"})
    def test_matrix(self, provider, source):
        plan = resolve.plan("qt", {"msvc_version": "18.13.2"})
        self.assertEqual(len(plan["targets"]), 4)
        self.assertEqual(provider.call_count, 4)
        provider.assert_any_call("msvc", "18.13.2")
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
