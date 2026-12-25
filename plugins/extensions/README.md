# 本地扩展目录

每个扩展独占一个与 ID 同名的目录，内含 `plugin.json`、`plugin.py`。参考[可复制的模板](../../src/zhuangfy/builtin_plugins/templates/example.hello)与[SDK v1 指南](../../docs/development/plugin-sdk-v1.md)。

`springsreturn plugins list --extensions ./plugins/extensions --json` 只检查清单。执行扩展还要提供 `--config`，逐项启用、绑定规范目录并授权。政策文件和任何私有数据请放在仓库外。可信 Python 代码能使用当前进程的权限，加载前须审阅源码。

桌面直聊可以加载明确批准的只读工具。复制[文字统计示例](../../src/zhuangfy/builtin_plugins/templates/example.stats)，按 [SDK 指南](../../docs/development/plugin-sdk-v1.md#为桌面主会话添加工具)生成本地 `direct/tools.json`，重启后在「插件管理」核对。只复制文件不会启用。旧 QQ 工具和授权不会自动迁入。庄方宜 Skill 继续作为独立的角色资料来源。
