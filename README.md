# Auto Build

Windows x64 静态库构建仓库。GitHub Actions 负责调度，CMake Presets 管理 Qt 配置，Python 3.12 标准库负责版本解析、工具链、验证及发布，SkiaSharp 保留 Nushell 和 GN 构建步骤。默认不缓存编译目录或第三方源码。

## 使用

| Actions 入口 | 触发 | 默认行为 |
| --- | --- | --- |
| Build SkiaSharp | 每天 03:00 UTC 或手动 | 每日检测上游稳定标签，缺少完整 Release 时构建并发布。手动默认仅构建 |
| Build Qt | 手动 | 输入 Qt 6.5 或更新的 Qt 6 稳定版，如 6.12.1。默认四个目标、essentials、Release、静态运行库、LTO |
| Release artifacts | 手动 | 输入本仓库默认分支已成功构建的 Run ID，校验后发布原产物，无需重新编译 |

手动构建勾选 publish 可在全部选定目标通过后直接发布。只选一个工具链时仅发布所选目标。发布必须来自默认分支。历史 Run 的 plan 和所有 sdk-* Artifacts 仍需在保留期内。首次验证建议使用单一目标和 base，然后验证完整矩阵。

GitHub Release 使用仓库 GITHUB_TOKEN，需要允许 Actions 写入 Contents 与 Attestations，且仓库支持构建证明。仅发布任务请求这些权限。配置仓库 Secret NUGET_KEY 后，稳定版 SkiaSharp 还会推送 NuGet，重复版本跳过。未配置时仅发布 GitHub Release。过去的 v* 标签不再触发任务，versions/last-built.txt 仅保留历史记录。

## Qt 默认发布矩阵

在 Build Qt 中填写版本号，保留其余默认值即可构建四份 Windows x64 静态 SDK。均使用 Essentials、Release、静态 CRT、LTO 和预编译头。默认只上传构建产物，发布时勾选 `publish` 或在构建成功后单独运行发布工作流。

| 目标 | 优化 | CPU 选项 | LTO | 7-Zip | 跨 Runner 重新链接 |
|---|---|---|---|---|---|
| MSVC | /O2 | /arch:AVX2 | /GL + /LTCG | 3 | 是 |
| clang-cl | /O2 | x86-64-v3 | ThinLTO | 5 | 否 |
| MinGW GCC | -O3 | x86-64-v3 | GCC LTO | 5 | 否 |
| LLVM-MinGW | -O3 | x86-64-v3 | ThinLTO | 5 | 否 |

单工具链、Base、动态 CRT、非 LTO 和 LLVM Full LTO 可按需手动选择。发布说明根据实际构建结果生成。SDK 以 1900 MiB 分卷，下载时请按目标选齐所有分卷。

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

`base` 构建 qtbase。`essentials` 另外构建 qtshadertools、qtdeclarative、qtsvg、qtimageformats、qttools、qttranslations。见[模块配置](packages/qt/package.toml)。Qt PDF 和 WebEngine 暂未包含。

### 构建流程

1. `resolve` 固定源码 ZIP、SHA-256、模块及工具链。每个 Runner 独立下载和选择性解压，避免上传和再解压多 GB 的源码树。工具链、临时文件、源码、构建树、安装目录和归档共用一个新目录，优先选系统、工作区和 Runner 临时目录所在卷中可用空间最多的卷。
2. `host` 读取 Qt 官方 Windows 在线安装器索引，校验索引及各组件的 SHA-256，用同版本动态 Qt 提供 moc、uic、rcc 等工具。essentials 还需要 Qt Declarative、Shader Tools、SVG 和 Qt Tools。四个编译器共享同一份 `qt-host` 临时 Artifact，保留一天。过期后需重跑准备任务。Release 只读取 plan 和 sdk-*，无需该临时文件。
3. [Windows 预设](cmake/presets/windows.json)定义编译器、指令集和 IPO。[Qt 预设](packages/qt/CMakePresets.json)定义目标 SDK 和消费端配置。启用 LTO 时由 CMake 管理 IPO，保留 Qt Quick 的 MSVC 例外。四个目标默认开启 PCH。MinGW 使用 -O3，LLVM-MinGW 使用 LLD。
4. [补丁目录](packages/qt/patches/6.12.1)按 Qt 版本组织。0005 和 0007 排除工具、应用及对应安装链接。MSVC LTO 构建 Shader Tools 时用 0002 关闭 glslang 单个源文件的 LTO。GCC LTO 用 0003 防止 AVX 汇编宏重复定义。其他版本优先使用同名版本目录，缺少时尝试 6.12.1 补丁，无法干净应用即失败。6.5 是输入下限，实际可用性取决于官方工具包和补丁兼容性。
5. 安装后拒绝含 EXE 或 DLL 的目标 SDK。打包后移走原安装目录，解压到新目录，检查各模块和工具的实际路径，编译运行[消费端示例](packages/qt/tests/CMakeLists.txt)，验证 GUI、SQLite、Schannel 和可选 QML，并检查 DLL 依赖。

