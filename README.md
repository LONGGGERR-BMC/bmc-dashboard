# BMC 诊断中心开发包

- bmc_coredump/web 是诊断中心。Python 服务入口为 server.py，前端在 static/，完整操作手册在 static/help/。
- bmc_coredump 目录下是命令行采集和解析工具及其测试。部署时安装器会从这里复制 corekit 所需的四个文件。
- mleak 提供独立的 C 库、头文件、Makefile、示例及测试。诊断中心需要时在站点配置中指定此目录。
- corelab 是独立的 CoreDump 测试工具，不随 Web 服务启动。

## 核对与重新打包

在开发包根目录执行以下命令。离线依赖已随包提供，Ubuntu amd64 及系统依赖要求见 bmc_coredump/web/README.md。

```sh
sha256sum -c SOURCE.sha256
cd bmc_coredump/web
./dashboard verify
./dashboard pack
```

修改部署文件后，先核对 deploy.py 中的 FILES 清单和改动范围，确认内容可信后重新生成校验清单。

```sh
python3 -B -c 'import deploy; deploy.Path("SHA256SUMS").write_text(deploy.manifest())'
```

本包保留离线 Python 依赖、帮助文档和脱敏截图。未收录运行数据库、设备配置、私钥、日志、构建缓存、BMC 固件工程或交叉编译 SDK。独立示例 ultra_complex_leak.c 的本机目录已替换为相对路径 build/host/modules，在 mleak 目录下运行该示例。
