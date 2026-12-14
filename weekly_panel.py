"""只通过面板的导航和免费「出战」按钮操作。读取页面自身加载的周进度及配置。"""
import json
import re
from urllib.parse import urlsplit

from weekly import plan, read_goals


WAIT = 5000
HERO_LINK = 'a[data-type="hero"]'
UNLOCKED = '[data-hcid][data-hid]:not([data-locked])'
ACTIVE = UNLOCKED + '[data-active="true"]'
BATTLE = 'button[data-type="battle"]:disabled'


class WeeklyPanel:
    def __init__(self, page, stopped):
        self.page = page
        self.stopped = stopped
        self.original = None
        self.config = None
        self.config_response = None
        self.hero_names = {}
        self.unlocked = set()
        page.on("response", self.observe_config)

    def observe_config(self, response):
        if urlsplit(response.url).path.endswith("/acthero_w.json") and response.ok:
            self.config_response = response

    def click(self, locator):
        locator.wait_for(state="visible", timeout=WAIT)
        if self.stopped():
            raise InterruptedError
        locator.click(timeout=WAIT)

    def home(self, expected=None):
        self.click(self.page.get_by_role("link", name="返回", exact=True))
        link = HERO_LINK
        if expected is not None:
            link += f'[href*="hid={expected}"]'
        self.page.locator(link).wait_for(state="visible", timeout=WAIT)
        if expected is not None:
            href = self.page.locator(link).get_attribute("href", timeout=WAIT)
            if not re.search(rf"[?&]hid={expected}(?:&|#|$)", href):
                raise ValueError("主页未确认出战英雄")

    def progress(self):
        if self.config_response:
            raw = self.config_response.text()
            self.config = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])["data"]
            self.config_response = None
        if not self.config:
            raise ValueError("未读取到游戏周成就配置")
        with self.page.expect_response(
                lambda r: urlsplit(r.url).path.endswith("/collect/userListWeek")
                and r.request.method != "OPTIONS", timeout=WAIT) as received:
            self.click(self.page.locator('a[data-type="achievement"]'))
        response = received.value
        if not response.ok:
            raise ValueError("周成就加载失败")
        data = response.json()["data"]
        self.home()
        return read_goals(self.config, data)

    def open_heroes(self):
        self.click(self.page.locator(HERO_LINK))
        self.page.locator(BATTLE).wait_for(state="visible", timeout=WAIT)
        return int(self.page.locator(ACTIVE).get_attribute("data-hcid", timeout=WAIT))

    def deploy(self, current, target):
        if current != target:
            self.click(self.page.locator(UNLOCKED + f'[data-hcid="{target}"]'))
            chosen = self.page.locator(ACTIVE + f'[data-hcid="{target}"]')
            chosen.wait_for(state="visible", timeout=WAIT)
            button = self.page.locator('button[data-type="deploy"]').filter(has_text=re.compile(r"^出战$"))
            self.click(button)
            self.page.locator(BATTLE).wait_for(state="visible", timeout=WAIT)
            chosen.wait_for(state="visible", timeout=WAIT)
        self.home(target)

    def prepare(self, budget):
        heroes, skills = self.progress()
        current = self.open_heroes()
        if self.original is None:
            self.original = current
        self.unlocked = set(self.page.locator(UNLOCKED).evaluate_all("els => els.map(e => +e.dataset.hcid)"))
        starters = {int(item["id"]): int(item["heroSkillType"]) for item in self.config["hero_config_list"]
                    if int(item["id"]) in self.unlocked}
        if self.unlocked != starters.keys():
            raise ValueError("英雄列表与技能配置不一致")
        self.hero_names = {key: goal.name for key, goal in heroes.items()}
        result = plan(heroes, skills, starters, current, budget)
        self.deploy(current, result.hero if result else current)
        return result

    def completed(self):
        heroes, skills = self.progress()
        return (not any(goal.remaining() for goal in skills.values())
                and not any(heroes[hid].remaining() for hid in self.unlocked if hid in heroes))

    def restore(self):
        if self.original is not None and not self.stopped():
            self.deploy(self.open_heroes(), self.original)
