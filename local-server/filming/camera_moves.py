"""運鏡積木 × 3D 預演（plan_ea79c4 M7-2）：shot_controls 的運鏡 id → previs/core.js camPath 的 move id。

**只有一份運鏡詞彙**：根目錄的 shot_controls.MOVES（M2 期 2b，已經接上送件；提示詞第一行、一鏡一種、一鏡到底都在那裡）。
這支只補 3D 預演那一側的對照，攝影機路徑也不重算——previs/core.js 的 camPath() 已經把大部分運鏡做成關鍵影格。
tests/test_filming_scene.py 三方比對：PREVIS 的鍵＝shot_controls.MOVES 的鍵；每個 previs id 都在 core.js 的 switch；
core.js 的每個 move 都被某個運鏡認領。

    None＝3D 預演做不到（只寫進提示詞）：小星球、穿越機、機械臂高速
"""

PREVIS = {
    "static": "static",
    "pan_left": "pan_l", "pan_right": "pan_r",
    "tilt_up": "tilt_up", "tilt_down": "tilt_down",
    "dolly_in": "dolly_in", "dolly_out": "dolly_out",
    "zoom_in": "zoom_in", "zoom_out": "zoom_out",
    "truck_left": "truck_l", "truck_right": "truck_r",
    "pedestal_up": "crane_up", "pedestal_down": "crane_down",      # 預演裡沒有分仰俯，升降同一條路徑
    "arc": "arc",
    "tracking": "track",
    "handheld": "handheld",
    "whip_pan": "whip",
    "crane_up": "crane_up", "crane_down": "crane_down",
    "aerial": "drone_rise",
    "tiny_planet": None,
    "orbit_360": "orbit_360",
    "bullet_time": "orbit_360",                                     # 時間凍結交給模型，預演只交代繞一圈
    "camera_roll": "roll",
    "dolly_zoom": "dolly_zoom",
    "rack_focus": "rack",
    "crash_zoom": "zoom_in",
    "fpv_drone": None,
    "top_down_drop": "crane_down",
    "bolt_cam": None,
}
# 預演裡只有左右各 60 度的 orbit_l／orbit_r：不在 shot_controls 的詞彙裡，3D 預演編輯器手動選得到
EDITOR_ONLY = ("orbit_l", "orbit_r")
SPEED = {"slow": "slow", "medium": "steady", "fast": "fast", None: "steady", "": "steady"}   # shot_controls → core.js
SIZES = ("ews", "ws", "ms", "mcu", "cu", "ecu")
ANGLES = ("eye", "high", "low", "top", "dutch")


class MoveError(ValueError):
    pass


def previs_cam(move, speed=None, size="ms", angle="eye"):
    """→ 3D 預演攝影機欄位（previs/core.js camPath 吃的 {move, speed, size, angle}）；預演做不到回 None。"""
    if move not in PREVIS:
        raise MoveError("不認得的運鏡：%r（用 shot_controls 的 id）" % move)
    if speed not in SPEED:
        raise MoveError("speed 只能是 slow／medium／fast")
    if size not in SIZES or angle not in ANGLES:
        raise MoveError("size 只能是 %s；angle 只能是 %s" % ("／".join(SIZES), "／".join(ANGLES)))
    pid = PREVIS[move]
    return None if pid is None else {"move": pid, "speed": SPEED[speed], "size": size, "angle": angle}
