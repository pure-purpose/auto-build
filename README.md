# Auto Build

Windows x64 静态库构建仓库。GitHub Actions 负责调度，Python 3.12 标准库负责版本解析、工具链、验证及发布，SkiaSharp 保留 Nushell 和 GN 构建步骤。默认不缓存编译目录或第三方源码。

## 使用

| Actions 入口 | 触发 | 默认行为 |
| --- | --- | --- |
| Build SkiaSharp | 每天 03:00 UTC 或手动 | 每日检测上游稳定标签，缺少完整 Release 时构建并发布。手动默认仅构建 |
| Build Qt | 手动 | 输入 Qt 6.5 或更新的 Qt 6 稳定版，如 6.10.2。默认四个目标、essentials、Release、静态运行库、LTO |
| Release artifacts | 手动 | 输入本仓库默认分支已成功构建的 Run ID，校验后发布原产物，无需重新编译 |

手动构建勾选 publish 可在全部选定目标通过后直接发布。只选一个工具链时仅发布所选目标。发布必须来自默认分支。历史 Run 的 plan 和所有 sdk-* Artifacts 仍需在保留期内。首次验证建议使用单一目标和 base，然后验证完整矩阵。

GitHub Release 使用仓库 GITHUB_TOKEN，需要允许 Actions 写入 Contents 与 Attestations，且仓库支持构建证明。仅发布任务请求这些权限。配置仓库 Secret NUGET_KEY 后，稳定版 SkiaSharp 还会推送 NuGet，重复版本跳过。未配置时仅发布 GitHub Release。过去的 v* 标签不再触发任务，versions/last-built.txt 仅保留历史记录。

## 工具链

留空或 latest 从下列发行源选取最新可用的稳定 Windows x64 包。GitHub 发行源检查最近 30 个发布，跳过预览和不提供目标文件的记录。明确指定的版本缺失时任务失败。工具链更新本身不会触发构建。

| toolchain | 输入 | 来源及精确版本格式 | 链接与指令集 |
| --- | --- | --- | --- |
| msvc | msvc_version | [VS 2026 Stable](https://learn.microsoft.com/en-us/visualstudio/releases/2026/release-history) 的产品版本，如 18.13.2 | cl /GL + link /LTCG，/arch:AVX2 |
| clang-cl | clang_cl_version 和 msvc_version | [LLVM](https://github.com/llvm/llvm-project/releases) 版本，如 23.1.7，配合上面的 VS | MSVC STL、lld-link、ThinLTO、x86-64-v3 |
| mingw-gcc | mingw_gcc_version | [MinGW Builds](https://github.com/niXman/mingw-builds-binaries/releases) 完整标签，如 16.2.0-rt_v14-rev1 | UCRT、POSIX、SEH、libstdc++、GCC LTO、x86-64-v3 |
| llvm-mingw | llvm_mingw_version | [LLVM-MinGW](https://github.com/mstorsjo/llvm-mingw/releases) 日期标签，如 20261215 | UCRT、libc++、LLD、ThinLTO、x86-64-v3 |

MSVC 的 AVX2 选项与 x86-64-v3 定义有差异。下游使用 LTO 时应匹配完整发行包，尤其是 MSVC /GL 要求精确匹配工具版本。不要混用两种 MinGW 的 C++ 库。Qt 可取消 lto。旧工具链和新 Qt 可能不兼容，构建不会自动降级。

每次运行先生成 plan.json。Release 含下载链接、实际编译器和链接器信息、manifest.json、toolchains.lock.json 及 SHA256SUMS。需要复用时，将锁文件提交为 toolchains/locks/my-build.json，在 lock 填 my-build.json，版本输入保持 latest。锁文件复用工具链发行包，仍需上游可下载。Windows SDK、CMake、Ninja、Runner 镜像等环境可能变化，详见构建元数据。上游未提供 SHA256 时首次下载会记录实际摘要，复用锁文件时强制校验。

## Qt

Windows 使用 Qt 官方 ZIP，校验 SHA256 后仅解压所选模块及顶层构建文件。构建目录优先使用 C 盘和工作区所在盘中可用空间较大的卷，并尝试启用 NTFS 压缩。解压时每 30 秒、编译时每 2 分钟报告可用空间。编译结束或失败时按扩展名统计压缩前的文件大小，列出最大的十个库。MSVC 和 clang-cl 只支持 VS 2026 Stable，仅 MSVC 禁用预编译头。

SDK 保留库以及 moc、uic、rcc 等编译工具。essentials 还包含 qsb、QML 编译和导入扫描工具、lrelease 等。Assistant、Designer 和 Linguist 图形程序、QDoc、QML 预览和分析工具可使用单独安装的动态版 Qt。静态包仍保留 Help 和 Designer 的库目标。

scripts/qt_source.py 在临时源码目录中裁剪工具。仅对 MinGW GCC 的 LTO 构建给 Qt 的 AVX 汇编宏加防重复定义保护。build-info.json 和发布清单记录源码修改前后的 SHA256 和实际安装的程序列表。

base 构建 qtbase。essentials 在此基础上加入 qtshadertools、qtdeclarative、qtsvg、qtimageformats、qttools、qttranslations。完整列表见 [模块配置](packages/qt/package.toml)。Qt PDF 和 WebEngine 暂不包含。

解压 SDK 后，将 CMAKE_PREFIX_PATH 指向解压目录。分卷包需下载所有分卷并解压 .7z.001。使用与 manifest.json 对应的编译器、CRT 和链接选项。可参考 [下游示例](packages/qt/tests/CMakeLists.txt)。每个目标从解压后的 SDK 重新配置并运行示例，验证 GUI、SQLite、TLS 和可选 QML，再检查可执行文件依赖。

Release 标签为 qt/vX.Y.Z-rN，每次发布自增。重新使用同一 Qt 版本时可保留先前工具链生成的 SDK。分发前请核对选用的 Qt 及第三方组件许可，SDK 中的模块许可证目录不能替代应用的合规审查。

## SkiaSharp

保留 2ndLAB.SkiaSharp.Static 和 buildTransitive NativeAOT 集成，输出两个 7z 及一个 nupkg。手动输入上游版本时省略 v，留空获取最新稳定版。标签为 skiasharp/vX.Y.Z。SkiaSharp 3 搭配 Avalonia 12，[应用示例](https://github.com/peaceshi/Avalonia-NativeAOT-SingleFile)。

## 维护

- 入口位于 .github/workflows。_build.yml 复用解析、安装、矩阵、验证与归档，release.yml 汇总发布。
- packages/<name>/package.toml 声明支持的目标。添加新软件包时补充源码解析、构建和验证逻辑，并加入 release.py 的可信入口列表。
- toolchains/registry.toml 定义源及文件匹配规则。scripts/resolve.py 负责版本选择，scripts/install.py 面向干净的 Windows 托管 Runner。
- 在仓库根目录运行 python -m unittest discover -s tests -v 和 actionlint。完整 SDK 测试需要 Windows Runner，建议先关闭 publish 验证。
