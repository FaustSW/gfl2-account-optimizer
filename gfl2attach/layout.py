"""Where everything is on the game's screens, in the 1920 x 1080 client area (EN global PC client).

Mapped from OBS recordings and screenshots of the game client at 1920 x 1080. Rects are (x0, y0, x1, y1), points are (x, y).
If the game moves something in a patch, this is the only file to change.
"""
from __future__ import annotations

CLIENT_W, CLIENT_H = 1920, 1080

# ---- top-left buttons (calibration screen and Storeroom) ----
BACK = (57, 52)
HOME = (150, 52)

# ---- calibration screen, normal view ----
CAL_NAME = (1380, 90, 1815, 142)
CAL_LOCK = (1832, 116)
CAL_SLOT = (1380, 146, 1760, 186)
CAL_STATS_AREA = (1380, 232, 1852, 600)        # stat labels + values (3 or 4 rows, 65 px apart)
CAL_STAT_ROW_Y = (258, 323, 388, 453)
CAL_STAT_LABEL_X = (1382, 1650)
CAL_STAT_VALUE_X = (1660, 1852)
CAL_CRYSTAL_COUNT = (94, 196, 193, 218)          # dark band under the Focusing Crystal Cluster tile (inside its
                                                 # border): "184137", or "25/184137" while 25 are picked by hand
CAL_MATERIAL_LABEL = (1385, 790, 1600, 822)      # "Material Selection"
CAL_MATERIAL_COUNT = (1690, 790, 1850, 822)      # "0/5000"
CAL_BOOST_COUNT = (1785, 862, 1845, 900)         # orange chips "0/3"
CAL_QUICK_SELECTION = (90, 995, 560, 1040)       # "Quick Selection"
CAL_QUICK_SELECTION_BG = (110, 1000, 200, 1008)  # plain light-gray strip of that button (dims under popups)
CAL_EXTREME_BTN_TEXT = (1075, 985, 1360, 1035)   # "Extreme Calibration" (opens the Extreme view)
CAL_CALIBRATE_BTN_TEXT = (1480, 992, 1745, 1034) # "Calibrate" here; "Extreme Calibration" / "Stat maximum reached" in Extreme view
CAL_BATCH_BTN = (1815, 1009)                     # Batch Calibration (square button)
CAL_BATCH_BTN_RECT = (1785, 980, 1846, 1039)

# ---- Extreme Calibration view ----
EXT_BACK_TAB_TEXT = (1195, 995, 1365, 1042)      # "Calibrate" tab (goes back to the normal view)
EXT_COMMIT_RECT = (1388, 990, 1848, 1046)        # "Extreme Calibration" commit
EXT_WARNING = (100, 955, 470, 980)               # "Attachments cannot be calibrated" (first line of the warning)

# ---- Batch Calibration popup ----
BP_TITLE = (700, 205, 1220, 250)
BP_TIMES_LABEL = (790, 340, 1010, 372)           # "Times" (second line of "Batch Calibration Times")
BP_EXPENDS_LABEL = (770, 476, 885, 512)          # "Expends"
BP_COUNT = (1022, 324, 1086, 358)                # the number inside the white box
BP_MINUS = (622, 417)
BP_PLUS = (1297, 417)
BP_TO_ONE = (546, 417)                           # left button, labeled "Max": count -> 1
BP_TO_ONE_RECT = (508, 398, 584, 436)
BP_TO_TEN = (1374, 417)                          # right button, labeled "Min": count -> 10
BP_TO_TEN_RECT = (1336, 398, 1412, 436)
BP_JUMP_ACTIVE_MAX = 125                         # mean brightness: active ~103, grayed out ~141
BP_SLIDER_RECT = (700, 400, 1230, 436)           # slider track and knob: never clicked
BP_EXPENDS = (925, 476, 1150, 512)               # "<gold>/<cost>"
BP_BOX_CHIPS = (1394, 564)                       # "Maximum number of Precision Boost Chips used per calibration"
BP_BOX_CRYSTALS = (1394, 636)                    # "If there are insufficient Focusing Crystal Clusters ..."
BP_BOX_EARLY_STOP = (1394, 708)                  # "Ends ahead of time once Extreme Calibration is possible ..."
BP_LABEL_CHIPS = (505, 548, 1360, 582)
BP_LABEL_CRYSTALS = (505, 606, 1360, 666)
BP_LABEL_EARLY_STOP = (505, 678, 1360, 738)
BP_CANCEL = (771, 827)
BP_CANCEL_TEXT = (690, 805, 900, 850)
BP_START = (1148, 827)
BP_START_TEXT = (1045, 805, 1295, 850)

