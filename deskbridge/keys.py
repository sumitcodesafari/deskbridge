"""Keys travel between machines as USB HID usage numbers, which are OS-neutral."""

LCTRL, LSHIFT, LALT, LGUI, RCTRL, RSHIFT, RALT, RGUI = range(0xE0, 0xE8)
ESCAPE = 0x29

_SWAP = {LCTRL: LGUI, LGUI: LCTRL, RCTRL: RGUI, RGUI: RCTRL}


def translate(hid, source_os, target_os, swap_cmd_ctrl):
    """Make Cmd on a Mac act as Ctrl on Windows, and the other way round."""
    if swap_cmd_ctrl and source_os != target_os and "mac" in (source_os, target_os):
        return _SWAP.get(hid, hid)
    return hid


_LETTERS = "abcdefghijklmnopqrstuvwxyz"
_DIGITS = "1234567890"

# Windows: (scan code, extended flag) -> HID
_WIN_LETTER_SCANS = [30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50,
                     49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44]
WINDOWS = {(scan, False): 0x04 + i for i, scan in enumerate(_WIN_LETTER_SCANS)}
WINDOWS.update({(2 + i, False): 0x1E + i for i in range(len(_DIGITS))})
WINDOWS.update({
    (28, False): 0x28, (1, False): ESCAPE, (14, False): 0x2A, (15, False): 0x2B,
    (57, False): 0x2C, (12, False): 0x2D, (13, False): 0x2E, (26, False): 0x2F,
    (27, False): 0x30, (43, False): 0x31, (39, False): 0x33, (40, False): 0x34,
    (41, False): 0x35, (51, False): 0x36, (52, False): 0x37, (53, False): 0x38,
    (58, False): 0x39, (87, False): 0x44, (88, False): 0x45,
    (55, True): 0x46, (70, False): 0x47, (69, False): 0x48,
    (82, True): 0x49, (71, True): 0x4A, (73, True): 0x4B, (83, True): 0x4C,
    (79, True): 0x4D, (81, True): 0x4E, (77, True): 0x4F, (75, True): 0x50,
    (80, True): 0x51, (72, True): 0x52,
    (69, True): 0x53, (53, True): 0x54, (55, False): 0x55, (74, False): 0x56,
    (78, False): 0x57, (28, True): 0x58, (79, False): 0x59, (80, False): 0x5A,
    (81, False): 0x5B, (75, False): 0x5C, (76, False): 0x5D, (77, False): 0x5E,
    (71, False): 0x5F, (72, False): 0x60, (73, False): 0x61, (82, False): 0x62,
    (83, False): 0x63, (86, False): 0x64, (93, True): 0x65,
    (29, False): LCTRL, (42, False): LSHIFT, (56, False): LALT, (91, True): LGUI,
    (29, True): RCTRL, (54, False): RSHIFT, (56, True): RALT, (92, True): RGUI,
})
WINDOWS.update({(59 + i, False): 0x3A + i for i in range(10)})  # F1-F10
WINDOWS_REVERSE = {hid: code for code, hid in WINDOWS.items()}

# macOS: virtual key code -> HID
_MAC_LETTER_CODES = [0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46,
                     45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6]
MAC = {code: 0x04 + i for i, code in enumerate(_MAC_LETTER_CODES)}
MAC.update({code: 0x1E + i for i, code in
            enumerate([18, 19, 20, 21, 23, 22, 26, 28, 25, 29])})
MAC.update({
    36: 0x28, 53: ESCAPE, 51: 0x2A, 48: 0x2B, 49: 0x2C, 27: 0x2D, 24: 0x2E,
    33: 0x2F, 30: 0x30, 42: 0x31, 41: 0x33, 39: 0x34, 50: 0x35, 43: 0x36,
    47: 0x37, 44: 0x38, 57: 0x39,
    122: 0x3A, 120: 0x3B, 99: 0x3C, 118: 0x3D, 96: 0x3E, 97: 0x3F, 98: 0x40,
    100: 0x41, 101: 0x42, 109: 0x43, 103: 0x44, 111: 0x45,
    114: 0x49, 115: 0x4A, 116: 0x4B, 117: 0x4C, 119: 0x4D, 121: 0x4E,
    124: 0x4F, 123: 0x50, 125: 0x51, 126: 0x52,
    71: 0x53, 75: 0x54, 67: 0x55, 78: 0x56, 69: 0x57, 76: 0x58,
    83: 0x59, 84: 0x5A, 85: 0x5B, 86: 0x5C, 87: 0x5D, 88: 0x5E, 89: 0x5F,
    91: 0x60, 92: 0x61, 82: 0x62, 65: 0x63, 10: 0x64, 110: 0x65,
    59: LCTRL, 56: LSHIFT, 58: LALT, 55: LGUI,
    62: RCTRL, 60: RSHIFT, 61: RALT, 54: RGUI,
})
MAC_REVERSE = {hid: code for code, hid in MAC.items()}
