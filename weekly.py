"""周成就规划。只用本周实际进度，计划中的胜场不计入进度。"""
from dataclasses import dataclass
from typing import NamedTuple


MAX_ACTIVE_NUM = 5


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
    targets: tuple[tuple[int, str], ...]
    budget: int = 0
    skill_details: tuple[dict, ...] = ()
    alternatives: tuple[tuple[int, str], ...] = ()
    starter: tuple[int, str] | None = None


class Allocation(NamedTuple):
    hero: int | None
    hero_rounds: int
    skill: int
    skill_rounds: int

    def pick_risk(self, budget):
        # 12 月 16 日连续 30 局，非伴生技能在满槽前出现 297/420 次。
        # 用十分之一局为单位，只惩罚超过约七成机会的手选需求。
        # 平方让相同的超额场次分摊到不同技能，少依赖某个技能连续出现。
        manual = self.skill_rounds - self.hero_rounds
        chances = budget - self.hero_rounds
        return max(0, 10 * manual - 7 * chances) ** 2


def plan(heroes, skills, starters, current, budget, slots=MAX_ACTIVE_NUM):
    """每局一个英雄，自带技能也占一槽。假设全部胜利、所需技能均能出现。"""
    eligible = {hid: heroes[hid] for hid in starters if hid in heroes}
    if budget <= 0 or not any(g.remaining() for g in (*eligible.values(), *skills.values())):
        return None
    # 一个自带技能对应一个英雄。没有可用英雄的技能也能通过选卡获得。
    by_skill = {skill: hero for hero, skill in starters.items()}
    if current not in starters or len(by_skill) != len(starters):
        raise ValueError("无法确认出战英雄或自带技能")
    # (已分配英雄场次, 已占技能槽次) -> (新增印章, 负手选风险, 有效进度, 保留场次, 分配明细)
    states = {(0, 0): (0, 0, 0, 0, ())}
    for sid in sorted(set(by_skill) | set(skills)):
        hid = by_skill.get(sid)
        hero, skill = heroes.get(hid), skills.get(sid)
        # 自带技能至少覆盖英雄的出战次数，额外选卡只需枚举能多到达一个档位的次数。
        steps = [n for n, _ in skill.remaining() if n <= budget] if skill else []
        options = []
        for hero_rounds in range(budget + 1 if hid else 1):
            progress = sum(min(hero_rounds, max(g.awards) - g.wins) for g in (hero, skill)
                           if g and g.remaining())
            hero_gain = hero.gain(hero_rounds) if hero else 0
            for skill_rounds in [hero_rounds] + [n for n in steps if n > hero_rounds]:
                reward = hero_gain + (skill.gain(skill_rounds) if skill else 0)
                allocation = Allocation(hid, hero_rounds, sid, skill_rounds)
                options.append((allocation, reward, allocation.pick_risk(budget), progress))
        updated = {}
        for (used, occupied), (earned, safety, progress, kept, assignments) in states.items():
            for allocation, reward, risk, extra in options:
                if used + allocation.hero_rounds > budget:
                    break
                if occupied + allocation.skill_rounds > budget * slots:
                    continue
                key = used + allocation.hero_rounds, occupied + allocation.skill_rounds
                score = (earned + reward, safety - risk, progress + extra,
                         kept + (allocation.hero_rounds if hid == current else 0))
                if key not in updated or score > updated[key][:4]:
                    updated[key] = (*score, assignments + (allocation,))
        states = updated
    earned, _, _, _, assignments = max(value for (used, _), value in states.items() if used == budget)
    selected = max((a.hero for a in assignments if a.hero_rounds),
                   key=lambda hid: (heroes[hid].priority() if hid in heroes else 0,
                                    hid == current))
    # 先保住不拿就会错过档位的技能；多局计划允许调换顺序时，优先兑现下一档。
    starter = starters[selected]
    picks = []
    details = []
    for allocation in assignments:
        skill = skills.get(allocation.skill)
        if not skill or not skill.remaining():
            continue
        needed_picks = allocation.skill_rounds - allocation.hero_rounds
        need, reward = skill.remaining()[0]
        details.append(dict(id=allocation.skill, name=skill.name, wins=skill.wins,
                            next_need=need, next_stamps=reward, planned=allocation.skill_rounds,
                            starter_rounds=allocation.hero_rounds, manual_picks=needed_picks))
        if allocation.skill != starter and (needed_picks or allocation.hero_rounds < need):
            picks.append((allocation.skill_rounds == budget, needed_picks > 0,
                          reward / need, -need, needed_picks, (allocation.skill, skill.name)))
    ranked = sorted(picks, reverse=True)
    targets = tuple(pick[-1] for pick in ranked[:slots - 1])
    # 备选只包括仍需手选的技能。完全由未来出战英雄覆盖的场次无需再抢槽。
    alternatives = tuple(target for _, requires_pick, _, _, _, target in ranked[slots - 1:]
                         if requires_pick)
    starter_name = skills[starter].name if starter in skills else f"技能#{starter}"
    return Plan(selected, earned, targets, budget, tuple(details), alternatives, (starter, starter_name))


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