# ---- "Making Batch Calibration..." ----
RUNNING_AREA = (500, 420, 1420, 720)

# ---- "Batch Calibration Successful" result list ----
RES_TITLE = (700, 55, 1220, 102)
RES_LIST = (190, 318, 1775, 952)                 # visible part of the list
RES_LIST_TOP, RES_LIST_BOTTOM = 318, 952
RES_SPLIT_X = 980                                # left column of stat lines < 980 <= right column
RES_ENTRY_PITCH = 170                            # entries are 170 px apart
RES_ROW1_DY = 48                                 # first stat row, from the header's center
RES_ROW2_DY = 105                                # second stat row
RES_CHECK_X = 100                                # checkbox x
RES_CHECK_DY = 55                                # checkbox y, from the header's center
RES_CHECK_HALF = 11
RES_SCROLL_AT = (960, 640)                       # where the mouse wheel scrolls the list
RES_SCROLLBAR_X = (1893, 1899)                   # the list's scrollbar thumb (bright ~145; track ~70)
RES_SCROLL_TRACK = (321, 945)                    # thumb top when at the top / thumb bottom when at the end
RES_RESTORE = (782, 1008)
RES_RESTORE_TEXT = (630, 988, 935, 1030)
RES_CONFIRM = (1137, 1008)
RES_CONFIRM_TEXT = (985, 988, 1290, 1030)

# ---- "Revert Calibration" / "Calibration updated" dialog ----
RV_PANEL = (505, 253, 1415, 826)
RV_PLAIN = (530, 600, 640, 700)
RV_TITLE = (780, 274, 1140, 316)
RV_QUESTION = (630, 467, 1290, 503)
RV_DONT_SHOW = (775, 628, 1150, 668)             # never clicked
RV_CANCEL_RECT = (580, 727, 927, 790)            # never clicked
RV_CANCEL_TEXT = (705, 738, 845, 778)
RV_CONFIRM = (1166, 758)
RV_CONFIRM_TEXT = (1110, 738, 1262, 778)
RV_CLOSE = (1367, 296)                           # never clicked

# ---- single-roll result popup ----
SR_TITLE = (700, 295, 1220, 365)
SR_RESTORE = (770, 866)
SR_CONFIRM = (1150, 866)

# ---- Storeroom, Weapon Attachments ----
ST_TAB_STOREROOM = (1375, 28, 1530, 68)
ST_TAB_DISMANTLE = (1540, 20, 1700, 75)          # never clicked
ST_TAB_CRAFT = (1710, 20, 1860, 75)              # never clicked
ST_TITLE = (180, 104, 470, 140)
ST_OWN = (1120, 112, 1300, 142)
ST_GRID_X0, ST_GRID_Y0 = 228, 222
ST_GRID_DX, ST_GRID_DY = 127.2, 127.0
ST_GRID_COLS = 9
ST_GRID_ROWS_FULL = 6
ST_NAME = (1378, 135, 1730, 202)
ST_SLOT = (1378, 204, 1650, 238)
ST_LOCK = (1818, 168)                            # never clicked
ST_STATS_AREA = (1375, 350, 1840, 600)
ST_STAT_ROW_Y = (371, 426, 481, 536)
ST_EQUIPPED = (1415, 950, 1840, 985)
ST_CALIBRATE = (1482, 1020)
ST_CALIBRATE_TEXT = (1370, 1000, 1595, 1042)
ST_DETAILS_TEXT = (1620, 1000, 1845, 1042)
ST_LOCK_PLAN_RECT = (1105, 995, 1302, 1046)      # never clicked
ST_FILTER = (195, 1020)
ST_BAR_DY = 21
ST_BAR_X0, ST_BAR_X1 = 1380, 1835
ST_BAR_W = ST_BAR_X1 - ST_BAR_X0 + 1             # 456
ST_LABEL_X = (1378, 1650)
ST_VALUE_X = (1660, 1842)
ST_SET_LINE = (1405, 524, 1760, 556)
ST_LOCK_RECT = (1806, 156, 1831, 181)
ST_EQUIPPED_BAR = (1370, 952, 1850, 984)
ST_PANEL = (1370, 130, 1850, 990)
ST_VIEW = (172, 156, 1303, 985)
ST_TILE_X0 = 170.5
ST_PITCH_X, ST_PITCH_Y = 127.25, 127.2
ST_TILE = 116
ST_TOP0 = 165
ST_FULL_TOP, ST_FULL_BOTTOM = 156, 985
ST_CLICK_MAX_Y = 930
ST_FILTER_CHIP = (172, 950, 545, 986)
ST_CHIP_X = (550, 967)
ST_CHIP_X_RECT = (530, 940, 580, 994)
ST_FILTER_RECT = (168, 994, 222, 1046)
ST_SORT_TEXT = (228, 994, 516, 1046)
ST_SORT_FLIP_RECT = (518, 994, 574, 1046)

