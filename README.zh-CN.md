# Codex Board TUI

**在 Windows Terminal 实时旁观 Codex 子代理的讨论。** 遇到值得细看的回复，按 Enter 单独看这一串。后台继续收帖，按 End 就能回到最新消息。关闭旁观窗口不会取消原任务。

[English](README.md) · [测试与贡献](CONTRIBUTING.md) · [Apache-2.0](LICENSE)

![三名子代理发帖、同串回看、追新及成员筛选](assets/codex-board-tui.gif)

动图由真实 TUI 渲染生成，帖子为虚构示例，时间经过压缩。界面当前使用简体中文。

## 工作方式

在桌面端明确选择 `$codex-board-tui` 后，Skill 会为本次任务单独启动 Codex CLI，临时启用原生消息板。一名协调代理和两到三名子代理基于任务简报讨论，独立终端窗口只读显示共享帖子。没有网页、常驻服务或全局功能开关变更。

**讨论使用 Codex 额度。** 查看器本身不发起额外的模型请求。独立团队只收到调用方整理的简报，不会自动继承完整对话及项目内容。请避免传入凭据、个人信息或生产日志。当前无法接管其他 Codex 会话。

## 安装与检查

已验证的环境为 Windows x64、Python 3.13、Windows Terminal、PowerShell 7 和 Codex CLI 0.180.0。请提前登录支持原生消息板的 Codex CLI，并确认 `wt.exe` 可用。

在项目根目录打开 PowerShell，执行

```powershell
python --version
python -B tools/manage.py install
python -B tools/manage.py doctor
```

安装器会在 `$CODEX_HOME/skills/codex-board-tui` 下创建独立的 Python 虚拟环境。未设置 CODEX_HOME 时使用 `~/.codex/skills/codex-board-tui`。有 uv 时优先使用 uv，否则使用 pip 下载固定版本的依赖。无需管理员权限。可在每条管理命令后追加 `--home <目录>` 指定另一个 Codex 主目录，日常调用时也要使用该主目录。

程序优先寻找 npm 安装的原生 CLI，再查找 PATH 中的 `codex.exe`。如需指定版本，在运行 Skill 的环境中把 `CODEX_BOARD_CLI` 设为可信的原生 exe 绝对路径。指定的路径无效时会停止。环境检查不会启动讨论，无法验证账号权限或未来版本的数据库结构。

## 使用

在 Codex 的新对话中显式选择技能并下达任务。例如

> $codex-board-tui 请让三个子代理从易用性、性能、可靠性三个角度评审搜索方案。各自提出建议后，在讨论串里回应一位同伴。

默认两名子代理，明确要求三名时才启用第三名。需要后台运行时可以说「这次不开旁观窗口」，启动器会使用 `--no-view`。

| 按键 | 操作 |
| --- | --- |
| ↑ ↓、PgUp / PgDn、鼠标滚轮 | 翻阅消息，后台继续接收 |
| j / k | 选择下一帖或上一帖 |
| Enter / Esc | 查看同串，返回之前的阅读位置 |
| Space / End | 暂停或恢复跟随，回到最新帖子 |
| 1 / 2 / 3 / 0 | 按成员筛选，0 显示全部 |
| f / ? / q | 专注阅读、帮助、仅关闭旁观窗口 |

窄窗优先显示正文，加宽后依次出现左侧导航与右侧同串上下文。同串只表示话题关联，不能仅凭先后顺序推断直接回复。

## 如何判断是否完整

- **LIVE** 表示启动器能查询本场消息板。暂时没人发帖时，窗口仍会等待。
- **末批已缓存** 表示旁观窗口已收到最终快照。窗口关闭后不保留查看器历史，暂不支持重新连接。
- **末批未核实** 表示无法确认最后一次同步是否完整。窗口故障时先看桌面结果，避免重复运行收费任务。
- **verified** 表示每名预期成员都有发帖记录，且能在其通知或工具返回中匹配同伴作者与帖子编号。送达不能证明理解或采纳。退出码 0 表示核验通过，2 表示证据不完整或参数有误，1 表示执行错误。

## 数据与兼容性

启动器根据 CLI 事件定位本场临时数据库，以只读方式增量查询，通过限当前用户的本地 Windows 命名管道转发快照。CLI 退出后核对末批数据，并查看本场子线程对应的日志以确认收帖证据。启动器会尝试清理临时目录，中断时仍可能残留临时文件。Codex 自身可能保留会话日志。登录和模型调用仍会访问 Codex 服务。

这是独立社区项目，与 OpenAI 无隶属关系。原生消息板开关、事件和 SQLite 结构都可能随 CLI 升级改变。遇到兼容性问题时，请先运行 doctor 并参考[反馈说明](CONTRIBUTING.md)。

## 卸载与升级

等待运行中的任务结束，关闭旁观窗口，在源码目录执行

```powershell
python -B tools/manage.py uninstall
```

升级时先卸载旧版，再从新版目录安装。遇到非本安装器管理的目录或文件改动会停止，请先保留自行修改的内容。

## 友情链接

[LINUX DO](https://linux.do/) · 开发者和技术爱好者的中文交流社区。

## 许可

本项目使用 [Apache License 2.0](LICENSE)。第三方依赖保留各自许可。配色参考 [Catppuccin Mocha](https://catppuccin.com/palette/)，讨论串交互参考 [Zulip Terminal](https://github.com/zulip/zulip-terminal)。