### Qt 性能实验

| 手动参数 | 默认 `auto` | 对照选项 |
|---|---|---|
| `ntfs` | 解压源码后可用空间低于 96 GiB 时仅压缩构建目录 | `on` 压缩构建、安装和验证目录，`off` 全部关闭 |
| `parallel` | 预留 2 GiB 可用物理内存，每个任务预算 2 GiB，上限为逻辑处理器数 | 2、4、6、8 |
| `archive` | MSVC LTO 用 7-Zip `-mx3`，其他用 `-mx5` | 1、3、5 或 `compare` |

`msvc_pch` 和 `gcc_pch` 分别控制 MSVC 和 MinGW GCC 的预编译头，默认均开启。两种 Clang 沿用原设置。报告中可对照 `pch_requested` 和实际生成的 `pch_tasks`。

启用 `msvc_pch` 和 LTO 并构建 MSVC 时，另一台 Runner 会校验归档和工具版本，重新链接并运行验证程序。该步骤失败将阻止自动发布。通过只能说明本次 SDK 和工具链组合在干净环境中可用。

`toolchain=llvm` 同时构建 clang-cl 和 LLVM-MinGW。开启 LTO 后，`llvm_lto` 可选 `thin`（默认）或 `full`，作用于 SDK 和验证程序。ThinLTO 的验证链接按 `parallel` 设置后端并发数。Full LTO 可能显著增加峰值内存和链接时间。

验证程序对 JSON 解析与序列化、图像缩放各预热一次，再各测七次。报告展示中位数（毫秒），原始样本和校验值在 `verification.json` 的 `benchmark` 中。比较时需核对 CPU 型号和负载。不同 Runner 上的微基准只能作为参考。MSVC ABI 验证程序显式使用 `/OPT:REF,ICF`，MinGW 另测移除符号后的副本大小。

`archive=compare` 对同一份 SDK 分别压缩、解压三个等级，最后测试并保留自动选择的等级。额外两轮计入总时长，报告中的 Pack 仅指保留的归档。建议对照时固定版本、工具链、模块和其他参数，每次只改变一个变量。原构建参数为 `ntfs=on`、`parallel=4`、`archive=5`。

GCC LTO 验证程序按编译并发数显式请求 `-flto=N`，优先使用工具链的 `mingw32-make`，其次查找 `make`。诊断记录候选路径、GNU Make 版本和详细链接日志。实际并发度以 `resources.csv` 中的 `lto1.count` 为准。

GCC LTO 会先编译并运行[多重继承测试](packages/qt/tests/gcc-probe)。复现已知析构函数冲突且兼容链接通过时，提前给消费端验证程序加 `-Wl,--allow-multiple-definition`。该选项会放宽整个验证程序的重复定义检查，可能掩盖其他冲突，不写入 SDK。预检正常时仍严格链接，仅对已知 Qt 符号和相同的 `.gnu.linkonce` 节名重试。检查 `settings.json` 中的 `gcc_probe` 及 `summary.json` 中的 `retry_count` 可区分两种路径。

### 使用静态 SDK

使用 MinGW GCC 的 LTO 包时，所有参与 LTO 的 C/C++ 对象必须统一使用 BigObj。请在创建目标前设置 `add_compile_options(-Wa,-mbig-obj)`，覆盖应用、静态依赖和自动生成的 moc、QML 源文件。切换后请清理旧对象并重新编译。

下载全部分卷并解压 .7z.001，单卷直接解压 .7z。单独安装与 SDK 同版本的官方动态 Qt（6.12.1 使用 msvc2022_64，包含所需工具组件）。构建时只让 CMake 从静态 SDK 查找目标库，动态 Qt 仅提供本机运行的工具。以默认静态 CRT 的 MSVC Essentials 包为例，在匹配的 VS 开发环境中运行以下 PowerShell 命令。

