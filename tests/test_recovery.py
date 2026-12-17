import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import bot


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.logs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(bot, "LOGDIR", str(self.logs)))
        self.enterContext(patch("bot.log"))
        self.elapsed = 0
        clock = self.enterContext(patch("bot.time"))
        clock.time.side_effect = lambda: 10000 + self.elapsed
        clock.monotonic.side_effect = lambda: self.elapsed
        clock.sleep.side_effect = self.advance
        self.app = bot.MagicKnightBot(no_move=True)
        self.page = self.app.page = Mock()
        self.page.evaluate.side_effect = self.evaluate
        self.timer = lambda: 377 - int(self.elapsed // 28)
        self.fighting = lambda: self.elapsed < 80

    def advance(self, seconds):
        self.elapsed += seconds

    def evaluate(self, script, *args):
        if script == bot.JS_RENDER_READY:
            return True
        if script == bot.JS_SNAPSHOT:
            return {"fight": self.fighting(), "popups": []}
        if script == bot.JS_HUD:
            m, s = divmod(self.timer(), 60)
            return {"timer": f"{m:02}:{s:02}", "stopBtn": {"x": 44, "y": 1291}}
        if script == bot.JS_WORLD_TO_CSS:
            return [24, 23]
        if script == bot.JS_ACTIVE_POPUPS:
            return []
        if script == bot.JS_START_INFO:
            return {"status": "nf"}

    def test_slow_countdown_wakes_before_timeout(self):
        # 第 250 关从 06:17 开始，每 28 秒只推进约 1 秒。
        self.app.run_battle(15)
        self.page.mouse.click.assert_called_once_with(24, 23)
        events = json.loads(next(self.logs.glob("battle_*.jsonl")).read_text(
            encoding="utf8").splitlines()[-1])["events"]
        self.assertEqual(events[0]["ev"], "stall_resume")
        self.assertEqual(events[0]["progress"], 2)

    def test_restore_minimized_game_before_pausing(self):
        session = self.page.context.new_cdp_session.return_value
        session.send.return_value = {"windowId": 42, "bounds": {"windowState": "minimized"}}
        self.timer = lambda: 377 - int(max(0, self.elapsed - 61))
        self.app.run_battle(15)
        session.send.assert_any_call("Browser.setWindowBounds",
                                     {"windowId": 42, "bounds": {"windowState": "normal"}})
        self.page.mouse.click.assert_not_called()

    def test_normal_countdown_and_boss_reset_do_not_pause(self):
        self.timer = lambda: 65 - int(self.elapsed) if self.elapsed < 65 else 300
        self.app.run_battle(1)
        self.page.mouse.click.assert_not_called()

    def test_progressing_past_fifteen_minutes_keeps_current_round(self):
        self.fighting = lambda: self.elapsed < 980
        self.assertEqual(self.app.run_battle(15), "fight-gone")
        self.page.reload.assert_not_called()

    def test_live_debug_switch_stops_sampling_but_keeps_low_speed_protection(self):
        probes = []

        def diagnostics(script, *args):
            if script == bot.JS_RENDER_SAMPLE:
                probes.append(args[0])
                return {"fps": 5, "visibility": "visible", "focused": True}
            if script == bot.JS_SNAPSHOT and self.elapsed >= 5:
                self.app.debug = False
            return self.evaluate(script, *args)

        self.page.context.new_cdp_session.return_value.send.return_value = {
            "bounds": {"windowState": "normal"}}
        self.page.evaluate.side_effect = diagnostics
        self.app.run_battle(15)
        self.assertEqual(probes, [True, True, False])
        self.page.mouse.click.assert_called_once_with(24, 23)
        samples = [json.loads(line) for line in next(self.logs.glob("gamedata_*.jsonl"))
                   .read_text(encoding="utf8").splitlines()]
        self.assertEqual(samples[0]["render"]["fps"], 5)
        self.assertTrue(all("render" not in s for s in samples[1:]))

    def test_disabled_debug_never_starts_diagnostic_probe(self):
        self.app.debug = False
        self.app.run_battle(1)
        self.assertFalse(any(c.args[0] == bot.JS_RENDER_SAMPLE
                             for c in self.page.evaluate.call_args_list))

    def test_late_pause_dialog_continues_instead_of_quitting(self):
        def dialog(script, *args):
            if script == bot.JS_POPUP_TARGET:
                return {"revive": False, "buttons": [
                    {"name": "quit", "label": "结束游戏", "wp": [55, 55]},
                    {"name": "resume", "label": "继续游戏", "wp": [60, 60]}]}
            if script == bot.JS_WORLD_TO_CSS:
                return args[0]
            if script == bot.JS_SNAPSHOT and self.elapsed == 69:
                return {"fight": True, "popups": ["fightPause"]}
            return self.evaluate(script, *args)
        self.page.evaluate.side_effect = dialog
        self.app.run_battle(15)
        self.page.mouse.click.assert_called_with(60, 60)

    def run_timeout(self, after_reload, *, lost_scene=False):
        self.timer = lambda: 377
        self.app.rounds = 2
        self.app.start_browser = Mock()
        self.app.panel_state = {}
        self.starts = []
        self.reloaded = False

        def reload(**kwargs):
            self.reloaded = True
            if after_reload == "stop":
                self.app.request_stop()

        def panel(script, *args):
            active = len(self.starts) == 1 and (not self.reloaded or after_reload == "fight")
            if lost_scene and active and self.elapsed >= 300 and script == bot.JS_ACTIVE_POPUPS:
                raise RuntimeError("original game scene unavailable")
            if script == bot.JS_START_INFO:
                status = "nf" if active else after_reload if self.reloaded else "ok"
                if args[0] and status == "ok":
                    self.starts.append(self.elapsed)
                left = 0 if status == "exhausted" else 15 - len(self.starts)
                return {"status": status, "left": left, "total": 30}
            if script == bot.JS_HAS_FIGHT:
                return active or len(self.starts) == 2
            if script == bot.JS_SNAPSHOT:
                return {"fight": active, "popups": []}
            if "window.cc" in script:
                return True
            return self.evaluate(script, *args)

        self.page.reload.side_effect = reload
        self.page.evaluate.side_effect = panel
        self.app.run()

    def test_timeout_reloads_then_starts_next_round_with_confirmed_cost(self):
        self.run_timeout("ok")
        self.assertEqual(len(self.starts), 2)
        self.assertGreaterEqual(self.starts[1] - self.starts[0], 300)
        self.assertGreaterEqual(self.page.mouse.click.call_count, 3)
        self.assertEqual(self.stop_record()["reason"], "round-limit")

    def stop_record(self):
        return json.loads((self.logs / "run.jsonl").read_text(
            encoding="utf8").splitlines()[-1])

    def test_unclear_cost_stops_and_persists_reason(self):
        self.run_timeout("unknown")
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.stop_record()["reason"], "timeout-unconfirmed")
        self.assertEqual(self.stop_record()["rounds"], 1)

    def test_reconnected_fight_is_one_round_and_recovery_is_bounded(self):
        self.run_timeout("fight")
        self.assertEqual(len(self.starts), 1)
        build = json.loads((self.logs / "builds.jsonl").read_text(encoding="utf8"))
        self.assertGreaterEqual(build["duration"], 600)
        self.assertEqual(self.stop_record()["reason"], "timeout-unconfirmed")

    def test_exhausted_after_timeout(self):
        self.run_timeout("exhausted")
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.stop_record()["reason"], "exhausted")

    def test_manual_stop_during_reload(self):
        self.run_timeout("stop")
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.stop_record()["reason"], "user-stop")

    def test_lost_scene_at_timeout_still_reloads(self):
        self.run_timeout("ok", lost_scene=True)
        self.assertEqual(len(self.starts), 2)
