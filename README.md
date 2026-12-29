# mubu-cli

假设你想把散落在不同目录里的组会记录收进一个文件夹，偏偏有好几篇都叫「组会记录」。用 `mubu-cli` 可以先查到每篇的路径，对照文档 ID 预览移动清单，再决定哪些要搬。

你可以在终端直接操作，也可以把[幕布 skill](agent-harness/cli_anything/mubu/skills/SKILL.md)交给 Agent。云端操作复用本机幕布桌面端的登录信息，不依赖[幕布官方 MCP](https://mubu.com/help/124)。

## 安装与检查

在仓库根目录执行。下面使用 Linux 或 WSL 路径。已验证的组合为 Python 3.13、WSL 和 Windows 幕布桌面端数据。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e agent-harness/
.venv/bin/mubu-cli --help
.venv/bin/mubu-cli workspace --help
.venv/bin/mubu-cli doctor --json
```

`doctor` 检查本地目录、登录信息和每日笔记配置。即使没设置每日目录，也可以用下面的第一条命令单独核实云端账号是否可用。

## 试一次移动预览

```bash
.venv/bin/mubu-cli workspace account --json
.venv/bin/mubu-cli workspace search '组会记录' --sort name --json
.venv/bin/mubu-cli workspace list --folder-id 0 --json
```

`0` 表示根目录。沿着 `folders[].id` 逐层列出子目录，从 `documents[].id` 选出要读的文档。把下面的占位符换成刚刚查到的 ID。

```bash
.venv/bin/mubu-cli workspace read '<DOC_ID>' --json
.venv/bin/mubu-cli workspace move-document '<DOC_ID>' \
  --from-folder-id '<OLD_PARENT_ID>' --to-folder-id '<NEW_PARENT_ID>' --json
```

用 `ancestors` 核对完整路径，`OLD_PARENT_ID` 取读回的 `document.folder_id`。上面的移动命令**只预览**。确认来源和去向后才加 `--execute`，再分别列出新旧目录，用同一个文档 ID 检查结果。

一次搬多篇时，按[基础操作手册](agent-harness/cli_anything/mubu/skills/references/basic-operations.md)保存整批计划，确认后执行同一份计划。遇到冲突，先用 `workspace status` 核对进度和云端状态。已经成功的步骤可能保留，整批操作无法一键回滚。

## 还能做什么

| 任务 | 命令入口 | 需要留意 |
| --- | --- | --- |
| 查云端目录、文档和账号 | `workspace list/search/read/account` | 普通搜索不覆盖全库正文。可用 `search` 的 `--doc-id` 查指定文档 |
| 查本地快照、关键词或已有链接 | `discover`、`inspect search/links` | 只覆盖本地备份或元数据 |
| 新建、移动或重命名 | `workspace` 下的 `create-*`、`move-*`、`rename-*` | 支持 Markdown 新建文档。写入后按 ID 回读 |
| 批量整理 | `workspace plan/apply/status` | 按步骤记录状态，基础批次不支持删除整篇文档或文件夹 |
| 编辑文档内的节点 | `inspect doc-nodes`、`mutate create-child/update-text/delete-node` | 默认预览。写入需要文档的桌面协作上下文，删除会影响整棵子树 |
| 在已有每日笔记中追加记录 | `workflow capture` | 显式指定每日目录和父节点，无需修改全局设置 |

## 给 Agent 使用

按客户端说明注册 [skill 目录](agent-harness/cli_anything/mubu/skills/)，连同其中的 `references/` 一起保留。安装 Python 包会带上这些文件，客户端可能还需要手动指定路径。

手册示例使用 `$HOME/.local/bin/mubu-cli`。按上面的方式安装后，在仓库里改用 `.venv/bin/mubu-cli`，从其他目录调用时用对应的绝对路径。兼容入口有 `cli-anything-mubu` 和 `python -m cli_anything.mubu`。不带参数会进入 REPL，脚本请传具体子命令。

## 隐私与认证

云端命令会把本机桌面端的认证信息发送给幕布 API。自定义 API 地址也会收到这些信息，只使用可信地址。不要在报告或日志里公开认证数据。

即使只预览，部分命令也会把搜索词、文档 ID 或节点正文写进本地会话历史。REPL、shell 历史和系统进程列表也可能暴露输入。用 `mubu-cli session state-path` 查看状态文件位置，检查访问权限和 umask。请在私有环境中运行，保护状态、计划与进度文件，避免将它们加入版本控制。

## 源码与许可

主要代码和 skill 在 [agent-harness/](agent-harness/)，根目录保留兼容入口。构建和测试见 [CONTRIBUTING.md](CONTRIBUTING.md)。项目沿用 [CLI-Anything](https://github.com/HKUDS/CLI-Anything) 的目录布局，参见[上游 PR #99](https://github.com/HKUDS/CLI-Anything/pull/99)。本工具不提供 Markdown 实时双向同步。

本项目自有部分按 [MIT](LICENSE) 分发，第三方代码适用原许可证。`agent-harness/cli_anything/mubu/utils/repl_skin.py` 与 [CLI-Anything 上游组件](https://github.com/HKUDS/CLI-Anything/blob/5ebde79f23/cli-anything-plugin/repl_skin.py) 一致，保留 [Apache-2.0 许可证](LICENSE-APACHE-2.0)。Copyright 2026 HKUDS CLI-Anything Team。
