import unittest

from weekly import Goal, plan


class PlanningTests(unittest.TestCase):
    def test_two_wins_can_be_worth_more_than_two_quick_rewards(self):
        heroes = {1: Goal("小丑皇", 13, {3: 50, 10: 100, 15: 200}),
                  2: Goal("小王子", 2, {3: 50}),
                  3: Goal("安娜", 2, {3: 50})}
        skills = {1: Goal("剑", 19, {20: 100})}
        result = plan(heroes, skills, {1: 1, 2: 2, 3: 3}, 2, 2)
        self.assertEqual((result.hero, result.stamps), (1, 300))

    def test_starter_can_change_the_best_hero_when_slots_are_scarce(self):
        heroes = {1: Goal("小丑皇", 2, {3: 50}), 2: Goal("小王子", 3, {3: 50})}
        skills = {1: Goal("剑", 3, {3: 30}), 2: Goal("月光斩", 19, {20: 100}),
                  3: Goal("飞镖", 19, {20: 100})}
        result = plan(heroes, skills, {1: 1, 2: 2}, 1, 1, slots=2)
        self.assertEqual((result.hero, result.stamps, result.targets), (2, 200, ((3, "飞镖"),)))

    def test_use_spare_budget_for_progress_and_stop_when_done(self):
        heroes = {1: Goal("小丑皇", 0, {3: 50}), 2: Goal("小王子", 3, {3: 50})}
        skills = {1: Goal("剑", 3, {3: 30}), 3: Goal("飞镖", 0, {3: 30})}
        starters = {1: 1, 2: 2}
        result = plan(heroes, skills, starters, 2, 2)
        self.assertEqual((result.hero, result.stamps, result.targets), (1, 0, ((3, "飞镖"),)))
        self.assertIsNone(plan(heroes, {1: skills[1]}, {2: 2}, 2, 30))

    def test_future_companion_covers_skill_without_an_extra_pick(self):
        heroes = {1: Goal("小丑皇", 2, {3: 50}), 2: Goal("小王子", 2, {3: 50})}
        skills = {1: Goal("剑", 2, {3: 30}), 2: Goal("月光斩", 2, {3: 30})}
        result = plan(heroes, skills, {1: 1, 2: 2}, 1, 2)
        self.assertEqual(result.stamps, 160)
        self.assertEqual(result.starter, (1, "剑"))
        self.assertEqual((result.targets, result.alternatives), ((), ()))


class ProgressTests(unittest.TestCase):
    def test_only_unearned_weekly_stamps_count(self):
        from weekly import read_goals
        config = {
            "hero_config_list": [{"id": 1, "heroSkillType": 1}],
            "hero_achieve": {
                "weekHeroAchieveList": [{"id": 1, "name": "小丑皇", "awardList": [
                    {"step": 3, "awardName": "陪伴印章", "num": 50},
                    {"step": 10, "awardName": "陪伴印章", "num": 100}]}],
                "weekSkillAchieveList": [{"id": 1, "name": "剑", "awardList": [
                    {"step": 3, "awardName": "陪伴印章", "num": 30}]}]}}
        data = {"full": 0, "list": [
            {"bizType": 311, "id": 1, "detail": [
                {"step": 3, "cur": 3, "curMax": 3, "done": 1, "claim": 1},
                {"step": 10, "cur": 9, "curMax": 10, "done": 0}]},
            {"bizType": 312, "id": 1, "detail": [
                {"step": 3, "cur": 3, "curMax": 3, "done": 1}]}]}
        heroes, skills = read_goals(config, data)
        self.assertEqual(plan(heroes, skills, {1: 1}, 1, 1).stamps, 100)
        data["list"].pop()
        with self.assertRaises(ValueError):
            read_goals(config, data)

    def test_incomplete_details_must_not_replan_an_earned_tier(self):
        from weekly import read_goals
        entry = {"id": 1, "name": "剑", "awardList": [
            {"step": n, "awardName": "陪伴印章", "num": n * 10} for n in (3, 10)]}
        config = {"hero_achieve": {"weekHeroAchieveList": [entry], "weekSkillAchieveList": [entry]}}
        data = {"list": [{"bizType": kind, "id": 1,
                          "detail": [{"step": 3, "curMax": 3, "done": 1, "cur": 3}]}
                         for kind in (311, 312)]}
        with self.assertRaises(ValueError):
            read_goals(config, data)


class WeeklyPriorityTests(unittest.TestCase):
    def test_equal_stamps_prefer_two_skills_over_needing_the_same_card_every_game(self):
        skills = {1: Goal("剑", 8, {10: 50}), 2: Goal("月光斩", 8, {10: 50}),
                  12: Goal("激光", 16, {20: 100})}
        result = plan({}, skills, {9: 9}, 9, 4, slots=2)
        self.assertEqual(result.stamps, 100)
        self.assertEqual({d["id"]: d["manual_picks"] for d in result.skill_details},
                         {1: 2, 2: 2, 12: 0})
        # 手选风险只打破平局，不能牺牲理想新增印章。
        skills[12] = Goal("激光", 26, {30: 150})
        result = plan({}, skills, {9: 9}, 9, 4, slots=2)
        self.assertEqual((result.stamps, result.targets), (150, ((12, "激光"),)))

    def test_earlier_stamps_when_both_tiers_still_fit(self):
        tiers = {3: 30, 10: 50, 20: 100, 30: 150}
        skills = {sid: Goal(name, wins, tiers) for sid, name, wins in [
            (1, "剑", 10), (14, "立场", 10), (13, "龙卷风", 10),
            (5, "炸弹", 11), (11, "反射粒子", 1)]}
        # 10 局只有 40 个额外槽次。4 个百章档位消耗 39 个，不能挤出 2 个。
        tight = plan({}, skills, {9: 9}, 9, 10)
        self.assertEqual(tight.stamps, 400)
        self.assertNotIn((11, "反射粒子"), tight.targets)
        # 11 局可以同时达成 4 个百章档位和粒子的 30 章，先排单位收益更高的粒子。
        flexible = plan({}, skills, {9: 9}, 9, 11)
        self.assertEqual(flexible.stamps, 430)
        self.assertEqual(flexible.targets[0], (11, "反射粒子"))
