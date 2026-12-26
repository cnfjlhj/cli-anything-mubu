---
name: >-
  mubu-cli
description: >-
  Use when 操作或整理幕布（Mubu）：查找、读取笔记，新建 Markdown、建目录、移动归档，追加/修改/删除节点，每日记录，以及跨文档关联导航。通过独立 mubu-cli 完成基础操作。
---

# mubu-cli

幕布是用户的输入和阅读界面。Agent 承担费时的结构整理，不要求用户先整理内容或学习命令。CLI 运行时独立，云端操作复用本机桌面端认证，不调用官方 MCP。

基础操作先读 [`references/basic-operations.md`](references/basic-operations.md)：包含完整命令、ID 获取、预览转执行、返回字段和失败恢复。下面的命令表是索引，不能替代这些执行步骤。不要依赖对话里未明说的环境变量、旧会话焦点或隐含授权。

## 工作原则

1. 先理解用户意图，再查看与本次任务相关的目录和内容。不要默认扫描整个知识库。
2. 分清**归属**和**关联**：归属决定放在哪个目录，关联通过链接或导航文档表达。有关联不代表必须搬到一起。
3. 默认整理目录和建立关联导航，不重写原文。不要把个人日记、匿名材料或其他私密内容外传。
4. 多步整理先展示目标、来源与去向、创建和编辑清单、原文是否受影响；用户整批确认后执行。新增范围、冲突及删除另行确认，不逐条打断已批准范围。
5. 默认预览；明确批准后才用 `--execute`。预览不是执行成功。执行成功也不能只看 API code，必须核对结果。
6. 不承诺一键回滚、事务原子性或实时双向同步。多步任务失败后保留进度，先核对已知 ID 和云端状态，不盲目重复创建。

## 环境与入口

- 优先使用已安装的 `mubu-cli`；若 PATH 找不到，检查 `"$HOME/.local/bin/mubu-cli" --help`，不要立即重装或改全局 PATH。需要重装时，先定位仓库，在项目既有环境中安装，例如从仓库执行 `.venv/bin/python -m pip install -e agent-harness/`。依赖包括 Click、Mistune 3、Beautiful Soup 4 和 Pillow，不默认改全局 Python。
- 主入口 `mubu-cli`；兼容入口 `cli-anything-mubu`；模块入口 `python -m cli_anything.mubu`。
- 无参数会进入 REPL，不要把它用作无人值守检查；用 `--help` 或具体子命令。
- 云端能力需要桌面端留下的有效认证，不要求桌面进程一直运行。`doctor --json` 的 `active_user` 只检查本地认证是否存在；用 `workspace account --json` 确认能否实际访问云端。
- 本地数据可用 `MUBU_DATA_ROOT`、`MUBU_STORAGE_ROOT`、`MUBU_BACKUP_ROOT`、`MUBU_LOG_ROOT` 覆盖；`MUBU_DAILY_FOLDER` 是每日笔记目录引用。
- 保留 TLS 校验；不要输出 token、手机号或邮箱。不要在计划或日志中保存认证信息。

## Command Groups

### Workspace

这是整篇文档和目录管理的主要入口，结果始终为 JSON；可显式加 `--json`。

