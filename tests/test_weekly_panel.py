import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

import bot
from weekly import Plan


HOME = """<div class="Overview-module_staminaEntry-test"><strong>3/30</strong></div>
<button data-type="game" onclick="events.push('start')">消耗1点体力</button>
<a data-type="achievement" href="/achievement" onclick="wall();return false">成就</a>
<a data-type="hero" href="/hero?hid=1" onclick="heroes(main);return false">英雄</a>
<script>
let main=1, events=[], home=document.body.innerHTML;
function back(){
  document.body.innerHTML=home;
  document.querySelector('a[data-type=hero]').href='/hero?hid='+main;
}
const link='<a href="/home" onclick="back();return false">返回</a>';
function wall(){
  document.body.innerHTML=link+'<button data-active="true">周成就</button>'
    +'<button onclick="events.push(99)">领取</button>';
  fetch('/acthero/collect/userListWeek?rid=1');
}
function heroes(active){
  document.body.innerHTML=link+[1,2,3].map(id=>
    '<div data-hcid="'+id+'" data-hid="'+id+'" '+(id===3?'data-locked="true"':'')
    +(id===active?' data-active="true"':'')+' onclick="heroes('+id+')">英雄'+id+'</div>').join('')
    +'<button onclick="events.push(99)">解锁</button>'
    +(main===active?'<button data-type="battle" disabled>出战</button>':
    '<button data-type="deploy" onclick="deploy('+active+')">出战</button>');
}
function deploy(id){events.push(id);main=id;heroes(id)}
</script>"""


def goal(key, name, amount):
    return {"id": key, "name": name, "awardList": [
        {"step": 3, "awardName": "陪伴印章", "num": amount}]}


CONFIG = {"hero_config_list": [{"id": i, "heroSkillType": i} for i in (1, 2, 3)],
          "hero_achieve": {"weekHeroAchieveList": [goal(1, "小丑皇", 50), goal(2, "小王子", 50),
                                                 goal(3, "安娜", 200)],
                           "weekSkillAchieveList": [goal(1, "剑", 30)]}}


class WeeklyChoiceTests(unittest.TestCase):
    def choose(self, plan, owned, cards, picks_done=0):
        app = bot.MagicKnightBot(weekly=True)
        app.weekly_plan = plan
        rows = [(score, -i, {"text": text, "idx": i}, sid not in owned, int(sid in owned),
                 text, "stars" if sid in owned else "new")
                for i, (sid, text, score) in enumerate(cards)]
        top, _ = app.weekly_choice(sorted(rows, reverse=True), [{"type": x} for x in owned],
                                   [{"type": x} for x, _, _ in cards], 0, picks_done)
        return top[5]

    def test_reserve_only_needed_slots_until_late_in_battle(self):
        # 04:07 第 11 次选卡。激光距下一档 3 胜，但拿完计划内全部档位需要 13/13 胜。
        plan = Plan(10, 1700, ((12, "激光"), (13, "龙卷风"), (2, "月光斩"), (9, "闪电")),
                    budget=13, alternatives=((14, "立场"), (5, "炸弹")), skill_details=(
                        dict(id=12, name="激光", planned=13, manual_picks=13, next_need=3, starter_rounds=0),))
        cards = [(5, "炸弹", 120), (103, "攻击力", 60), (14, "立场区域扩大", 72.2)]
        owned = [10, 2, 13, 14]
        self.assertEqual(self.choose(plan, owned, cards, 10), "立场区域扩大")
        self.assertEqual(self.choose(plan, owned, cards, bot.WEEKLY_WAIT_PICKS), "炸弹")
        self.assertEqual(self.choose(plan, [10, 2, 14], cards), "炸弹")
        self.assertEqual(self.choose(plan, owned, [cards[0], (6, "胡萝卜", 120), (3, "飞镖", 117)]), "炸弹")

    def test_one_win_away_reserves_against_alternatives_but_accepts_an_offered_target(self):
        plan = Plan(10, 1300, ((1, "剑"), (12, "激光"), (14, "立场"), (9, "闪电")),
                    budget=8, alternatives=((5, "炸弹"),), skill_details=(
                        dict(id=12, name="激光", planned=1, manual_picks=1, next_need=1, starter_rounds=0),))
        owned = [10, 1, 9, 14]
        cards = [(104, "经验拾取范围", -100), (5, "炸弹", 120), (14, "立场区域扩大", 100)]
        self.assertEqual(self.choose(plan, owned, cards), "立场区域扩大")
        cards[0] = (12, "激光", 120)
        self.assertEqual(self.choose(plan, owned, cards), "激光")

    def test_forced_new_skill_earns_progress_instead_of_repeating_finished_tiers(self):
        # 06:05 月光斩与魔法球已完成，反射粒子虽够不到下一档，仍能积累进度。
        plan = Plan(13, 50, ((1, "剑"), (12, "激光"), (4, "火球"), (15, "陨石")),
                    budget=2, skill_details=(
                        dict(id=11, name="反射粒子", next_need=7, next_stamps=50, starter_rounds=0),))
        cards = [(11, "反射粒子", 109), (10, "魔法球", 117), (2, "月光斩", 125)]
        self.assertEqual(self.choose(plan, [13, 1], cards), "反射粒子")
        cards[0] = (11, "未知技能", 109)
        self.assertEqual(self.choose(plan, [13, 1], cards), "月光斩")

    def test_late_spare_slot_builds_progress_without_displacing_a_reachable_tier(self):
        # 05:53 第 19 次选卡。剩 3 局，剑还差 6 胜，陨石还差 5 胜。
        owned = [13, 10, 9, 5]
        cards = [(101, "移速", -100), (9, "闪电增加闪电数量", 116), (15, "陨石", 130)]
        skills = (dict(id=1, name="剑", manual_picks=0, planned=0, next_need=6, starter_rounds=0),
                  dict(id=15, name="陨石", next_need=5, next_stamps=50, starter_rounds=0))
        plan = Plan(13, 500, ((1, "剑"),), budget=3, skill_details=skills)
        self.assertEqual(self.choose(plan, owned, cards, 17), "闪电增加闪电数量")
        self.assertEqual(self.choose(plan, owned, cards, 18), "陨石")
        reachable = Plan(13, 650, ((1, "剑"),), budget=3, skill_details=(
            dict(skills[0], manual_picks=2, planned=2, next_need=2), skills[1]))
        self.assertEqual(self.choose(reachable, owned, cards, 18), "闪电增加闪电数量")


