import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from common import save
from diagnostics import artifacts, ninja, report
import qt_performance as qt
import build
import release
import resolve


class DiagnosticTests(unittest.TestCase):
    def test_archive_level(self):
        for setting in ("auto", "compare"):
            self.assertEqual(qt.archive_level(setting, True), 3)
            self.assertEqual(qt.archive_level(setting, False), 5)
        for explicit in ("1", "3", "5"):
            for msvc_lto in (True, False):
                self.assertEqual(qt.archive_level(explicit, msvc_lto), int(explicit))

    def test_pch_selection(self):
        plan = dict(profile="essentials", runtime="static", version="6.12.1", lto=True, modules=["qtbase"])
        for target, default, experiment in (("msvc", "OFF", "ON"), ("mingw-gcc", "OFF", "ON"),
                                            ("llvm-mingw", "OFF", "OFF"), ("clang-cl", "OFF", "OFF")):
            changed = dict(plan, msvc_pch=False, gcc_pch=False)
            self.assertEqual(build.preset_env(Path.cwd(), plan, target)["AB_DISABLE_PCH"], default)
            self.assertEqual(build.preset_env(Path.cwd(), changed, target)["AB_DISABLE_PCH"], experiment)

    @unittest.skipUnless(sys.platform == "win32", "Windows PE")
    def test_pe_measurement(self):
        sizes = qt.executable_sizes(Path(sys.executable), "msvc")
        self.assertGreater(sizes["section_bytes"][".text"], 0)
        self.assertNotIn("stripped_bytes", sizes)

    @patch("qt_performance.shutil.which", side_effect=["C:/tc/mingw32-make.exe", None])
    @patch("qt_performance.subprocess.run")
    def test_make_selection(self, run, which):
        run.return_value.returncode = 0
        run.return_value.stdout = "GNU Make 4.4"
        env = {}
        qt.gcc_link_env(env, 4)
        self.assertEqual(env["MAKE"], "C:/tc/mingw32-make.exe")

    def test_ninja_edges(self):
        rows = ["# ninja log v7", "0\t100\t1\tCMakeFiles/Core.dir/cmake_pch.hxx.gch\ta",
                "0\t100\t1\talias\ta", "50\t150\t1\tCMakeFiles/Core.dir/main.cpp.obj\tb",
                "150\t220\t1\tsmoke.exe\tc", "truncated"]
        result = ninja.analyze(rows)
        self.assertEqual(result["tasks"], 3)
        self.assertEqual(result["wall_ms"], 220)
        self.assertEqual(result["modules"]["Core"]["pch_ms"], 100)
        self.assertEqual(result["groups"]["link"]["ms"], 70)
        self.assertEqual(result["concurrency_ms"][2], 50)
        self.assertEqual(result["slowest_compiles"][0]["ms"], 100)

    def test_sampling(self):
        rows = [dict(time=i, cpu_pct=i, read_bytes_s=5, read_counter=i*5) for i in range(1, 21)]
        values = report.stats(rows)
        self.assertEqual(values["cpu_pct"]["p95"], 19)
        self.assertEqual(values["read_bytes_s"]["total_bytes"], 95)
        events = [dict(time=i, name=name, free_bytes=100-i)
                  for i, name in [(0, "consumer.build"), (10, "consumer.retry"), (21, "end")]]
        first, second = report.phases(events, rows, "failure")
        self.assertEqual(first["resources"]["cpu_pct"]["max"], 9)
        self.assertEqual(first["status"], "retry")
        self.assertEqual(second["status"], "failure")
        self.assertEqual(second["disk_delta_bytes"], 11)

    def test_retry_clock_resets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / ".ninja_log"
            first = b"# ninja log v7\n1\t1000\t1\tmain.cpp.obj\ta\n"
            log.write_bytes(first + b"2\t27\t2\tsmoke.exe\tb\n")
            retry = ninja.inspect(root, len(first))
            self.assertEqual(retry["wall_ms"], 27)
            self.assertEqual(retry["groups"]["link"]["ms"], 25)
            self.assertNotIn("compile", retry["groups"])

    @patch.dict(os.environ, GITHUB_STEP_SUMMARY="")
    def test_failed_job_and_missing_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            events = [dict(time=i, name=name, free_bytes=100) for i, name in enumerate(["compile", "end"])]
            (out / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
            plan = dict(targets=["msvc", "clang-cl"], run="1", version="1", package="qt")
            row = report.finish(out, plan, "msvc", "failure")
            report.aggregate(plan, {"msvc": row}, out)
            self.assertEqual(row["build_s"], 1)
            self.assertIn("missing", (out / "build-report.md").read_text(encoding="utf8"))
            self.assertEqual(report.read(out / "timings.json")[0]["status"], "failure")

    @patch.dict(os.environ, GITHUB_STEP_SUMMARY="")
    def test_release_summary_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            out = folder / "release"
            out.mkdir()
            sdk = folder / "sdk-msvc"
            sdk.mkdir()
            plan = dict(targets=["msvc"], tools={}, run="1", version="1", package="skiasharp")
            asset = sdk / "example.7z"
            asset.write_bytes(b"verified")
            save(sdk / "msvc.json", dict(**plan, target="msvc", assets={asset.name: release.sha(asset)}))
            save(sdk / "summary.json", dict(target="msvc", run="1", status="success"))
            with patch.object(release, "OUT", out):
                release.collect(plan, folder)
            self.assertIn("build-report.md", (out / "SHA256SUMS").read_text())

    def test_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "CMakeFiles/Core.dir"
            folder.mkdir(parents=True)
            (folder / "a.obj").write_bytes(b"123")
            (root / "QtCore.lib").write_bytes(b"test")
            data = artifacts.inventory(root)
            self.assertEqual(data["total"]["bytes"], 7)
            self.assertEqual(data["modules"]["Core"][".obj"], 3)
            self.assertEqual(data["largest"]["libraries"], [(4, "QtCore.lib")])

    @patch.dict(os.environ, GITHUB_SHA="sha", GITHUB_RUN_ID="123", SCHEDULE="false")
    @patch("resolve.source", return_value=("6.12.1", {}))
    @patch("resolve.resolve", return_value={"version": "fixed"})
    def test_settings(self, *_):
        for name in ("parallel", "archive", "ntfs"):
            self.assertEqual(resolve.plan("qt", {})[name], "auto")
            with self.assertRaises(ValueError):
                resolve.plan("qt", {name: "invalid"})
        self.assertEqual(qt.jobs("4"), 4)
        self.assertGreaterEqual(qt.jobs("auto"), 1)

    def test_probe_scope(self):
        section = "(symbol from plugin):(.gnu.linkonce.t._ZN1XD0Ev[_ZThn8_N1XD0Ev]+0x0)"
        msg = f"ld: {section}: multiple definition of " + chr(96) + f"X::~X()'; {section}: first defined here"
        self.assertTrue(qt.probe_failure(msg))
        self.assertFalse(qt.probe_failure(msg + "\nmultiple definition of other"))
        self.assertFalse(qt.probe_failure(msg.replace("X::~X", "Y::~Y")))

    @unittest.skipUnless(sys.platform == "win32" and shutil.which("g++"), "Requires Windows GCC")
    def test_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsInstance(qt.gcc_probe(Path(tmp)), bool)

    @unittest.skipUnless(os.getenv("TEST_7ZIP"), "Requires 7-Zip")
    def test_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            sdk = work / "sdk"
            sdk.mkdir()
            (sdk / "library.lib").write_bytes(b"test" * 1024)
            with patch("qt_performance.record") as rec:
                qt.archive_sdk(sdk, work / "sdk.7z", work / "verify", "compare", True)
            levels = [c.args[1] for c in rec.call_args_list if c.args[0] == "archive-benchmark"]
            self.assertEqual(levels, ["mx1", "mx5", "mx3"])
            self.assertEqual((work / "verify/library.lib").read_bytes(), b"test" * 1024)
            self.assertTrue((work / "sdk.7z").is_file())
            self.assertFalse(sdk.exists())
