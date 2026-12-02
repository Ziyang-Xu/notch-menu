# 刘海菜单 · NotchMenu

带刘海的 MacBook 菜单栏太短，图标一多就会被系统直接隐藏，而且你找不到它们去了哪里。刘海菜单把**所有菜单栏图标**放进刘海下方的一个面板里，被挡住的排在最前面，点一下就能打开它的菜单。

On a MacBook with a notch, menu-bar icons that don't fit are silently hidden. NotchMenu lists every menu-bar item, hidden ones first, in a panel under the notch; click one to open its menu.

## 用法

- **打开面板**：把鼠标移到刘海上停一下，或者按 `⌃⌥M`。
- 面板里分两组：「被刘海挡住的图标」和「菜单栏上可见的图标」，每项显示应用图标和名字。
- **点一项**就会打开那个图标的菜单。被挡住的图标，菜单会出现在屏幕左上角，因为它在菜单栏上没有位置。
- **关闭**：鼠标移开、点别处或者按 `Esc`。
- 面板底部可以设置开机启动，或者退出。

刘海菜单**自己没有菜单栏图标**（它的图标也会被挡住），也不显示在 Dock 里。没有刘海的 Mac 上，鼠标停在菜单栏正中间顶部即可。

## 和 Bartender / Ice 的区别

| | 刘海菜单 | Bartender / Ice |
|---|---|---|
| 原理 | 通过辅助功能接口列出并「按下」菜单栏项 | 给图标截图，挪动图标位置 |
| 权限 | 只要「辅助功能」 | 「辅助功能」+「屏幕录制」 |
| 面板里显示 | 应用的图标和名字 | 菜单栏图标本身的样子 |
| 隐藏图标的菜单位置 | 屏幕左上角 | 图标下方 |
| 调整图标顺序 / 主动隐藏图标 | 不支持（请用 系统设置 → 菜单栏，或按住 ⌘ 拖动） | 支持 |

## 安装

需要 macOS 13 及以上、Python 3.12 和 [uv](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/Ziyang-Xu/notch-menu
cd notch-menu
tools/install_app.sh          # 生成 ~/Applications/刘海菜单.app，并设为开机启动
open ~/Applications/刘海菜单.app
```

第一次运行时，在「系统设置 → 隐私与安全性 → 辅助功能」里允许「刘海菜单」。

不安装也可以直接运行：`uv run notchmenu`。

## 实现

`notchmenu/app.py` 一个文件，使用 PyObjC：

- **列出图标**：读取每个应用的辅助功能属性 `AXExtrasMenuBar`，得到它的菜单栏项和位置。位置为 −1，或者位于刘海左侧，就表示被隐藏了。
- **找全进程**：除了系统登记的应用，也会检查看起来像应用的进程，比如通过启动脚本交给 Python 运行的应用，它们不在系统的应用列表里。
- **后台刷新**：列表每 3 秒在后台刷新一次，面板总是立刻打开。不响应的应用每 30 秒才重试一次。
- **打开菜单**：点击时对该项执行 `AXPress`，放在后台线程里，因为打开的菜单会一直占住这次调用，直到菜单关闭。
