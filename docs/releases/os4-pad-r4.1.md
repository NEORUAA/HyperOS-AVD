# HyperOS Pad 4.0.100.1 · r4.1

适用于 **OS4.0.100.1.XBMCNXM / Android 17**。本次提供 r4.0 → r4.1 的直达增量，约 20 MiB。

- 修复从设置进入小米账号后，因「查找设备」服务不可用而闪退的问题。首次开机引导完成后，Core 会恢复账号页需要的状态查询组件。
- 更新至 KernelSU 3.3.2（32767）和 Core 22，随包提供内核模块、守护进程和管理器。

关闭当前实例，在 Installer 1.3.1 中选择「保数据升级」，再选 Pad r4.1。首次安装时，安装器会自动获取 r4.0 完整包和本次增量。启动完成后请再正常重启一次，让新模块生效。

[安装与恢复指南](https://github.com/NEORUAA/HyperOS-AVD/blob/pad-v0.1.3-a17-hyperos4-yingtian-r4.1/docs/installing.md)