# ---- Storeroom general catalog (all 12 left-sidebar tabs, client 1920x1080) ----
CAT_TAB_X = 68
CAT_TAB_Y = (152, 229, 306, 383, 460, 537, 614, 691, 768, 845, 922, 999)
CAT_TAB_AREA = (24, 125, 108, 1030)
CAT_NAME = (1374, 148, 1690, 258)
CAT_W_NAME = (1374, 146, 1795, 212)
CAT_W_SUB = (1374, 212, 1690, 248)
CAT_W_LV = (1374, 306, 1585, 352)
CAT_STOCK = (1374, 265, 1705, 365)
CAT_BODY = (1374, 355, 1858, 945)
CAT_ACTION_DENY = (1360, 985, 1865, 1052)        # never clicked (Use / Details / Proceed to enhance)
CAT_SORT_DENY = (168, 990, 580, 1052)            # never clicked (filter / sort bar)

# ---- Storeroom filter ----
FM_ROWS = (("All", 582), ("HG", 637), ("SMG", 689), ("RF", 742), ("AR", 794), ("MG", 848), ("SG", 900),
           ("Blade", 953))
FM_CLICK_X = 330
FM_TEXT_X = (182, 290)
FM_AREA = (182, 560, 560, 977)
FP_TITLE = (880, 212, 1040, 262)
FP_CLOSE = (1448, 237)
FP_RESET = (755, 818)
FP_RESET_TEXT = (700, 796, 860, 840)
FP_CONFIRM = (1165, 818)
FP_CONFIRM_TEXT = (1100, 796, 1270, 840)
FP_VIEW = (425, 296, 1478, 739)
FP_MARGIN = (425, 300, 462, 735)
FP_COL_CX = (558, 758, 956, 1156, 1355)
FP_BTN_HW, FP_BTN_HH = 90, 25
FP_WHEEL = (1460, 520)

# ---- Storeroom > Keys ----
KY_VIEW = (172, 106, 1303, 973)
KY_FULL_TOP, KY_FULL_BOTTOM = 106, 973
KY_CLICK_MAX_Y = 930
KY_PITCH_Y = 127.3
KY_SECTION_GAP = 76
KY_HDR_TITLE = (184, -62, 760, -24)
KY_HDR_OWN = (1120, -58, 1300, -22)
KY_NAV_KEYS = (20, 425, 125, 495)
KY_NAME = (1378, 135, 1685, 205)
KY_KIND = (1378, 204, 1680, 238)
KY_STAT_ROW_Y = (371, 424, 477)
KY_BAR_DY = 21
KY_BAR_X0, KY_BAR_W = 1382, 452
KY_TEXT = (1378, 505, 1842, 940)
KY_SORT_TEXT = (176, 996, 505, 1044)
KY_TOPOLOGIZE_RECT = (1362, 994, 1536, 1046)
KY_EVOLVE_RECT = (1542, 994, 1856, 1046)
KY_EVOLVE_CLICK = (1700, 1020)

