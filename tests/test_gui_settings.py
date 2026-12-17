import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

import bot
from knight_gui import App


class GuiSettingsTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.settings = Path(directory) / "gui_settings.json"
        self.enterContext(patch.object(bot, "DATA_DIR", directory))
        self.enterContext(patch.object(bot, "LOGDIR", directory))
        self.enterContext(patch.object(bot, "CHROME", "test"))
        self.enterContext(patch.object(bot, "has_login", return_value=False))
        self.addCleanup(lambda: self.root.destroy())

    def open_app(self):
        self.root = tk.Tk()
        self.root.withdraw()
        return App(self.root)

    def test_debug_defaults_on_for_existing_settings_and_can_be_disabled(self):
        self.settings.write_text('{"weekly":true}', encoding="utf-8")
        app = self.open_app()
        self.assertTrue(app.debug.get())
        with patch("threading.Thread.start"):
            app.start_btn.invoke()
        self.assertTrue(app.bot.debug)
        app.debug_box.invoke()
        self.assertFalse(app.bot.debug)
        app.root.destroy()
        app = self.open_app()
        self.assertFalse(app.debug.get())
        self.assertTrue(app.weekly.get())

    def test_reopen_without_starting(self):
        app = self.open_app()
        app.rid.set("123456")
        app.rounds.set("3")
        app.gap_min.set("0.5")
        app.gap_max.set("2")
        app.limit_btn.invoke()
        app.weekly_box.invoke()
        app.on_close()

        app = self.open_app()
        self.assertEqual(app.rid.get(), "123456")
        self.assertEqual(app.rounds.get(), "3")
        self.assertEqual((app.gap_min.get(), app.gap_max.get()), ("0.5", "2"))
        self.assertEqual(app.limit_btn["text"], "限伤模式：开")
        self.assertEqual(app.god_btn["text"], "无敌模式：关")
        self.assertTrue(app.weekly.get())
        self.assertFalse(app.running)

    def test_start_saves_changes_before_window_closes(self):
        app = self.open_app()
        app.limit_btn.invoke()
        app.weekly_box.invoke()
        app.gap_max.set("5")
        app.on_close()

        app = self.open_app()
        app.god_btn.invoke()
        app.weekly_box.invoke()
        app.gap_min.set("1.5")
        app.gap_max.set("")
        with patch("threading.Thread.start"):
            app.start_btn.invoke()
        self.assertEqual((app.bot.gap_min, app.bot.gap_max), (1.5, 1.5))
        app.root.destroy()  # 跳过正常关窗时的保存

        app = self.open_app()
        self.assertEqual(app.god_btn["text"], "无敌模式：开")
        self.assertEqual(app.limit_btn["text"], "限伤模式：关")
        self.assertFalse(app.weekly.get())
        self.assertEqual((app.gap_min.get(), app.gap_max.get()), ("1.5", ""))

    def test_corrupt_settings_use_defaults_and_can_be_saved_again(self):
        self.settings.write_text("{", encoding="utf-8")
        app = self.open_app()
        self.assertEqual(app.rid.get(), "2561707")
        self.assertFalse(app.weekly.get())
        app.rounds.set("4")
        app.on_close()
        self.assertEqual(self.open_app().rounds.get(), "4")

    def test_invalid_fields_do_not_replace_valid_settings(self):
        self.settings.write_text(
            '{"rid":"123456","rounds":[],"gap_min":"NaN","gap_max":"-1","weekly":"false"}',
            encoding="utf-8")
        app = self.open_app()
        self.assertEqual(app.rid.get(), "123456")
        self.assertEqual(app.rounds.get(), "0")
        self.assertEqual((app.gap_min.get(), app.gap_max.get()), ("", ""))
        self.assertFalse(app.weekly.get())
        app.rid.set("abc")
        app.rounds.set("7")
        app.on_close()
        app = self.open_app()
        self.assertEqual(app.rid.get(), "123456")
        self.assertEqual(app.rounds.get(), "7")

    def test_unwritable_settings_do_not_block_start_or_exit(self):
        self.settings.mkdir()
        app = self.open_app()
        with patch("threading.Thread.start"):
            app.start()
        self.assertTrue(app.running)
        with patch("knight_gui.messagebox.askokcancel", return_value=True):
            app.on_close()
        self.open_app()
