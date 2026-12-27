from __future__ import annotations

import unittest
from contextlib import nullcontext
from unittest.mock import Mock, call, patch

from src.audio.character_cues import (
    CHIYO_CHARGE_2,
    CHIYO_FINISHER,
    LURUKA_CHARGE_1,
    LURUKA_CHARGE_2,
    LURUKA_FINISHER,
    cue_templates,
)
from src.audio.listener import AudioListener
from src.audio.matching import AudioMatch
from src.char.base_char import SkillCastResult
from src.combat import META, DefaultScheduler
from src.combat.team_manager import TeamSlot
from tests.test_combat_framework import make_combat


def team(*names, meta=META):
    combat = make_combat(meta=meta)
    combat.team_manager.observe.return_value = tuple(TeamSlot(char_name=name) for name in names)
    return combat


class TestCharacterCues(unittest.TestCase):
    def test_bundled_templates_and_cache(self):
        cues = (CHIYO_FINISHER, CHIYO_CHARGE_2, LURUKA_FINISHER, LURUKA_CHARGE_1, LURUKA_CHARGE_2)
        templates = cue_templates(*cues, CHIYO_FINISHER)
        self.assertEqual(len(templates), 8)
        self.assertEqual({t.name for t in templates}, {name for cue in cues for name in cue.names})
        self.assertIs(cue_templates(CHIYO_FINISHER)[0], templates[0])
        self.assertTrue(all(t.cooldown == 0.25 and not t.spectrum.flags.writeable for t in templates))

    def test_only_fresh_hits_from_this_action(self):
        audio = AudioListener(cue_templates(LURUKA_CHARGE_1), Mock())
        fast, normal = LURUKA_CHARGE_1.names
        audio._latest[fast] = AudioMatch(fast, 0.96, 10.40, 10.47)
        audio._latest[normal] = AudioMatch(normal, 0.94, 10.53, 10.60)
        with patch("src.audio.listener.perf_counter", return_value=10.65):
            hit = LURUKA_CHARGE_1.poll(audio, since=10.0)
            assert hit is not None
            self.assertEqual(hit.name, normal)
            self.assertIsNone(LURUKA_CHARGE_1.poll(audio, since=10.0))
            audio._latest[fast] = AudioMatch(fast, 0.99, 10.30, 10.37)
            self.assertIsNone(LURUKA_CHARGE_1.poll(audio, since=9.0))

    def test_default_fight_registers_once_and_detaches(self):
        combat = team("MinamotoChiyo", "Abby", "Luruka", meta=None)
        device = combat.task.executor.device_manager = object()
        listener = Mock()
        actors = []

        def run():
            actors.extend(combat.chars)
            self.assertEqual([char.cue_listener for char in actors], [listener, None, None])

        with (
            patch("src.combat.combat.selected_plans", return_value=[]),
            patch("src.combat.combat.sound_detection_enabled", return_value=True),
            patch("src.audio.game_audio.game_audio_listener", return_value=nullcontext(listener)) as listen,
            patch.object(DefaultScheduler, "run", side_effect=run),
        ):
            self.assertTrue(combat.combat_once())
        listen.assert_called_once_with(device, cue_templates(CHIYO_CHARGE_2))
        self.assertTrue(all(char.cue_listener is None for char in actors))

    def test_no_audio_work_when_disabled_unsupported_or_custom(self):
        with (
            patch("src.audio.character_cues.cue_templates") as load,
            patch("src.combat.combat.sound_detection_enabled") as setting,
            patch.object(DefaultScheduler, "run"),
        ):
            setting.return_value = False
            self.assertTrue(team("MinamotoChiyo", "Abby", "Luruka").combat_once())
            setting.return_value = True
            self.assertTrue(team("Starborn", "Abby", "Ruby").combat_once())
            self.assertTrue(team("Luruka", "Abby", "Ruby").combat_once())
            self.assertTrue(team("MinamotoChiyo", "Abby", "Ruby", meta=dict(META)).combat_once())
            custom = team("MinamotoChiyo", "Abby", "Luruka", meta=None)
            with (
                patch("src.combat.combat.selected_plans", return_value=["custom"]),
                patch("src.combat.combat.load_plan", return_value=nullcontext(META)),
            ):
                self.assertTrue(custom.combat_once())
        load.assert_not_called()

    def test_unavailable_cue_does_not_start_listener(self):
        combat = team("MinamotoChiyo", "Abby", "Luruka")
        with (
            patch("src.combat.combat.sound_detection_enabled", return_value=True),
            patch("src.audio.character_cues.cue_templates", side_effect=ValueError("bad file")),
            patch.object(combat, "listen_audio") as listen,
            patch.object(DefaultScheduler, "run"),
        ):
            self.assertTrue(combat.combat_once())
        listen.assert_not_called()


