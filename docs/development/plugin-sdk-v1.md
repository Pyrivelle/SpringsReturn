# SpringsReturn 插件 SDK v1

面向 Python 3.12。插件只导入 `zhuangfy.sdk` 和自身依赖。宿主在同一 Python 进程执行受信代码。先审阅插件和依赖，再决定是否启用。清单授权只约束宿主提供的接口，无法限制 Python 直接读写文件、访问网络或调用系统 API。宿主不会自动安装依赖。

## 五分钟试用

在已安装本项目的 Python 3.12 环境打开 PowerShell。`python` 和 `springsreturn` 应来自同一环境。使用源码时也可以用 `.\SpringsReturn.cmd` 代替 `springsreturn`。

```powershell
springsreturn host check --profile demo
```

预期看到 `pong, observed=2, unhandled, tasks=0`。下面的命令在全新的临时目录复制随包提供的模板，生成独立策略，启动一个只有本地问候命令的控制台。它不修改项目文件或桌面授权。

```powershell
$work = Join-Path ([IO.Path]::GetTempPath()) ("springs-demo-" + [guid]::NewGuid().ToString("N"))
$ext = Join-Path $work "extensions"
New-Item -ItemType Directory -Path $ext -Force | Out-Null
$template = python -c "from pathlib import Path; import zhuangfy; print(Path(zhuangfy.__file__).parent / 'builtin_plugins/templates/example.hello')"
Copy-Item -LiteralPath $template -Destination $ext -Recurse
$folder = Join-Path $ext "example.hello"
$canonical = python -c "import sys; from pathlib import Path; print(Path(sys.argv[1]).resolve(strict=True))" $folder
$config = Join-Path $work "host.json"
$policy = @{
    plugins = @{
        "example.hello" = @{
            enabled = $true
            trusted_source = $canonical
            grants = @("command.register")
            settings = @{ greeting = "hello from SDK" }
        }
    }
}
[IO.File]::WriteAllText($config, ($policy | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
springsreturn plugins list --config $config --extensions $ext --json
springsreturn host console --config $config --extensions $ext
```

在控制台输入 `/hello`，得到 `hello from SDK`。输入 `/quit` 退出。把上面策略中的 `enabled` 改为 `$false`，重新写入 JSON 并重启控制台，`/hello` 应显示未处理。以后也可以用 [plugins/extensions](../../plugins/extensions/README.md) 作为显式扩展根目录，记得同步修改 `trusted_source`。策略文件留在仓库外。

## 两个完整文件

对应[随包模板](../../src/zhuangfy/builtin_plugins/templates/example.hello)。也可以自行在扩展根下建立 `example.hello` 文件夹，写入下面两个 UTF-8 文件，然后使用前面的授权配置。

### `example.hello/plugin.json`

```json
{
  "manifest_version": 1,
  "id": "example.hello",
  "name": "本地问候",
  "version": "1.0.0",
  "sdk_version": 1,
  "entry": "plugin.py",
  "requires": [],
  "permissions": [
    "command.register"
  ],
  "components": [
    {
      "kind": "command",
      "name": "hello"
    }
  ]
}
```

### `example.hello/plugin.py`

```python
"""Copy this directory as a unit. No private host imports."""
from zhuangfy.sdk import CommandResult, PluginContext, Request


class Hello:
    def register(self, ctx: PluginContext):
        self.greeting = ctx.settings.get("greeting", "hello")
        ctx.commands.register("hello", self.hello)

    async def start(self):
        pass

    async def hello(self, request: Request) -> CommandResult:
        return CommandResult(text=self.greeting)

    async def stop(self):
        pass


def create_plugin():
    return Hello()
```

## 声明和授权

- 清单最大 16 KiB，宿主配置文件最大 64 KiB。重复 JSON 键、错误类型、未知字段、重复声明、路径越界和符号链接或 Windows 目录联接都会被拒绝。入口固定为 `plugin.py` 和同步工厂 `create_plugin()`。`manifest_version` 与 `sdk_version` 必须是整数 1。`version` 用于显示和诊断。
- 目录名与 `id` 完全相同。ID、组件名和依赖 ID 最长 80 个字符，使用小写字母开头，符合 `[a-z][a-z0-9_]*(?:[.-][a-z0-9_]+)*`。`requires` 是插件 ID 列表。按依赖分层启动，同层按 ID 排序。
- `--profile` 和 `--config` 二选一。默认 `empty` 不扫描外部目录。`--config` 读取指定文件、检查内置清单，只在提供 `--extensions` 时检查本地扩展。配置中的 `plugins` 按 ID 保存规则。`enabled` 默认关闭，`grants` 默认空。清单请求的权限必须全部在授权内，多给的权限不会变成清单未申请的能力。
- `trusted_source` 对随包插件填写 `builtin`，对外部插件填写其自身目录的规范绝对路径，不能只填扩展根。与内置插件同 ID 的外部目录不会继承信任。ID 冲突会阻断双方和依赖方。重名组件不会覆盖已经发布的组件。
- `settings` 仅作为该插件自己的只读 JSON 快照提供。`sources` 默认 `["console"]`，`scopes` 默认 `["private"]`，也可包括 `"group"`。`require_identity` 默认 `false`。只有受信入口可以绑定已验证身份。来源字符串、正文和用户名不能自行证明身份。
- 根配置 `engine` 选择一个声明了 `behavior` 的插件 ID。未选择时认知插件不激活，配置歧义时拒绝普通输入，独立命令仍可用。`tools_enabled` 默认 `false`。完整例子见[演示](../../src/zhuangfy/builtin_plugins/profiles/demo.json)配置与[直聊装配](../../src/zhuangfy/application/direct.py)。

