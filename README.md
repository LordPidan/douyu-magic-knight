# 魔法骑士 · 自动挂机助手 v1.1.3

斗鱼直播间 H5 小游戏「魔法骑士」的自动化挂机工具。Windows 桌面 GUI + 免安装单文件 exe。

> 仅供学习 Playwright / Cocos 运行时分析使用。使用本工具可能违反平台用户协议，账号风险自负。

## 功能

- **图形界面**：房间号 / 局数输入、无敌模式开关、实时状态条（剩余时间·击杀·金币·血量·无敌）、彩色日志
- **无敌模式**：调用游戏内 `player.setInvincible()` 维持无敌状态，真实免伤（不改血量，血条数值正常）；开启后只主动找精英/Boss，其余时间专心吃经验
- **自动选卡**：升级三选一自动评分。MAX 卡（选后技能满 6 级）无条件最高优先；已满级卡判为浪费；集中升级优于平均升级
- **自动弹窗处理**：复活弹窗不花骑士币、结算弹窗自动领取
- **多局循环**：每局消耗 1 点体力，每日 30 点。以面板显示的剩余体力为准，体力用尽或达到指定局数就停止。不会消耗骑士币开局或购买体力。
- **竖屏结算**：游戏视口为 405×720。胜利点击「收下」，失败点击「退出」，确认结算弹窗关闭后才写入结果。

## 周成就优先

勾选「周成就优先」再开始挂机，或在命令行加 `--weekly`。默认关闭。助手在每局前读取成就墙和已解锁英雄，按剩余局数和体力中较小的值规划。局数填 0 时按当前剩余体力规划。

- 日志中的「理想新增」是剩余各局全部获胜、目标技能都能拿到且同时计入成就时的陪伴印章总数。已达成未领取的档位不重复计算。实际以成就墙为准，奖励请手动领取。
- 先最大化本次可达档位的印章总数。伴生技能占一个主动槽，出战已覆盖的场次从手选需求和可手选局数中扣除。总数相同时，尽量少安排需要在超过七成可手选局中拿到同一技能的方案。七成来自近期 30 局的观察，实际发牌会有波动。
- 同屏按顺序拿本局目标。必须每局取得的技能优先，其余需要手选的技能按下一档奖励除以还差的胜场数排序，同等效率优先离达标更近的技能。
- 前 18 次选卡，若拿备选会挤掉每局必选或再赢一场就达标的手选目标，优先升级已有技能或拿可用属性卡留槽。此后允许计划内备选补位。被迫选新技能，或末段只剩本次够不到的档位时，优先积累未完成技能的进度。
- 目标已拿齐或信息不足时沿用普通评分。不会付费刷新、解锁英雄或购买体力。
- 每局的 `logs/gamedata_*.jsonl` 会记录 `weekly_plan`（局数、目标、各未完成技能的进度和计划场次）与 `skill_option`（已持有技能、候选、普通评分、实际选择和原因）。
- 本次够不到下个档位时继续积累进度。免费可做的档位全部达成就提前停止。正常结束时尝试切回原英雄，手动停止后不再切换。
- 开局前读不到可靠进度或无法确认出战时，重试一次，仍失败则停止。出现异常时请检查当前出战英雄。

## 快速开始（免安装）

1. 到 [Releases](../../releases) 下载 `魔法骑士挂机助手.exe`
2. 双击运行 → 点「登录斗鱼」登录账号（登录态保存在本机）
3. 点「无敌模式」→ 填房间号（默认 `2561707`）→ 点「开始挂机」

**运行要求**：Windows 10/11 x64 + Google Chrome 或 Microsoft Edge（程序自动查找）。无需安装 Python。

## 命令行模式

```
魔法骑士挂机助手.exe --login                    # 打开浏览器手动登录
魔法骑士挂机助手.exe --run --god --rounds 1     # 跑 1 局，无敌模式
魔法骑士挂机助手.exe --run --rid 2561707        # 普通躲避流
魔法骑士挂机助手.exe --run --weekly --rounds 5  # 周成就优先，最多 5 局
魔法骑士挂机助手.exe --selftest                 # 自检（driver / Chrome 可用性）
```

窗口程序没有控制台，日志写入 exe 同级目录的 `run.log`。

## 从源码运行

```bash
pip install playwright
python -m playwright install   # 仅首次；本工具用系统 Chrome，也可不装浏览器
python knight_gui.py           # 图形界面
python bot.py --god --rounds 3 # 命令行
```

需要系统 Python 3.11+（打包用的 GUI 依赖 tkinter，需完整版 Python）。

## 打包

```bat
打包exe.bat
```

产物：`魔法骑士自动挂机\魔法骑士挂机助手.exe`。需要完整版 Python（自带 tkinter），PyInstaller 会自动装。

Playwright 官方没有 PyInstaller hook，`knight_gui.spec` 里手动把 `site-packages/playwright/driver`（node.exe + cli.js，约 102MB）打进了包，`compute_driver_executable()` 才能命中。

## 项目结构

```
bot.py                    核心：Playwright 驱动 + 注入 JS（走位 / 无敌）
weekly.py                 周成就档位与多局收益规划
weekly_panel.py           成就墙读取、免费英雄出战与恢复
knight_gui.py             桌面 GUI + CLI 入口
knight_gui.spec           PyInstaller 打包配置
打包exe.bat               一键打包
启动桌面助手.bat           优先跑 exe，否则跑源码
```

## 原理简述

- 直接打开游戏面板页 `douyu.com/pages/vibe-lab-act202608-game/home?rid=<房间号>`，不依赖直播间入口
- 注入 JS 读取 Cocos 运行时对象（`fight` / `player` / `enemy` / `dropProp`），直接写 `fight.keyboardInput.dir` 控制走位，不模拟键盘
- 无敌来自逆向出的原型方法：`setInvincible(t)` → `state.invincibleUntil = max(...)`，而 `setHP()` 在减血分支首行判定 `isInvincible()` 直接返回 0
- 升级卡等级状态靠卡片节点判定，**不是**靠名字：徽标节点为 `new` / `max`，星星节点为 `star0..starN`

## 数据目录

默认存在 exe 同级：`chrome_profile/`（登录态）、`logs/`（每局战报 jsonl + 异常截图）。
exe 所在目录不可写（如装在 `Program Files`）时自动回退到 `%LOCALAPPDATA%\MagicKnight`。

升级时把新版 exe 放到原来的目录即可复用登录态。源码运行也可通过环境变量 `MAGIC_KNIGHT_PROFILE` 指定已有的助手专用 `chrome_profile` 目录。请先退出旧助手，避免两个实例同时使用同一个目录。

## 回归测试

安装 Playwright 和 Chrome 或 Edge 后运行 `python -m unittest discover -s tests -v`。测试在本地模拟面板和结算画布，不读取登录态或消耗体力。

## 免责声明

本项目仅用于技术学习。游戏每 10 秒向服务器上报战况，使用自动化/无敌会产生异常数据，可能导致成绩无效或账号风控。请自行评估风险，勿用于商业用途。