```powershell
cmake -S packages/qt/tests -B build-smoke -G Ninja -DCMAKE_BUILD_TYPE=Release `
  -DSDK_VERSION=6.12.1 -DPROFILE=essentials -DCMAKE_PREFIX_PATH=D:/sdk `
  -DQT_HOST_PATH=D:/Qt/6.12.1/msvc2022_64 -DQT_FORCE_FIND_TOOLS=ON `
  -DCMAKE_MSVC_RUNTIME_LIBRARY=MultiThreaded -DCMAKE_INTERPROCEDURAL_OPTIMIZATION_RELEASE=ON `
  -DCMAKE_CXX_FLAGS=/arch:AVX2
cmake --build build-smoke
./build-smoke/smoke.exe
```

`runtime` 只控制目标 C/C++ 运行库，Qt 始终静态链接。MSVC 和 clang-cl 的 static 对应 /MT，dynamic 对应 /MD。两种 MinGW 的 static 在最终链接时加 -static，dynamic 沿用工具链默认值，可能需要部署运行库 DLL。工具链、运行库及 LTO 应与 build-info.json 匹配。动态 Host Tools 不随 SDK 分发，运行应用无需将动态 Qt 加到 PATH。

Release 标签为 qt/vX.Y.Z-rN，每次发布自增。重新使用同一 Qt 版本时可保留先前工具链生成的 SDK。分发前请核对选用的 Qt 及第三方组件许可，SDK 中的模块许可证目录不能替代应用的合规审查。

## SkiaSharp

保留 2ndLAB.SkiaSharp.Static 和 buildTransitive NativeAOT 集成，输出两个 7z 及一个 nupkg。手动输入上游版本时省略 v，留空获取最新稳定版。标签为 skiasharp/vX.Y.Z。SkiaSharp 3 搭配 Avalonia 12，[应用示例](https://github.com/peaceshi/Avalonia-NativeAOT-SingleFile)。

## 构建诊断

Qt 和 SkiaSharp 都在 Actions Summary 展示单目标报告和跨目标对比。总时长从工具链准备开始，到产物校验结束，不含排队、共享 Host Tools 准备和上传。失败时尽量保留已采集的数据，矩阵报告将缺少报告的目标标为 missing。

每个 `diagnostics-<target>` Artifact 包含以下数据，具体文件随阶段和构建类型而变。

- `environment.json` 和 `settings.json` 记录机器、工具版本和实际配置。
- `resources.csv` 每约 10 秒采样一次，覆盖机器 CPU、物理内存、提交量、分页、构建卷 I/O 和相关进程数量及工作集。`resources.json` 提供汇总。短阶段可能没有采样点，机器指标也包含其他进程。
- `timings.json` 记录阶段起止、状态、磁盘变化和阶段资源统计。`ninja-stats.json` 按成功完成的 Ninja 任务分析编译、PCH、归档、链接、并发及慢任务。并行任务的累计时间可以超过实际经过时间，失败链接耗时参考阶段记录。
- `artifact-sizes.json` 记录文件分布、逻辑大小及 Windows 报告的压缩后大小。`archive-benchmark.json` 记录压缩比、分卷数和吞吐量。`verification.json` 记录 Qt 下游 EXE 大小、PE 节原始字节数、COFF 符号记录大小（不含字符串表）、依赖和兼容选项。两种 MinGW 在 strip 可用时额外测量去符号副本，原始文件保持不变。
- `summary.json` 和 `report.md` 为单目标摘要。矩阵生成 `build-report` Artifact。发布时从 SDK Artifact 的摘要重新生成 `build-report.json` 和 `build-report.md`，详细采样数据仅保存在 Actions。

## 维护

- 入口位于 `.github/workflows`，通过 `package` 选择软件包，通过 `product` 设置构建步骤的显示名称。`_build.yml` 负责版本解析、构建矩阵、工具链安装和归档，`release.yml` 汇总发布。
- 每个包用 `packages/<name>/action.yml` 定义构建与验证步骤。公共工作流只把选中的清单复制到 `out/package-action` 后调用。引用仓库内的辅助脚本或 Action 时使用相对仓库根目录的路径。
- 新增 CMake 软件包时可复用 Windows 预设。需要 vcpkg 时由包提供自己的 manifest 和 triplet。SkiaSharp 继续使用 Nushell 与 GN。
- `packages/<name>/package.toml` 声明支持的目标。添加新软件包时补充源码解析、构建和验证逻辑，并加入 release.py 的可信入口列表。
- toolchains/registry.toml 定义源及文件匹配规则。scripts/resolve.py 负责版本选择，scripts/install.py 面向干净的 Windows 托管 Runner。
- 在仓库根目录运行 python -m unittest discover -s tests -v 和 actionlint。完整 SDK 测试需要 Windows Runner，建议先关闭 publish 验证。