@unittest.skipUnless(bot.CHROME, "需要 Chrome 或 Edge")
class WeeklyPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=bot.CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        logs = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(bot, "LOGDIR", logs))
        self.week_reads = 0
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.data = {"list": [
            {"id": i, "bizType": kind, "detail": [
                {"step": 3, "curMax": 3, "cur": wins, "done": int(wins == 3)}]}
            for i, kind, wins in [(1, 311, 0), (2, 311, 2), (3, 311, 2), (1, 312, 3)]]}
        self.page.route("**/*", self.serve)

    def serve(self, route):
        if "userListWeek" in route.request.url:
            self.week_reads += 1
            route.fulfill(json={"data": self.data})
        elif "acthero_w.json" in route.request.url:
            route.fulfill(body="callback(" + json.dumps({"data": CONFIG}) + ")")
        else:
            route.fulfill(body=getattr(self, "home", HOME), content_type="text/html; charset=utf-8")

    def test_only_deploy_free_hero_then_restore(self):
        from weekly_panel import WeeklyPanel
        panel = WeeklyPanel(self.page, lambda: False)
        self.page.goto("https://panel.test/home")
        self.page.evaluate("fetch('/acthero_w.json')")
        result = panel.prepare(1)
        self.assertEqual((result.hero, result.stamps), (2, 50))
        panel.restore()
        self.assertEqual(self.page.evaluate("events"), [2, 1])

    def run_bot(self, battle, rounds=2):
        app = bot.MagicKnightBot(weekly=True, rounds=rounds)
        app.page = self.page
        app.start_browser = app.stop = Mock()

        def load():
            self.page.goto("https://panel.test/home")
            self.page.evaluate("fetch('/acthero_w.json')")

        app.open_panel = load
        app.wait_fight = Mock(return_value=True)
        app.run_battle = lambda idx: battle(app)
        with patch("bot.time.sleep"):
            app.run()
        return self.page.evaluate("events")

    def test_stop_at_completion_even_with_stamina_left(self):
        def won(app):
            app.gap_min = 60
            app.round_gap = Mock(side_effect=AssertionError("达成后不应等待"))
            for row in self.data["list"][:2]:
                row["detail"][0].update(cur=3, done=1)
        self.assertEqual(self.run_bot(won), [2, "start", 1])

    def test_second_round_waits_for_start_label_after_hero_page(self):
        # 模拟第二局从英雄页返回时，按钮已占位但布局暂时隐藏。
        self.home = HOME.replace("function back(){", """function back(){
          const fromHeroes = !!document.querySelector('[data-hcid]');
        """).replace("document.body.innerHTML=home;", """
          document.body.innerHTML=home;
          if (fromHeroes && events.includes('start')) {
            const btn = document.querySelector('button[data-type=game]');
            btn.style.visibility = 'hidden';
            const rects = btn.getClientRects.bind(btn);
            let reads = 0;
            btn.getClientRects = () => {
              if (++reads === 2) btn.style.visibility = 'visible';
              return rects();
            };
          }
        """)
        self.assertEqual(self.run_bot(lambda app: "collected"), [2, "start", "start", 1])

    def test_missing_progress_retries_once_then_never_starts(self):
        self.data["list"].pop()
        self.assertEqual(self.run_bot(lambda app: self.fail("不应开局")), [])
        self.assertEqual(self.week_reads, 2)

    def test_manual_stop_never_switches_back(self):
        self.assertEqual(self.run_bot(lambda app: app.request_stop()), [2, "start"])

    def test_target_before_max_only_with_free_slot_and_valid_context(self):
        from weekly import Plan
        app = bot.MagicKnightBot(weekly=True)
        app.page = self.page
        self.page.set_content("""<canvas></canvas><script>
          const cards = ['炸弹终极形态','剑','攻击力'].map((text,i)=>({
            name:'skillCard'+i,activeInHierarchy:true,worldPosition:{x:50+i*100,y:75},
            components:[{string:text}],children:[{name:i?'new':'max',activeInHierarchy:true}]}));
          const fight = {__classname__:'fight',serverActiveSkills:[{skillType:5,skillName:'炸弹',level:5}],
            serverSkillChoices:[{skillType:5},{skillType:1},{skillType:20}]};
          const scene={name:'popupParent',components:[fight],children:[
            {name:'fightUpLevel',activeInHierarchy:true,getChildByName:()=>({
              getChildByName:()=>({getChildByName:n=>cards.find(c=>c.name===n)})})}]};
          window.cc={director:{getScene:()=>scene},view:{getVisibleSize:()=>({width:300,height:150})}};
          window.picks=[];
          document.querySelector('canvas').onclick=e=>picks.push(Math.floor(e.offsetX/100));
          </script>""")
        app.pick_skill_card([])
        app.weekly_plan = Plan(2, 100, ((1, "剑"),))
        app.pick_skill_card([])
        self.page.evaluate("fight.serverActiveSkills.push({},{},{},{})")
        app.pick_skill_card([])
        self.page.evaluate("scene.components=[]")
        app.pick_skill_card([])
        self.assertEqual(self.page.evaluate("picks"), [0, 1, 0, 0])
        self.page.evaluate("""() => {
            scene.components=[fight]; fight.serverActiveSkills.length=1;
            cards[1].components[0].string='新技能';
            fight.serverSkillChoices[1].skillType=99;
        }""")
        from weekly import Goal, plan
        app.weekly_plan = plan({}, {99: Goal("新技能", 2, {3: 30})}, {2: 5}, 2, 1)
        app.pick_skill_card([])
        self.assertEqual(self.page.evaluate("picks.at(-1)"), 1)

    def test_already_stopped_bot_does_not_start_browser(self):
        app = bot.MagicKnightBot(weekly=True)
        app.request_stop()
        app.start_browser = Mock(side_effect=AssertionError("不应启动浏览器"))
        app.run()

    def test_exhaustion_after_deploy_restores_without_starting(self):
        self.home = HOME.replace("main=id;", """main=id;
            home=home.replace('3/30','0/30');""")
        self.assertEqual(self.run_bot(lambda app: self.fail("不应开局")), [2, 1])

    def test_last_slot_waits_for_tornado_when_sword_can_upgrade(self):
        from weekly import Plan
        app = bot.MagicKnightBot(weekly=True)
        app.page = self.page
        app.weekly_plan = Plan(9, 0, ((1, "剑"), (14, "立场"), (13, "龙卷风"), (5, "炸弹")))
        # 03:28 场次，第五次三选一。卡面与前后技能状态来自战报。
        self.page.set_content("""<canvas></canvas><script>
          const cards = ['毒液在随机位置生成并且对敌人造成伤害','攻击力攻击力提升5%','剑剑长度升级，冷却降低']
            .map((text,i)=>({name:'skillCard'+i,activeInHierarchy:true,worldPosition:{x:50+i*100,y:75},
              components:[{string:text}],children:[{name:i===2?'star0':'new',activeInHierarchy:true}]}));
          const fight={__classname__:'fight',
            serverActiveSkills:[[9,'闪电',1],[5,'炸弹',2],[14,'立场',1],[1,'剑',1]]
              .map(([skillType,skillName,level])=>({skillType,skillName,level})),
            serverSkillChoices:[8,103,1].map(skillType=>({skillType}))};
          const scene={name:'popupParent',components:[fight],children:[
            {name:'fightUpLevel',activeInHierarchy:true,getChildByName:()=>({
              getChildByName:()=>({getChildByName:n=>cards.find(c=>c.name===n)})})}]};
          window.cc={director:{getScene:()=>scene},view:{getVisibleSize:()=>({width:300,height:150})}};
          document.querySelector('canvas').onclick=e=>window.pick=Math.floor(e.offsetX/100);
          </script>""")
        app.pick_skill_card([])
        self.assertEqual(self.page.evaluate("window.pick"), 2)
        # 下一屏若出现龙卷风，应立即拿到，并按真实候选顺序记录决策。
        self.page.evaluate("""() => {
            fight.serverSkillChoices[0].skillType=13;
            cards[0].components[0].string='龙卷风随机方向造成伤害';
        }""")
        app.pick_skill_card([])
        self.assertEqual(self.page.evaluate("window.pick"), 0)

    def test_simultaneous_new_targets_follow_plan_not_base_score(self):
        from weekly import Plan
        app = bot.MagicKnightBot(weekly=True)
        app.weekly_plan = Plan(9, 130, ((11, "反射粒子"), (5, "炸弹")))
        choices = [{"type": 5}, {"type": 11}, {"type": 13}]
        rows = [(score, -idx, {"text": name, "idx": idx}, True, 0, name, "new")
                for idx, (score, name) in enumerate([(120, "炸弹"), (109, "反射粒子"), (117, "龙卷风")])]
        top, reason = app.weekly_choice(sorted(rows, reverse=True), [{"type": 9}], choices, 0)
        self.assertEqual((top[5], reason), ("反射粒子", "周成就目标"))

    def test_white_ghost_picks_planned_field_instead_of_ice_arrow(self):
        # 04:03 白幽灵，已持有伴生闪电与魔法球。第 4 次三选一。
        from weekly import Goal, plan
        names = "剑 月光斩 飞镖 火球 炸弹 胡萝卜 寒冰箭 毒液 闪电 魔法球 反射粒子 激光 龙卷风 立场 陨石"
        wins = [17, 8, 3, 4, 12, 4, 3, 3, 7, 8, 1, 8, 6, 7, 4]
        skills = {i: Goal(name, count, {3: 30, 10: 50, 20: 100, 30: 150})
                  for i, (name, count) in enumerate(zip(names.split(), wins), 1)}
        app = bot.MagicKnightBot(weekly=True)
        app.weekly_plan = plan({}, skills, {9: 9}, 9, 14)
        # 同为 980 章，新分配无需连续 14 局手选龙卷风，立场仍在计划内。
        self.assertEqual(app.weekly_plan.stamps, 980)
        self.assertEqual(app.weekly_plan.targets, ((1, "剑"), (12, "激光"), (2, "月光斩"), (10, "魔法球")))
        self.assertEqual(app.weekly_plan.starter, (9, "闪电"))
        self.assertEqual(app.weekly_plan.alternatives, ((14, "立场"), (11, "反射粒子"), (13, "龙卷风"), (5, "炸弹")))
        lightning = next(d for d in app.weekly_plan.skill_details if d["id"] == 9)
        self.assertEqual((lightning["starter_rounds"], lightning["manual_picks"]), (14, 0))
        app.page = self.page
        self.page.set_content("""<canvas></canvas><script>
          const cards = ['寒冰箭攻击随机目标并冻结','毒液在随机位置生成并且对敌人造成伤害','立场对范围内敌人造成伤害']
            .map((text,i)=>({name:'skillCard'+i,activeInHierarchy:true,worldPosition:{x:50+i*100,y:75},
              components:[{string:text}],children:[{name:'new',activeInHierarchy:true}]}));
          const fight={__classname__:'fight',
            serverActiveSkills:[{skillType:9,level:2},{skillType:10,level:1}],
            serverSkillChoices:[7,8,14].map(skillType=>({skillType}))};
          const scene={name:'popupParent',components:[fight],children:[
            {name:'fightUpLevel',activeInHierarchy:true,getChildByName:()=>({
              getChildByName:()=>({getChildByName:n=>cards.find(c=>c.name===n)})})}]};
          window.cc={director:{getScene:()=>scene},view:{getVisibleSize:()=>({width:300,height:150})}};
          document.querySelector('canvas').onclick=e=>window.pick=Math.floor(e.offsetX/100);
          </script>""")
        app.pick_skill_card([])
        self.assertEqual(self.page.evaluate("window.pick"), 2)
        # 同屏有本局目标和备选时，仍然先选目标。
        self.page.evaluate("""() => {
            fight.serverSkillChoices[1].skillType=12;
            cards[1].components[0].string='激光随机方向造成伤害';
        }""")
        app.pick_skill_card([])
        self.assertEqual(self.page.evaluate("window.pick"), 1)