## 组件接口

一个插件可注册多个组件。`register(ctx)` 只能同步注册清单中列出的异步回调，实际集合必须和清单一致。组件键是 `(kind, name)`。同一插件至多声明一个认知引擎。

| 清单 kind | 接口 | 声明与授权 | 异步回调 |
| --- | --- | --- | --- |
| `command` | `ctx.commands.register(name, handler)` | `command.register` | `Request → CommandResult(text)`，按首个词 `/name` 精确匹配 |
| `event` | `ctx.events.register(name, handler)` | `event.subscribe` | `Event → None`，接收获准的只读事件，返回值不作为回复 |
| `behavior` | `ctx.engines.register(name, handler)` | `behavior.register` | `Request → EngineResult`，只处理命令未消费的普通输入 |
| `adapter`（仅内置） | `BuiltinContext.adapters.register(name, handler)` | `adapter.register` | 由可信入口调用的异步适配器，外部扩展不能声明此权限 |
| `tool` | `ctx.tools.register(name, handler)` | `tool.register` | `Request → CommandResult(text)`，通过 `request.arguments` 读取参数 |

`Event` 有 `event_id`、`kind`、`source`、`session_id`、`trace_id`、`payload`。消息在 `payload["text"]`。`Request` 包含 `event`、`scope`、`session_key`、`tools`、`arguments`。只有认知回调获得非空的不透明会话键，只有工具回调收到工具参数。事件、配置和参数中的对象为只读映射，数组为元组。公开插件接口不提供原始身份、模型凭据、投递回执接口或宿主对象。

直聊的内置适配器由应用侧使用 `Host.run_adapter(plugin_id, name, request)` 调用。设备、连接和投递操作仅从这一侧进入，不能由聊天命令或模型工具触发。只接受来源为内置且显式获准的组件，外部清单声明 `adapter.register` 时会在导入前被拒绝。应用传入的请求及三类内置入口见[桌面直聊](../architecture/direct-chat.md)。

`EngineResult("reply", text, finish)` 要求非空草稿和同步 `finish(accepted: bool) -> bool` 回调。回调只在本轮被入口结算或宿主放弃时执行，成功确认才提交历史。`EngineResult("wait")` 与 `EngineResult("stop")` 不带回调。示例见[直聊引擎](../../src/zhuangfy/builtin_plugins/catalog/direct.chat/plugin.py)。

`await request.tools.call(name="text_stats.length", arguments={"text": "abc"})` 只能在命令或认知回调的当前任务中使用。调用者还需声明并获授 `tool.call.text_stats.length`，工具提供者需独立获准并启动。工具开关、已核验身份、双方来源和范围、受信入口的动态策略都要通过。过期、转交给另一任务或从工具内再次调用均拒绝。`Denied` 和 `Busy` 会转为可判定的状态。不要把内部工具直接加入模型提示。

## 角色资料与工具

演示配置只提供问候与计数。庄方宜 Skill 是由[角色资料选择器](../../src/zhuangfy/persona/skill.py)按主题读取的本地资料，只开放固定文档。它无法获取命令、工具、设备或网络授权。新增一个能由模型按需查询的功能，使用下方的工具接口。没有自动执行任意 `SKILL.md` 的入口。

## 为桌面主会话添加工具

[文字统计模板](../../src/zhuangfy/builtin_plugins/templates/example.stats)提供完整的 [plugin.json](../../src/zhuangfy/builtin_plugins/templates/example.stats/plugin.json) 和 [plugin.py](../../src/zhuangfy/builtin_plugins/templates/example.stats/plugin.py)。更换功能时，让目录名与清单 ID 一致，让清单、注册和本机授权清单使用相同的工具名。插件只声明 `tool.register`，无其他插件依赖。处理器用 `@model_tool` 标记用途。

```python
from zhuangfy.sdk import CommandResult, model_tool

class Example:
    def register(self, ctx):
        ctx.tools.register("text_stats", self.count)

    @model_tool("用户询问字数时，统计 query 的字符数。")
    async def count(self, request):
        return CommandResult(f"共 {len(request.arguments['query'])} 个字符。")
```

