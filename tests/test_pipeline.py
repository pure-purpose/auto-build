import json
import os
import shutil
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
import qt_host
import release
import resolve
import verify_msvc
from common import save, sha


class PipelineTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32" and all(shutil.which(tool) for tool in
                         ("g++", "gcc-ar", "cmake", "ninja")), "Requires Windows MinGW GCC and Ninja")
    def test_gcc_lto_object_format(self):
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp)
            save(src / "CMakeUserPresets.json", dict(version=8, include=[
                (build.ROOT / "packages/qt/CMakePresets.json").as_posix()]))
            (src / "CMakeLists.txt").write_text("""
cmake_minimum_required(VERSION 3.29)
project(Check LANGUAGES CXX)
add_library(foo STATIC foo.cpp)
target_compile_options(foo PRIVATE -Wa,-mbig-obj)
add_executable(app main.cpp)
target_link_libraries(app PRIVATE foo)
""")
            (src / "foo.cpp").write_text("int foo() { return 0; }")
            (src / "main.cpp").write_text("int foo(); int main() { return foo(); }")
            for lto, preset, folder in [(True, "qt", "b"), (True, "test", "app"), (False, "test", "app")]:
                plan = dict(runtime="static", profile="base", version="6.12.1", modules=["qtbase"], lto=lto)
                work = src / str(lto)
                env = build.preset_env(work, plan, "mingw-gcc")
                out = work / folder
                subprocess.run(["cmake", "--preset", preset + "-mingw-gcc"], cwd=src, env=env, check=True,
                               stdout=subprocess.DEVNULL)
                subprocess.run(["cmake", "--build", out], env=env, check=True)
                subprocess.run([out / "app.exe"], check=True)
                obj = next(out.rglob("main.cpp.obj"))
                self.assertEqual(obj.read_bytes().startswith(bytes.fromhex("0000ffff")), lto)

    def test_gcc_retry_scope(self):
        section = "(symbol from plugin):(.gnu.linkonce.t._ZNtest[_ZTh]+0x0)"
        line = f"ld: a.obj {section}: multiple definition of `QComObject<T>::AddRef()'; b.obj {section}: first defined here"
        self.assertTrue(build.known_gcc_duplicates(line))
        for symbol in ("QAccessibleLineEdit::~QAccessibleLineEdit", "QQuickPopupWindow::~QQuickPopupWindow",
                       "QQmlPrivate::QQmlElement<QQuickWindowQmlImpl>::~QQmlElement"):
            self.assertTrue(build.known_gcc_duplicates(line.replace("QComObject<T>::AddRef", "non-virtual thunk to " + symbol)))
        self.assertFalse(build.known_gcc_duplicates(line.replace("_ZNtest", "_ZNother", 1)))
        self.assertFalse(build.known_gcc_duplicates(line.replace("QComObject<T>", "Other")))
        self.assertFalse(build.known_gcc_duplicates(line + "\nlto1.exe: error: COFF object format mismatch"))
        self.assertFalse(build.known_gcc_duplicates(line + "\nld: multiple definition of main"))
        self.assertFalse(build.known_gcc_duplicates("undefined reference to Foo"))

    def test_host_release_mismatch(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root)
            plan = dict(package="qt", version="6.12.1", runtime="static",
                        targets=["msvc", "clang-cl"], tools={})
            for target in plan["targets"]:
                sdk = folder / f"sdk-{target}"
                sdk.mkdir()
                asset = sdk / f"{target}.7z"
                asset.write_bytes(b"sdk")
                report = dict(**plan, target=target, assets={asset.name: sha(asset)},
                              host=dict(version=plan["version"], sha256=target))
                save(sdk / f"{target}.json", report)
            with patch.object(release, "OUT", folder), self.assertRaisesRegex(ValueError, "host tool"):
                release.collect(plan, folder)

    def test_patch_scope(self):
        plan = dict(version="6.12.1", modules=["qtbase"], lto=True)

        def selected(target):
            return {p.name[:4] for p in qt_source.select(plan, target)}

        common = {"0005", "0007"}
        self.assertEqual(selected("msvc"), common)
        self.assertEqual(selected("mingw-gcc"), common | {"0003"})
        plan["modules"].append("qtshadertools")
        self.assertEqual(selected("msvc"), common | {"0002"})
        self.assertEqual(selected("clang-cl"), common)
        plan["lto"] = False
        self.assertEqual(selected("mingw-gcc"), common)
        self.assertEqual(selected("msvc"), common)

    def test_host_index(self):
        xml = """<Updates>
          <PackageUpdate><Name>qt.qt6.6121.win64_msvc2022_64</Name>
          <Version>6.12.1-0-123</Version>
          <DownloadableArchives>qtbase-win.7z, qttools-win.7z</DownloadableArchives></PackageUpdate>
          <PackageUpdate><Name>qt.qt6.6121.addons.qtshadertools.win64_msvc2022_64</Name>
          <Version>6.12.1-0-456</Version>
          <DownloadableArchives>qtshadertools-win.7z</DownloadableArchives></PackageUpdate>
        </Updates>"""
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "index.xml"
            path.write_text(xml)
            args = (path, "6.12.1", "win64_msvc2022_64")
            result = qt_host.archives(*args, ["qtbase", "qtshadertools"])
            self.assertEqual(set(result), {"qtbase", "qtshadertools"})
            self.assertTrue(result["qtbase"].endswith("/6.12.1-0-123qtbase-win.7z"))
            with self.assertRaises(ValueError):
                qt_host.archives(*args, ["qtdeclarative"])
            (Path(t) / "share").mkdir()
            save(Path(t) / "share/host.json", {"version": "6.12.1", "sha256": "0"*64})
            (Path(t) / "share/host.7z").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Unexpected host"):
                qt_host.restore(Path(t), dict(version="6.12.1"))

    def test_consumer_origins(self):
        with tempfile.TemporaryDirectory() as t:
            work = Path(t)
            for name in ["app", "host", "verify"]:
                (work / name).mkdir()
            path = work / "app/origins.txt"
            path.write_text(f"verify={work / 'verify'}\nhost={work / 'host'}")
            build.check_origins(work)
            path.write_text(f"verify={work / 'host'}")
            with self.assertRaises(ValueError):
                build.check_origins(work)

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
        self.assertEqual(plan["runtime"], "static")
        self.assertEqual(resolve.plan("qt", {"runtime": "dynamic"})["runtime"], "dynamic")
        with self.assertRaises(ValueError):
            resolve.plan("qt", {"runtime": "bad"})
        one = resolve.plan("qt", {"toolchain": "clang-cl", "lto": False})
        self.assertEqual(set(one["tools"]), {"msvc", "clang-cl"})
        self.assertFalse(one["lto"])
        self.assertTrue(plan["gcc_pch"])
        self.assertTrue(plan["msvc_pch"])
        self.assertEqual(plan["targets"], ["msvc", "clang-cl", "mingw-gcc", "llvm-mingw"])
        self.assertEqual(plan["profile"], "essentials")
        self.assertEqual(plan["archive"], "auto")
        self.assertFalse(resolve.plan("qt", {"msvc_pch": False})["msvc_pch"])
        self.assertEqual(plan["llvm_lto"], "thin")
        llvm = resolve.plan("qt", {"toolchain": "llvm", "llvm_lto": "full"})
        self.assertEqual(llvm["targets"], ["clang-cl", "llvm-mingw"])
        self.assertEqual(set(llvm["tools"]), {"msvc", "clang-cl", "llvm-mingw"})
        with self.assertRaises(ValueError):
            resolve.plan("qt", {"llvm_lto": "bad"})

    def test_llvm_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for target, flags in (("clang-cl", "/clang:-march=x86-64-v3 -MT"),
                                  ("llvm-mingw", "-march=x86-64-v3 -O3")):
                for mode in ("thin", "full"):
                    save(work / "compile_commands.json", [
                        dict(file="qcoreapplication.cpp", command=f"{flags} -flto={mode}")])
                    plan = dict(llvm_lto=mode, lto=True, runtime="static")
                    self.assertIn("-flto=" + mode, build.verify_flags(work, target, plan))
                    plan["llvm_lto"] = "full" if mode == "thin" else "thin"
                    with self.assertRaises(ValueError):
                        build.verify_flags(work, target, plan)

    def test_relink_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            plan = dict(run="123", lto=True, msvc_pch=True)
            installed = dict(info={"cl": "exact"}, tools={"msvc": {}})
            archive = work / "sdk.7z.001"
            archive.write_bytes(b"test")
            save(work / "msvc.json", dict(**plan, installed=installed["info"], tools=installed["tools"],
                                          target="msvc", assets={archive.name: sha(archive)}, host={}))
            self.assertEqual(verify_msvc.check_sdk(work, plan, installed), (archive, {}))
            with self.assertRaisesRegex(ValueError, "toolchain"):
                verify_msvc.check_sdk(work, plan, dict(installed, info={}))
            archive.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "archive"):
                verify_msvc.check_sdk(work, plan, installed)

    @patch.dict(os.environ, SCHEDULE="true")
    @patch("resolve.capture", side_effect=["abc refs/tags/v4.9.0\nxyz refs/tags/v4.10.0\nxyz refs/tags/v5.0.0-rc",
                                           "skiasharp/v4.10.0"])
    def test_skip_scheduled_release(self, cmd):
        self.assertIsNone(resolve.plan("skiasharp", {}))

    def test_presets(self):
        folder = Path(__file__).resolve().parents[1] / "packages/qt"
        presets = json.loads((folder / "CMakePresets.json").read_text())["configurePresets"]
        plan = dict(version="6.12.1", profile="base", modules=["qtbase"], runtime="static", lto=True)
        for target in ("msvc", "clang-cl", "mingw-gcc", "llvm-mingw"):
            for prefix in ("qt-", "test-"):
                self.assertIn(prefix + target, [item["name"] for item in presets])
            env = build.preset_env(folder, plan, target)
            self.assertEqual(env["AB_LTO"], "ON")
            self.assertEqual(env["AB_CRT_SUFFIX"], "")
            env = build.preset_env(folder, dict(plan, runtime="dynamic", lto=False), target)
            self.assertEqual(env["AB_LTO"], "OFF")
            self.assertEqual(env["AB_CRT_SUFFIX"], "DLL")
            self.assertEqual(env["AB_MINGW_RUNTIME"], "")

    @patch.dict(os.environ, GITHUB_REPOSITORY="owner/repo")
    def test_workflow_origin(self):
        meta = dict(head_branch="main", event="workflow_dispatch", path=".github/workflows/qt.yml",
                    head_repository={"full_name": "owner/repo"}, conclusion="success")
        self.assertEqual(release.validate_run(meta, "main", False), "qt")
        for key, val in [("head_branch", "dev"), ("event", "pull_request"), ("conclusion", "failure")]:
            with self.assertRaises(ValueError):
                release.validate_run({**meta, key: val}, "main", False)

    def test_qt_release_matrix(self):
        plan = dict(profile="essentials", modules=["qtbase"], runtime="static", lto=True,
                    targets=["msvc", "clang-cl"])
        reports = [dict(target="msvc", flags=["/arch:AVX2", "/GL"], assets=["a.7z.001", "a.7z.002"]),
                   dict(target="clang-cl", flags=["-flto=thin"], assets=["b.7z"])]
        notes = "\n".join(release.qt_matrix(plan, reports))
        self.assertIn("| msvc | `/arch:AVX2` `/GL` | 2 |", notes)
        self.assertIn("-flto=thin", notes)
        self.assertIn("toolchains.lock.json", notes)
        self.assertIn("lld-link", notes)
        self.assertIn("/LTCG", notes)
        plan.update(targets=["mingw-gcc"], lto=False, runtime="dynamic")
        notes = "\n".join(release.qt_matrix(plan, [dict(target="mingw-gcc", assets=["c.7z"])]))
        self.assertIn("dynamic CRT", notes)
        self.assertNotIn("LTO enabled", notes)
        self.assertNotIn("msvc", notes)
        self.assertNotIn("lld-link", notes)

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
