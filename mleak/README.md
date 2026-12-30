# mleak 内存泄漏监控工具

`mleak` 用于排查进程堆内存增长，记录未释放块的分配大小、时间、调用函数、所属模块和线程归因，并通过 Web 页面/API 实时查看。

Web 服务使用固定容量 `poll` 状态机，慢客户端不会阻塞其他客户端；分配记录同时保留原始分配点和最后一次成功 `realloc` 点，并记录对应的 TID/线程名。

未释放字节包含正常持有的缓存和常驻对象，不能单独证明泄漏。内存净增长速率按本进程最近最多 7 个样本的字节差和实际时间差计算，负值表示净释放。重启或 fork 后历史仍可查看，当前进程不足两个样本或时间未递增时显示短横线。历史 API 新增 `session_count`，保留原有字段名。

工具只在 `SIGUSR1` 为默认处理方式时安装报告回调。业务已有处理器或忽略该信号时保留业务设置。已跟踪块的 `malloc_usable_size` 按请求大小保守返回，未跟踪块转给底层分配器（若支持）。可用 `sh tests/run_safety.sh` 执行启动、信号、容量和历史写失败回归，使用 `node tests/regression_rate.js` 验证速率。

页面提供四个报表风格单轴趋势图：

- 最近 1 小时未释放字节：每 10 秒采样；
- 最近 1 小时 RSS：每 10 秒采样；
- 最近 3 天未释放字节：每 1 分钟聚合；
- 最近 3 天 RSS：每 1 分钟聚合。

每张图使用白色绘图区、横向网格、中文 Y 轴标题、竖排时间标签、底部“时间”标题和右侧图例，避免双轴误读。历史数据写入文件，进程重启后自动加载。可用 `MLEAK_HISTORY_FILE` 指定路径，默认按端口写入 `/conf/mleak/history_<port>.json`。可用 `MLEAK_WEB_SAMPLE_INTERVAL_SEC` 和 `MLEAK_WEB_LONG_INTERVAL_SEC` 覆盖采样周期。

## 快速构建

所有库、对象、demo 二进制和模块都输出到 `build/`，源码根目录保持整洁。

推荐使用统一编译脚本：

```sh
./build.sh host
```

等价的 Makefile 命令：

```sh
make CC=gcc
```

构建多模块验证 demo：

```sh
./build.sh host ultra_app ultra_modules
```

产物位置：

```text
build/host/lib/libmleak.so
build/host/lib/libmleak.a
build/host/bin/*
build/host/modules/*.so
```

## 编译脚本

`build.sh` 支持本机、ARM 动态库和编译期 wrap 静态库：

```sh
./build.sh host          # 本机完整构建
./build.sh arm           # ARM 完整构建
./build.sh arm-lib       # 只构建 ARM libmleak.so / libmleak.a
./build.sh arm-ci        # 构建 ARM 编译期 wrap 版 libmleak.a
./build.sh clean host    # 只清理本机产物
./build.sh clean arm     # 只清理 ARM 产物
./build.sh clean arm-ci  # 只清理 ARM wrap 静态库
./build.sh clean all     # 清理所有构建目录
./build.sh info          # 查看编译器和输出目录
```

ARM 编译器默认路径：

```text
/tmp/armcc/arm-soft-linux-gnueabi/bin/arm-soft-linux-gnueabi-gcc
```

如需覆盖：

```sh
ARM_CC=/path/to/arm-soft-linux-gnueabi-gcc ./build.sh arm
```

ARM 产物位置：

```text
build/arm/lib/libmleak.so
build/arm/lib/libmleak.a
build/arm/bin/*
build/arm/modules/*.so
```

编译期 wrap 静态库位置：

```text
build/arm_ci/lib/libmleak.a
```

## 快速使用

对本机目标程序开启 Web 监控：

```sh
LD_PRELOAD=$PWD/build/host/lib/libmleak.so \
MLEAK_WEB=1 \
MLEAK_WEB_ADDR=0.0.0.0 \
MLEAK_WEB_PORT=18080 \
MLEAK_QUIET=1 \
./target_program
```

浏览器访问：

```text
http://<device-ip>:18080/
```

默认监听 `0.0.0.0`，如需仅本机访问，设置 `MLEAK_WEB_ADDR=127.0.0.1`。调试页面无鉴权，请只在受控网络使用。

## 常用验证 demo

周期泄漏：

```sh
LD_PRELOAD=$PWD/build/host/lib/libmleak.so \
MLEAK_WEB=1 MLEAK_WEB_PORT=18092 MLEAK_QUIET=1 \
./build/host/bin/leaky_forever 3 1024
```

多层调用链：

```sh
LD_PRELOAD=$PWD/build/host/lib/libmleak.so \
MLEAK_WEB=1 MLEAK_WEB_PORT=18093 MLEAK_QUIET=1 \
./build/host/bin/complex_leak 300 4096
```

多模块 dlopen 场景：

```sh
ULTRA_MODULE_DIR=$PWD/build/host/modules \
LD_PRELOAD=$PWD/build/host/lib/libmleak.so \
MLEAK_WEB=1 MLEAK_WEB_PORT=18094 MLEAK_QUIET=1 \
./build/host/bin/ultra_complex_leak 300 4096
```

## 性能优化

当前版本做了低风险热路径优化，不改变 API 字段和页面主结构：

- `malloc` 热路径从两次全局锁压缩为一次主临界区；
- 块头初始化和 `time(NULL)` 移出全局锁；
- `/api/blocks` 快照改为锁外分配、一次链表遍历；
- hash 加入高位折叠，改善大对齐地址分布；
- hash 扩容不再重复扫描全表；
- 簇尾墓碑直接回收，减少探测链增长；
- 符号解析加入固定大小缓存，减少重复 `dladdr()`；
- 原始分配点和最后重分配点相同时复用符号解析结果；
- 专项 fork 用例通过 PID 文件精确清理子进程，不使用进程名匹配；
- `realloc` 双归因字段和页面语义保持不变。

## 回归测试

```sh
./run_tests.sh
./run_web_test.sh
./run_review_regression.sh
```

## 地址转源码

```sh
./mleak_symbolize.sh ./target_program 0x1234
```

## 文档

完整使用说明、环境变量、Web API、BMC wrapper 注入、编译期 wrap、清理和打包方法见：

```text
docs/使用说明_20261216.md
```

页面结果看不懂时，先看小白解读指南：

```text
docs/页面结果小白解读指南_20261217.md
```

## 注意事项

- `LD_PRELOAD` 只适用于动态链接程序。
- 编译期接入使用 `libmleak.a` + `-Wl,--wrap=...`，详见 `docs/使用说明_20261216.md`。
- 不要直接注入 IPMIMain；实测会触发 SIGSEGV 和 respawn 风暴。
- 排查自定义内存池程序时，可设置 `MLEAK_UNTRACKED_FREE=ignore` 进入诊断模式：
  - `pass`：默认，未追踪指针仍交给 libc `free`；
  - `ignore`：忽略未追踪/池内指针释放，并记录 `caller/module/offset`；
  - `abort`：打印日志后 `abort()`。
- `ignore` 会故意不释放这些指针以避免 `free(): invalid pointer`，只适合短时诊断。
- 清理测试进程只按精确 PID `kill`，不要使用 `pkill -f`。
- 本工具用于问题定位，不建议长期挂在生产业务上。