上面只展示注册和回调。完整的 `create_plugin`、`start` 和 `stop` 见模板。可把工具做成只读知识查询，按主题返回一段本地技能资料。工具结果会回到原回复模型，请避免输出不相关的私人内容。工具使用与宿主相同的 Python 进程，插件仍能直接访问操作系统，授权机制无法沙箱化第三方代码。

下面的 PowerShell 在源码根目录为**首次安装**创建本地授权文件。先审阅模板。命令遇到已有目录或配置会停止，以免覆盖。已有配置时，将一个新项目合入原文件的 `plugins` 字段即可。路径应使用对应机器的规范绝对路径，不要将本机授权文件提交到仓库。

```powershell
$python = (Resolve-Path -LiteralPath ".\.venv\Scripts\python.exe").Path
$env:PYTHONPATH = (Resolve-Path -LiteralPath ".\src").Path
$profileDir = & $python -B -c "from zhuangfy.core.transcript import direct_root; print(direct_root().resolve())"
if ($LASTEXITCODE -ne 0 -or -not $profileDir) { throw "无法读取资料位置" }
$file = Join-Path $profileDir "tools.json"
$root = (Resolve-Path -LiteralPath ".\plugins\extensions").Path
$dest = Join-Path $root "example.stats"
if ((Test-Path -LiteralPath $file) -or (Test-Path -LiteralPath $dest)) { throw "已有配置或插件，请手动合并" }
Copy-Item -LiteralPath ".\src\zhuangfy\builtin_plugins\templates\example.stats" -Destination $dest -Recurse
$policy = @{ root = $root; plugins = @{
    "example.stats" = @{ trusted_source = $dest; tools = @("text_stats") }
} }
New-Item -ItemType Directory -Path $profileDir -Force | Out-Null
[IO.File]::WriteAllText($file, ($policy | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
```

从托盘退出再打开，查看「插件管理 → 主会话可用工具」。可在主会话要求「请使用 text_stats 统计『海风 计划』这段文字」。是否发起工具调用由模型决定。移除对应的授权后重启即停用。移除最后一个工具时一并移走 `tools.json`。记忆插件的授权单独在「记忆中心」控制。

**调用边界**

- [应用装配](../../src/zhuangfy/application/extensions.py)只接受逐个绑定目录的受信插件，最多授权 12 个外部工具。名称限 64 个字符，符合清单命名规则且不含点号。`memory_context` 和 `memory_search` 保留给内置记忆插件。
- 受信内置引擎声明 `tool.model` 后，宿主按本机清单逐项授予 `tool.call.<工具名>` 并生成 `request.tools.definitions`。只有主会话可以发现和使用这些定义。每轮最多调用一个只读工具，调用时重新检查授权。普通命令、事件和适配器走各自原有路径。
- 模型只可提交 `{"query":"非空短文本"}`，最多 256 字符。结果只取前 1600 字符。模型无法通过参数选中其他人或其他会话。工具不应阻塞后台事件循环。超时、参数异常或撤销授权时，模型拿到失败提示，不能假定执行成功。
- 官方 OpenAI API 带工具时和订阅连接共用 Responses 协议，工具续答继续使用原连接。兼容接口采用 Chat Completions，部分供应商不支持工具。发生 400 或 422 拒绝时会尝试在同一连接正常回复，在运行监控标明回退。旧 QQ 工具、任意命令执行、外部写操作或自动发送消息均未开放。

## 生命周期和诊断

1. 导入、工厂和构造只建立对象。在 `register` 期间暂存注册。`await start()` 成功后才发布组件。启动失败会撤销已有资源，依赖方被阻断，独立插件继续运行。
2. 需要后台任务时，声明并获授 `task.spawn`，在 `start` 或运行期间用 `ctx.spawn(coroutine)` 注册协作式协程。退出时允许取消，使用 `finally` 释放资源。`ctx.count()` 增加匿名计数。遵循已有事件循环，不在回调中嵌套 `asyncio.run`。
3. 关闭时先停止收件并清理在途工作，再逆序撤销注册、取消受管任务和执行 `await stop()`。停止钩子也应能处理启动不完整的实例。独立、无后台任务的插件可在接口与授权不变时[单独重载](../architecture/host-and-plugins.md#单独重载)，新实例先启动再释放旧实例。插件不提供进程沙箱。
4. `plugins list` 的 `eligible`、`disabled`、`blocked` 是静态检查结果。运行时由 `Host.status()` 查看 `running`、`failed`、`stopped`、`reason`、`errors`、`count` 和任务数。`untrusted_source` 检查目录，`insufficient_grants` 检查授权，`dependency_unavailable` 或 `dependency_cycle_or_downstream` 检查依赖，`component_conflict` 检查重名，`register_failed` 检查声明，`start_failed` 检查插件前置条件。异常原文不会写入公开状态。

入口收到的 `Outcome.status` 为 `handled`、`unhandled`、`denied`、`busy`、`failed` 或 `cancelled`。`handled` 表示已处理，`action="reply"` 仍需要受信入口用原票据和绑定目标确认。完整调用顺序见[宿主架构](../architecture/host-and-plugins.md)。
