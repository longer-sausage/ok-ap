"""Locate the selected world interaction when its keycap shows a custom binding."""

import cv2
import numpy as np

from src.image.combat_hud import hud_crop
from src.image.team_portraits import valid_frame


def selected_interaction_key(frame):
    if not valid_frame(frame):
        return None
    # The white four-point marker is between the circular keycap and the selected row.
    left, top = 1076, 534
    row_area = hud_crop(frame, left, top, 1144, 891).min(axis=2)
    marker_left = 1124 - left
    white = (row_area[:, marker_left:] >= 222).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(white)
    matches = []
    for index, (x, y, width, height, area) in enumerate(stats[1:], 1):
        marker_x = 1124 + x + width // 2
        cy = y + height // 2 + 1
        if not (abs(marker_x - 1132) <= 3 and 4 <= width <= 12 and 5 <= height <= 13
                and 10 <= area <= 75 and 545 <= top + cy <= 880):
            continue
        shape = labels[y:y + height, x:x + width] == index
        if max(shape[0].sum(), shape[-1].sum()) > 3 or shape.sum(axis=1).max() < width - 1:
            continue
        key_x = marker_x - 39
        cap = row_area[cy - 8:cy + 9, key_x - left - 8:key_x - left + 9]
        ink = cap >= max(178, np.median(cap) + 55)
        if 4 <= ink.sum() <= cap.size * .60:
            matches.append((key_x * frame.shape[1] / 1920, (top + cy) * frame.shape[0] / 1080))
    return matches[0] if len(matches) == 1 else None
