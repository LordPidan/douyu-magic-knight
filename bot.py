# -*- coding: utf-8 -*-
"""
斗鱼「魔法骑士」H5 小游戏自动挂机 bot
====================================
原理：
  1. Playwright 持久化 Chrome 直接打开游戏面板页
     https://www.douyu.com/pages/vibe-lab-act202608-game/home?rid=<房间号>
  2. 点击「开始游戏」（DOM 按钮）
  3. 向页面注入 JS bot：读取 Cocos 引擎运行时状态（fight/player/enemy/dropProp），
     直接写 keyboardInput.dir 实现走位（躲怪 + 吸经验宝石）
  4. 升级弹窗(fightUpLevel)按评分选卡；胜利收下奖励，失败退出
  5. 一局结束后有体力才开下一局；全程状态落盘到 logs/*.jsonl

用法：
  python bot.py                    # 默认挂机，直到手动 Ctrl+C 或体力用尽
  python bot.py --rounds 3         # 只打 3 局
  python bot.py --rid 2561707      # 指定房间号
  python bot.py --no-move          # 只开局不走位（对照用）
  python bot.py --god              # 无敌模式（真实免伤，血条不掉）
"""
import os
import re
import sys
import json
import time
import random
import shutil
import argparse
import datetime
import tempfile
from collections import deque
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeoutError
from weekly import MAX_ACTIVE_NUM
from weekly_panel import WeeklyPanel

__version__ = "1.1.7"
ROOT = os.path.dirname(os.path.abspath(__file__))
IS_FROZEN = getattr(sys, "frozen", False)          # PyInstaller 打包后为 True
APP_DIR = os.path.dirname(sys.executable) if IS_FROZEN else ROOT


def _writable(d):
    try:
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, ".wtest")
        open(p, "w").close()
        os.remove(p)
        return True
    except Exception:
        return False


# 数据目录：优先放到 exe 旁边（便于查看 logs / 迁移 chrome_profile），
# 不可写时（如装在 Program Files）回退到 %LOCALAPPDATA%\MagicKnight
DATA_DIR = APP_DIR if _writable(APP_DIR) else os.path.join(
    os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "MagicKnight")
PROFILE = os.environ.get("MAGIC_KNIGHT_PROFILE") or os.path.join(DATA_DIR, "chrome_profile")
LOGDIR = os.path.join(DATA_DIR, "logs")


def portable_marks(exe):
    """检测「便携改装版」Chrome（官方 Chrome / Edge 都不带这些）。

    典型是 RunningCheese Chrome 等集成了 **Chrome++（shuax/Bush2021 的 version.dll DLL 劫持）**
    的构建：Chrome++ 的便携化功能会**强制覆盖 data_dir / cache_dir**，把命令行里
    `--user-data-dir=<我们的 profile>` 改写成它自己的便携目录。若该目录已被用户
    日常浏览器实例占用，新进程会直接把请求转交给已有实例然后 **exit 0**，
    Playwright 侧表现为 `Target page, context or browser has been closed`。
    这类构建**无法做隔离 profile，也无法建立 CDP 连接**，只能尽量避开。
    """
    marks = []
    if not exe:
        return marks
    d = os.path.dirname(exe)
    if os.path.isfile(os.path.join(d, "version.dll")):
        marks.append("version.dll(Chrome++)")
    if os.path.isfile(os.path.join(d, "chrome++.ini")):
        marks.append("chrome++.ini")
    try:
        if os.path.isdir(os.path.join(os.path.dirname(d), "Data")):
            marks.append("..\\Data 便携目录")
    except Exception:
        pass
    return marks


