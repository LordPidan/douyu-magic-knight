# GitHub Issues

工单和规格都放在 `LordPidan/douyu-magic-knight`。使用 `gh` 操作。
本地 `gh` 默认指向上游。所有工单和标签命令都显式指定 `-R LordPidan/douyu-magic-knight`。
以下命令中的 `<repo>` 均代表 `LordPidan/douyu-magic-knight`。

## 常用操作

- 每次会话首次写入前，用 `gh repo view <repo> --json nameWithOwner,hasIssuesEnabled` 核对目标和 Issues 状态。
- 发布工单或规格用 `gh issue create -R <repo> --title "..." --body "..."`。多行正文可用 `--body-file`。
- 获取工单用 `gh issue view <编号> -R <repo> --json number,title,body,labels,comments`。
- 列出待处理工单用 `gh issue list -R <repo> --state open`，可按 `--label` 筛选。
- 添加或移除标签用 `gh issue edit <编号> -R <repo> --add-label "..."` 或 `--remove-label "..."`。
- 评论用 `gh issue comment <编号> -R <repo> --body "..."`。关闭前先评论说明原因，再用 `gh issue close <编号> -R <repo>`。

## 子任务与依赖

- 创建子任务时加 `--parent <父编号>`，已有工单用 `gh issue edit <父编号> -R <repo> --add-sub-issue <子编号>`。无法使用时，在子任务正文开头写 `Part of #<父编号>`。
- 创建时加 `--blocked-by <编号>`，已有工单用 `gh issue edit <子编号> -R <repo> --add-blocked-by <阻塞项编号>`。无法使用时，在正文开头写 `Blocked by: #<编号>`。
- 用 `gh api repos/<repo>/issues/<编号> --jq .issue_dependencies_summary.blocked_by` 查看未关闭的阻塞项数量。所有阻塞项关闭后才能开始。

## Pull requests as a triage surface

**PRs as a request surface: no.**

## Wayfinder

- 用带 `wayfinder:map` 标签的工单记录笔记、已做决定和待解问题。子任务使用 `wayfinder:<类型>`，类型为 `research`、`prototype`、`grilling` 或 `task`。
- 按地图中的顺序，选择第一个未关闭、无人认领且没有阻塞项的子任务。无法使用子任务时，按地图正文的任务清单查找。
- 开工前用 `gh issue edit <编号> -R <repo> --add-assignee "@me"` 认领。完成后评论结论、关闭工单，并将摘要和链接补入地图。