| Command | 用途 |
|---|---|
| `workspace account` | 查询允许展示的账号字段，不返回认证或联系方式。 |
| `workspace list --folder-id ID` | 读取指定云端目录。根目录 ID 为 `0`。 |
| `workspace read DOC_ID` | 读取云端正文、标题、直接父目录、祖先路径和角色。 |
| `workspace search '关键词' --doc-id DOC_ID` | 在指定云端文档中查找，返回匹配数和节点 ID。普通搜索可用 `--sort time` 或 `--sort name`；`--folder-id` 只是服务端提示，不是严格过滤。 |
| `workspace create-document --title '标题' --markdown-file note.md --folder-id ID` | 预览 Markdown 导入，执行时先根目录导入，再按 ID 移入目标目录。 |
| `workspace create-folder --name '目录' --folder-id ID` | 预览建子目录；同名默认失败，明确 `--reuse` 才复用唯一同名目录。 |
| `workspace move-document DOC_ID --from-folder-id OLD --to-folder-id NEW` | 按文档身份移动，并验证新旧位置。 |
| `workspace move-folder FOLDER_ID --from-folder-id OLD --to-folder-id NEW` | 移动文件夹；拒绝移入自身或后代。 |
| `workspace rename-document DOC_ID --from-folder-id PARENT --name '新标题'` | 预览改标题；ID、父目录不变。 |
| `workspace rename-folder FOLDER_ID --from-folder-id PARENT --name '新名称'` | 预览原位改名；拒绝已有同名对象，回读核对结果。 |
| `workspace format-node DOC_ID --node-id NODE_ID --style bold` | 预览整字段加粗等样式；执行需预览版本号和桌面协作上下文。 |
| `workspace plan spec.json --out approved-plan.json` | 只读预检并冻结具体操作和来源快照。 |
| `workspace apply approved-plan.json` | 只展示冻结计划，不读取认证、不写云端。 |
| `workspace apply approved-plan.json --execute` | 执行已确认批次，持久记录每步进度。 |
| `workspace status approved-plan.json` | 本地查询批次进度，不发网络请求。 |

新建、移动命令没有 `--execute` 时均为预览。单步命令适合明确的小操作；体系整理使用冻结批次，避免在确认和执行之间重新解释操作范围。

### Discover

本地发现只代表可取得的本地快照，不保证覆盖全部云端资料。

| Command | 用途 |
|---|---|
| `docs` | 本地已有文档快照；优先文档元数据标题，缺失时标明首节点标题。 |
| `folders` | 本地可解析目录元数据。 |
| `recent` | 按统一时间单位列出最近活动。 |
| `daily-current` | 解析当前每日文档。 |
| `path-docs` | 根据已有路径查文档。 |

### Inspect

使用 `inspect search` 进行本地备份正文检索；使用 `inspect links` 提取已有链接；使用 `inspect snapshot-diff DOC_ID --json` 比较最近两个本地快照，默认只返回变化节点 ID、父节点和计数，需要正文时才加 `--include-text`。快照不是实时云端状态；写节点前仍需用 `inspect doc-nodes` 查看最新目标。

### Mutate

`mutate create-child`、`mutate update-text`、`mutate delete-node` 用于现有文档内的节点操作。优先明确 `--node-id` / `--parent-node-id`，先看预览，再按授权执行。`delete-node` 删除整棵子树；即使写回相同文本，也可能推进版本历史。
兼容的短命令 `update-text`、`create-child`、`delete-node` 仍可使用，但新工作流优先用分组命令。

### Workflow

`workflow daily-open`、`today-scan`、`pick`、`ctx`、`append`、`capture` 支持当前文档和节点工作流。`workflow today-start` 默认仅预览创建计划，只有 `--execute` 才创建每日文档；旧 `--dry-run` 仍兼容，不能与 `--execute` 同用。

### Session

| Command | 用途 |
|---|---|
| `status` | 当前文档、节点和历史状态。 |
| `state-path` | 查询状态文件路径。 |
| `use-doc` / `use-node` | 选定上下文。 |
| `history` | 查看本地命令历史。 |

## 批次格式与执行

先写任务专属的 spec；它只能有 `steps`，每步有唯一 `step` 名称和以下一种 `op`：

```json
{
  "steps": [
    {"step": "area", "op": "folder-create", "name": "主题导航", "folder_id": "0"},
    {"step": "index", "op": "document-create", "title": "入口", "folder_id": "$area", "markdown": "# 入口\n- [已有笔记](https://example.com/replace-with-real-mubu-document-link)"},
    {"step": "relocate", "op": "document-move", "id": "DOCUMENT_ID", "from_folder_id": "SOURCE_ID", "to_folder_id": "$area"}
  ]
}
```

