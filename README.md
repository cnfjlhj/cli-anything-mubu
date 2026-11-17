# mubu-cli

让终端和 Agent 读取、整理和编辑幕布笔记。`mubu-cli` 使用本机桌面端数据和有效登录态独立运行，不依赖[幕布官方 MCP](https://mubu.com/help/124)。

## 能力与边界

| 任务 | 入口 | 数据来源或行为 |
|---|---|---|
| 浏览目录、查找文档和文件夹、读取正文、查询账号 | `workspace list/search/read/account` | 查询云端；搜索不是全库正文检索 |
| 查本地快照、正文关键词或已有链接 | `discover`、`inspect search/links` | 本地备份或元数据；不代表完整云端 |
| 新建 Markdown 文档、建文件夹、移动文档或文件夹 | `workspace create-document/create-folder/move-document/move-folder` | 默认预览；执行后按 ID 回读验证 |
| 整理多个文档和目录 | `workspace plan/apply/status` | 冻结方案、整批确认，执行记录每步状态；有冲突停止，不承诺原子执行或一键回滚 |
| 追加、修改或删除已有文档里的节点 | `inspect doc-nodes`、`mutate create-child/update-text/delete-node` | 默认预览；删除影响整棵子树；写入需要该文档的桌面协作上下文 |
| 在已有每日笔记追加记录 | `workflow capture` | 显式指定每日目录和父节点；无需改全局设置 |

操作步骤、完整命令和成功检查见[基础操作手册](agent-harness/cli_anything/mubu/skills/references/basic-operations.md)。Agent 从[主 Skill](agent-harness/cli_anything/mubu/skills/SKILL.md)进入；不要从 README 猜写入参数。基础批次不提供整篇文档或文件夹删除，也不是 Markdown 实时双向同步工具。

## 安装与检查

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e agent-harness/
.venv/bin/mubu-cli --help
.venv/bin/mubu-cli workspace --help
.venv/bin/mubu-cli doctor --json
```

已在 Python 3.13、WSL 和 Windows 幕布桌面端数据的组合中验证。云端命令需要有效的桌面登录态，不能用“桌面进程正在运行”代替认证检查。`doctor` 会单独检查每日目录配置；是否能读云端可用 `workspace account --json` 核实。

`mubu-cli` 是主入口；`cli-anything-mubu` 和 `python -m cli_anything.mubu` 是兼容入口。不带参数会进入 REPL；脚本和 Agent 应使用 `--help` 或具体子命令。

## 项目布局

canonical 源码和配套 Skill 位于 `agent-harness/`；仓库根目录保留兼容入口。构建和测试说明见 [CONTRIBUTING.md](CONTRIBUTING.md)。本项目沿用 [CLI-Anything](https://github.com/HKUDS/CLI-Anything) 的 harness 布局（[上游 PR #99](https://github.com/HKUDS/CLI-Anything/pull/99)）。

## License

MIT