KE_NAME = (1380, 95, 1822, 142)
KE_KIND = (1380, 143, 1720, 184)
KE_LABEL_Y = (227, 347, 467)
KE_ROW_Y = (281, 401, 521)
KE_VALUE_X = (1388, 1715)
KE_COUNT_X = (1771, 1804)
KE_MINUS_X = 1741
KE_PLUS_X = 1831
KE_UNLOCK_X = (1722, 1852)
KE_UNLOCK_CLICK_X = 1787
KE_RESET_ARRAY_X = (1815, 1858)
KE_LOCK = (1833, 117)
KE_ARRAY_TITLE = (780, 240, 1140, 290)
KE_ARRAY_BG = (500, 295, 760, 322)
KE_ARRAY_VIEW = (505, 320, 1415, 620)
KE_ARRAY_CB_X = (897, 1363)
KE_ARRAY_BOX_AREA = (875, 330, 1390, 560)
KE_ARRAY_CHAIN = (870, 665, 965, 705)
KE_ARRAY_CONDUCTOR = (965, 665, 1060, 705)
KE_ARRAY_CANCEL = (555, 750, 925, 815)
KE_ARRAY_CONFIRM = (1180, 785)
KE_ARRAY_CONFIRM_TEXT = (1030, 760, 1330, 810)
KE_ARRAY_CLOSE = (1405, 265)
KE_CHAIN = (1530, 905, 1620, 940)
KE_CONDUCTOR = (1618, 905, 1708, 940)
KE_GOLD = (1540, 946, 1845, 986)
KE_BUILD = (1617, 1017)
KE_BUILD_TEXT = (1560, 998, 1676, 1038)
KE_MATERIAL_TILES = (1530, 858, 1705, 942)
KE_BUILD_PLAIN = (1400, 1000, 1550, 1036)
KE_RARITY_BAR = (1380, 190, 1850, 196)
KY_SORT_RECT = (170, 992, 575, 1048)

# ---- Formation presets ----
FO_HEADER = (1000, 165, 1600, 220)
FO_SELECT_BTN = (1125, 998)
FO_SELECT_TEXT = (1000, 975, 1250, 1020)
FO_SELECT_RECT = (1010, 980, 1240, 1015)
FO_SAVE_BTN = (1458, 998)
FO_SAVE_TEXT = (1280, 975, 1640, 1020)
FO_SAVE_RECT = (1290, 980, 1630, 1015)
FO_REFIT = (240, 970, 800, 1028)                 # never clicked
FO_RENAME = (1570, 165, 1620, 220)               # never clicked
FO_ADD_BAR = (262, 775, 1658, 835)               # never clicked
FO_CARDS = (255, 210, 1662, 768)
FO_NEXT = (1885, 540)
FO_PREV = (35, 540)
FO_CARD_X0 = (265, 981)
FO_CARD_Y0 = (227, 412, 597)
FO_CARD_W, FO_CARD_H = 672, 163
FO_CARD_NAME = (20, 100, 130, 134)
FO_CARD_CORE = (563, 88, 652, 126)               # Growth Data core level "Lv.30", relative
FO_CARD_APC = (140, 18, 217, 58)                 # Fire Control icon (dark button above weapon box), relative
FO_CARD_FILL = (240, 75, 330, 145)

SD_TITLE = (800, 170, 1120, 220)
SD_HEAD = (340, 160, 760, 230)
SD_TAB_ALL = (427, 288)
SD_TABS_OTHER = (515, 262, 1582, 314)
SD_GRID = (358, 330, 1562, 745)
SD_NAME_X0 = (474, 880, 1286)
SD_COL_RIGHT = (748, 1154, 1560)
SD_CLICK_AREA = (380, 340, 1520, 700)
SD_WHEEL = (960, 560)
SD_CONFIRM = (1386, 856)
SD_CLOSE = (1561, 192)
SD_SORT = (350, 835, 905, 892)
SD_BANNER = (356, 752, 1564, 795)

SY_SYNC_TEXT = (1240, 868, 1570, 912)
SY_ALL_TEXT = (400, 868, 900, 912)
SY_BAR = (1240, 868, 1568, 910)
SY_CLOSE = (1538, 240)
SY_SYNC_RECT = (1230, 860, 1580, 918)
SY_CHECK = (355, 865, 400, 912)
SY_ROW_CHECKS = (1495, 285, 1550, 670)
SY_TOGGLE = (1440, 765, 1545, 810)
SY_PORTRAITS = (225, 195, 335, 690)