- `$area` 引用前面创建步骤返回的对象 ID；只能引用前面的正确类型对象，不能用于正文模板替换。示例中的链接必须替换成实际取得的文档链接，不用 ID 猜 URL，也不为取链接创建公开分享。
- `folder-move` 与 `document-move` 使用相同的 `id`、`from_folder_id`、`to_folder_id` 字段。
- `folder-rename` 与 `document-rename` 使用 `id`、`from_folder_id`、`name`。一个对象在同一计划里最多移动或改名一次。
- 预检冻结来源信息、目标目录及祖先路径；执行前发现外部改名或移动就停止，不拿旧快照覆盖用户的新内容。批次中已批准的目录移动会更新后续步骤的预期路径。
- 冻结计划后向用户展示中文方案和具体清单；确认后执行同一计划文件，不悄悄替换正文或目标。
- 计划、receipt 可能包含私密正文，必须留在本地任务目录；生成的计划与进度文件权限为 `0600`，不要提交 Git 或公开发布。
- 进度文件位于 CLI 状态目录下的 `operations/`。已完成步骤不会重复执行。`needs_reconciliation` 表示停止并核对，不能当作成功或直接重试；返回值可能包含已创建对象的 ID。
- 不要直接编辑 receipt 来伪造完成状态。需要恢复时先核对云端，再制定剩余操作的新计划并确认授权范围。
- workspace 批次不提供删除。删除必须单独制定方案、确认影响和备份。

## Markdown 合同与验收

支持标题、段落、嵌套及有序列表、任务状态、强调与删除线、代码、引用、表格、图片和常见安全 HTML。引用用独立“引用”节点及子层级保留；表格使用原生 `table-container` / `auto-table` 富文本结构，保留单元格和链接，不压成普通段落。

- 单篇命令自动使用 Markdown 文件目录解析本地图；批次默认使用 spec 文件目录，也可为创建步骤指定 `source_dir`。本地图优先于网页基址，预览只列资源与尺寸，不上传；`--execute` 才上传，并在写入前检查文件是否变化。同一文件只上传一次，已上传 URI 写入进度，失败后先核对再恢复。
- 外链图和通过校验的内嵌位图按原生 `images` 字段保留；CLI 不在预览或执行时偷偷抓取外链图片。外链可用性依赖原站。图片说明文字和标题也保留。本地 PNG/JPEG/GIF 保留原文件；其他可识别位图转 PNG/APNG，不缩放并保留动画帧。
- 相对网页链接使用 `--base-url`；已有文档引用可用 `--link-map map.json` 映射到真实 URL。Agent 负责查明目标并填映射，不要求用户维护 JSON，不猜测幕布文档地址。批次对应字段为 `base_url` 和 `link_map`。无法解析时保留原标签和引用并列入 `warnings`，不生成貌似可用的错误云链接。
- HTML 保留常见块结构、列表、表格、图片和富文本；可执行标签保留为惰性代码，不执行。表格标题保留在备注，单元格内段落保留换行。复杂合并单元格额外保留原始表格源码；表格内图片保留为该表格节点的原生图片，并明确说明布局变化。
- 资源缺失、样式无法表达或布局需转换时，预览和执行结果都会列出具体 `warnings`。先修正可恢复的来源或映射；需接受布局变化时，在整批方案中说明，不悄悄删内容。代码保留语言、文本和换行，不承诺原编辑器的语法高亮。

创建后核对文本、链接、表格矩阵、图片 URI/尺寸、备注、任务状态与层级；移动后按 ID 核对新位置和旧目录中消失，不用复制后删除冒充移动。区别离线测试、云端回读和实际界面验收，每次说明实际验证范围。

## 维护

本文件由 `agent-harness/templates/SKILL.md.template` 生成；只在该源模板维护操作说明，再运行 `python agent-harness/skill_generator.py agent-harness` 更新打包版。根目录和兼容目录的 SKILL 文件仅指向这一份操作说明。

## Version

0.1.0