class TestChargeTiming(unittest.TestCase):
    def test_chiyo_spends_fire_without_adding_a_finishing_hold(self):
        combat = team("MinamotoChiyo", "Abby", "Luruka")
        self.assertTrue(combat.in_combat())
        char = combat.chars[0]
        char.cue_listener = Mock(ready=True)
        with (
            patch.object(combat.task, "click") as click,
            patch.object(char, "_read_fire", side_effect=[6, 0]),
        ):
            self.assertTrue(char._spend_fire(deadline=combat.task.now + 8))
        click.assert_called_once()
        char.cue_listener.poll.assert_not_called()
        combat.task.executor.interaction.mouse_down.assert_not_called()

    def test_chiyo_only_releases_existing_hold_early_on_a_match(self):
        for ready, hit in ((False, False), (True, False), (True, True)):
            with self.subTest(ready=ready, hit=hit):
                combat = team("MinamotoChiyo", "Abby", "Luruka")
                self.assertTrue(combat.in_combat())
                char = combat.chars[0]
                audio = char.cue_listener = Mock(ready=ready)
                audio.poll.return_value = Mock() if hit else None
                before = combat.task.now
                with patch("src.char.base_char.perf_counter", return_value=15.0):
                    self.assertTrue(char._perform_heavy())
                elapsed = combat.task.now - before
                if ready:
                    audio.poll.assert_called_with("chiyo_charge_2", since=15.0, max_age=0.25)
                else:
                    audio.poll.assert_not_called()
                self.assertGreaterEqual(elapsed, 0.3 if hit else 1.9)
                self.assertLess(elapsed, 0.65 if hit else 2.2)
                combat.task.executor.interaction.mouse_up.assert_called_once_with(key="left")

    def test_default_luruka_does_not_add_normals_or_a_heavy(self):
        combat = team("Luruka", "Abby", "MinamotoChiyo")
        self.assertTrue(combat.in_combat())
        char = combat.chars[0]
        self.assertEqual(char.audio_cues(), ())
        char.cue_listener = Mock(ready=True)
        actions = []
        with (
            patch.object(char, "skill_ready", return_value=True),
            patch.object(
                char, "cast_skill_once", side_effect=lambda key, **kw: actions.append(key) or SkillCastResult.CONFIRMED
            ),
            patch.object(char, "cast_skill", side_effect=actions.append),
            patch.object(char, "normal_attack") as normal,
        ):
            char.do_perform()
        self.assertEqual(actions, ["q", "e", "e", "r"])
        normal.assert_not_called()
        combat.task.executor.interaction.mouse_down.assert_not_called()

    def test_opted_in_plan_only_registers_selected_luruka_stage(self):
        for mode, cue, limit in (("half", LURUKA_CHARGE_1, 1.6), ("full", LURUKA_CHARGE_2, 3.2)):
            with self.subTest(mode=mode):
                combat = team("Luruka", "Abby", "Ruby", meta=META | {"luruka_heavy_mode": mode})
                audio = Mock(ready=True)
                audio.poll.return_value = None
                device = combat.task.executor.device_manager = object()

                def run():
                    char = combat.chars[0]
                    self.assertIsNone(char.cue_listener)
                    self.assertIs(combat.listen_character_audio(), audio)
                    with (
                        patch.object(char, "normal_attack", return_value=True) as normal,
                        patch.object(char, "hold_attack", return_value=True) as hold,
                    ):
                        self.assertTrue(char.cast_heavy_debuff(mode=mode))
                    normal.assert_called_once_with(1)
                    self.assertEqual(hold.call_args.args, (limit,))
                    self.assertEqual(hold.call_args.kwargs["settle"], 0.25)
                    release = hold.call_args.kwargs["release_when"]
                    self.assertFalse(release(14.0))
                    self.assertEqual(audio.poll.call_args_list, [call(n, since=14.48, max_age=0.20) for n in cue.names])
                    audio.poll.return_value = Mock()
                    self.assertTrue(release(14.0))

                with (
                    patch("src.combat.combat.sound_detection_enabled", return_value=True),
                    patch("src.audio.game_audio.game_audio_listener", return_value=nullcontext(audio)) as listen,
                    patch.object(DefaultScheduler, "run", side_effect=run),
                ):
                    self.assertTrue(combat.combat_once())
                listen.assert_called_once_with(device, cue_templates(cue))
