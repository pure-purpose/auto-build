"""Targeted edits of the disposable Qt source tree before configuration."""
import re

from common import sha


def guard_gcc_avx(text):
    # LTO may concatenate several translation units in one assembler input.
    # Keep Qt's unaligned moves, defining the macros once per assembler input.
    marker = ".macro vmovapd "
    if marker not in text or ".ifndef qt_win_avx_defined" in text:
        return text
    start = text.rfind("asm(", 0, text.index(marker))
    end = text.find("\n);", text.index(marker))
    block = text[start:end]
    macros = re.findall(r"\.macro (\w+)", block)
    if (start < 0 or end < 0 or block.count(".endm") != 5 or
            macros != ["vmovapd", "vmovaps", "vmovdqa", "vmovdqa32", "vmovdqa64"]):
        raise ValueError("Unexpected Qt GCC AVX workaround in qsimd_p.h")
    begin = '\n    ".ifndef qt_win_avx_defined\\n.set qt_win_avx_defined, 1\\n"'
    return text[:start + 4] + begin + block[4:] + '\n    ".endif\\n"' + text[end:]


def skip_directories(text, names):
    def replace(match):
        return "# skipped " + match[0] if match[1] in names else match[0]
    return re.sub(r"(?m)^[ \t]*add_subdirectory\(([\w/-]+)(?:[ \t]+[^)]*)?\)", replace, text)


def prepare_sources(src, modules, target, lto):
    changes = []

    def edit(relative, transform):
        path = src / relative
        original = path.read_text(encoding="utf-8")
        updated = transform(original)
        if updated != original:
            before = sha(path)
            path.write_text(updated, encoding="utf-8", newline="\n")
            changes.append(dict(file=relative, before=before, sha256=sha(path)))
            print(f"Patched {relative}", flush=True)

    if target == "mingw-gcc" and lto:
        edit("qtbase/src/corelib/global/qsimd_p.h", guard_gcc_avx)

    if "qttools" in modules:
        # Keep Help and its plugins, stop before Assistant pulls in litehtml.
        def help_only(text):
            anchor = "add_subdirectory(qhelpgenerator)"
            if anchor not in text or "add_subdirectory(help)" not in text.partition(anchor)[0]:
                raise ValueError("Unexpected Qt Assistant layout")
            return text.replace(anchor, "return() # SDK only", 1)

        edit("qttools/src/CMakeLists.txt", lambda s: skip_directories(s, {"qdoc"}))
        edit("qttools/src/assistant/CMakeLists.txt", help_only)
        edit("qttools/src/designer/src/CMakeLists.txt", lambda s: skip_directories(s, {"designer"}))
        edit("qttools/src/linguist/CMakeLists.txt", lambda s: skip_directories(s, {
            "linguist", "lcheck", "ltext2id", "lrelease-pro", "lupdate-pro",
        }))

    if "qtdeclarative" in modules:
        edit("qtdeclarative/src/plugins/CMakeLists.txt", lambda s: skip_directories(s, {"qmllint"}))
        edit("qtdeclarative/tools/CMakeLists.txt", lambda s: skip_directories(s, {
            "qml", "qmldom", "qmllint", "qmlformat", "qmlcontextpropertydump", "qmlls",
            "qmlprofiler", "qmlpreview", "qmlscene", "qmltime", "qmlplugindump",
            "qmltestrunner", "qmljs", "qmleasing", "svgtoqml",
        }))
        # qt_add_qml_module otherwise emits TARGET_FILE for the absent qmllint.
        def optional_lint(text):
            anchor = "function(_qt_internal_target_enable_qmllint target)"
            if anchor not in text and "::qmllint>" in text:
                raise ValueError("Unexpected QML lint target layout")
            return text.replace(anchor, anchor + """
    if(NOT TARGET ${QT_CMAKE_EXPORT_NAMESPACE}::qmllint)
        return()
    endif()""", 1)

        edit("qtdeclarative/src/qml/Qt6QmlMacros.cmake", optional_lint)
    return changes


def sdk_options(modules):
    flags = ["-DFEATURE_windeployqt=OFF"]
    if "qttools" in modules:
        flags.append("-DCMAKE_DISABLE_FIND_PACKAGE_WrapLibClang=ON")
        flags += [f"-DFEATURE_{feature}=OFF" for feature in (
            "clang", "qdoc", "pixeltool", "distancefieldgenerator", "kmap2qmap",
            "qtattributionsscanner", "qtplugininfo", "qtdiag", "qdbus", "qev",
        )]
    return flags


def verify_tools(sdk, modules):
    expected = {"moc", "rcc", "uic"}
    if "qtdeclarative" in modules:
        expected.update(("qsb", "qmlcachegen", "qmlimportscanner", "qmltyperegistrar"))
    if "qttools" in modules:
        expected.add("lrelease")
    programs = {p.stem.lower() for sub in ("bin", "libexec") for p in (sdk / sub).glob("*.exe")}
    unexpected = programs.intersection({
        "assistant", "designer", "linguist", "qdoc", "qtdiag", "pixeltool",
        "qml", "qmlls", "qmllint", "qmlpreview", "qmlprofiler", "qmlformat", "windeployqt",
    })
    if expected - programs or unexpected:
        raise ValueError(f"SDK tools: missing {sorted(expected - programs)}, unexpected {sorted(unexpected)}")
    return sorted(programs)