NT_TITLE = (840, 272, 1080, 320)
NT_BG = (540, 340, 1380, 460)
NT_CONFIRM = (1165, 758)
NT_CONFIRM_TEXT = (1080, 735, 1330, 782)
NT_CANCEL = (575, 724, 932, 794)
NT_DONT_SHOW = (772, 626, 1148, 672)
NT_CLOSE = (1366, 295)
NT_MOVE_TEXT = (540, 380, 1380, 480)

FO_CARD_WEAPON = (140, 73, 217, 148)
FO_WEAPON_AREA = (405, 300, 1198, 746)

ED_TAB_ATT = (1180, 155, 1370, 205)
ED_TAB_HELIX = (1415, 170, 1605, 215)
ED_LEFT_TILE = (305, 272, 388, 330)
ED_DOLL = (415, 186, 720, 226)
ED_PRESET_LINE = (415, 148, 720, 186)
ED_SLOT_X = 345
ED_SLOT_Y = (310, 462, 567, 672, 778)
ED_SLOT_AREA = (330, 300, 361, 790)
ED_HEAD = (450, 268, 1140, 312)
ED_GRID = (444, 326, 1131, 858)
ED_TILE_X0 = (444, 584, 725, 865, 1006)
ED_TILE_W = 125
ED_TILE_TOP0 = 326
ED_PITCH_Y = 140.6
ED_WHEEL = (790, 600)
ED_NAME = (1205, 262, 1605, 318)
ED_SUB = (1205, 310, 1560, 350)
ED_ROW_Y = (390, 455, 520, 585)
ED_LABEL_X = (1210, 1450)
ED_VALUE_X = (1450, 1602)
ED_WLEVEL = (1215, 500, 1420, 552)
ED_EQUIPPED = (1270, 815, 1600, 862)
ED_ACTION = (1440, 895)
ED_ACTION_TEXT = (1290, 872, 1530, 918)
ED_FILTER = (468, 897)
ED_SORT_TEXT = (500, 872, 900, 922)
ED_SORT_READ = (446, 872, 900, 922)
ED_CHIP = (446, 826, 915, 864)
ED_CLOSE = (1860, 47)
ED_EXPORT = (300, 870, 392, 922)
ED_LOCK = (1565, 310, 1602, 345)
ED_COMPARE = (1215, 868, 1270, 922)
ED_NOTES = (1095, 870, 1145, 922)
ED_SORT_AREA = (500, 870, 955, 924)
ED_CHIP_X = (912, 826, 952, 864)
ED_TABS = (1160, 150, 1395, 225)
ED_TAB_HELIX_BTN = (1506, 193)
ED_UNDERLINE_ATT = (1170, 226, 1385, 230)
ED_UNDERLINE_HELIX = (1400, 226, 1615, 230)
ED_X_RECT = (1840, 25, 1882, 70)
NH_FIXED_Y = (325, 410, 495)
NH_AFFINITY_Y = 603
NH_UNIVERSAL_Y = (688, 773, 858)
NH8_FIXED_Y = (294, 379, 464)
NH8_PEAK_Y = 549
NH8_AFFINITY_Y = 634
NH8_UNIVERSAL_Y = (719, 804, 889)
NH_SLOT_AREA = (330, 280, 361, 905)
NH_ROW_Y = (408, 456, 503)
NH_BADGE = (88, 4, 122, 38)
ED_TOP = (280, 140, 720, 230)

