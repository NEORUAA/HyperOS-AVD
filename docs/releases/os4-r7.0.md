# HyperOS 4.0.100.1 · v0.2.6 · Apple Silicon · r7.0

基于小米 18 Pro（hongkong）官方 **OS4.0.100.1.XFRCNXM / Android 17** OTA 移植。

- 更新 Core 21 与 Apps 9，适配新底包的 Vulkan、Flutter 渲染、桌面手势和独立背屏。
- 推荐配置为 4 核、6 GiB 内存、32 GiB 存储。安装器中可调整这些配置。
- 全新安装和旧版升级都使用本页的完整包。已有用户关闭手机 AVD 后，在 Installer 1.3.1 的「保数据升级」中选中原来的 hongkong 实例，再选择 r7.0。

使用系统相机前，请启动 AVD，在实例目录运行下面的命令，再正常重启。相机适配支持虚拟场景预览和基础拍照。

```sh
HYPEROS_AVD_WORKSPACE="$PWD" python3 -B \
  versions/v0.2.6-a17-hyperos4-hongkong-r7.0/runtime/scripts/apply_app_compat.py \
  --feature oem-camera --enable
```

[安装、升级与恢复指南](https://github.com/NEORUAA/HyperOS-AVD/blob/main/docs/installing.md) · [Installer 1.3.1](https://github.com/NEORUAA/HyperOS-AVD/releases/tag/installer-v1.3.1)
