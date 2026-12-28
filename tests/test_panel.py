import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from playwright.sync_api import sync_playwright

import bot


@unittest.skipUnless(bot.CHROME, "需要 Chrome 或 Edge")
class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=bot.CHROME)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(bot, "LOGDIR", temp.name))
        self.app = bot.MagicKnightBot()
        self.app.page = self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.app.sh = Mock()
        self.app._seen_popups = set()

    def panel(self, left, label="消耗 1 点体力"):
        self.page.set_content(f"""
          <div class="Overview-module_staminaEntry-test"><strong>{left}/30</strong></div>
          <a class="Action-module_item-test" onclick="window.clicked='lottery'">500</a>
          <button class="Action-module_item-test" data-type="game"
            aria-label="开始游戏，{label}" onclick="window.clicked='game'">{label}</button>""")

    def test_stamina_start(self):
        self.panel(1)
        self.assertEqual(self.app.click_start(wait=1), "ok")
        self.assertEqual(self.page.evaluate("window.clicked"), "game")

    def test_exhausted(self):
        self.panel(0)
        self.assertEqual(self.app.click_start(wait=1), "exhausted")
        self.assertIsNone(self.page.evaluate("window.clicked"))

    def test_updated_stamina_read_from_panel(self):
        self.panel(0)
        self.assertEqual(self.app.click_start(wait=1), "exhausted")
        self.page.locator("strong").evaluate("e => e.textContent='30/30'")
        self.assertEqual(self.app.click_start(wait=1), "ok")
        self.assertEqual(self.page.evaluate("window.clicked"), "game")

    def test_refuse_other_costs_and_unloaded_stamina(self):
        for label in ("消耗 1000 骑士币", "消耗 2 点体力", "购买体力", "500"):
            with self.subTest(label=label):
                self.panel(30, label)
                self.assertEqual(self.app.click_start(wait=1), "unknown")
                self.assertIsNone(self.page.evaluate("window.clicked"))
        self.panel("--")
        with patch("bot.time.sleep"):
            self.assertEqual(self.app.click_start(wait=1), "nf")
        self.assertIsNone(self.page.evaluate("window.clicked"))

    def test_last_point_stops_loop(self):
        self.panel(1)
        self.page.evaluate("""() => document.querySelector('button').onclick = () => {
          window.starts = (window.starts || 0) + 1;
          document.querySelector('strong').textContent = '0/30';
        }""")
        self.app.start_browser = self.app.open_panel = self.app.stop = Mock()
        self.app.wait_fight = Mock(return_value=True)
        self.app.run_battle = Mock(side_effect=[None])
        self.app.round_gap = Mock()
        with patch("bot.time.sleep"):
            self.app.run()
        self.assertEqual(self.page.evaluate("window.starts"), 1)
        self.app.round_gap.assert_not_called()

    def test_no_new_round_when_rendering_is_frozen_even_with_debug_off(self):
        self.panel(14)
        self.page.evaluate("window.requestAnimationFrame = () => 0")
        self.app.debug = False
        self.app.start_browser = self.app.open_panel = self.app.stop = Mock()
        self.app.wait_fight = Mock(return_value=False)
        with patch("bot.time.sleep"):
            self.app.run()
        self.assertIsNone(self.page.evaluate("window.clicked"))
        record = json.loads((Path(bot.LOGDIR) / "run.jsonl").read_text(encoding="utf8"))
        self.assertEqual(record["reason"], "render-unavailable")

    def test_no_double_spend_after_timeout(self):
        self.panel(29)
        self.app.start_browser = self.app.open_panel = self.app.stop = Mock()
        self.app.wait_fight = Mock(side_effect=[False])
        self.app.run_battle = Mock()
        with patch("bot.time.sleep"):
            self.app.run()
        self.app.wait_fight.assert_called_once()
        self.app.run_battle.assert_not_called()

    def test_cost_changes_during_render_check_never_clicks_and_records_diagnostic(self):
        self.panel(13)
        self.app.start_browser = self.app.open_panel = self.app.stop = Mock()
        self.page.evaluate("""() => {
            const btn = document.querySelector('button');
            const rects = btn.getClientRects.bind(btn);
            btn.getClientRects = () => {
                btn.getClientRects = rects;
                requestAnimationFrame(() => {
                    btn.setAttribute('aria-label', '开始游戏，消耗 1000 骑士币');
                });
                return rects();
            };
        }""")
        with patch("bot.time.sleep"):
            self.app.run()
        self.assertIsNone(self.page.evaluate("window.clicked"))
        record = json.loads((Path(bot.LOGDIR) / "run.jsonl").read_text(encoding="utf8"))
        self.assertEqual(record["reason"], "cost-unknown")
        self.assertEqual(record["rounds"], 0)
        self.assertEqual(record["start_mismatches"][0]["phase"], "before-click")
        self.assertEqual(record["start_mismatches"][-1]["aria"], "开始游戏，消耗1000骑士币")

    def test_persistent_mismatch_is_not_logged_when_debug_is_disabled(self):
        self.panel(13, "消耗 2 点体力")
        self.app.debug = False
        self.app.start_browser = self.app.open_panel = self.app.stop = Mock()
        with patch("bot.time.sleep"):
            self.app.run()
        self.assertIsNone(self.page.evaluate("window.clicked"))
        record = json.loads((Path(bot.LOGDIR) / "run.jsonl").read_text(encoding="utf8"))
        self.assertNotIn("start_mismatches", record)

    def settlement(self, viewport=bot.GAME_VIEWPORT):
        # 面板实测固定宽度 750，设计高度 1334。模拟居中弹窗底部的收下按钮。
        w, h = viewport
        self.page.set_viewport_size({"width": w, "height": h})
        self.page.set_content("""
          <style>body{margin:0}canvas{display:block;width:100vw;height:100vh}</style>
          <canvas></canvas><script>
          const height = () => 750*innerHeight/innerWidth;
          const btn = {name:'collectButton', activeInHierarchy:true, children:[],
            get worldPosition(){return {x:375,y:height()/2-470}},
            components:[{__classname__:'cc.Button',string:'收下'}]};
          const scene={name:'popupParent',children:[
            {name:'fightStop',activeInHierarchy:true,children:[btn]}]};
          window.cc={Button:class {},director:{getScene:()=>scene},
            view:{getVisibleSize:()=>({width:750,height:height()})}};
          document.querySelector('canvas').onclick=e=>{
            if(Math.abs(e.clientX-innerWidth/2)<50 &&
               Math.abs(e.clientY-innerHeight/2-470*innerWidth/750)<20)
              scene.children=[];
          };
          </script>""")

    def test_collect_in_viewport(self):
        self.settlement()
        events = []
        with patch("bot.time.sleep"):
            result = self.app.handle_popups(["fightStop"], events)
        self.assertEqual(self.page.evaluate(bot.JS_ACTIVE_POPUPS), [])
        self.assertEqual(events[-1]["btn"], "collectButton")
        self.assertEqual(result, "collected")

    def test_landscape_recovery_without_reload(self):
        self.settlement((1500, 940))
        self.app.recover_home = Mock()
        events = []
        self.assertIsNone(self.app.handle_popups(["fightStop"], events))
        self.assertEqual(events, [])
        self.assertEqual(self.app.handle_popups(["fightStop"], events), "collected")
        self.app.recover_home.assert_not_called()

    def test_different_popup_cannot_claim_victory(self):
        self.settlement()
        self.page.evaluate("scene.children[0].name='other'")
        events = []
        self.assertIsNone(self.app.handle_popups(["fightStop"], events))
        self.assertEqual(self.page.evaluate(bot.JS_ACTIVE_POPUPS), ["other"])
        self.assertEqual(events, [])

    def test_defeat_exit(self):
        self.settlement()
        self.page.evaluate("btn.components[0].string='退出'")
        events = []
        result = self.app.handle_popups(["fightStop"], events)
        self.assertEqual(self.page.evaluate(bot.JS_ACTIVE_POPUPS), [])
        self.assertEqual(result, "defeated")

    def test_late_settlement_archived_before_next_round(self):
        self.settlement()
        self.app.no_move = True
        evaluate = self.page.evaluate

        def dispatch(script, *args):
            if script == bot.JS_SNAPSHOT:
                return {"fight": False, "popups": []}
            if script == bot.JS_HUD:
                return {"kills": "2,449", "gold": "0"}
            if script == bot.JS_SKILLS_STATE:
                return None
            return evaluate(script, *args)

        with patch.object(self.page, "evaluate", side_effect=dispatch), patch("bot.time.sleep"):
            self.app.run_battle(1)
        build = json.loads((Path(bot.LOGDIR) / "builds.jsonl").read_text(encoding="utf8"))
        self.assertTrue(build["victory"])
        self.assertEqual(build["kills"], 2449)
        self.assertEqual(build["end"], "collected")

    def test_debug_records_browser_frames_and_removes_probe_on_exit(self):
        self.panel(14)
        self.page.evaluate("window.cc = { director: { getScene: () => ({children: []}) } }")
        self.app.no_move = True
        self.app.run_battle(1)
        path = next(Path(bot.LOGDIR).glob("gamedata_*.jsonl"))
        sample = json.loads(path.read_text(encoding="utf8").splitlines()[0])["render"]
        self.assertGreater(sample["fps"], 0)
        self.assertEqual(sample["visibility"], "visible")
        self.assertIsInstance(sample["focused"], bool)
        self.assertIn(sample["windowState"], ("normal", "maximized", "fullscreen"))
        self.assertTrue(self.page.evaluate("window.__knightFrames === undefined"))

    def test_stuck_popup_does_not_count_as_win(self):
        self.settlement()
        self.page.evaluate("document.querySelector('canvas').onclick = null")
        events = []
        with patch.object(self.page, 'wait_for_function', side_effect=bot.PWTimeoutError('timeout')):
            self.assertIsNone(self.app.handle_popups(["fightStop"], events))
        self.assertEqual(events, [])

    def test_decline_paid_revive(self):
        self.settlement()
        self.page.evaluate("""() => {
          const popup = scene.children[0];
          popup.name='fightPause';
          popup.components=[{string:'送出礼物立即复活'}];
          btn.name='primaryButton';
          btn.components[0].string='结束游戏';
          popup.children.unshift({...btn, name:'secondaryButton',
            components:[{__classname__:'cc.Button', string:'继续游戏'}]});
        }""")
        events = []
        self.app.handle_popups(["fightPause"], events)
        self.assertEqual(events[-1]["btn"], "primaryButton")

    def test_never_resume_paid_revive(self):
        self.settlement()
        self.page.evaluate("""() => {
          const popup=scene.children[0];
          popup.name='fightPause';
          popup.components=[{string:'送出礼物立即复活'}];
          btn.components[0].string='继续游戏';
        }""")
        self.assertFalse(self.app.popup_click("fightPause", prefer="resume"))
        self.assertEqual(self.page.evaluate(bot.JS_ACTIVE_POPUPS), ["fightPause"])