# Growth Data (Remolding)
FO_CORE_AREA = (828, 315, 1633, 723)
GD_HOME_HEAD = (50, 132, 420, 174)
GD_HOME_IMAGO = (50, 285, 200, 312)
GD_HOME_QE_TEXT = (1540, 982, 1840, 1020)
GD_HOME_RA_RECT = (1145, 980, 1490, 1020)
GD_HOME_REMOVE_ALL = (1135, 972, 1500, 1028)
GD_HOME_QUICK = (1505, 972, 1870, 1028)
GD_HOME_SLOT_X = (1101, 1240, 1379, 1518, 1657, 1796)
GD_HOME_SLOT_Y = 875
GD_HOME_SLOT_AREA = (1060, 840, 1840, 905)
GD_HOME_IMAGO_NUM_X = (105, 199, 292, 386)
GD_INFO = (143, 52)
GD_EXPAND_RECT = (1740, 100, 1830, 132)
GD_EXPAND_TEXT = (1730, 98, 1840, 134)
GD_EXPAND_AREA = (1725, 92, 1870, 140)
GD_TOP_RIGHT = (1665, 20, 1880, 88)
GD_SLOT_X = (1094, 1238, 1382, 1526, 1670, 1814)
GD_SLOT_Y = 767
GD_SLOT_AREA = (1050, 735, 1850, 800)
GD_IMAGO_NUM = ((1250, 98, 1290, 134), (1343, 98, 1383, 134), (1436, 98, 1480, 134), (1530, 98, 1570, 134))
GD_NAME = (40, 95, 420, 175)
GD_ROW_Y = (261, 316, 372)
GD_ROW_LV = (62, -20, 122, 20)
GD_ROW_DIGIT = (90, -16, 111, 16)
GD_ROW_NAME = (126, -30, 312, 30)
GD_ROW_PIPS = (312, -7, 410, 8)
GD_TILE_X0 = 120
GD_TILE_PITCH = 113.2
GD_TILE_Y = 905
GD_TILE_HW = 50
GD_TILE_COUNT = 16
GD_STRIP = (68, 852, 1872, 958)
GD_STRIP_WHEEL = (960, 905)
GD_PORTRAIT_DX, GD_PORTRAIT_Y = 31, 908
GD_FILTER = (95, 1000)
GD_SORT_AREA = (118, 975, 550, 1025)
GD_ACTION = (1670, 1000)
GD_ACTION_TEXT = (1500, 980, 1840, 1020)

# Fire Control Presets (re-pinned from live 1920x1080 client screenshots)
FO_APC_AREA = (405, 245, 1198, 655)              # every card's Fire Control icon lies inside
APC_DOLL_HEAD = (155, 42, 540, 76)
APC_TITLE = (155, 74, 460, 110)
APC_MOVE_BAR = (65, 152, 1200, 208)
APC_MOVE_VAL = (1455, 152, 1850, 208)
APC_MOVE_BTN = (1655, 180)
APC_MOVE_DROP = (1450, 210, 1845, 390)
APC_SKILL_VAL = (1455, 228, 1850, 284)
APC_TABLE_AREA = (40, 315, 1880, 965)
APC_TABLE_BOTTOM = 950
APC_ROW_Y0 = 450
APC_ROW_PITCH = 80.0
APC_ORDER_X = (70, 210)
APC_SKILL_X = (220, 660)
APC_SKILL_CLICK_X = 440
APC_ROW_RED_X = (240, 1200)
APC_DROP_X = (220, 690)
APC_SKILL_AREA = (220, 410, 660, 950)
APC_LOAD = (156, 1015)
APC_LOAD_TEXT = (68, 990, 244, 1040)
APC_RESET_RECT = (255, 990, 435, 1042)
APC_UPDATE_KEYS_RECT = (445, 990, 740, 1042)
APC_SHARE_RECT = (1285, 990, 1395, 1042)
APC_TEST_RECT = (1405, 990, 1620, 1042)
APC_DELETE_RECT = (1660, 315, 1825, 362)
APC_CONFIRM = (1742, 1015)
APC_CONFIRM_RECT = (1630, 990, 1855, 1040)
APC_CLOSE = (1860, 56)
APC_CODE_TITLE = (820, 272, 1100, 325)
APC_CODE_BG = (530, 335, 760, 362)
APC_CODE_BOX = (565, 370, 1355, 695)
APC_CODE_INPUT = (960, 530)
APC_CODE_CANCEL = (575, 722, 932, 792)
APC_CODE_CONFIRM = (1165, 758)
APC_CODE_CONFIRM_TEXT = (1030, 735, 1330, 782)
APC_CODE_CLOSE = (1366, 295)


def grid_cell(col: int, row: int):
    """Center of a Storeroom grid cell (0-based col, row) on the unscrolled page."""
    return (int(round(ST_GRID_X0 + col * ST_GRID_DX)), int(round(ST_GRID_Y0 + row * ST_GRID_DY)))