def chrome_candidates():
    """按优先级列出候选浏览器：[{exe,label,marks,rank,prio}]（rank 越小越优先）

    0 = 官方 Chrome（无便携特征）
    1 = Microsoft Edge（Win10/11 自带，官方二进制，自动化兼容好）
    2 = 便携改装版（Chrome++ 等，最后才试）
    """
    raw = []
    seen = set()

    def add(p, prio):
        if not p:
            return
        try:
            p = os.path.abspath(p)
        except Exception:
            return
        if p.lower() in seen or not os.path.isfile(p):
            return
        seen.add(p.lower())
        raw.append((p, prio))

    env = os.environ.get("CHROME_PATH")
    if env:
        add(env, -1)                       # 用户显式指定 -> 最高优先
    try:
        import winreg
        for root, sub in ((winreg.HKEY_LOCAL_MACHINE,
                           r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                          (winreg.HKEY_CURRENT_USER,
                           r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"),
                          (winreg.HKEY_LOCAL_MACHINE,
                           r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe")):
            try:
                with winreg.OpenKey(root, sub) as k:
                    add(winreg.QueryValue(k, None), 0)
            except Exception:
                pass
    except Exception:
        pass
    for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if not base:
            continue
        add(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"), 0)
        add(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"), 0)
    for name in ("chrome", "msedge"):
        add(shutil.which(name), 0)

    out = []
    for exe, prio in raw:
        marks = portable_marks(exe)
        is_edge = os.path.basename(exe).lower().startswith("msedge")
        rank = 2 if marks else (1 if is_edge else 0)
        label = "Edge" if is_edge else "Chrome"
        if marks:
            label += "（便携改装版：" + "、".join(marks) + "）"
        out.append({"exe": exe, "label": label, "marks": marks,
                    "rank": rank, "prio": prio})
    out.sort(key=lambda c: (c["rank"], c["prio"], c["exe"].lower()))
    return out


def find_chrome():
    """兼容旧接口：返回最优先的候选浏览器路径，找不到返回空串"""
    c = chrome_candidates()
    return c[0]["exe"] if c else ""


CHROME = find_chrome()


# Cocos 按 750 固定宽度缩放，横屏会裁掉 750×1334 设计画面底部的结算按钮。
GAME_VIEWPORT = (405, 720)


def launch_persistent(pw, user_data_dir, headless=False, viewport=GAME_VIEWPORT):
    """按候选顺序启动持久化浏览器，返回 (ctx, exe)。

    逐个候选尝试；每个候选重试 2 次（第一次失败通常是 profile 残留占用）。
    便携改装版会强制改写 user-data-dir，因此排到最后并在日志里给出提示。
    """
    cands = chrome_candidates()
    if not cands:
        raise RuntimeError("未检测到 Chrome/Edge，请先安装 Google Chrome")
    errs = []
    warned = set()
    for cand in cands:
        exe = cand["exe"]
        if cand["marks"] and exe not in warned:
            warned.add(exe)
            log("⚠️ 检测到便携改装版浏览器：%s" % exe)
            log("   （%s 会强制改写 user-data-dir，自动化经常启动即退出，已排到最后尝试）"
                % cand["label"])
        for attempt in range(2):
            try:
                ctx = pw.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir, executable_path=exe, headless=headless,
                    viewport={"width": viewport[0], "height": viewport[1]},
                    args=["--disable-blink-features=AutomationControlled", "--no-first-run",
                          "--no-default-browser-check"],
                    ignore_default_args=["--enable-automation"])
                return ctx, exe
            except Exception as e:
                errs.append("%s -> %s" % (os.path.basename(exe), str(e).split("\n")[0][:90]))
                if attempt == 0:
                    log("  %s 启动失败，清理残留后重试：%s"
                        % (os.path.basename(exe), str(e).split("\n")[0][:70]))
                    kill_stale_chrome()
                    time.sleep(2)
    raise RuntimeError(
        "所有浏览器都启动失败（共试 %d 个）：\n  %s\n"
        "提示：若上表里有 RunningCheese 等「便携改装版 Chrome」（带 Chrome++ / version.dll），"
        "它会强制覆盖 user-data-dir，导致自动化无法启动 —— 请安装官方 Google Chrome，"
        "或改用系统自带的 Microsoft Edge。" % (len(cands), "\n  ".join(errs)))

# 技能体系硬上限（源码 SKILL_CONFIG 实测：maxLevel:6, maxActiveNum:5, maxPassiveNum:2）
MAX_SKILL_LEVEL = 6      # 单技能满级（卡片显示 MAX / 终极形态）
MAX_PASSIVE_NUM = 2      # 被动技能槽上限
# 近期完整的 30 局每局选卡 22～28 次，末段允许备选或其他未完成技能补位。
WEEKLY_WAIT_PICKS = 18
STALL_TIMEOUT = 300
PROGRESS_WINDOW = 60
MIN_PROGRESS = 10

# ---------------- 注入的走位 bot ----------------
# 策略：出现即拾取（用户要求：经验宝石绿/红出现就立刻去吃，血瓶/磁铁同吃）
#   1) 找 800 内最近的掉落物(dropProp)作为目标，全力奔袭
#   2) 仅被贴身(<150)或近(<330)敌人威胁时叠加逃逸向量，避免撞怪掉血
#   3) 升级/其它弹窗打开（游戏暂停）时停走
MOVE_BOT_JS = r"""
(opt) => {
  if (window.__BOT__) clearInterval(window.__BOT__);
  const G = window.__BOT_STATE = {dir:{x:0,y:0}, battles:0, notes:[],
                                  bprev:{}, bullets:[], lastBulletScan:0,
                                  god: !!(opt && opt.god)};
  const find = (pred) => { const r=[]; const w=n=>{ if(!n||!n.components) return;
      for(const c of n.components) if(pred(c)) r.push(c);
      for(const ch of (n.children||[])) w(ch); };
    const s=cc.director.getScene(); if(s) w(s); return r; };
  const getFight = () => find(c=>c.__classname__==='fight')[0] || null;
  window.__BOT_HELPERS = {find, getFight};

  window.__BOT__ = setInterval(() => {
    try {
      const f = getFight(); if (!f) { G.dir.x=0; G.dir.y=0; G.fight=false; return; }
      G.fight = true;
      // 弹窗（暂停）检测
      let popOpen = false;
      const s = cc.director.getScene();
      (function w(n){ if(!n || popOpen) return;
        if (n.name==='popupParent') {
          for (const c of n.children) if (c.activeInHierarchy && c.name!=='mask') popOpen = true;
          return;
        }
        for (const ch of n.children) w(ch);
      })(s);

      const now = Date.now();
      const pp = f.player.node.worldPosition;
      // 存活过滤（对齐游戏内判定：node 激活 + 未失败 + HP>0），
      // 否则对象池里已回收的敌人位置会残留，导致 bot 追着"幽灵怪"越跑越远
      const enemies = find(c=>c.__classname__==='enemy' && c.isInit).filter(e =>
        e.node && e.node.activeInHierarchy
        && !(e.state && e.state.lose)
        && !(e.data && typeof e.data.HP === 'number' && e.data.HP <= 0));
      // 精英 / Boss：源码判定为 data.bossLevel > 0（小 Boss），
      // >= spawn.finalBossLevel 为最终 Boss；isChallengeBoss 为挑战 Boss
      const isBossLike = (e) => (e.data && (e.data.bossLevel || 0) > 0)
                                || e.isChallengeBoss || !!e.finalBossDash;
      // ---- 敌方伤害弹道（实时抓取+躲避）----
      // 自动学习（每 ~100ms 扫描一次，跨帧缓存）：任何带 roleUid 且非玩家、
      // 非本体类的活动组件都视为敌方伤害实体（bulletItem/stonyItem/Boss 冲刺自动纳入）
      if (now - G.lastBulletScan > 100 || !G.bullets) {
        G.lastBulletScan = now;
        const SKIP_CLS = {'enemy':1, 'player':1, 'fight':1, 'dropProp':1,
                          'gameAnimation':1, 'animExt':1, 'colliderExt':1, 'rvo':1};
        const pUid2 = f.player.uid;
        const seenCls = G.threatSeen = G.threatSeen || {};
        const next = [];
        (function scan(n){ if(!n || !n.components) return;
          for (const c of n.components) {
            const cls = c.__classname__;
            if (!cls || SKIP_CLS[cls]) continue;
            if (!c.roleUid || c.roleUid === pUid2) continue;   // 我方实体忽略
            if (!c.node || !c.node.activeInHierarchy) continue;
            seenCls[cls] = (seenCls[cls] || 0) + 1;
            const q = c.node.worldPosition;
            next.push({uid:c.roleUid, cls:cls, x:q.x, y:q.y, node:c.node});
          }
          for (const ch of (n.children || [])) scan(ch);
        })(cc.director.getScene());
        G.bullets = next;
      }
      G.evBullets = G.bullets.length;
      // 敌弹逃逸向量：按"上一帧位置"算速度，对靠近玩家的弹做垂直切向规避
      let bx=0, by=0, bThreat=0;
      const prevMap = G.bprev;
      G.threats = [];                       // 实时弹道数据（供抓取落盘）
      for (const b of G.bullets) {
        const dx = b.x-pp.x, dy = b.y-pp.y, d = Math.hypot(dx,dy)||1;
        const pr = prevMap[b.uid];
        let vx=0, vy=0;
        if (pr) { vx = (b.x-pr.x)/0.12; vy = (b.y-pr.y)/0.12; }
        G.threats.push({cls:b.cls, x:Math.round(b.x), y:Math.round(b.y),
                        vx:Math.round(vx), vy:Math.round(vy),
                        d:Math.round(d)});
        if (d > 300) continue;
        // 来向接近判定（点积>0 → 朝向玩家）
        const closing = (vx*dx + vy*dy)/d > 40 || !pr;   // 无历史也当威胁（保守）
        if (!closing) continue;
        const w = (300-d)/300;
        // 切向规避：垂直弹道方向，取使玩家离开弹道的一侧
        const len = Math.hypot(vx,vy)||1;
        let tx=-vy/len, ty=vx/len;
        if (tx*dx + ty*dy < 0) { tx=-tx; ty=-ty; }
        bx += tx * w * w * 2.6; by += ty * w * w * 2.6;
        if (d < 260) bThreat = Math.max(bThreat, (260-d)/260);
      }
      G.bprev = {};
      for (const b of G.bullets) G.bprev[b.uid] = {x:b.x, y:b.y};

      // 本体排斥：挑战级大 Boss 强排斥；普通精英交给猎杀逻辑；
      // 普通小怪仅极端贴身(<90)轻排斥（用户：拾取经验优先于躲普通小怪）
      let ex=0, ey=0, nearEnemy=1e9;
      const elites = [];
      for (const e of enemies) {
        const p = e.node.worldPosition;
        const dx=pp.x-p.x, dy=pp.y-p.y, d=Math.hypot(dx,dy)||1;
        if (d < nearEnemy) nearEnemy = d;
        const isBoss = isBossLike(e);
        const isChal = e.isChallengeBoss;
        if (isBoss) elites.push(e);
        let k=0;
        if (isChal && d < 520) { k = 3.2 * (520-d)/520; }
        else if (!isBoss && d < 90) { k = 0.9 * (90-d)/90; }   // 普通小怪：贴着也优先捡经验
        else continue;
        ex += dx/d*k; ey += dy/d*k;
      }
      // ---- 掉落目标（分类独立，不互相短路）----
      // 分类依据 = 游戏内「带提示标签」的特殊掉落集合：
      //   dropBox/dropEquipBox/dropRoleChip/dropSkillChip/dropFireJet/healPotion/pickup
      // 优先级：宝箱(box/chest) > 稀有随机buff(磁铁pickup·火喷fireJet·血瓶healPotion·碎片chip)
      //         > 经验(exp1~3)/金币(gold)
      // ⚠️ 抽搐根因：玩家 moveSpeed 290~350，注入 tick 120ms -> 单帧位移 35~42 单位，
      //   比拾取判定半径还大。贴身时每帧都会冲过头再回头 -> 原地来回摆。
      //   对策：① 贴身死区 ② 卡住黑名单 ③ 软带降权 ④ 目标粘滞
      const drops = find(c=>c.__classname__==='dropProp' && c.isInit !== false);
      const dropTypes = G.dropTypes = G.dropTypes || {};
      const RE_CHEST = /box|chest/i;
      const RE_RARE  = /pickup|magnet|firejet|fire_jet|healpotion|heal_potion|chip|buff/i;
      const DZ = 40;                          // 贴身死区：进入即停手，交给游戏自身拾取
      const nearMap = G.nearMap = G.nearMap || {};
      const skipMap = G.skipMap = G.skipMap || {};
      // 卡住判定：贴到 70 以内 900ms 仍未消失 -> 认为该掉落捡不到，忽略 3 秒后再试
      const reachable = (type, x, y, d) => {
        const k = type + ':' + Math.round(x/60) + ',' + Math.round(y/60);
        if (skipMap[k] && now < skipMap[k]) return false;
        if (d > 70) { delete nearMap[k]; return true; }
        const s = nearMap[k] || (nearMap[k] = now);
        if (now - s > 900) { skipMap[k] = now + 3000; delete nearMap[k]; return false; }
        return true;
      };
      let cd=1e9, cx=0, cy=0;                 // 宝箱
      let rd=1e9, rx=0, ry=0;                 // 稀有（随机buff 类）
      let ggD=1e9, ggx=0, ggy=0;              // 经验/金币
      for (const dr of drops) {
        const p=dr.node.worldPosition;
        const ddx=p.x-pp.x, ddy=p.y-pp.y, d=Math.hypot(ddx,ddy);
        const t = String(dr.type || (dr.node && dr.node.name) || '?');
        dropTypes[t] = (dropTypes[t]||0) + 1;
        if (!(d > DZ)) continue;              // 贴身死区：不再推进
        const ux = ddx/d, uy = ddy/d;
        if (RE_CHEST.test(t)) {
          if (reachable('chest', p.x, p.y, d) && d < cd) { cd=d; cx=ux; cy=uy; }
        } else if (RE_RARE.test(t)) {
          if (reachable('rare', p.x, p.y, d) && d < rd) { rd=d; rx=ux; ry=uy; }
        } else {
          if (d < ggD) { ggD=d; ggx=ux; ggy=uy; }
        }
      }
      G.chest = cd < 1e9 ? Math.round(cd) : 0;
      G.rare  = rd < 1e9 ? Math.round(rd) : 0;
      G.buff  = G.rare;                       // 兼容旧字段名（GUI/日志）
      G.nearestDrop = ggD < 1e9 ? Math.round(ggD) : 0;
      if (Object.keys(skipMap).length > 300) {  // 防内存无限增长
        for (const k in skipMap) if (skipMap[k] < now) delete skipMap[k];
      }
      const hasChest = cd < 1e9, hasRare = rd < 1e9, hasExp = ggD < 1e9;
      // 软带降权：d>=180 全速，越近权重越低（配合死区，逼近过程不飘）
      const near = (d) => Math.min(1, d / 180);
      // 目标粘滞：同一目标 800ms 内锁定，避免两个等距目标来回切换
      const goalDir = (type, ux, uy, d) => {
        const gx0 = pp.x + ux*d, gy0 = pp.y + uy*d;
        const prev = G.goal;
        let g;
        if (prev && prev.type === type && now < prev.until
            && Math.hypot(prev.x - gx0, prev.y - gy0) < 240) g = prev;
        else { g = {type: type, x: gx0, y: gy0, until: now + 800}; G.goal = g; }
        const vx = g.x - pp.x, vy = g.y - pp.y, vd = Math.hypot(vx, vy) || 1;
        return {ux: vx/vd, uy: vy/vd, d: vd};
      };

      // ---- 精英猎杀向量：主动近身环绕输出清精英（仍受弹幕/贴脸保护优先）----
      let mdx=0, mdy=0, eliteMode=false, eliteD=1e9;
      if (elites.length && !popOpen) {
        let e0=null, ed=1e9;
        for (const e of elites) {
          const p=e.node.worldPosition;
          const d=Math.hypot(p.x-pp.x, p.y-pp.y)||1;
          if (d<ed) { ed=d; e0=p; }
        }
        if (e0) {
          eliteMode = true; eliteD = ed;
          const rx=pp.x-e0.x, ry=pp.y-e0.y;         // 背离精英方向
          const rd=Math.hypot(rx,ry)||1;
          const ux=rx/rd, uy=ry/rd;                 // 径向（向外）
          const tx=-uy, tyy=ux;                     // 切向
          if (ed > 300)      { mdx = -ux*1.6 + tx*0.8; mdy = -uy*1.6 + tyy*0.8; } // 靠近
          else if (ed < 170) { mdx = ux*1.8 + tx*0.6;  mdy = uy*1.8 + tyy*0.6; } // 退开
          else               { mdx = tx*2.0 - ux*0.25; mdy = tyy*2.0 - uy*0.25; } // 环绕输出
          if (bThreat > 0.42 || nearEnemy < 120) { mdx *= 0.3; mdy *= 0.3; }      // 紧急先撤
        }
      }
      G.eliteMode = eliteMode; G.eliteD = Math.round(eliteD);

      let dx, dy;
      if (G.god && !popOpen) {
        // ---- 无敌模式（v2）：不再无脑追小怪 ----
        // 规则：只主动找 精英/Boss(bossLevel>0)；其余时间专心吃经验/宝箱
        //  1) 场上有 Boss：螺旋逼近 -> 环绕输出（保持 130~240 的输出距离）
        //  2) 无 Boss：奔向最近的经验/血瓶掉落（不限距离，优先于任何走位）
        //  3) 宝箱永远最高优先
        let bx2=0, by2=0, bd=1e9, bosses=0;
        for (const e of enemies) {
          if (!isBossLike(e)) continue;
          bosses++;
          const p = e.node.worldPosition;
          const d = Math.hypot(p.x-pp.x, p.y-pp.y)||1;
          if (d < bd) { bd = d; bx2 = p.x; by2 = p.y; }
        }
        G.bosses = bosses; G.bossD = bd < 1e9 ? Math.round(bd) : 0;
        G.elites = bosses;
        dx = 0; dy = 0;
        if (bosses) {
          const rx = pp.x-bx2, ry = pp.y-by2, rd = Math.hypot(rx,ry)||1;
          const ux = rx/rd, uy = ry/rd;                 // 径向（背离 Boss）
          if (bd > 240)      { dx = -ux*1.8 - uy*0.9; dy = -uy*1.8 + ux*0.9; } // 螺旋逼近
          else if (bd < 130) { dx =  ux*1.3 - uy*0.7;  dy =  uy*1.3 + ux*0.7; } // 稍退防推挤
          else               { dx = -uy*1.6 - ux*0.2;  dy =  ux*1.6 - uy*0.2; } // 环绕输出
        }
        // 掉落物主动吃（分级 + 粘滞 + 近距衰减）：
        //   宝箱 > 稀有随机buff(磁铁/火喷/血瓶/碎片) > 经验/金币
        const gW = bosses ? 1.4 : 2.8;
        let hunt = 'idle';
        if (hasChest) {
          const g = goalDir('chest', cx, cy, cd), k = 2.6*near(g.d);
          dx += g.ux*k; dy += g.uy*k; hunt = 'chest';
        } else if (hasRare && rd < 1600) {
          const g = goalDir('rare', rx, ry, rd), k = gW*near(g.d);
          dx += g.ux*k; dy += g.uy*k; hunt = 'rare';
        } else if (hasExp && ggD < 4000) {
          const g = goalDir('exp', ggx, ggy, ggD), k = gW*near(g.d);
          dx += g.ux*k; dy += g.uy*k; hunt = 'exp';
        }
        if (bosses) hunt = 'boss+' + hunt;
        G.hunt = {enemies: enemies.length, nearest: Math.round(nearEnemy),
                  bosses: bosses, bossD: G.bossD,
                  chest: G.chest, rare: G.rare, exp: G.nearestDrop, target: hunt};
      }
      else if (popOpen) { dx=0; dy=0; }
      else if (bThreat > 0.42) {
        // 弹幕接近：侧移为主（伤害性技能必须躲）
        dx = bx*1.1 + ex*0.3; dy = by*1.1 + ey*0.3;
      }
      else if (eliteMode) {
        // 主动猎杀精英（解锁升级）
        dx = mdx + ex*0.2 + bx*0.3; dy = mdy + ey*0.2 + by*0.3;
      }
      else if (hasChest) {
        // 宝箱：最高优先（粘滞 + 近距衰减，避免贴身抽搐）
        const g = goalDir('chest', cx, cy, cd);
        dx = g.ux*3.0*near(g.d) + ex*0.3; dy = g.uy*3.0*near(g.d) + ey*0.3;
      }
      else if (hasRare && rd < 1600) {
        // 稀有随机buff（磁铁/火喷/血瓶/碎片）：专程去拿，优先级高于经验
        const g = goalDir('rare', rx, ry, rd);
        dx = g.ux*2.8*near(g.d) + ex*0.3 + bx*0.5;
        dy = g.uy*2.8*near(g.d) + ey*0.3 + by*0.5;
      }
      else if (hasExp && ggD < 1100) {
        // 经验/金币：优先于躲普通小怪，直接奔（近的贴脸也吃）
        const g = goalDir('exp', ggx, ggy, ggD);
        dx = g.ux*3.0*near(g.d) + ex*0.3 + bx*0.4;
        dy = g.uy*3.0*near(g.d) + ey*0.3 + by*0.4;
      } else {
        // 无目标：被大群围(<90)才轻规避，否则等待
        dx = ex + bx; dy = ey + by;
      }
      const m=Math.hypot(dx,dy);
      if (m>0.001) { G.dir.x=dx/m; G.dir.y=dy/m; } else { G.dir.x=0; G.dir.y=0; }
      if (f.keyboardInput) { f.keyboardInput.dir.x=G.dir.x; f.keyboardInput.dir.y=G.dir.y; }
      G.enemies=enemies.length; G.nearest=Math.round(nearEnemy);
      G.minute=f.minute;
      G.battleId=f.launchData && f.launchData.battleId;
      G.leftReviveNum=f.launchData && f.launchData.leftReviveNum;
    } catch(e) { G.err=String(e).slice(0,120); }
  }, 120);
  return 'ok';
}
"""

# ---------------- 注入的无敌模式 ----------------
# 机制（2026-09-09 逆向 player 原型链源码确认）：
#   setInvincible(t){ state.invincibleUntil = max(state.invincibleUntil||0, Date.now()+1000*t) }
#   isInvincible(){ return state.invincibleUntil > Date.now() }
#   setHP() 内首行判定：if (减血 && target.isInvincible()) return 0;   -> 伤害被完全吞掉
# 因此持续维持 state.invincibleUntil 即可真免伤（不是改血量，HP 条仍是正常数值）。
# 实测：5.5 分钟、敌人贴脸 8 距离，HP 恒定不掉，未死亡；可越过原本 4-5 分钟的暴毙点。
GOD_INTERVAL_MS = 300
GOD_MODE_JS = r"""
(opt) => {
  const on = !(opt && opt.god === false);
  if (window.__GOD_T__) { clearInterval(window.__GOD_T__); window.__GOD_T__ = null; }
  window.__GOD = null;
  if (!on) return 'off';
  const findFight = () => { let r=null; const w=n=>{ if(r||!n) return;
      for(const c of (n.components||[])) if(c.__classname__==='fight'){r=c;return;}
      for(const ch of (n.children||[])) w(ch); };
    w(cc.director.getScene()); return r; };
  const G = window.__GOD = {on:false, calls:0, hpMin:null, diedTicks:0, err:null};
  if (window.__GOD_T__) clearInterval(window.__GOD_T__);
  window.__GOD_T__ = setInterval(() => {
    try {
      const f = findFight(); if (!f || !f.player) return;
      const p = f.player;
      if (typeof p.setInvincible === 'function') p.setInvincible(60);
      else if (p.state) p.state.invincibleUntil = Date.now() + 60000;
      G.on = true; G.calls++;
      const hp = p.data && p.data.HP;
      if (typeof hp === 'number' && (G.hpMin === null || hp < G.hpMin)) G.hpMin = hp;
      if (p.state && p.state.lose) G.diedTicks++;
    } catch(e) { G.err = String(e).slice(0,120); }
  }, %d);
  return 'ok';
}
""" % GOD_INTERVAL_MS

# 限伤模式：每次受到的伤害固定为「总血量的 5%~10%」（随机），血量低于 20% 立刻回满。
# ⚠️ 关键机制（源码实测）：
#   setHP(target, opt, mode) 挂在**共享的 role 原型**上，由**攻击方**调用
#   （敌人打玩家展开为 enemy.setHP(player)），所以必须包装原型并判断 target === 玩家。
#   mode 省略时函数内部按阵营推断：this.group === target.group ? '+' : '-'。
#   伤害调用不传 value（默认 0），真实伤害在函数内部按 ATK/hurtPercent 算 ——
#   因此拦到伤害调用后直接塞一个 value（>0 会跳过内部 ATK 计算），即可精确控制伤害量。
LIMIT_DAMAGE_JS = r"""
(opt) => {
  const o = opt || {};
  const LO = 0.05, HI = 0.10, REFILL_BELOW = 0.20;
  const S = window.__LIMIT_DMG = window.__LIMIT_DMG ||
    {on: false, hits: 0, refills: 0, minRatio: 1, player: null, log: [], err: null};
  if (o.on === false) { S.on = false; S.player = null; return 'off'; }
  S.on = true;
  let fc = null;
  const w = n => { if (fc || !n) return;
    for (const c of (n.components || [])) if (c.__classname__ === 'fight') { fc = c; return; }
    for (const ch of (n.children || [])) w(ch); };
  const sc = cc.director.getScene(); if (sc) w(sc);
  if (!fc || !fc.player) return 'no player';
  S.player = fc.player;
  // ⚠️ setHP 由**攻击方**调用（敌人打玩家 = enemy.setHP(player)），而玩家/敌人/精英/Boss
  //    可能来自**不同的类**（各自原型上都有一份 setHP）。所以扫描整个场景，
  //    把每个「真正持有 setHP 的原型」都打上补丁（用 window.__LIMIT_PROTOS 记住已打的，避免重复）。
  const seen = window.__LIMIT_PROTOS = window.__LIMIT_PROTOS || [];
  let patched = 0;
  const scan = n => {
    if (!n) return;
    for (const c of (n.components || [])) {
      if (!c || typeof c.setHP !== 'function') continue;
      let pr = Object.getPrototypeOf(c), d = 0;
      while (pr && d < 6) {
        if (Object.prototype.hasOwnProperty.call(pr, 'setHP')) break;
        pr = Object.getPrototypeOf(pr); d++;
      }
      if (!pr || seen.indexOf(pr) >= 0) continue;
      seen.push(pr);
      const orig = pr.setHP;
      pr.setHP = function (target, e, i) {
        const st = window.__LIMIT_DMG;
        const self = st && st.on ? st.player : null;
        if (self && target === self && self.state && !self.state.lose
            && self.data && self.data.default) {
          let mode = i;
          if (!mode) mode = (this.group === target.group) ? '+' : '-';
          if (mode === '-') {
            const max = self.data.default.HP;
            if (max > 0) {
              const dmg = max * (LO + Math.random() * (HI - LO));
              st.hits++;
              if (st.log.length < 60)
                st.log.push({t: Date.now(), dmg: Math.round(dmg), hp0: Math.round(self.data.HP)});
              const r = orig.call(this, target, Object.assign({}, e, {value: dmg}), '-');
              const ratio = self.data.HP / max;
              if (ratio < st.minRatio) st.minRatio = ratio;
              if (ratio < REFILL_BELOW) {
                orig.call(this, target, {value: max}, '+');   // 低于 20% 立刻回满
                st.refills++;
              }
              return r;
            }
          }
        }
        return orig.apply(this, arguments);
      };
      patched++;
    }
    for (const ch of (n.children || [])) scan(ch);
  };
  scan(cc.director.getScene());
  S.protos = seen.length;
  S.playerCls = fc.player.__classname__ || '?';
  return patched ? ('patched+' + patched) : 'on';
}
"""

# 停服/活动公告浮层：它是**外层 H5 的 HTML 弹窗**（不是 Cocos 节点！），
# 所以 popupParent 那套完全看不到它 —— 它会盖住画布，导致「开始游戏」点不动、卡住不开下一把。
JS_NOTICE_INFO = r"""
() => {
  const c = document.querySelector('div[class*="index-module_container"]');
  if (!c) return null;
  const t = (c.innerText || '');
  if (!/公告|停服|升级维护|亲爱的玩家/.test(t)) return null;
  const b = c.querySelector('button[class*="index-module_close"]');
  return {len: t.length, hasClose: !!b, head: t.slice(0, 60)};
}
"""

JS_CLOSE_NOTICE = r"""
() => {
  // 类名带构建 hash，用子串匹配；先找公告容器内的关闭按钮
  const c = document.querySelector('div[class*="index-module_container"]');
  if (c) {
    const b = c.querySelector('button[class*="index-module_close"]')
           || [...c.querySelectorAll('button,div,span,i,a')].find(e => {
                const t = (e.innerText || '').trim();
                return t === '关闭' || /^[×✕✖]$/.test(t); });
    if (b) { try { b.click(); } catch (e) {} return 'clicked'; }
  }
  // 兜底：任何文字为「关闭」/× 的小按钮
  for (const b of document.querySelectorAll('button,div,span,i,a')) {
    const t = (b.innerText || '').trim();
    if (t !== '关闭' && !/^[×✕✖]$/.test(t)) continue;
    const r = b.getBoundingClientRect();
    if (r.width < 10 || r.height < 10 || r.width > 160) continue;
    try { b.click(); } catch (e) {}
    return 'fallback';
  }
  return 'none';
}
"""

# 节点世界坐标 -> 页面 CSS 坐标
JS_WORLD_TO_CSS = r"""
(pos) => {
  const vis = cc.view.getVisibleSize();
  const canvas = document.querySelector('canvas');
  const r = canvas.getBoundingClientRect();
  return [r.left + pos.x / vis.width * r.width,
          r.top + (vis.height - pos.y) / vis.height * r.height];
}
"""

# 列出弹窗内全部按钮（含文字），由 Python 决策，避免误点付费项
JS_POPUP_TARGET = r"""
(args) => {
  const s = cc.director.getScene(); let pp = null;
  (function w(n){ if(pp) return; if(n.name==='popupParent'){pp=n;return;}
    for(const c of n.children) w(c); })(s);
  if (!pp) return null;
  const pops = pp.children.filter(c=>c.activeInHierarchy);
  if (!pops.length) return null;
  let node = pops.find(c=>c.name===args.popup);
  if (!node) return null;
  if (args.child) {
    const dig=(n,d)=>{ if(!n.children||!n.children.length) return null;
      for(const c of n.children){ if(c.name===args.child && c.activeInHierarchy) return c;
        const r=dig(c,d+1); if(r) return r; } return null; };
    const ch = dig(node,0); if (!ch) return null;
    node = ch;
    const wp = node.worldPosition;
    return {buttons:[{name:node.name, wp:{x:wp.x,y:wp.y}, label:childLabel(node)}]};
  }
  const buttons = [];
  function childLabel(n){ let s='';
    (function w3(m){for(const c of (m.components||[])) if(typeof c.string==='string') s+=c.string;
      for(const c of (m.children||[])) w3(c);})(n); return s.trim(); }
  (function w2(n){
    const hasBtn=(n.components||[]).some(c=>c.__classname__==='cc.Button' || c instanceof cc.Button);
    if (hasBtn && n.activeInHierarchy) {
      const wp=n.worldPosition;
      buttons.push({name:n.name, wp:{x:wp.x,y:wp.y}, label:childLabel(n)});
    }
    for(const c of (n.children||[])) w2(c);
  })(node);
  return {buttons, revive: node.name==='fightPause' && /复活|鱼翅|送出/.test(childLabel(node))};
}
"""

JS_ACTIVE_POPUPS = r"""
() => {
  const s = cc.director.getScene(); let pp=null;
  if (!s) return [];
  (function w(n){ if(pp) return; if(n.name==='popupParent'){pp=n;return;}
    for(const c of n.children) w(c); })(s);
  if (!pp) return [];
  return pp.children.filter(c=>c.activeInHierarchy).map(c=>c.name);
}
"""

# 战斗内关键节点世界坐标（stopBtn/finalSkillButton/击杀金币/计时）
JS_HUD = r"""
() => {
  let fight=null;const w=n=>{if(fight)return;for(const c of(n.components||[]))
    if(c.__classname__==='fight'){fight=n;return;}
    for(const ch of(n.children||[]))w(ch);};w(cc.director.getScene());
  if(!fight) return null;
  const find=(name)=>{let r=null;(function w2(n){if(r)return;if(n.name===name){r=n;return;}
    for(const c of (n.children||[])) w2(c);})(fight);return r;};
  const labelStr=(n)=>{ if(!n) return ''; let s='';
    (function w3(m){for(const c of (m.components||[])) if(typeof c.string==='string') s+=c.string;
      for(const c of (m.children||[])) w3(c);})(n); return s.trim(); };
  const wp=(n)=>{ if(!n) return null; const p=n.worldPosition; return {x:p.x,y:p.y}; };
  return {
    stopBtn: wp(find('stopBtn')),
    finalSkillButton: wp(find('finalSkillButton')),
    finalSkillCount: labelStr(find('countBadge')),
    kills: labelStr(find('killCount')),
    gold: labelStr(find('goldCount')),
    timer: labelStr(find('secondLabel')),
    level: labelStr(find('levelLabel')),
  };
}
"""

JS_HAS_FIGHT = """() => {
  if (!window.cc || !cc.director.getScene) return false;
  let found = false;
  const w = (n) => { if (found || !n) return;
    for (const c of (n.components || [])) if (c.__classname__ === 'fight') { found = true; return; }
    for (const ch of (n.children || [])) w(ch); };
  const s = cc.director.getScene(); if (s) w(s);
  return found;
}"""

# 技能实时状态（技能档案抓取）：已拥有技能 + 本轮候选
JS_SKILLS_STATE = r"""
() => {
  let fc=null; const w=n=>{if(fc)return;for(const c of(n.components||[]))
    if(c.__classname__==='fight'){fc=c;return;}for(const ch of(n.children||[]))w(ch);};
  w(cc.director.getScene());
  if(!fc) return null;
  return {active: (fc.serverActiveSkills||[]).map(a=>({type:a.skillType, name:a.skillName||null,
           level:a.level, num:a.num, max:a.max})),
          choices: (fc.serverSkillChoices||[]).map(c=>({type:c.skillType, num:c.num}))};
}
"""

# 升级弹窗三张候选卡的文字
JS_SKILL_CARDS = r"""
() => {
  const s = cc.director.getScene(); let pp = null;
  (function w(n){ if(pp) return; if(n.name==='popupParent'){pp=n;return;}
    for(const c of n.children) w(c); })(s);
  if (!pp) return null;
  const pop = pp.children.find(c=>c.name==='fightUpLevel' && c.activeInHierarchy);
  if (!pop) return null;
  const textOf = (n) => { let t='';
    (function w2(m){ for(const c of (m.components||[])) if(typeof c.string==='string') t+=c.string;
      for(const c of (m.children||[])) w2(c); })(n); return t.trim(); };
  const bg = pop.getChildByName('bg');
  const cards = bg && bg.getChildByName('cards');
  if (!cards) return null;
  // 卡片等级状态（源码 fightUpLevel.renderLevelStatus）：
  //   statusNewNode 节点名 = 'new'  -> 新技能（level 0）
  //   statusMaxNode 节点名 = 'max'  -> level 已达 maxLevel-1（选后到 6 级）
  //   starNodes     节点名 = 'star0..starN' -> 点亮颗数 = level+1（level 1~4）
  const badgeOf = (n) => {
    let badge = null, stars = 0;
    (function w3(m){
      for (const c of (m.children||[])) {
        if (!c.activeInHierarchy) continue;
        if (c.name === 'new' || c.name === 'statusNew') badge = badge || 'new';
        else if (c.name === 'max' || c.name === 'statusMax') badge = 'max';
        else if (/^star-?\d+$/.test(c.name)) stars++;
        w3(c);
      }
    })(n);
    return {badge: badge, stars: stars};
  };
  const out = [];
  for (const card of ['skillCard0','skillCard1','skillCard2']) {
    const node = cards.getChildByName(card);
    if (node && node.activeInHierarchy) {
      const wp = node.worldPosition;
      const b = badgeOf(node);
      out.push({idx: parseInt(card.slice(-1), 10), text: textOf(node),
                max: b.badge === 'max', badge: b.badge, stars: b.stars,
                wp: {x: wp.x, y: wp.y}});
    }
  }
  return out;
}
"""

# 技能上下文：已有主动技能(名/等级) + 被动数量 + 本轮候选
# 用于把「卡片文本」映射到「该技能当前等级」——这是判定满级浪费/升6质变的关键
JS_CHOICES = r"""
() => {
  let fc=null; const w=n=>{if(fc)return;for(const c of(n.components||[]))
    if(c.__classname__==='fight'){fc=c;return;}for(const ch of(n.children||[]))w(ch);};
  w(cc.director.getScene());
  if(!fc) return null;
  const actives = (fc.serverActiveSkills||[]).map(a=>({
    name: a.skillName || null, type: a.skillType, level: a.level || 0}));
  let passiveNum = 0;
  try { passiveNum = Object.keys(fc.player.passiveSkill||{}).length; } catch(e) {}
  const chs = (fc.serverSkillChoices||[]).map(c => ({
    type: c.skillType, num: c.num,
    have: actives.some(a=>a.type===c.skillType)}));
  return {choices: chs, actives: actives, passiveNum: passiveNum};
}
"""

JS_SNAPSHOT = r"""
() => {
  const G = window.__BOT_STATE || {};
  const f = window.__BOT_HELPERS && __BOT_HELPERS.getFight();
  const o = {ts: Date.now()/1000, enemies: G.enemies, nearest: G.nearest,
             nearestDrop: G.nearestDrop,
             minute: G.minute, battleId: G.battleId, leftReviveNum: G.leftReviveNum,
             dir: G.dir, popups: [], fight: !!f, threats: (G.threats||[]).slice(0,20),
             threatSeen: G.threatSeen ? Object.assign({}, G.threatSeen) : {},
             dropTypes: G.dropTypes ? Object.assign({}, G.dropTypes) : {},
             eliteMode: !!G.eliteMode, eliteD: G.eliteD, elites: G.elites,
             chest: G.chest, buff: G.buff, rare: G.rare,
             bosses: G.bosses, bossD: G.bossD, hunt: G.hunt};
  try {
    if (f) {
      const p = f.player.node.worldPosition;
      o.pos = [Math.round(p.x), Math.round(p.y)];
      o.hp = f.player.data ? f.player.data.HP : null;
      o.maxhp = (f.player.data && f.player.data.default) ? f.player.data.default.HP : null;
      try { o.inv = f.player.isInvincible ? f.player.isInvincible() : null; } catch(e) {}
      if (window.__GOD) o.god = {on: window.__GOD.on, calls: window.__GOD.calls,
                                 hpMin: window.__GOD.hpMin, died: window.__GOD.diedTicks};
      if (window.__LIMIT_DMG) o.limit = {on: window.__LIMIT_DMG.on,
                                         hits: window.__LIMIT_DMG.hits,
                                         refills: window.__LIMIT_DMG.refills,
                                         minRatio: window.__LIMIT_DMG.minRatio,
                                         protos: window.__LIMIT_DMG.protos};
      o.skills = f.activeSkills ? f.activeSkills.length : null;
      o.stage = f.launchData ? f.launchData.stage : null;
      // 经验条进度(0-100) 与 待处理升级轮（诊断 12 级卡升级问题）
      try {
        o.exp = f.expProgressBar ? Math.round((f.expProgressBar.progress || 0) * 100) : null;
      } catch(e) { o.exp = null; }
      try {
        o.upgradeRoundId = f.upgradeRoundId;
        o.skillChoiceRoundId = f.skillChoiceRoundId;
      } catch(e) {}
    }
    // 敌方/全弹道实体统计（bulletItem/stonyItem 疑似弹道，用于调试躲避）
    const find2 = (pred) => { const r=[]; const w=n=>{ if(!n||!n.components) return;
        for(const c of n.components) if(pred(c)) r.push(c);
        for(const ch of (n.children||[])) w(ch); };
      const s=cc.director.getScene(); if(s) w(s); return r; };
    const bis = find2(c=>c.__classname__==='bulletItem');
    const sis = find2(c=>c.__classname__==='stonyItem');
    o.bullets = {bi: bis.length, si: sis.length};
    if (bis.length || sis.length) {
      const it = (bis[0] || sis[0]);
      const ch=[]; let e=it.node; while(e && ch.length<5){ ch.push(e.name); e=e.parent; }
      const fd={}; for(const k of Object.keys(it)){ if(k.startsWith('_')) continue;
        const v=it[k]; if(typeof v==='number'||typeof v==='boolean'||typeof v==='string') fd[k]=v; }
      const q=it.node.worldPosition;
      o.bulletSample = {cls: it.__classname__, chain: ch.join('>'),
                        pos:[Math.round(q.x),Math.round(q.y)], f: JSON.stringify(fd).slice(0,200)};
    }
    const s = cc.director.getScene(); let pp=null;
    (function w(n){ if(pp) return; if(n.name==='popupParent'){pp=n;return;}
      for(const c of n.children) w(c); })(s);
    if (pp) o.popups = pp.children.filter(c=>c.activeInHierarchy).map(c=>c.name);
  } catch(e) { o.err = String(e).slice(0,80); }
  return o;
}
"""

# 调试专用：统计浏览器动画帧回调频率，和游戏自身的模拟速度分开记录。
JS_RENDER_SAMPLE = r"""
enabled => {
  let p = window.__knightFrames;
  if (!enabled) {
    if (p) cancelAnimationFrame(p.id);
    delete window.__knightFrames;
    return null;
  }
  const now = performance.now();
  if (!p) {
    p = window.__knightFrames = {frames:0, start:now};
    function count() {
      p.frames++;
      p.id = requestAnimationFrame(count);
    }
    p.id = requestAnimationFrame(count);
  }
  const elapsed = now - p.start;
  const fps = elapsed > 0 ? Math.round(p.frames * 10000 / elapsed) / 10 : null;
  p.start = now;
  p.frames = 0;
  return {fps, visibility:document.visibilityState, focused:document.hasFocus()};
}
"""

# 开局前的短时检查只返回是否正常。即使关掉诊断采集也不能在隐藏或停帧时扣体力。
JS_RENDER_READY = r"""
() => new Promise(resolve => {
  if (document.hidden) return resolve(false);
  const start = performance.now();
  let frames = 0, id;
  const timeout = setTimeout(() => {
    cancelAnimationFrame(id);
    resolve(false);
  }, 800);
  function tick() {
    const elapsed = performance.now() - start;
    frames++;
    if (document.hidden || elapsed >= 500) {
      clearTimeout(timeout);
      resolve(!document.hidden && frames * 1000 >= elapsed * 10);
    } else id = requestAnimationFrame(tick);
  }
  id = requestAnimationFrame(tick);
})
"""

# 在同一次页面调用里核对体力、消耗和点击目标。忽略旁边的抽奖链接和获取体力按钮。
JS_START_INFO = r"""
(click) => {
  const entry = document.querySelector('[class*="Overview-module_staminaEntry"] strong');
  const btn = document.querySelector('button[data-type="game"]');
  const amount = (entry?.textContent || '').trim().match(/^(\d+)\s*\/\s*(\d+)$/);
  if (!amount || !entry.getClientRects().length) return {status:'nf'};
  const left = Number(amount[1]), total = Number(amount[2]);
  if (left === 0) return {status:'exhausted', left, total};
  if (!btn || !btn.getClientRects().length) return {status:'nf'};
  const label = (btn.innerText || '').replace(/\s/g,'');
  const aria = (btn.getAttribute('aria-label') || '').replace(/\s/g,'');
  if (label !== '消耗1点体力' || (aria && aria !== '开始游戏，消耗1点体力'))
    return {status:'unknown',left,total,label:label.slice(0,48),aria:aria.slice(0,48),
            disabled:btn.disabled || btn.getAttribute('aria-disabled') === 'true',
            visibility:getComputedStyle(btn).visibility};
  if (btn.disabled || btn.getAttribute('aria-disabled') === 'true') return {status:'nf'};
  if (click && click.hero) {
    const href = document.querySelector('a[data-type="hero"]')?.getAttribute('href');
    const hero = href?.match(/[?&]hid=(\d+)(?:&|#|$)/);
    if (!hero || +hero[1] !== click.hero) return {status:'changed'};
  }
  if (click && document.hidden) return {status:'render-unavailable'};
  if (click) btn.click();
  return {status:'ok', left, total};
}
"""


def ts():
    return datetime.datetime.now().strftime("%H:%M:%S")


# GUI / 外部日志订阅（线程安全：回调由调用方自行入队）
_LOG_SINKS = []


def add_log_sink(fn):
    if fn not in _LOG_SINKS:
        _LOG_SINKS.append(fn)


def log(*a):
    s = "[%s] %s" % (ts(), " ".join(str(x) for x in a))
    try:
        if sys.stdout is not None:      # 打包为窗口程序时 stdout 为 None
            print(s, flush=True)
    except Exception:
        pass
    for fn in list(_LOG_SINKS):
        try:
            fn(s)
        except Exception:
            pass


def timer_seconds(timer):
    match = re.fullmatch(r"(\d+):([0-5]\d)", timer or "")
    return int(match[1]) * 60 + int(match[2]) if match else None


class BattleProgress:
    """短窗口发现低速。只有持续无进展并且唤醒多次无效才允许重载。"""
    def __init__(self):
        self.last_progress = self.last_wake = time.monotonic()
        self.wakes = 0
        self.remaining = None
        self.peaks = {}
        self.samples = deque()

    def observe(self, st):
        now = time.monotonic()
        hud = st.get("hud") or {}
        remaining = timer_seconds(hud.get("timer"))
        advanced = False
        if remaining is not None:
            if self.remaining != remaining:
                advanced = True
            if self.remaining is not None and remaining > self.remaining:
                self.samples.clear()  # Boss 阶段换表
            self.remaining = remaining
        for key, value in (("kills", hud.get("kills")), ("upgrade", st.get("upgradeRoundId")),
                           ("exp", st.get("exp"))):
            text = str(value).replace(",", "")
            if text.isdecimal() and int(text) > self.peaks.get(key, -1):
                self.peaks[key] = int(text)
                advanced = True
        if advanced:
            self.last_progress = now
            self.wakes = 0
        idle = now - self.last_progress
        if idle >= STALL_TIMEOUT and self.wakes >= 3:
            return "reload", 0
        progress = None
        if remaining is None or st.get("popups"):
            self.samples.clear()
        else:
            self.samples.append((now, remaining))
            while len(self.samples) > 1 and now - self.samples[1][0] >= PROGRESS_WINDOW:
                self.samples.popleft()
            if now - self.samples[0][0] >= PROGRESS_WINDOW:
                progress = self.samples[0][1] - remaining
        slow = progress is not None and progress < MIN_PROGRESS
        if (slow or idle >= PROGRESS_WINDOW) and now - self.last_wake >= PROGRESS_WINDOW:
            self.samples.clear()
            self.last_wake = now
            self.wakes += 1
            return "wake", progress
        return "wait", progress


class MagicKnightBot:
    def __init__(self, rid=2561707, rounds=0, headless=False, no_move=False, god=False,
                 gap_min=0.0, gap_max=0.0, limit_dmg=False, weekly=False, debug=True):
        self.panel_url = ("https://www.douyu.com/pages/vibe-lab-act202608-game/home"
                          "?rid=%d&isAnchorSide=0" % rid)
        self.rounds = rounds
        self.weekly = weekly
        self.debug = debug
        self._window_session = None
        self._sampling = False
        self._start_mismatches = deque(maxlen=12)
        self.weekly_plan = None
        self.headless = headless
        self.no_move = no_move
        self.god = god
        self.limit_dmg = limit_dmg      # 限伤模式：伤害固定 5%~10% 总血量，<20% 回满
        self.gap_min = float(gap_min or 0)   # 两局之间随机等待下限（分钟）
        self.gap_max = float(gap_max or 0)   # 上限；<=0 表示不等待，立即开下一把
        self._stop = False            # GUI 停止按钮置 True，主循环各检查点退出
        os.makedirs(LOGDIR, exist_ok=True)

    def request_stop(self):
        self._stop = True

    def round_gap(self):
        """一局结束后到下一局之间的随机等待（分钟）。

        未填 / 填 0 -> 立即开下一把。等待期间每秒检查停止信号，每 30 秒报一次剩余时间。
        """
        lo, hi = self.gap_min, self.gap_max
        if hi <= 0 and lo <= 0:
            log("随机间隔未设置 -> 立即开下一把")
            return
        if hi <= 0:                      # 只填了下限，按固定值处理
            hi = lo
        if lo > hi:
            lo, hi = hi, lo
        wait_s = random.uniform(lo, hi) * 60.0
        pretty = ("约 %d 秒" % round(wait_s)) if wait_s < 60 else \
                 ("约 %d 分 %02d 秒" % (int(wait_s // 60), int(wait_s % 60)))
        log("随机间隔 %.1f~%.1f 分钟 -> 本局等待 %s 后开下一把" % (lo, hi, pretty))
        nxt = time.time() + wait_s
        last_log = time.time()
        while True:
            left = nxt - time.time()
            if left <= 0:
                break
            if self._stop:
                log("等待期间收到停止信号，退出")
                return
            time.sleep(min(1.0, left))
            if time.time() - last_log >= 30:
                last_log = time.time()
                left = int(max(0, nxt - time.time()))
                log("  距下一把还有 %d 分 %02d 秒" % (left // 60, left % 60))
        if self._stop:
            return
        log("等待结束，开始下一把")

    # ---------- 基础 ----------
    @staticmethod
    def _kill_stale_chrome():
        return kill_stale_chrome()

    def start_browser(self):
        if not CHROME:
            raise RuntimeError("未检测到 Chrome/Edge 浏览器，请先安装 Google Chrome，"
                               "或设置环境变量 CHROME_PATH 指向 chrome.exe")
        self.pw = sync_playwright().start()
        self.ctx, exe = launch_persistent(self.pw, PROFILE, headless=self.headless)
        log("浏览器: %s" % exe)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self.panel_state = {"body": ""}

        def on_resp(r):
            if "panelInfo" in r.url:
                try:
                    self.panel_state["body"] = r.text()[:200]
                except Exception:
                    pass
        self.ctx.on("response", on_resp)

    def stop(self):
        try:
            self.ctx.close()
        except Exception:
            pass
        try:
            self.pw.stop()
        except Exception:
            pass

    def open_panel(self):
        pg = self.page
        pg.goto(self.panel_url, wait_until="domcontentloaded", timeout=60000)
        for i in range(40):
            if self._stop:
                return
            time.sleep(2)
            try:
                if pg.evaluate("() => !!(window.cc && cc.director.getScene && cc.director.getScene())"):
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("Cocos 引擎加载超时（未登录？网络？）")
        time.sleep(3)
        if "用户未登录" in self.panel_state.get("body", ""):
            raise RuntimeError("斗鱼未登录：请先在助手中点击「登录斗鱼」")
        log("面板就绪")

    def dismiss_notice(self):
        """关掉外层 H5 的停服/活动公告浮层。

        ⚠️ 它是 HTML 弹窗（`div[class*=index-module_container]` + `button[class*=index-module_close]`），
        不是 Cocos 节点，所以 popupParent 那套逻辑看不到它；它会盖住画布让「开始游戏」点不动。
        """
        try:
            info = self.page.evaluate(JS_NOTICE_INFO)
            if not info:
                return False
            log("检测到公告弹窗（%s…），关闭它" % (info.get("head", "")[:28]))
            r = self.page.evaluate(JS_CLOSE_NOTICE)
            log("  关闭结果: %s" % r)
            time.sleep(0.8)
            return r != "none"
        except Exception as e:
            log("关闭公告失败:", str(e)[:80])
            return False

    def _check_start(self, phase, *, start=False, retries=10):
        """只重试尚未点击的文案不匹配。点击前仍须重新核对渲染、费用和英雄。"""
        for attempt in range(retries + 1):
            if self._stop:
                return {"status": "stopped"}
            info = self.page.evaluate(JS_START_INFO, False)
            check = phase
            if start and info["status"] == "ok":
                if not self.wait_render_ready():
                    return {"status": "stopped" if self._stop else "render-unavailable"}
                if self._stop:
                    return {"status": "stopped"}
                click = {"hero": self.weekly_plan.hero} if self.weekly_plan else True
                check = "before-click"
                info = self.page.evaluate(JS_START_INFO, click)
            if info["status"] != "unknown":
                return info
            if not attempt:
                log("开局按钮消耗暂时无法确认，等待页面稳定后重新核对")
            if self.debug and attempt in (0, retries):
                self._start_mismatches.append({"ts": time.time(), "phase": check,
                                               "attempt": attempt + 1, **info})
            if attempt < retries:
                time.sleep(0.5)
        return info

    def click_start(self, wait=30):
        """仅允许明确消耗 1 点体力的开局，余量从当前面板实时读取。"""
        for _ in range(wait * 2):
            info = self._check_start("start", start=True, retries=min(10, wait * 2 - 1))
            status = info["status"]
            if status == "ok":
                log("当前体力 %d/%d，点击开始游戏（消耗 1 点体力）" %
                    (info["left"], info["total"]))
            if status != "nf":
                return status
            time.sleep(0.5)
        return "nf"

    def wait_render_ready(self):
        for attempt in range(4):
            if self._stop:
                return False
            try:
                if attempt:
                    self.restore_window()
                    for _ in range(5):
                        if self._stop:
                            return False
                        time.sleep(1)
                if self.window_state() != "minimized" and self.page.evaluate(JS_RENDER_READY):
                    return True
            except Exception as exc:
                log("渲染检查失败", type(exc).__name__)
            log("开局前画面刷新异常，暂不开局（%d/4）" % (attempt + 1))
        return False

    def wait_fight(self, timeout=30):
        for _ in range(timeout * 2):
            if self._stop:
                return False
            time.sleep(0.5)
            try:
                if self.page.evaluate(JS_HAS_FIGHT):
                    return True
            except Exception:
                pass
        return False

    # ---------- 弹窗处理 ----------
    # 涉及付费（鱼翅）的按钮文字特征 —— 一律回避
    PAY_WORDS = ("鱼翅", "充值", "购买", "支付", "¥", "元", "元/", "获得", "升级", "购买次数")

    def popup_click(self, popup, child=None, prefer="free"):
        """返回实际点击的按钮。结算需确认弹窗已消失才算成功。"""
        t = self.page.evaluate(JS_POPUP_TARGET, {"popup": popup, "child": child})
        if not t or not t.get("buttons"):
            return False
        btns = t["buttons"]

        if popup == "fightStop":
            # 胜利时收下奖励，失败后退出。同名节点也要校验文案。
            b = next((b for b in btns if b["name"] == "collectButton" and b["label"] == "收下"), None)
            if not b:
                b = next((b for b in btns if b["label"] == "退出"), None)
        elif child:
            b = btns[0]
        elif popup == "fightPause":
            # 实测失败复活页的「继续游戏」消耗鱼翅。
            target = "继续游戏" if prefer == "resume" and not t.get("revive") else "结束游戏"
            b = next((b for b in btns if b["label"] == target), None)
        else:
            b = next((b for b in btns
                      if (prefer != "secondary" or b["name"] == "secondaryButton")
                      and b["label"] and not any(w in b["label"] for w in self.PAY_WORDS)), None)
        if not b:
            log("  弹窗[%s] 未找到可确认的免费按钮，跳过" % popup)
            return None
        css = self.page.evaluate(JS_WORLD_TO_CSS, b["wp"])
        if popup == "fightStop":
            viewport = self.page.viewport_size
            if not (0 <= css[0] < viewport["width"] and 0 <= css[1] < viewport["height"]):
                log("结算按钮在画面外，调整竖屏后重新定位", css)
                width, height = GAME_VIEWPORT
                self.page.set_viewport_size({"width": width, "height": height})
                return False
        self.page.mouse.click(css[0], css[1])
        if popup == "fightStop":
            try:
                self.page.wait_for_function(
                    "() => !(" + JS_ACTIVE_POPUPS + ")().includes('fightStop')", timeout=3000)
            except PWTimeoutError:
                log("点击%s后结算弹窗仍在，等待重试" % b["label"], css)
                return False
            log("已确认结算弹窗关闭")
        log("  点击弹窗[%s] 按钮=%s 文字='%s'" % (popup, b["name"], b["label"]))
        return b

    # ---- 升级三选一策略 ----
    # 依据（2026-09-08 采集 8 次弹窗 24 张候选卡 + 斗鱼规则帖）：
    #   卡文字 = 技能名 + 描述/升级描述。技能分两类：武器技（火球/剑/龙卷风/炸弹/飞镖/
    #   毒液/反射粒子/陨石...）与属性技（攻击力/生命值上限/经验拾取范围 +5%/10%/20%）。
    #   武器技再次出现时是升级（+数量/冷却降低），叠加输出 > 开新武器。
    # 技能强度分：依据 ACTIVE_SKILL_GROWTH 的 6 级(MAX)成长表（源码实测）
    #   6 级几乎是质变：闪电/炸弹/胡萝卜 num 5→10、激光 num 3→6+scale5、
    #   陨石 cd→0+num5、龙卷风 num 1→5、魔法球 cd→0.1、飞镖/寒冰箭 pierce 无限…
    #   所以「能把技能顶到 6 级的卡」永远是最优解（用户 2026-09-09 指定）。
    SKILL_TIER = {
        "闪电": 95, "炸弹": 95, "胡萝卜": 95, "激光": 95, "陨石": 95,
        "龙卷风": 92, "魔法球": 92, "飞镖": 92, "寒冰箭": 90,
        "火球": 86, "剑": 86, "月光斩": 86, "毒液": 84, "立场": 84,
        "反射粒子": 84, "宝石": 82,
    }
    # 升级类型加成（同一技能内比较用）
    UPGRADE_BONUS = (
        ("终极形态", 40),      # 满级后的终极进化，战力大幅提升
        ("数量翻倍", 30), ("增加数量", 26), ("数量提升", 26), ("数量", 22),
        ("冷却降低", 18), ("冷却小幅降低", 10),
        ("伤害提升", 16), ("伤害大幅提升", 22),
        ("穿透", 14), ("区域扩大", 12), ("范围扩大", 12),
        ("长度升级", 14), ("格挡子弹", 10), ("环绕", 10),
    )
    PASSIVE_ATK = "攻击力"
    PASSIVE_HP = ("生命值上限",)
    SKILL_BLACKLIST = ("经验拾取范围", "拾取范围", "移动速度", "移速", "速度提升")

    @staticmethod
    def match_skill_name(text):
        """卡片文本 -> 技能中文名（取最长前缀匹配）"""
        best = None
        for name in MagicKnightBot.SKILL_TIER:
            if text.startswith(name) and (best is None or len(name) > len(best)):
                best = name
        return best

    def score_card(self, text, level, is_new, n_active, n_passive, max_flag):
        """
        升级三选一 v3（2026-09-09）：
        1) MAX 卡（选后技能直接到 6 级）= 无条件最高优先，立刻选
        2) 已满级(6)的技能卡 = 纯浪费，永不选
        3) 新技能：主动槽 5 个满后无效 -> 降权；否则按技能强度给分
        4) 已有技能：等级越高越值得继续推（集中资源顶满，收益远大于平均升级）
        5) 被动(攻击力/生命/移速/拾取范围)：最多 2 个槽，只留攻击力
        """
        name = self.match_skill_name(text)
        # 被动技能（属性卡）
        if name is None and any(k in text for k in ("攻击力", "生命值上限", "移速", "拾取范围")):
            if any(w in text for w in self.SKILL_BLACKLIST):
                return -100
            if n_passive >= MAX_PASSIVE_NUM:
                return -800
            if self.PASSIVE_ATK in text:
                return 60
            if any(w in text for w in self.PASSIVE_HP):
                return 8
            return -50
        if any(w in text for w in self.SKILL_BLACKLIST):
            return -100
        if level >= MAX_SKILL_LEVEL:
            return -900                    # 已满级(6)，选了没收益
        if max_flag:
            return 100000 + self.SKILL_TIER.get(name, 70)   # 出现就立刻选（用户指定）
        s = self.SKILL_TIER.get(name, 70)
        if level == MAX_SKILL_LEVEL - 1:
            return 10000 + s               # 服务器等级 5->6（即 MAX）亦最优先
        if is_new:
            if n_active >= MAX_ACTIVE_NUM:
                return -800                   # 主动槽已满，新技能无处安放
            s += 25
        else:
            s = s * 0.55 + level * 14         # 等级越高越优先继续推
        for kw, sc in self.UPGRADE_BONUS:
            if kw in text:
                s += sc
                break
        return s

    def weekly_choice(self, scored, actives, choices, passive_count, picks_done=0):
        """给不能再漏的目标留槽，临近结算或被迫拿新技能时尽量积累有效进度。"""
        free = MAX_ACTIVE_NUM - len(actives)
        if free <= 0:
            return scored[0], "主动槽已满"
        owned = {a.get("type") for a in actives}
        if (not owned or None in owned or len(owned) != len(actives)
                or len(choices) != len(scored) or any(c.get("type") is None for c in choices)):
            return scored[0], "技能信息不足"
        plan = self.weekly_plan
        pending = [(sid, name) for sid, name in plan.targets if sid not in owned]
        if not pending:
            return scored[0], "目标已拿齐"
        new_cards = {}
        keep_slot = []
        for row in scored:
            score, _, card, _, level, name, badge = row
            idx = card["idx"]
            if idx >= len(choices):
                return scored[0], "候选卡不完整"
            sid = choices[idx]["type"]
            if sid in owned:
                if badge != "new" and level < MAX_SKILL_LEVEL and score >= 0:
                    keep_slot.append(row)
            elif (passive_count < MAX_PASSIVE_NUM and
                  card["text"].startswith((self.PASSIVE_ATK, *self.PASSIVE_HP, *self.SKILL_BLACKLIST))):
                keep_slot.append(row)
            elif badge == "new":
                new_cards[sid] = row

        def offered(sid, name):
            return sid in new_cards and new_cards[sid][2]["text"].startswith(name)

        for sid, name in pending:
            if offered(sid, name):
                return new_cards[sid], "周成就目标"
        missing = {sid for sid, _ in pending}
        manual = [d for d in plan.skill_details if d["id"] in missing and d["manual_picks"]]
        early = picks_done < WEEKLY_WAIT_PICKS
        # 只拦截挤占紧缺槽位的备选。已经出现的本局目标直接拿，避免白等。
        if keep_slot and early:
            urgent = [d for d in manual if d["planned"] == plan.budget
                      or (d["next_need"] == 1 and not d["starter_rounds"])]
            if len(urgent) >= free:
                return keep_slot[0], "为紧急周成就目标留槽"
        for sid, name in plan.alternatives:
            if offered(sid, name):
                return new_cards[sid], "周成就备选"
        if keep_slot and len(pending) >= free and (manual or early):
            return keep_slot[0], "保留技能槽"
        # 被迫拿新技能，或末段只剩积累进度的目标时，跳过已完成或已由伴生覆盖的技能。
        progress = [d for d in plan.skill_details if d["starter_rounds"] < d["next_need"]
                    and offered(d["id"], d["name"])]
        if progress:
            best = max(progress, key=lambda d: (d["next_stamps"] / d["next_need"],
                                                -d["next_need"], new_cards[d["id"]][0]))
            return new_cards[best["id"]], "积累周成就进度"
        if len(pending) >= free:
            if keep_slot:
                return keep_slot[0], "保留技能槽"
            return scored[0], "无可用留槽卡"
        return scored[0], "目标未出现，有空余槽"

    def pick_skill_card(self, battle_log):
        cards = None
        cho = None
        self._skill_archive = getattr(self, "_skill_archive", {})
        try:
            cards = self.page.evaluate(JS_SKILL_CARDS)
        except Exception as e:
            log("选卡读取失败:", str(e)[:60])
        try:
            cho = self.page.evaluate(JS_CHOICES)
        except Exception as e:
            log("候选结构读取失败:", str(e)[:60])
        if not cards:
            if self.popup_click("fightUpLevel", child="skillCard1"):
                battle_log.append({"ev": "levelup", "pick": "skillCard1(fallback)", "ts": time.time()})
            return

        actives = (cho or {}).get("actives") or []
        n_active = len(actives)
        n_passive = (cho or {}).get("passiveNum") or 0
        lvl_by_name = {}
        lvl_by_type = {}
        for a in actives:
            if a.get("name"):
                lvl_by_name[a["name"]] = a.get("level") or 0
            if a.get("type") is not None:
                lvl_by_type[a["type"]] = a.get("level") or 0
        chs = (cho or {}).get("choices") or []

        scored = []
        for i, c in enumerate(cards):
            text = c["text"]
            name = self.match_skill_name(text)
            badge = c.get("badge")
            sv = 0
            if i < len(chs):
                sv = lvl_by_type.get(chs[i].get("skillType"), 0) or 0
            # 卡片自带等级状态优先（不受 title2 改名影响）：
            #   new -> 0；stars -> 点亮数-1（level 1~4）；max -> level 5（选后 6）
            if badge == "new":
                level = 0
            elif badge == "max":
                level = sv if sv >= MAX_SKILL_LEVEL - 1 else MAX_SKILL_LEVEL - 1
            elif badge == "stars" and c.get("stars"):
                level = max(1, c["stars"] - 1)
            else:
                level = lvl_by_name.get(name, 0) if name else sv
            is_new = (badge == "new") or (bool(i < len(chs)) and not chs[i].get("have"))
            s = self.score_card(text, level, is_new, n_active, n_passive,
                                c.get("max") or ("终极形态" in text))
            scored.append((s, -c["idx"], c, is_new, level, name, badge))
        scored.sort(key=lambda x: -x[0])
        top = scored[0]
        reason = ""
        if self.weekly_plan:
            picks_done = sum(e["ev"] == "levelup" for e in battle_log)
            top, reason = self.weekly_choice(scored, actives, chs, n_passive, picks_done)
        idx = top[2]["idx"]
        css = self.page.evaluate(JS_WORLD_TO_CSS, top[2]["wp"])
        if self._stop:
            return
        self.page.mouse.click(css[0], css[1])
        tag = "MAX" if top[0] >= 10000 else ("新" if top[3] else "升%d" % top[4])
        if reason:
            tag = f"{reason} · {tag}"
        log("  升级选卡 #%d [%s] %s  (score=%d lv=%s %s)" %
            (idx, tag, top[2]["text"][:36], top[0], top[4], top[6] or "-"))
        battle_log.append({"ev": "levelup", "pick": idx, "text": top[2]["text"],
                           "score": top[0], "max": top[0] >= 10000,
                           "all": [c["text"][:40] for c in cards], "ts": time.time()})
        for c in cards:
            key = c["text"][:16]
            ar = self._skill_archive.setdefault(
                key, {"type": None, "seen": 0, "picked": 0, "maxLevel": 0, "levels": []})
            ar["seen"] += 1
            if c["idx"] == idx:
                ar["picked"] += 1
        self._log_data({"ev": "skill_option", "ts": time.time(),
                        "reason": reason or "普通评分", "active_types": list(lvl_by_type),
                        "choice_types": [item.get("type") for item in chs],
                        "options": [{"card": c["text"][:60],
                                     "score": next(x[0] for x in scored if x[2]["idx"] == c["idx"]),
                                     "picked": c["idx"] == idx} for c in cards],
                        "chosen": idx})

    def handle_popups(self, pops, battle_log):
        self._popup_clicks = getattr(self, "_popup_clicks", {})
        self._seen_popups = getattr(self, "_seen_popups", set())
        for pop in pops:
            if pop == "fightUpLevel":
                self.pick_skill_card(battle_log)
                continue
            self._popup_clicks[pop] = self._popup_clicks.get(pop, 0) + 1
            n = self._popup_clicks[pop]
            if pop == "fightStop" and n > 3:
                log("  弹窗[%s] %d 次尝试未关闭，重载面板兜底" % (pop, n - 1))
                self.sh("popup_stuck_%s" % re.sub(r"\W", "_", pop)[:20])
                self.recover_home()
                battle_log.append({"ev": "popup_stuck_reload", "popup": pop, "ts": time.time()})
                return "popup-reload"
            if re.search(r"revive|relive|fuhuo", pop, re.I):
                if self.popup_click(pop, prefer="secondary"):
                    battle_log.append({"ev": "revive_decline", "popup": pop, "ts": time.time()})
                continue
            if pop not in self._seen_popups:
                self._seen_popups.add(pop)
                log("  处理弹窗:", pop)
                self.sh("popup_%s" % re.sub(r"\W", "_", pop)[:24])
            # 低帧率下暂停框可能迟到。付费复活页仍由 popup_click 识别并退出。
            button = self.popup_click(pop, prefer="resume" if pop == "fightPause" else "free")
            if not button:
                continue
            battle_log.append({"ev": "popup", "popup": pop, "click": n,
                               "btn": button["name"], "label": button["label"], "ts": time.time()})
            if pop == "fightStop":
                return "collected" if button["label"] == "收下" else "defeated"
            time.sleep(1.5 if n > 2 else 0.2)

    def sh(self, name):
        try:
            self.page.screenshot(path=os.path.join(LOGDIR, name + ".png"))
        except Exception:
            pass

    def window_state(self, restore=False):
        """只操作助手自己的浏览器窗口，保留最大化及全屏状态。"""
        if self.headless:
            return "headless"
        try:
            if self._window_session is None:
                self._window_session = self.page.context.new_cdp_session(self.page)
            info = self._window_session.send("Browser.getWindowForTarget")
            state = info["bounds"]["windowState"]
            if restore and state == "minimized":
                self._window_session.send("Browser.setWindowBounds", {
                    "windowId": info["windowId"], "bounds": {"windowState": "normal"}})
            return state
        except Exception:
            return "unknown"

    def restore_window(self):
        self.window_state(restore=True)
        self.page.bring_to_front()

    def _render_sample(self, enabled):
        if not enabled and not self._sampling:
            return None
        try:
            sample = self.page.evaluate(JS_RENDER_SAMPLE, enabled)
            self._sampling = enabled
            if enabled and sample:
                sample["windowState"] = self.window_state()
                return sample
        except Exception:
            # 导航或窗口销毁时不能让诊断中断战斗。
            return None

    def resume_battle(self):
        """先恢复显示，仍然缓慢时才尝试免费暂停、继续。"""
        try:
            self.restore_window()
            if self._stop or self.page.evaluate(JS_ACTIVE_POPUPS):
                return
            before = timer_seconds((self.page.evaluate(JS_HUD) or {}).get("timer"))
            for _ in range(4):
                if self._stop:
                    return
                time.sleep(1)
            if self._stop or self.page.evaluate(JS_ACTIVE_POPUPS):
                return
            hud = self.page.evaluate(JS_HUD) or {}
            after = timer_seconds(hud.get("timer"))
            if before is not None and after is not None and (after > before or before - after >= 2):
                return
            if hud and hud.get("stopBtn"):
                css = self.page.evaluate(JS_WORLD_TO_CSS, hud["stopBtn"])
                self.page.mouse.click(css[0], css[1])
                time.sleep(2)
                pops = self.page.evaluate(JS_ACTIVE_POPUPS)
                if not self._stop and pops == ["fightPause"]:
                    self.popup_click("fightPause", prefer="resume")
        except Exception as e:
            log("resume 失败:", str(e)[:80])

    def recover_home(self):
        """重载面板并等待引擎就绪。主页体力和战斗状态仍需单独确认。"""
        if self._stop:
            return False
        log("重载面板页面...")
        try:
            self.page.reload(wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            log("reload 失败:", str(e)[:80])
            return False
        try:
            for _ in range(40):
                if self._stop:
                    return False
                time.sleep(2)
                if self.page.evaluate(
                        "() => !!(window.cc && cc.director.getScene && cc.director.getScene())"):
                    break
            else:
                return False
        except Exception:
            return False
        time.sleep(4)
        self._popup_clicks = {}
        self._seen_popups = set()
        return not self._stop

    def recover_timeout(self, idx, blog):
        """只读取重载后的状态，不在恢复过程中点击开局。"""
        log("第 %d 局连续 %d 秒无进展且多次唤醒无效，检查结算并恢复面板" % (idx, STALL_TIMEOUT))
        self.sh("timeout_%d" % idx)
        if self._stop:
            return "user-stop"
        try:
            if "fightStop" in self.page.evaluate(JS_ACTIVE_POPUPS):
                result = self.handle_popups(["fightStop"], blog)
                if result:
                    return result
        except Exception as exc:
            log("超时后无法检查原场景结算，尝试重载", type(exc).__name__)
        if self.recover_home():
            self.dismiss_notice()
            for _ in range(20):
                if self._stop:
                    return "user-stop"
                if self.page.evaluate(JS_HAS_FIGHT):
                    return "resume"
                panel = self._check_start("recovery")
                if panel["status"] in ("ok", "exhausted"):
                    log("超时后已返回主页，剩余体力 %d" % panel["left"])
                    return "timeout"
                if panel["status"] == "unknown":
                    break
                time.sleep(1)
        return "user-stop" if self._stop else "timeout-unconfirmed"

    # ---------- 单局 ----------
    def _log_data(self, obj):
        """游戏实时数据抓取：技能档案 + 伤害弹道，追加写 logs/gamedata_*.jsonl"""
        if not getattr(self, "_dfn", None):
            return
        try:
            with open(self._dfn, "a", encoding="utf-8") as f:
                f.write(json.dumps(obj, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _inject_battle(self):
        self._render_sample(self.debug)
        if self.god:
            try:
                self.page.evaluate(GOD_MODE_JS, {"god": True})
                log("无敌模式已开启（setInvincible 常驻，真实免伤）")
            except Exception as e:
                log("无敌注入失败:", str(e)[:80])
        self._god_injected = self.god
        if self.limit_dmg:
            try:
                self.page.evaluate(LIMIT_DAMAGE_JS, {"on": True})
                log("限伤模式已开启（每次受伤=总血量 5%~10%，低于 20% 立刻回满）")
            except Exception as e:
                log("限伤注入失败:", str(e)[:80])
        self._limit_injected = self.limit_dmg
        if not self.no_move:
            try:
                self.page.evaluate(MOVE_BOT_JS, {"god": bool(self.god or self.limit_dmg)})
                log("走位 bot 已注入（模式=%s）"
                    % ("无敌猎杀·不躲避" if (self.god or self.limit_dmg) else "常规躲避"))
            except Exception as e:
                log("注入 bot 失败:", e)

    def run_battle(self, idx):
        log("=== 第 %d 局 ===" % idx)
        tsname = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        logfn = os.path.join(LOGDIR, "battle_%s.jsonl" % tsname)
        self._dfn = os.path.join(LOGDIR, "gamedata_%s.jsonl" % tsname)
        if self.weekly_plan:
            p = self.weekly_plan
            self._log_data({"ev": "weekly_plan", "ts": time.time(), "hero": p.hero,
                            "budget": p.budget, "stamps": p.stamps, "targets": p.targets,
                            "starter": p.starter, "alternatives": p.alternatives,
                            "skills": p.skill_details})
        blog = []
        self._seen_popups = set()
        self._popup_clicks = {}
        self._skill_archive = {}     # 技能档案：name/type -> {seen, picked, maxLevel}
        self._last_skills = {}
        st = {}
        self._bmax = {"kills": 0, "gold": 0}   # 局内击杀/金币峰值（局末 hud 会清空）
        self._inject_battle()
        t0 = time.time()
        monitor = BattleProgress()
        resumed = False
        last_dump = 0
        while True:
            if self._stop:
                end_reason = "user-stop"
                break
            # 运行中热切换无敌/限伤（GUI 按钮）：下个 tick 生效，避免跨线程调 Playwright
            if self.god != getattr(self, "_god_injected", None):
                self._god_injected = self.god
                try:
                    self.page.evaluate(GOD_MODE_JS, {"god": bool(self.god)})
                    if not self.no_move:
                        self.page.evaluate(MOVE_BOT_JS, {"god": bool(self.god or self.limit_dmg)})
                    log("模式切换 -> %s" % ("无敌猎杀·不躲避" if self.god else
                                          ("限伤·不躲避" if self.limit_dmg else "常规躲避")))
                except Exception as e:
                    log("切换失败:", str(e)[:80])
            if self.limit_dmg != getattr(self, "_limit_injected", None):
                self._limit_injected = self.limit_dmg
                try:
                    self.page.evaluate(LIMIT_DAMAGE_JS, {"on": bool(self.limit_dmg)})
                    log("限伤模式 -> %s" % ("开启" if self.limit_dmg else "关闭"))
                except Exception as e:
                    log("限伤切换失败:", str(e)[:80])
            # 限伤：每 tick 重新注入以绑定当前战局的 player 对象（原型补丁只需打一次）
            elif self.limit_dmg:
                try:
                    self.page.evaluate(LIMIT_DAMAGE_JS, {"on": True})
                except Exception:
                    pass
            time.sleep(1.0)
            if self._stop:
                end_reason = "user-stop"
                break
            try:
                st = self.page.evaluate(JS_SNAPSHOT)
                st["hud"] = self.page.evaluate(JS_HUD)
            except Exception as e:
                log("快照失败:", str(e)[:80])
                st = {"fight": True, "unavailable": True}
            now = time.time()
            if self.debug != self._sampling:
                self._render_sample(self.debug)
            if now - last_dump >= 5:
                last_dump = now
                try:
                    with open(logfn, "a", encoding="utf-8") as f:
                        f.write(json.dumps(st, ensure_ascii=False) + "\n")
                except Exception:
                    pass
                # ---- 实时数据抓取落盘（技能状态 + 敌弹道轨迹）----
                try:
                    sk = self.page.evaluate(JS_SKILLS_STATE)
                except Exception:
                    sk = None
                rec = {"ev": "state", "ts": now, "battleId": st.get("battleId"),
                       "minute": st.get("minute"),
                       "hud": st.get("hud"),
                       "threats": st.get("threats", []),
                       # 全量诊断字段（精英/经验/掉落/威胁类别/宝箱buff）
                       "threatSeen": st.get("threatSeen"),
                       "enemies": st.get("enemies"), "nearest": st.get("nearest"),
                       "nearestDrop": st.get("nearestDrop"), "pos": st.get("pos"),
                       "exp": st.get("exp"), "upgradeRoundId": st.get("upgradeRoundId"),
                       "eliteMode": st.get("eliteMode"), "eliteD": st.get("eliteD"),
                       "elites": st.get("elites"),
                       "chest": st.get("chest"), "buff": st.get("buff"),
                       "rare": st.get("rare"),
                       "dropTypes": st.get("dropTypes")}
                if self.debug:
                    sample = self._render_sample(True)
                    if sample and self.debug:
                        rec["render"] = sample
                if sk:
                    self._last_skills = sk       # 局末搭配快照用
                    rec["skills"] = sk
                    for a in (sk.get("active") or []):
                        key = a.get("name") or ("type%d" % a.get("type"))
                        ar = self._skill_archive.setdefault(
                            key, {"type": a.get("type"), "seen": 0, "picked": 0,
                                  "maxLevel": 0, "levels": []})
                        ar["maxLevel"] = max(ar["maxLevel"], a.get("level") or 0)
                        if a.get("level") not in ar["levels"]:
                            ar["levels"].append(a.get("level"))
                self._log_data(rec)
            hud = st.get("hud") or {}
            if "fightPause" not in (st.get("popups") or []):
                self._popup_clicks.pop("fightPause", None)
            for key in ("kills", "gold"):
                value = str(hud.get(key) or "").replace(",", "")
                if value.isdecimal():
                    self._bmax[key] = max(self._bmax[key], int(value))
            if st.get("popups"):
                result = self.handle_popups(st["popups"], blog)
                if result:
                    end_reason = result
                    break
            if not st.get("fight"):
                end_reason = "fight-gone"
                break
            # ⚠️ 绝技(finalSkillButton)消耗鱼翅，永不触碰
            action, progress = monitor.observe(st)
            if action == "reload":
                if resumed:
                    end_reason = "timeout-unconfirmed"
                    break
                end_reason = self.recover_timeout(idx, blog)
                blog.append({"ev": "timeout_recovery", "result": end_reason, "ts": time.time()})
                if end_reason != "resume":
                    break
                log("重载后原战斗仍在，继续接管第 %d 局" % idx)
                resumed = True
                monitor = BattleProgress()
                self._inject_battle()
                continue
            if action == "wake" and not self._stop:
                timer = hud.get("timer")
                log("  战斗过慢（%s），尝试恢复窗口并唤醒" % (timer or "计时不可用"))
                self.resume_battle()
                blog.append({"ev": "stall_resume", "timer": timer, "ts": now,
                             "progress": progress})
            if int(now) % 30 == 0:
                log("  局内 分钟=%s 击杀=%s 金币=%s 敌人=%s 最近=%s Boss=%s(%s) 箱=%s 稀有=%s 距=%s 血=%s 无敌=%s 限伤=%s 弹窗=%s" %
                    (hud.get("timer"), hud.get("kills"), hud.get("gold"),
                     st.get("enemies"), st.get("nearest"),
                     st.get("bosses"), st.get("bossD"), st.get("chest"),
                     st.get("rare"), st.get("nearestDrop"), st.get("hp"),
                     st.get("inv"),
                     (("%s次/回满%s/最低%s" % (st["limit"]["hits"], st["limit"]["refills"],
                                          round(st["limit"]["minRatio"], 2)))
                      if st.get("limit") and st["limit"].get("on") else "关"),
                     st.get("popups")))
        self._render_sample(False)
        # 战斗节点可能比结算界面先消失，先收尾再写入胜负。
        if end_reason == "fight-gone":
            for _ in range(8):
                if self._stop:
                    break
                time.sleep(1)
                pops = self.page.evaluate(JS_ACTIVE_POPUPS)
                if pops:
                    result = self.handle_popups(pops, blog)
                    if result:
                        end_reason = result
                        break
                elif self.page.evaluate(JS_START_INFO, False)["status"] != "nf":
                    break
        self.sh("battle_end_%d" % idx)
        log("本局结束（%s），用时 %.0f 秒；事件: %s" %
            (end_reason, time.time() - t0, [e["ev"] for e in blog]))
        with open(logfn, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ev": "battle_end", "reason": end_reason, "events": blog,
                                "ts": time.time()}, ensure_ascii=False) + "\n")
        # 技能档案汇总（本局出现过的所有技能：出现/被选/最高级）
        arc = [{"skill": k, "type": v["type"], "seen": v["seen"],
                "picked": v["picked"], "maxLevel": v["maxLevel"],
                "levels": sorted(v["levels"])} for k, v in self._skill_archive.items()]
        self._log_data({"ev": "skill_archive", "battleId": st.get("battleId"),
                        "reason": end_reason, "archive": arc, "ts": time.time()})
        # ---- 每局技能搭配记录：build + 结局，跨局累积到 logs/builds.jsonl ----
        last_skills = getattr(self, "_last_skills", None) or {}
        active_now = {(a.get("name") or ("type%d" % a.get("type"))): (a.get("level") or 0)
                      for a in (last_skills.get("active") or [])}
        kills = self._bmax["kills"] or (st.get("hud") or {}).get("kills") or ""
        gold = self._bmax["gold"] or (st.get("hud") or {}).get("gold") or ""
        hud_t = (st.get("hud") or {}).get("timer") or ""
        is_victory = end_reason == "collected"
        build_rec = {
            "battleId": st.get("battleId"), "ts": time.time(),
            "duration": round(time.time() - t0), "end": end_reason,
            "victory": bool(is_victory), "stage": st.get("stage"),
            "kills": kills, "gold": gold, "finalTimer": hud_t,
            "build": active_now,
            "picks": [e.get("text", "") for e in blog if e.get("ev") == "levelup"],
        }
        try:
            with open(os.path.join(LOGDIR, "builds.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(build_rec, ensure_ascii=False) + "\n")
        except Exception:
            pass
        log("搭配存档: %s | %s 击杀=%s 金币=%s | %s" % (
            "胜" if is_victory else "败" if end_reason == "defeated" else end_reason,
            round(time.time() - t0), kills, gold,
            ", ".join("%s(%d)" % (k, v) for k, v in sorted(active_now.items(),
                                                           key=lambda x: -x[1]))[:160]))

        return end_reason

    # ---------- 主循环 ----------
    def prepare_weekly(self, weekly, idx):
        for attempt in range(2):
            if self._stop:
                return "stop"
            try:
                if attempt:
                    self.open_panel()
                    self.dismiss_notice()
                panel = self._check_start("weekly-plan")
                if panel["status"] == "exhausted":
                    log("今日体力已用完，停止挂机")
                    return "exhausted"
                if panel["status"] != "ok":
                    raise ValueError("无法确认体力或开局消耗")
                budget = min(self.rounds - idx, panel["left"]) if self.rounds else panel["left"]
                self.weekly_plan = weekly.prepare(budget)
                if not self.weekly_plan:
                    log("周成就：免费可做的档位已全部达成，停止挂机。奖励请手动领取")
                    return "weekly-complete"
                p = self.weekly_plan
                log("周成就：剩余 %d 局，理想新增 %d 枚陪伴印章，本局英雄 %s，伴生技能 %s，目标技能（同屏按序选）%s" %
                    (budget, p.stamps, weekly.hero_names.get(p.hero, p.hero), p.starter[1],
                     "、".join(name for _, name in p.targets) or "按原评分选卡"))
                if p.alternatives:
                    log("周成就：计划内备选 " + "、".join(name for _, name in p.alternatives))
                details = {d["id"]: d for d in p.skill_details}
                if p.targets:
                    log("周成就：下一档 " + "，".join(
                        "%s 差%d胜 +%d章" % (name, details[sid]["next_need"], details[sid]["next_stamps"])
                        for sid, name in p.targets))
                return "ready"
            except InterruptedError:
                return "stop"
            except Exception as e:
                log("周成就：读取进度或确认出战失败，" + ("停止挂机" if attempt else "重试一次"),
                    str(e).partition("\n")[0][:100] or type(e).__name__)
        return "stop"

    def run(self):
        idx = 0
        self._start_mismatches.clear()
        reason = "user-stop"
        last_battle = None
        try:
            if self._stop:
                return
            self.start_browser()
            if self._stop:
                return
            weekly = WeeklyPanel(self.page, lambda: self._stop) if self.weekly else None
            self.open_panel()
            fail = 0
            while True:
                if self._stop:
                    log("收到停止信号，退出")
                    break
                if self.rounds and idx >= self.rounds:
                    reason = "round-limit"
                    log("已完成 %d 局，退出" % self.rounds)
                    break
                self.dismiss_notice()      # 公告浮层会盖住「开始游戏」，开下一把前先清掉
                if weekly:
                    status = self.prepare_weekly(weekly, idx)
                    if status in ("exhausted", "weekly-complete"):
                        reason = status
                        break
                    if status != "ready":
                        reason = "weekly-prepare-failed"
                        return
                res = self.click_start()
                if res == "render-unavailable":
                    reason = res
                    log("无法确认画面恢复正常，停止挂机，未消耗本局体力")
                    return
                if weekly and res not in ("ok", "exhausted"):
                    reason = "weekly-start-" + res
                    log("周成就：开局前状态变化或已停止，取消开局", res)
                    return
                if res == "ok":
                    fail = 0
                elif res in ("exhausted", "unknown", "stopped"):
                    reason = "cost-unknown" if res == "unknown" else res
                    if res == "exhausted":
                        log("今日体力已用完，停止挂机")
                    elif res == "unknown":
                        log("无法确认仅消耗 1 点体力，停止挂机")
                    break
                else:
                    # 按钮未找到：公告浮层 / 战斗中接管 / 界面异常恢复
                    if self.dismiss_notice():
                        continue                    # 关掉公告后立刻重试（不算失败）
                    if self.wait_fight(2):
                        log("检测到战斗进行中，接管")
                        fail = 0
                    else:
                        fail += 1
                        if fail == 5:
                            log("开始按钮多次未找到，重载面板恢复")
                            self.sh("start_fail_%d" % idx)
                            self.recover_home()
                        elif fail >= 12:
                            reason = "start-not-found"
                            log("连续 %d 次无法开始，判定异常，退出" % fail)
                            break
                        time.sleep(8)
                        continue
                if res == "ok" and not self.wait_fight(35):
                    if self._stop:
                        return
                    log("35 秒未进入战斗（弹窗拦截/卡界面），截图排查")
                    self.sh("no_fight_%d" % idx)
                    try:
                        pops = self.page.evaluate(JS_ACTIVE_POPUPS)
                        if pops:
                            self.handle_popups(pops, [])
                    except Exception:
                        pass
                    log("开局结果不明，为避免重复消耗体力，停止挂机")
                    reason = "start-unconfirmed"
                    return
                idx += 1
                last_battle = self.run_battle(idx)
                if last_battle == "timeout-unconfirmed":
                    reason = last_battle
                    log("超时后无法确认战斗结束，停止挂机")
                    return
                if self._stop:
                    break
                time.sleep(5)
                if self._stop:
                    break
                panel = self._check_start("settlement")
                if self._stop:
                    break
                if "left" in panel:
                    log("结算后体力 %d/%d" % (panel["left"], panel["total"]))
                if self.rounds and idx >= self.rounds:
                    continue                 # 已是最后一局，不必等待
                if panel["status"] == "exhausted":
                    reason = "exhausted"
                    log("今日体力已用完，停止挂机")
                    break
                if panel["status"] == "unknown":
                    reason = "cost-unknown"
                    log("无法确认仅消耗 1 点体力，停止挂机")
                    return
                if weekly and max(self.gap_min, self.gap_max) > 0:
                    try:
                        if weekly.completed():
                            reason = "weekly-complete"
                            log("周成就：免费可做的档位已全部达成，停止挂机。奖励请手动领取")
                            break
                    except InterruptedError:
                        return
                    except Exception:
                        log("周成就：结算后暂时无法确认进度，下局前将重新读取")
                self.round_gap()             # 随机间隔（未设置则立即开下一把）
            if weekly and not self._stop:
                try:
                    weekly.restore()
                except InterruptedError:
                    pass
                except Exception as e:
                    log("周成就：未能确认恢复原英雄，请检查出战状态", str(e)[:100])
        except KeyboardInterrupt:
            reason = "user-stop"
            log("手动停止")
        except Exception as exc:
            reason = "error-" + type(exc).__name__
            raise
        finally:
            record = {"ev": "run_end", "ts": time.time(), "version": __version__,
                      "reason": "user-stop" if self._stop else reason, "rounds": idx,
                      "last_battle": last_battle, "weekly": self.weekly}
            if self.debug and self._start_mismatches:
                record["start_mismatches"] = list(self._start_mismatches)
            try:
                with open(os.path.join(LOGDIR, "run.jsonl"), "a", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False) + "\n")
            except OSError as exc:
                log("停止原因写入失败", exc)
            self.stop()


def kill_stale_chrome():
    """按命令行精确匹配本 profile 的残留 chrome，避免 profile 被占用导致启动秒退"""
    import subprocess
    ps1 = os.path.join(tempfile.gettempdir(), "kill_mf_chrome.ps1")
    try:
        with open(ps1, "w", encoding="utf-8-sig") as f:
            f.write("$p = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                    "Where-Object { $_.CommandLine -like '*%s*' };"
                    "if ($p) { $p | ForEach-Object { "
                    "Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }" % PROFILE)
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", ps1], capture_output=True, timeout=30)
    except Exception:
        pass


def open_login(timeout=900):
    """打开持久化浏览器到斗鱼首页供手动登录；用户关闭浏览器后返回。

    登录态保存在 PROFILE（chrome_profile），之后挂机自动复用。
    """
    if not CHROME:
        raise RuntimeError("未检测到 Chrome/Edge 浏览器，请先安装 Google Chrome")
    kill_stale_chrome()
    pw = sync_playwright().start()
    ctx, exe = launch_persistent(pw, PROFILE, headless=False, viewport=(1360, 900))
    log("登录窗口使用的浏览器: %s" % exe)
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.douyu.com", timeout=60000)
        log("已打开登录窗口：请在浏览器里登录斗鱼，登录后直接关闭浏览器窗口即可")
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                # 等 context close 事件（用户关掉浏览器窗口即触发），5 秒一轮
                ctx.wait_for_event("close", timeout=5000)
                break
            except PWTimeoutError:
                continue                       # 还没关，继续等
            except Exception:
                break                          # 连接断了（浏览器被杀）
    finally:
        try:
            ctx.close()
        except Exception:
            pass
        try:
            pw.stop()
        except Exception:
            pass
    log("登录窗口已关闭，登录态已保存到 %s" % PROFILE)


def has_login():
    """粗判：profile 里是否已存在斗鱼登录 cookie（acf_uid）"""
    # Chrome 新旧版本路径不同：Default/Cookies 或 Default/Network/Cookies
    for p in (os.path.join(PROFILE, "Default", "Cookies"),
              os.path.join(PROFILE, "Default", "Network", "Cookies")):
        if not os.path.isfile(p):
            continue
        try:
            with open(p, "rb") as f:
                if b"acf_uid" in f.read():
                    return True
        except Exception:
            pass
    return False


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", action="version", version=f"%(prog)s v{__version__}")
    ap.add_argument("--rid", type=int, default=2561707, help="斗鱼房间号")
    ap.add_argument("--rounds", type=int, default=0, help="局数上限，0=不限")
    ap.add_argument("--weekly", action="store_true", help="周成就优先")
    ap.add_argument("--no-debug", action="store_true", help="关闭额外的渲染诊断采集")
    ap.add_argument("--headless", action="store_true", help="无头模式")
    ap.add_argument("--no-move", action="store_true", help="只开局不走位")
    ap.add_argument("--god", action="store_true", help="无敌模式（setInvincible 常驻，真实免伤）")
    ap.add_argument("--limit-dmg", action="store_true",
                    help="限伤模式（每次受伤=总血量5%%~10%%，低于20%%立刻回满）")
    ap.add_argument("--gap-min", type=float, default=0.0, help="两局之间随机等待下限（分钟），0=不等待")
    ap.add_argument("--gap-max", type=float, default=0.0, help="两局之间随机等待上限（分钟），0=不等待")
    args = ap.parse_args()
    MagicKnightBot(rid=args.rid, rounds=args.rounds,
                   headless=args.headless, no_move=args.no_move,
                   god=args.god, gap_min=args.gap_min, gap_max=args.gap_max,
                   limit_dmg=args.limit_dmg, weekly=args.weekly, debug=not args.no_debug).run()
