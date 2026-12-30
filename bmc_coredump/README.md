# BMC CoreDump 被动收集

在 Linux 主机安装 Python 3.8+、pyelftools、OpenSSH 客户端和支持目标架构的 GDB。板端需有 sh、test、stat -L -c 和 cat。提前核实 SSH 主机密钥，建议使用 SSH 配置别名和密钥或连接复用，每份文件会建立多次连接。

在有充足空间的私有目录运行，指定一个已写完、未压缩的 ELF core。将示例路径换成实际路径。

```sh
./bmc_coredump collect root@BMC_IP --core /tmp/core.1234 --gdb /usr/bin/gdb-multiarch
```

优先使用 gdb-multiarch，同架构可自动使用 gdb。按 AT_ENTRY 与 NT_FILE 推断主程序，按文件名筛选 .so 和加载器。无法识别时追加 --exe /usr/bin/demo 和多个 --lib /path/to/library。特殊命名映射可能漏收。只从可信设备收集可信文件，core 和调用栈可能包含敏感数据。

当前目录生成 CoreDump_* 目录和同名 tar.gz。analysis/report.md 为摘要，analysis/gdb.txt 包含寄存器、共享库和线程栈。manifest.json 记录映射和缺项。解包后进入目录执行 sha256sum -c SHA256SUMS。退出码 0 表示完成，2 表示已归档但存在警告或缺项，1 表示失败。失败时保留现场和可能的 .partial 文件。

收集的是板端当前文件，传输前后核对大小、时间和 inode，无法证明与崩溃时版本一致。指定 --project 后可比对采集文件与工程符号的 Build ID。固件升级、库替换或缺少调试符号时，栈和源码定位可能不完整。此版本不监控目录、不更改板端配置。

本地回归执行 bash test.sh，需要 gcc、原生 GDB 及 ptrace 权限，模拟 SSH 并保留临时目录。

## 自动匹配本地符号

在 collect 命令后追加 --project /path/to/workspace。离线复查用解包后的目录，生成新目录和新压缩包，保留原件。

```sh
./bmc_coredump analyze /path/to/CoreDump_xxx --project /path/to/workspace --gdb /path/to/gdb-multiarch
```

可重复指定 --project，优先选小范围的构建目录以缩短扫描时间。递归检查同名文件、.debug、.dbg、_unstripped、.unstripped、.elf 以及 GNU Build ID 调试文件名，跳过符号链接和 node_modules 等目录。默认要求采集 ELF 与本地符号的 Build ID、架构和入口一致，优先 DWARF，并将匹配文件复制到结果包。仅使用可信工程。复制的符号可能包含本地源码路径。离线重跑需重新指定工程。

当主程序两侧均无 Build ID 时，仅列出可执行节内容和分配节布局相同的候选。显式追加 --allow-code-match 可用其符号进行辅助诊断，仍使用采集的可执行文件。此模式无法保证数据、源码和固件版本一致。查看 manifest.json 和 analysis/gdb.txt 确认实际效果，DWARF 可能仅覆盖部分函数。符号与采集文件匹配不能证明崩溃时版本。

## BusyBox 一键源码级解析

使用可信且已经完成构建的 兼容工程。参数 --rebuild 接受工程根目录或 workspace，与 --project 互斥。它会执行本地工具链及构建记录中的参数，不能用于不可信工程。先准备支持 ARM 的 GDB，若 gdb-multiarch 在 PATH 中可省略 --gdb。

```sh
./bmc_coredump analyze /path/to/CoreDump_xxx --rebuild /path/to/firmware --gdb /path/to/gdb-multiarch
./bmc_coredump collect root@BMC_IP --core /tmp/core --rebuild /path/to/firmware --gdb /path/to/gdb-multiarch
```

适配 BusyBox 1.21.1 的 shell、kill 和 applet 入口。读取 Build/busybox/busybox 中 .cmd、busybox_unstripped.out 和原目标文件，给 shell/ash.c、procps/kill.c、libbb/appletlib.c 追加 -g，在本次输出的 rebuild 目录创建新对象、静态库和 ELF。其余 BusyBox 对象沿用本地构建。其他 SPX 应用和库按下节处理。

校验采集 ELF 和新 ELF 的架构、入口、Build ID（允许双方均无）、分配节布局和内容。只容许 .rodata 中特定 BusyBox CST 编译时间字符串变化。无 ID 时属于候选符号，不能证明固件同版。失败后保留日志并回退原始解析，返回 2。成功时将符号链接到 symbols/main.elf，GDB 仍以采集程序为主文件，输出线程栈和第 1 帧的源码及局部变量。优化变量可能不可用。请保护压缩包，其中包含内存、编译参数、源码摘录与重编产物。

回归命令为 bash test_rebuild.sh 原始解包目录 工程目录 GDB绝对路径。针对 2026-12-25 的 23511 样本，检查正例和修改机器码副本的拒绝路径。测试会在当前目录保留独立结果。

## 标准 SPX 应用与共享库

collect 和 analyze 使用同一个 --rebuild 工程路径。工具从 core 的 AT_ENTRY 与 NT_FILE 识别程序和映射文件，按 Build/.build 下实际输出、Makefile 的 TARGET 或 LIBRARY_NAME 和 spx/INFO 版本匹配源码包，记录 workspace/source 对应的源码目录。面向已完成构建的 ARM AST2600 ArcherCity 工程，支持使用 Rules.make.apps、Rules.make.libs 且源文件位于 data 顶层的标准包。自定义规则、缺少产物或源码、复杂子目录和系统库可能无法重编。

临时目录 spx-debug-* 中复制源码并执行可信 Makefile，追加 -g 并关闭 strip，保留原优化设置。构建日志保留临时路径，不自动清理。仅在架构、入口、Build ID（可均缺失）、分配节布局和内容一致时提供 DWARF。库根据 NT_FILE 的零偏移映射和首个 LOAD 段计算加载偏移，缺失或多义时跳过加载并警告。未匹配的库在清单标记，仍保留原始 ELF。校验对象是采集的文件，无法保证与崩溃时完全同版。查看 manifest.json、rebuild 下各包日志及 analysis/gdb.txt。

没有 core 时，可直接验证本地 ImageTree 文件。首个参数为 ELF 路径，--lib 可重复传入本地 ELF。输出 Symbols_* 目录和清单，无需运行目标程序。

```sh
P=/path/to/firmware
I="$P/workspace/Build/output/ImageTree/usr/local"
./bmc_coredump build-symbols "$I/bin/IPMIMain" --rebuild "$P" --lib "$I/bin/MCTPMain" --lib "$I/lib/libmctp.so.13.5.0"
```

bash test_spx.sh 工程目录 GDB路径 检查五个本地 ELF。python3 test_arm.py 工程目录 GDB路径 构造带指定 PC 的最小 ARM core，验证主程序识别和库地址重定位。合成样本不具备真实运行现场。
