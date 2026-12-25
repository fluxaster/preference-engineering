---
name: personal-judgment
description: 用户的个人偏好库。写、改、做设计或做关键取舍之前，用它查用户过去的纠正和标准；用户要求整理、查看、修改、删除或回滚偏好时，也用它。支持 Claude Code、Codex CLI 和其他命令行 AI 工具。
---

# Personal Judgment

把用户在历史对话和改稿里反复提出的意见，整理成具体的标准，供以后的新对话查阅。

命令前缀是 `python -I -B -X utf8 <本技能目录>/scripts/judge.py`，下文只写后面的部分。需要 Python 3.10 或更高版本。

还没安装过就运行 `install`，再按返回的 `todo` 告诉用户还要做什么。

## 做任务时怎么查

1. 上文有 `<personal_judgment_catalog>` 目录就直接看目录，没有就运行 `atlas`。
2. 有相关场景，运行 `atlas <场景1> [场景2...]`。先出细则，再出案例，新的在前。内容多时会分页，按提示加 `--page 2`。
3. 案例里写着“看图”的，先打开图片再动手。
4. 命中“不适用”就跳过。闲聊和无关任务不用查。
5. 用户本轮的要求永远优先于历史偏好。

## 怎么整理

每天会自动整理一次。用户要求现在就整理时：

1. 读 [references/study.md](references/study.md)。
2. 运行 `next` 取一批对话，默认从最近的开始。`next --sid <会话编号>` 只看某个会话，`next --history` 连 30 天前的一起看。
3. 写好 JSON，运行 `apply <文件>`。
4. 告诉用户新增、替换和删除了什么。

## 命令速查

| 想做什么 | 命令 |
| --- | --- |
| 安装，可重复运行 | `install`，可加 `--at 21:30` 改整理时间、`--runner codex` 换整理工具、`--no-schedule` 不设定时 |
| 检查并自动修复 | `doctor` |
| 看状态和最近一次整理的结果 | `status` |
| 看某条记录的前后对话 | `source <编号>`，加 `--images` 取出用户发的图片 |
| 删掉一条 | `remove <场景> --case <编号> --reason "<原因>"`，删细则用 `--detail "<序号或片段>"`，加 `--trash-orphan-assets` 连图片一起移走 |
| 回滚 | `revisions <场景>` 看版本，`restore <场景> <版本号>` 恢复，图片会一起回来 |
| 停用一个场景 | `restore <场景> 0` |
| 暂停或恢复提醒 | `pause`、`resume` |
| 合并另一份偏好库 | `merge <目录>` |
| 接上没有钩子的工具 | `rules` 输出一段话，加进它的全局规则文件 |
| 卸载 | `uninstall`，断开所有工具，保留偏好库 |

偏好库在用户目录的 `.personal-judgment` 里，所有工具共用一份。升级时替换技能目录里的程序文件，再运行一次 `install`。旧版技能目录里如果有 `data/`，里面是偏好库，要保留。
