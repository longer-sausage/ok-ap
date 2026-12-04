import time

from src.interaction.game_bindings import binding, press, release


def move_keys(self, keys, duration):
    if isinstance(keys, str):
        keys = list(keys)  # "wa" -> ["w", "a"]

    held = []
    try:
        for action in keys:
            key = binding(action)
            if key not in held:
                if press(self, key) is False:
                    return
                held.append(key)
        time.sleep(duration)
    finally:
        for key in reversed(held):
            release(self, key)
