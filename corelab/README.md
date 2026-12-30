# CoreLab 独立 Core 测试工具

在 Linux 编译服务器生成可复现的 Core + 符号包，单独运行，无需诊断中心、BMC、业务代码、网络或 sudo。已验证 Ubuntu 20.04 x86_64、GCC、GDB 9.2。依赖 Python 3.8+、pyelftools、GCC、glibc 开发头文件、支持 Python 的 GDB、bubblewrap 和可用的非特权用户命名空间。额外测试包需要 binutils 的 strip。工作目录须允许执行编译产物。

## 运行

在解包后的 corelab 目录选择一条命令。每次均新建私有子目录，第一行打印绝对路径，成功退出码为 0。每次会保留原始 Core 及解包回放副本，建议预留至少 512 MiB。

```sh
python3 corelab.py
python3 corelab.py --case segv --threads 5 --opt 2 --variants
python3 corelab.py --case abort --threads 1 --opt 0 --out ./samples
python3 corelab.py --case fpe --threads 3 --opt 1
```

默认 segv 在测试库访问自身不可访问的匿名页，产生 SIGSEGV。abort 调用 abort()，产生 SIGABRT。fpe 在 x86 上整数除零，其他架构代码使用 raise(SIGFPE)。线程总数含主线程，允许 1～16，工作线程经同步屏障等待。优化可选 0、1、2。仅验证本机原生 x86_64，未实现 QEMU 或跨架构运行。

## 结果

- core.tar.gz 仅包含一份 ELF Core。rootfs_symbol.tgz 保存同次构建的程序、动态库、映射的系统库及运行库别名，不含源码。可将两者分别交给解析器。
- --variants 额外生成 symbols-stripped.tgz 和 symbols-wrong-arch.tgz。前者裁剪测试程序和库，后者把它们的架构字段改为 EM_NONE，专测拒绝路径，禁止执行。不代表真实的另一版固件。
- result.json 记录预期信号、线程、实际映射和检查结果。capture.log、replay.log 保留 GDB 证据。进入结果目录执行 sha256sum -c SHA256SUMS。检查失败时查看对应日志，失败前可能尚未生成摘要。
- 在源码目录执行 python3 test.py 跑三组隔离回归。原始文件与测试目录保留，不自动清理。

## 测试范围

GDB 在故障信号处停止自建进程并执行 generate-core-file，随后结束该测试进程。仅测试进程设置自身 coredump_filter，保留文件映射段。不会更改全局 core_pattern、附加现有 PID 或向网页提交数据。该方式验证故障现场与解析能力，不能证明内核、Apport、业务启动限制或设备归档链路能自动落盘。

第二次 GDB 只读加载两份解包结果，检查信号、main → dispatch → test_crash、fault.c 行号、线程数、marker = 123456、record.id = 731 和 record.value = 123456。源码不挂载，日志可能提示找不到 fault.c，仍能从 DWARF 读出行号。个别优化变量不可用属正常现象。隔离失败时直接停止，排查权限或命名空间条件，不降级到直接运行故障程序。
