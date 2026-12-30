# BMC 诊断中心安装、升级与故障处理

## 在编译服务器安装

使用普通用户，在 Ubuntu 20.04、22.04 或 24.04 的 amd64 服务器解压发行包，进入 bmc-dashboard 目录。仅在受控内网开放，无登录认证。请先通过可信渠道核对压缩包 SHA256。安装使用系统 Python 3.8、3.10 或 3.12 和随包 wheels，无需 pip 联网。系统预装 python3、bash、dash、mawk、coreutils、openssl、openssh-client、iproute2、systemd、dbus-user-session。需有可用的 systemd 用户会话。退出后常驻需管理员配置 linger。以下 IP、端口用服务器实际值替换。

    ./dashboard verify
    ./dashboard check
    ./dashboard install IP PORT
    ./dashboard status

从 HTTPS 打开服务器地址和端口，核对证书指纹。首次打开不添加设备即可用离线分析。解析另需 bubblewrap、python3-pyelftools、可用的用户命名空间和与目标架构匹配的 GDB。若系统限制命名空间，请向管理员申请受控运行环境，勿关闭全局安全限制。中文 PDF 需 python3-gi、python3-gi-cairo、python3-cairo、gir1.2-pango-1.0 和中文字体，缺少时可下载 HTML 打印。

## 使用

在现场文件中打开解析向导，选一个 ELF Core 或单现场压缩包，按需选择同版本符号包和源码包。先核对架构、ABI、Build ID、缺失库和映射依据。仅有布局匹配时需人工确认版本。现场详情可切换解析版本、线程和栈帧，查看变量、寄存器、内存和反汇编。分析摘要提供信号线索，不能从一次快照确定死锁或原始故障位置。聚类结果按业务栈归组。关联现场使用已有记录，上传数据请核实设备与时间。报告可下载 PDF、HTML、TXT、JSON 或 ZIP。系统设置可选择跟随系统或固定主题。其他设备与采集操作见 README.md，工具链配置见 TOOLCHAINS.md。

## 升级和备份

停止提交新操作，确认没有采集、监控、传输、构建和调试任务。使用同一账户、原 IP 及端口，在新版发行包内执行下列命令。预留当前业务数据大小加运行目录和数据库副本的空间。

    ./dashboard upgrade IP PORT

升级先安装独立版本并自测，随后短暂停止网页，将数据库、设备密钥、TLS、配置、历史现场、内部工具链和分析文件备份到 ~/.local/share/bmc-backups/时间目录。校验摘要并使用私有副本预演数据库迁移。启动时自动补齐表和默认配置，已有配置沿用。健康检查失败时尝试恢复原服务单元，数据库不自动覆盖。请核对状态和历史数据。程序发行包、外部工程、外置 SDK 和浏览器偏好请另行保存。备份目录含敏感数据，权限 0700，未额外加密，仅限管理员，异机保存应使用加密存储。摘要仅检查完整性。仅恢复自己信任的备份。

    ./dashboard stop
    ./dashboard backup /绝对路径/新备份目录
    ./dashboard start
    ./dashboard verify-backup /绝对路径/新备份目录
    ./dashboard restore /绝对路径/新备份目录 /绝对路径/新演练目录

恢复演练只写入不存在的新目录，不启动服务。正式恢复先停服，保留现有 ~/.local/share/bmc-dashboard 整个目录和旧服务单元，在原绝对路径为空且目录不存在时运行 ./dashboard restore 备份目录，再使用匹配发行包执行 install。跨服务器需相同绝对数据路径，核对外部依赖、证书地址、计划任务和网络。恢复后启动前须确认允许恢复已有监控。服务端不自动清理旧版本、备份或 BMC 数据。

## 隔离验收与排障

在解压后的发行包目录运行 bash docker-verify.sh。首次构建需要联网获取 Ubuntu 基础镜像和系统依赖。已有匹配镜像时可用 bash docker-verify.sh --offline。逐个使用无外网、无主机目录挂载、只读根文件系统的临时容器执行 prepare、Web 自测、回环 HTTPS 和资源检查。容器保留供人工处置。不包含 systemd、宿主重启、真实设备、外置 GDB 或 PDF 测试。不要在生产数据目录运行 smoke.py。

- verify 失败时核对发行包完整性，勿绕过校验。缺少系统命令请先补齐操作系统依赖。
- 用户总线失败时使用正常登录会话，检查 systemctl --user status。端口冲突、证书过期或 IP 不匹配时检查 ./dashboard logs 和证书 SAN。已有密钥不可随意替换。
- 迁移预演失败时保留备份，检查磁盘、文件权限及 platform.json。恢复失败时保留失败目录并改用新的演练目录。
- 分析超时或无行号时核对调试器架构、符号来源、归档完整性与源码映射。不要向无关人员发送报告、密钥或数据库。

### 按服务登记原生调试配置

进程管理 → 选择进程 → 受控服务管理。查询按需执行，不启动轮询。平台手动填写的进程资料没有设备操作权限。网页无法上传控制脚本或指定命令。设备未登记时只能查看原因。

设备管理员将 service-manager.sh 作为 /usr/sbin/bmc-service-manager 安装，权限 0755。按 Linux comm 名登记 /etc/bmc-services/<名称>/control，名称限字母、数字、下划线、点和短横线，首字符不可为点或短横线。只登记拥有唯一实例、可同步启停、可独立恢复的服务。程序、注册目录、关联文件和所有父目录必须由设备管理员控制，普通用户不可写。接口通过已信任的 SSH 调用，不开放新端口。/run 必须可创建临时锁目录。

已有原生管理器可以实现两个固定调用。control status 输出一行 normal PID 0 或 mleak PID PORT。control restart 目标模式 旧PID 旧模式 必须再次确认实例，执行同步切换，返回前确保新服务已就绪。模式仅 normal 和 mleak。设备端通过 /proc 复核进程名和启动时刻。

提供 profile-pair.sh 作为 control 的可执行文件副本，适用于已有原始、内置 mleak 两套服务入口的设备。同目录 normal 与 mleak 是管理员部署的固定服务入口，分别接受 start 和 stop，启动成功时维护对应的 normal.pid 或 mleak.pid，停止成功时清空相应 PID 文件。port 保存调试服务端口数字。配置文件均为单行并以换行结束。仅切换已有服务，原始配置文件保持不变。两份 PID 同时存在、实例不符或停止未完成时不会启动第二份。停止后启动失败可能使服务离线，需从设备管理端恢复，网页不会自动重试。原始配置恢复只适用于此方式管理的服务，无法接管临时脚本。

管理密钥由平台管理员在数据目录 service.key 配置，文件仅运行账号可读写，内容为随机生成的 32–128 位 Base64URL 无填充字符串。未配置时禁用写入。仅使用可信 HTTPS，密钥不在网页保存。执行结果记入 inventory.db 的 service_audit，未取得有效回执时记录 unknown。调试端口须在平台允许列表内才能核验统计，设备报告的模式与统计核验分别显示。
