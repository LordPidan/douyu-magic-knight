"""周成就规划。只用本周实际进度，计划中的胜场不计入进度。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Goal:
    name: str
    wins: int
    awards: dict[int, int]

    def remaining(self):
        return sorted((step - self.wins, amount) for step, amount in self.awards.items()
                      if step > self.wins)

    def gain(self, wins):
        return sum(amount for need, amount in self.remaining() if need <= wins)

    def priority(self):
        return max((amount / need for need, amount in self.remaining()), default=0)


@dataclass(frozen=True)
class Plan:
    hero: int
    stamps: int
    targets: tuple[str, ...]


def plan(heroes, skills, starters, current, budget, slots=5):
    """每局一个英雄，自带技能也占一槽。假设全部胜利、所需技能均能出现。"""
    eligible = {hid: heroes[hid] for hid in starters if hid in heroes}
    if budget <= 0 or not any(g.remaining() for g in (*eligible.values(), *skills.values())):
        return None
    # 一个自带技能对应一个英雄。没有可用英雄的技能也能通过选卡获得。
    by_skill = {skill: hero for hero, skill in starters.items()}
    if current not in starters or len(by_skill) != len(starters):
        raise ValueError("无法确认出战英雄或自带技能")
    # 同等收益时，多积累有效进度，再优先保留当前英雄。
    # (已分配英雄场次, 已占技能槽次) -> (新增印章, 有效进度, 保留场次, 分配明细)
    states = {(0, 0): (0, 0, 0, ())}
    for sid in sorted(set(by_skill) | set(skills)):
        hid = by_skill.get(sid)
        hero, skill = heroes.get(hid), skills.get(sid)
        # 自带技能至少有 h 次，主动选卡只需枚举能多到达一个档位的次数。
        steps = [n for n, _ in skill.remaining() if n <= budget] if skill else []
        options = []
        for h in range(budget + 1 if hid else 1):
            for s in [h] + [n for n in steps if n > h]:
                reward = (hero.gain(h) if hero else 0) + (skill.gain(s) if skill else 0)
                progress = sum(min(h, max(g.awards) - g.wins) for g in (hero, skill)
                               if g and g.remaining())
                options.append((h, s, reward, progress))
        updated = {}
        for (used, occupied), (earned, progress, kept, assignments) in states.items():
            for h, s, reward, extra in options:
                if used + h > budget:
                    break
                if occupied + s > budget * slots:
                    continue
                key = used + h, occupied + s
                score = (earned + reward, progress + extra, kept + (h if hid == current else 0))
                if key not in updated or score > updated[key][:3]:
                    updated[key] = (*score, assignments + ((hid, h, sid, s),))
        states = updated
    earned, _, _, assignments = max(value for (used, _), value in states.items() if used == budget)
    selected = max((hid for hid, h, _, _ in assignments if h),
                   key=lambda hid: (heroes[hid].priority() if hid in heroes else 0,
                                    hid == current))
    # 自带技能无需再选。必须每局拿到的技能排在首位。
    picks = [(s == budget, s - h, skills[sid].priority(), skills[sid].name)
             for _, h, sid, s in assignments
             if sid != starters[selected] and sid in skills and skills[sid].remaining()]
    targets = tuple(pick[-1] for pick in sorted(picks, reverse=True)[:slots - 1])
    return Plan(selected, earned, targets)


def read_goals(config, data):
    """按成就墙的业务类型和 ID 关联档位，领取状态不影响已达成的次数。"""
    if int(data.get("full", 0)):
        raise ValueError("本房间周成就奖励已受领取房间数量限制")
    states = {(int(row["bizType"]), int(row["id"])): row["detail"] for row in data["list"]}

    def group(kind, field):
        result = {}
        for item in config["hero_achieve"][field]:
            key = int(item["id"])
            awards = {int(a["step"]): int(a["num"]) for a in item["awardList"]
                      if a["awardName"] == "陪伴印章"}
            if not awards:
                continue
            details = states.get((kind, key))
            if not details or not awards.keys() <= {int(d["step"]) for d in details}:
                raise ValueError(f'{item["name"]}缺少周成就进度')
            wins = 0
            for d in details:
                cur, step = int(d["cur"]), int(d["curMax"])
                if cur < 0 or step < 1 or step != int(d["step"]):
                    raise ValueError("周成就档位异常")
                wins = max(wins, step if int(d.get("done", 0)) else cur)
            result[key] = Goal(item["name"], wins, awards)
        if not result:
            raise ValueError("未读取到周成就奖励")
        return result

    return group(311, "weekHeroAchieveList"), group(312, "weekSkillAchieveList")
