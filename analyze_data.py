import json
import math
from collections import Counter, defaultdict
from pathlib import Path

BULK_RUNS_FILE = Path("silent_runs_bulk.jsonl")
BASELINE_FILE = Path("a10_weak_baseline.json")
ZH_NAMES_FILE = Path("zh_names.json")
OUT_JSON = Path("d3_dashboard_data.json")

VERSION_ORDER = [
    "v0.103.x",
    "v0.106.x",
    "v0.109.x",
    "v0.110.x",
    "v0.111.x",
    "v0.113.x",
    "v0.114.0",
    "v0.115.0",
]

CHAR_ZH = {
    "SILENT": "猎人",
    "IRONCLAD": "铁甲战士",
    "DEFECT": "故障机器人",
    "NECROBINDER": "亡灵契约师",
    "REGENT": "储君",
    "FOOL": "愚者",
}

ORIG_OTHER_CHARS = ("IRONCLAD", "DEFECT", "NECROBINDER", "REGENT")

PICK_ORDER_KEYS = ["1", "2", "3", "4", "5", "6", "7+"]
PICK_ORDER_LABELS = {
    "1": "第1抓", "2": "第2抓", "3": "第3抓",
    "4": "第4抓", "5": "第5抓", "6": "第6抓", "7+": "第7+抓",
}

# 桑基图 4 层固定节点定义（全量 6,400 局严格守恒，采用客观中性命名）
SANKEY_NODE_DEFS = [
    # Stage 0: 一层弱怪池战损
    {"id": "w_low",  "name": "弱怪低损 (0~4血)",  "stage": 0},
    {"id": "w_mid",  "name": "弱怪中损 (5~14血)", "stage": 0},
    {"id": "w_high", "name": "弱怪高损 (≥15血)",  "stage": 0},
    {"id": "w_none", "name": "未遇弱怪/开局弃局", "stage": 0},
    # Stage 1: 一层首火堆抉择
    {"id": "r_smith", "name": "首火堆锻造",     "stage": 1},
    {"id": "r_heal",  "name": "首火堆休息",     "stage": 1},
    {"id": "r_none",  "name": "未至火堆/其他",  "stage": 1},
    # Stage 2: 一层第4抓起跳过率分组（中性标签，避免预设因果）
    {"id": "s_low",   "name": "低跳过 (<25%)",  "stage": 2},
    {"id": "s_high",  "name": "高跳过 (≥25%)",  "stage": 2},
    {"id": "s_early", "name": "未满3抓止步",    "stage": 2},
    # Stage 3: 最终结局
    {"id": "e_win",       "name": "A10 通关",         "stage": 3},
    {"id": "e_high_wipe", "name": "高血三层Boss暴毙", "stage": 3},
    {"id": "e_low_wipe",  "name": "残血三层Boss战败", "stage": 3},
    {"id": "e_mid_die",   "name": "止步道中/前两层",  "stage": 3},
]


def load_zh_maps() -> dict:
    if ZH_NAMES_FILE.exists():
        return json.loads(ZH_NAMES_FILE.read_text(encoding="utf-8"))
    return {"cards": {}, "encounters": {}, "monsters": {}, "relics": {}}


def clean_id(raw_id: str | None) -> str:
    if not raw_id:
        return "UNKNOWN"
    for prefix in ("ENCOUNTER.", "CARD.", "MONSTER.", "RELIC.", "EVENT."):
        if raw_id.startswith(prefix):
            return raw_id[len(prefix):]
    return raw_id


# 兜底早期/更名版本中未收录于最新 zh_names.json 的极少数词条
MANUAL_ZH_CARDS = {
    "FOLLOW_THROUGH": "乘胜追击",
}
MANUAL_ZH_ENCOUNTERS = {
    "DOORMAKER_BOSS": "门扉缔造者",
    "DOORMAKER": "门扉缔造者",
}


def translate_card(cid: str, zh_maps: dict) -> str:
    return (
        zh_maps.get("cards", {}).get(cid)
        or MANUAL_ZH_CARDS.get(cid)
        or cid.replace("_", " ")
    )


def translate_encounter(eid: str, zh_maps: dict) -> str:
    if not eid or eid in ("NONE", "NONE.NONE", "UNKNOWN"):
        return "未知/放弃"
    if eid == "WIN":
        return "通关"
    enc_map = zh_maps.get("encounters", {})
    mon_map = zh_maps.get("monsters", {})
    if eid in enc_map:
        return enc_map[eid]
    if eid in MANUAL_ZH_ENCOUNTERS:
        return MANUAL_ZH_ENCOUNTERS[eid]
    base = eid
    for suffix in ("_WEAK", "_BOSS", "_NORMAL", "_ELITE"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
            break
    if base in mon_map:
        return mon_map[base]
    if base in MANUAL_ZH_ENCOUNTERS:
        return MANUAL_ZH_ENCOUNTERS[base]
    return base.replace("_", " ")

def wilson_ci(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if n <= 0:
        return None
    p = k / n
    denom = 1 + (z * z) / n
    center = (p + (z * z) / (2 * n)) / denom
    margin = z * math.sqrt((p * (1 - p) + (z * z) / (4 * n)) / n) / denom
    return [
        round(max(0.0, center - margin) * 100, 1),
        round(min(1.0, center + margin) * 100, 1),
    ]


def stratified_sample(items: list[dict], limit: int, key_fn) -> list[dict]:
    if len(items) <= limit:
        return items
    ordered = sorted(items, key=key_fn)
    n = len(ordered)
    return [ordered[int(i * (n - 1) / (limit - 1))] for i in range(limit)]


def build_sankey_payload(link_counter: Counter) -> dict:
    used_ids = set()
    links = []
    for (src, tgt), val in link_counter.items():
        if val > 0:
            used_ids.add(src)
            used_ids.add(tgt)
            links.append({"source": src, "target": tgt, "value": val})
    nodes = [nd for nd in SANKEY_NODE_DEFS if nd["id"] in used_ids]
    return {"nodes": nodes, "links": links}


def format_pick_order(order_stats: dict) -> list[dict]:
    out = []
    for k in PICK_ORDER_KEYS:
        rew = order_stats[k]["rewards"]
        skp = order_stats[k]["skips"]
        out.append({
            "key": k,
            "label": PICK_ORDER_LABELS[k],
            "rewards": rew,
            "skips": skp,
            "skip_rate": round(skp / rew * 100, 1) if rew else None,
            "ci": wilson_ci(skp, rew),
        })
    return out


def parse_baseline_a10() -> dict:
    if not BASELINE_FILE.exists():
        return {}
    raw = json.loads(BASELINE_FILE.read_text(encoding="utf-8"))
    out = {}
    for ver, chars in raw.items():
        other_dmg, other_cnt = 0.0, 0
        other4_avgs = []
        all_dmg, all_cnt = 0.0, 0
        per_char = []
        for ch_id, st in chars.items():
            if ch_id not in CHAR_ZH:
                continue
            cnt = st.get("fights", 0)
            dmg_sum = st.get("dmg_sum", 0.0)
            if cnt <= 0:
                continue
            avg_c = round(dmg_sum / cnt, 2)
            all_dmg += dmg_sum
            all_cnt += cnt
            if ch_id in ORIG_OTHER_CHARS:
                other_dmg += dmg_sum
                other_cnt += cnt
                if cnt >= 20:
                    other4_avgs.append(avg_c)
            if cnt >= 20:
                per_char.append({
                    "id": ch_id,
                    "name": CHAR_ZH.get(ch_id, ch_id),
                    "avg_dmg": avg_c,
                    "fights": cnt,
                    "is_silent": ch_id == "SILENT",
                    "is_fool": ch_id == "FOOL",
                })

        per_char.sort(key=lambda x: x["avg_dmg"], reverse=True)
        fool_info = chars.get("FOOL", {})
        fool_cnt = fool_info.get("fights", 0)
        out[ver] = {
            "other4_weak_dmg": round(other_dmg / other_cnt, 2) if other_cnt else None,
            "other4_min_dmg": min(other4_avgs) if other4_avgs else None,
            "other4_max_dmg": max(other4_avgs) if other4_avgs else None,
            "other4_weak_fights": other_cnt,
            "all_weak_dmg": round(all_dmg / all_cnt, 2) if all_cnt else None,
            "fool_weak_dmg": round(fool_info["dmg_sum"] / fool_cnt, 2) if fool_cnt >= 20 else None,
            "fool_weak_fights": fool_cnt,
            "per_char_weak": per_char,
        }
    return out


def analyze_all():
    zh_maps = load_zh_maps()
    baseline_map = parse_baseline_a10()

    by_build = defaultdict(list)
    seen_hashes = set()

    with BULK_RUNS_FILE.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            run = json.loads(line)
            h = run.get("run_hash")
            if h and h in seen_hashes:
                continue
            if h:
                seen_hashes.add(h)

            players = run.get("players") or []
            if len(players) != 1 or players[0].get("character") != "CHARACTER.SILENT":
                continue

            group = run.get("group_id") or run.get("build_id")
            if group in VERSION_ORDER:
                by_build[group].append(run)

    summary_list = []
    details_map = {}
    overall_sankey_links = Counter()
    overall_sankey_endgame_links = Counter()
    overall_pick_order = {k: {"rewards": 0, "skips": 0} for k in PICK_ORDER_KEYS}
    boss_name_totals = Counter()
    raw_compact_runs = []

    print(
        f"{'版本组':<10} {'局数':<6} {'胜率':<8} {'弱怪均伤':<9} "
        f"{'老4角范围':<14} {'高血三层暴毙':<18} {'一层锻造':<9} {'第4抓起跳过'}"
    )
    print("-" * 96)

    for build in VERSION_ORDER:
        runs = by_build.get(build, [])
        n = len(runs)
        if n == 0:
            continue

        wins = 0
        weak_fight_dmgs = []
        weak_run_totals = []
        weak_pool_runs_all = []
        weak_enc_stats = defaultdict(lambda: {"dmg_sum": 0, "cnt": 0, "max_dmg": 0})

        act3_high_hp_entries = 0
        act3_high_hp_wipes = 0
        act3_entry_points_all = []
        act3_boss_outcomes = defaultdict(lambda: {"high_hp_wipes": 0, "all_wipes": 0})

        act1_smith_cnt, act1_heal_cnt = 0, 0
        snowball = {
            "first_smith": {"runs": 0, "wins": 0, "later_heals": 0, "later_total": 0},
            "first_heal": {"runs": 0, "wins": 0, "later_heals": 0, "later_total": 0},
        }

        late_act1_skips, late_act1_rewards = 0, 0
        ver_pick_order = {k: {"rewards": 0, "skips": 0} for k in PICK_ORDER_KEYS}
        card_offer_cnt = Counter()
        card_pick_cnt = Counter()
        ver_sankey_links = Counter()
        ver_sankey_endgame_links = Counter()

        ver_idx = len(summary_list)
        for run in runs:
            is_win = bool(run.get("win"))
            is_abandoned = bool(run.get("was_abandoned"))
            killed_by_id = clean_id(run.get("killed_by_encounter"))
            killed_by_zh = "通关" if is_win else translate_encounter(killed_by_id, zh_maps)
            if is_win:
                wins += 1

            acts = run.get("map_point_history") or []
            run_weak_dmgs = []
            act1_combat_rewards = []
            first_act1_rest = None
            run_act1_smith = 0
            run_act1_heal = 0

            # ===== 1. 一层数据 =====
            if acts:
                act1 = acts[0]
                for floor in act1:
                    pstats = floor.get("player_stats") or []
                    rooms = floor.get("rooms") or []
                    if not pstats or not rooms:
                        continue
                    ps = pstats[0]
                    room = rooms[0]
                    room_type = room.get("room_type", "")
                    model_id = str(room.get("model_id", ""))

                    if model_id.endswith("_WEAK"):
                        dmg = ps.get("damage_taken", 0)
                        if isinstance(dmg, (int, float)) and 0 <= dmg <= 200:
                            weak_fight_dmgs.append(dmg)
                            run_weak_dmgs.append(dmg)
                            enc_id = clean_id(model_id)
                            weak_enc_stats[enc_id]["dmg_sum"] += dmg
                            weak_enc_stats[enc_id]["cnt"] += 1
                            weak_enc_stats[enc_id]["max_dmg"] = max(weak_enc_stats[enc_id]["max_dmg"], dmg)

                    if floor.get("map_point_type") == "rest_site":
                        choices = ps.get("rest_site_choices") or []
                        if "SMITH" in choices:
                            act1_smith_cnt += 1
                            run_act1_smith += 1
                            if first_act1_rest is None:
                                first_act1_rest = "SMITH"
                        elif "HEAL" in choices:
                            act1_heal_cnt += 1
                            run_act1_heal += 1
                            if first_act1_rest is None:
                                first_act1_rest = "HEAL"

                    if room_type in ("monster", "elite") and ps.get("card_choices"):
                        act1_combat_rewards.append(ps["card_choices"])

            total_w = sum(run_weak_dmgs) if run_weak_dmgs else 0
            if run_weak_dmgs:
                weak_run_totals.append(total_w)
                weak_pool_runs_all.append({
                    "id": str(run.get("run_hash", ""))[:8],
                    "total_dmg": total_w,
                    "max_single_dmg": max(run_weak_dmgs),
                    "fights": len(run_weak_dmgs),
                    "win": is_win,
                    "killed_by": killed_by_zh,
                })

            # 统计一层所有选牌顺位 (第1抓 ~ 第7+抓) 及第4抓起的跳过率/单卡明细
            run_late_rewards = 0
            run_late_skips = 0
            for idx, choices in enumerate(act1_combat_rewards):
                picked_any = any(c.get("was_picked") for c in choices)
                pk = str(idx + 1) if idx < 6 else "7+"
                ver_pick_order[pk]["rewards"] += 1
                overall_pick_order[pk]["rewards"] += 1
                if not picked_any:
                    ver_pick_order[pk]["skips"] += 1
                    overall_pick_order[pk]["skips"] += 1

                if idx >= 3:
                    late_act1_rewards += 1
                    run_late_rewards += 1
                    for c in choices:
                        cid = clean_id(c.get("card", {}).get("id"))
                        card_offer_cnt[cid] += 1
                        if c.get("was_picked"):
                            card_pick_cnt[cid] += 1
                    if not picked_any:
                        late_act1_skips += 1
                        run_late_skips += 1

            # ===== 2. 全流程火堆序列 =====
            all_rests = []
            for act in acts:
                for floor in act:
                    if floor.get("map_point_type") == "rest_site" and floor.get("player_stats"):
                        choices = floor["player_stats"][0].get("rest_site_choices") or []
                        if "SMITH" in choices:
                            all_rests.append("SMITH")
                        elif "HEAL" in choices:
                            all_rests.append("HEAL")

            if first_act1_rest and all_rests:
                gk = "first_smith" if first_act1_rest == "SMITH" else "first_heal"
                snowball[gk]["runs"] += 1
                if is_win:
                    snowball[gk]["wins"] += 1
                for later in all_rests[1:]:
                    snowball[gk]["later_total"] += 1
                    if later == "HEAL":
                        snowball[gk]["later_heals"] += 1

            # ===== 3. 三层 Boss 高血暴毙判定 =====
            run_outcome_stage = "e_win" if is_win else "e_mid_die"
            run_act3_hp_int = -1
            run_boss_zh = None
            run_boss_enc_zhs = set()
            if len(acts) >= 3:
                act3 = acts[2]
                boss_idx = next(
                    (i for i, fl in enumerate(act3) if fl.get("map_point_type") == "boss"),
                    None,
                )
                act3_boss_ids = {
                    clean_id(r.get("model_id"))
                    for fl in act3
                    if fl.get("map_point_type") == "boss"
                    for r in (fl.get("rooms") or [])
                }
                if not is_abandoned:
                    for bid in act3_boss_ids:
                        if bid:
                            run_boss_enc_zhs.add(translate_encounter(bid, zh_maps))
                if boss_idx is not None and boss_idx > 0 and act3[boss_idx - 1].get("player_stats"):
                    prev_ps = act3[boss_idx - 1]["player_stats"][0]
                    max_hp = prev_ps.get("max_hp", 0)
                    curr_hp = prev_ps.get("current_hp", 0)
                    if max_hp > 0:
                        hp_pct = round(curr_hp / max_hp * 100, 1)
                        is_high_hp = (curr_hp / max_hp) >= 0.80
                        hp_int = max(0, min(100, int(round(curr_hp / max_hp * 100))))
                        if not is_high_hp and hp_int >= 80:
                            hp_int = 79
                        run_act3_hp_int = hp_int
                        died_at_boss = (
                            (not is_win)
                            and (not is_abandoned)
                            and (killed_by_id in act3_boss_ids or (len(acts) == 3 and "BOSS" in killed_by_id))
                        )

                        act3_entry_points_all.append({
                            "id": str(run.get("run_hash", ""))[:8],
                            "hp_pct": hp_pct,
                            "high_hp": is_high_hp,
                            "win": is_win,
                            "died_at_boss": died_at_boss,
                            "abandoned": is_abandoned,
                            "killed_by": killed_by_zh,
                        })

                        if died_at_boss:
                            act3_boss_outcomes[killed_by_id]["all_wipes"] += 1
                            run_outcome_stage = "e_high_wipe" if is_high_hp else "e_low_wipe"
                            run_boss_zh = translate_encounter(killed_by_id, zh_maps)
                            run_boss_enc_zhs.add(run_boss_zh)
                            boss_name_totals[run_boss_zh] += 1

                        if is_high_hp and not is_abandoned:
                            act3_high_hp_entries += 1
                            if died_at_boss:
                                act3_high_hp_wipes += 1
                                act3_boss_outcomes[killed_by_id]["high_hp_wipes"] += 1
            # ===== 4. 累计全量 6,400 局严格守恒桑基图 + 紧凑明细 =====
            if not run_weak_dmgs:
                s0 = "w_none"
            else:
                s0 = "w_low" if total_w <= 4 else ("w_mid" if total_w < 15 else "w_high")

            s1 = "r_smith" if first_act1_rest == "SMITH" else ("r_heal" if first_act1_rest == "HEAL" else "r_none")
            if run_late_rewards == 0:
                s2 = "s_early"
            else:
                s2 = "s_high" if (run_late_skips / run_late_rewards) >= 0.25 else "s_low"
            s3 = run_outcome_stage

            for pair in ((s0, s1), (s1, s2), (s2, s3)):
                ver_sankey_links[pair] += 1
                overall_sankey_links[pair] += 1
                if s3 != "e_mid_die":
                    ver_sankey_endgame_links[pair] += 1
                    overall_sankey_endgame_links[pair] += 1

            first_rest_code = 1 if first_act1_rest == "SMITH" else (2 if first_act1_rest == "HEAL" else 0)
            outcome_code = 1 if s3 == "e_win" else (2 if s3 == "e_high_wipe" else (3 if s3 == "e_low_wipe" else 0))
            raw_compact_runs.append((
                ver_idx,
                int(round(total_w)) if run_weak_dmgs else -1,
                len(run_weak_dmgs),
                first_rest_code,
                run_act1_smith,
                run_act1_heal,
                run_late_rewards,
                run_late_skips,
                run_act3_hp_int,
                outcome_code,
                run_boss_zh,
                1 if is_abandoned else 0,
                run_boss_enc_zhs,
            ))

        # ===== 汇总该版本指标 =====
        win_rate = round(wins / n * 100, 1)
        sample_weak_fight = round(sum(weak_fight_dmgs) / len(weak_fight_dmgs), 2) if weak_fight_dmgs else None
        sample_weak_total = round(sum(weak_run_totals) / len(weak_run_totals), 2) if weak_run_totals else None
        high_dmg_rate = round(sum(1 for x in weak_run_totals if x >= 15) / len(weak_run_totals) * 100, 1) if weak_run_totals else None

        wipe_rate = round(act3_high_hp_wipes / act3_high_hp_entries * 100, 1) if act3_high_hp_entries else None
        rest_total = act1_smith_cnt + act1_heal_cnt
        smith_rate = round(act1_smith_cnt / rest_total * 100, 1) if rest_total else None
        skip_rate = round(late_act1_skips / late_act1_rewards * 100, 1) if late_act1_rewards else None

        base_info = baseline_map.get(build, {})
        summary_list.append({
            "build_id": build,
            "sample_runs": n,
            "win_rate": win_rate,
            "win_rate_ci": wilson_ci(wins, n),
            "sample_weak_dmg": sample_weak_fight,
            "sample_weak_total_dmg": sample_weak_total,
            "weak_15plus_rate": high_dmg_rate,
            "other4_weak_dmg": base_info.get("other4_weak_dmg"),
            "other4_min_dmg": base_info.get("other4_min_dmg"),
            "other4_max_dmg": base_info.get("other4_max_dmg"),
            "other4_weak_fights": base_info.get("other4_weak_fights", 0),
            "all_weak_dmg": base_info.get("all_weak_dmg"),
            "fool_weak_dmg": base_info.get("fool_weak_dmg"),
            "fool_weak_fights": base_info.get("fool_weak_fights", 0),
            "act3_high_hp_entries": act3_high_hp_entries,
            "act3_high_hp_wipes": act3_high_hp_wipes,
            "act3_high_hp_wipe_rate": wipe_rate,
            "act3_high_hp_wipe_ci": wilson_ci(act3_high_hp_wipes, act3_high_hp_entries),
            "act1_smith_cnt": act1_smith_cnt,
            "act1_heal_cnt": act1_heal_cnt,
            "act1_smith_rate": smith_rate,
            "act1_smith_ci": wilson_ci(act1_smith_cnt, rest_total),
            "act1_late_rewards": late_act1_rewards,
            "act1_late_skips": late_act1_skips,
            "act1_late_skip_rate": skip_rate,
            "act1_late_skip_ci": wilson_ci(late_act1_skips, late_act1_rewards),
        })

        weak_enc_list = sorted(
            [
                {
                    "id": k,
                    "name": translate_encounter(k, zh_maps),
                    "fights": v["cnt"],
                    "avg_dmg": round(v["dmg_sum"] / v["cnt"], 2),
                    "max_dmg": v["max_dmg"],
                }
                for k, v in weak_enc_stats.items()
                if v["cnt"] >= 20
            ],
            key=lambda x: x["avg_dmg"],
            reverse=True,
        )

        boss_outcome_list = sorted(
            [
                {
                    "id": k,
                    "name": translate_encounter(k, zh_maps),
                    "all_wipes": v["all_wipes"],
                    "high_hp_wipes": v["high_hp_wipes"],
                    "low_hp_wipes": max(0, v["all_wipes"] - v["high_hp_wipes"]),
                }
                for k, v in act3_boss_outcomes.items()
            ],
            key=lambda x: (x["all_wipes"], x["high_hp_wipes"]),
            reverse=True,
        )

        snowball_summary = {}
        for gk, gv in snowball.items():
            snowball_summary[gk] = {
                "runs": gv["runs"],
                "win_rate": round(gv["wins"] / gv["runs"] * 100, 1) if gv["runs"] else None,
                "later_heal_rate": round(gv["later_heals"] / gv["later_total"] * 100, 1) if gv["later_total"] else None,
                "later_rests": gv["later_total"],
            }

        # 卡牌样本门槛提升至 offered >= 50（不足12张时自动回落至 >=30），同时附带 95% Wilson CI
        min_offer = 50 if sum(1 for c in card_offer_cnt.values() if c >= 50) >= 12 else 30
        card_rows = []
        for cid, cnt in card_offer_cnt.items():
            if cnt < min_offer:
                continue
            pk = card_pick_cnt[cid]
            unpicked = cnt - pk
            card_rows.append({
                "id": cid,
                "name": translate_card(cid, zh_maps),
                "offered": cnt,
                "picked": pk,
                "pass_rate": round(unpicked / cnt * 100, 1),
                "pass_ci": wilson_ci(unpicked, cnt),
                "pick_rate": round(pk / cnt * 100, 1),
                "pick_ci": wilson_ci(pk, cnt),
            })

        # 按 95% Wilson 置信下界排序（压制 2/68 类小样本偶然极值，比纯点估计更稳健）
        top_skipped_cards = sorted(card_rows, key=lambda x: (x["pass_ci"][0], x["pass_rate"], x["offered"]), reverse=True)[:12]
        top_picked_cards = sorted(card_rows, key=lambda x: (x["pick_ci"][0], x["pick_rate"], x["offered"]), reverse=True)[:12]

        sampled_weak_runs = stratified_sample(
            weak_pool_runs_all, 220, key_fn=lambda d: (d["total_dmg"], int(d["win"]))
        )
        sampled_act3_entries = stratified_sample(
            act3_entry_points_all, 260, key_fn=lambda d: (d["hp_pct"], int(d["win"]))
        )

        details_map[build] = {
            "weak_pool_runs": sampled_weak_runs,
            "weak_pool_total_n": len(weak_pool_runs_all),
            "weak_encounters": weak_enc_list,
            "per_char_weak": base_info.get("per_char_weak", []),
            "act3_entry_points": sampled_act3_entries,
            "act3_entry_total_n": len(act3_entry_points_all),
            "act3_boss_outcomes": boss_outcome_list,
            "campfire_snowball": snowball_summary,
            "card_min_offer": min_offer,
            "top_skipped_cards": top_skipped_cards,
            "top_picked_cards": top_picked_cards,
            "skip_by_pick_order": format_pick_order(ver_pick_order),
            "sankey": build_sankey_payload(ver_sankey_links),
            "sankey_endgame": build_sankey_payload(ver_sankey_endgame_links),
        }

        wipe_str = f"{wipe_rate}% ({act3_high_hp_wipes}/{act3_high_hp_entries})" if wipe_rate is not None else "-"
        rng_str = f"{base_info.get('other4_min_dmg')}~{base_info.get('other4_max_dmg')}"
        print(
            f"{build:<10} {n:<6} {win_rate:<7.1f}% "
            f"{str(sample_weak_fight):<9} {rng_str:<14} "
            f"{wipe_str:<18} {str(smith_rate) + '%':<9} {str(skip_rate) + '%'}"
        )

    # 相对极差标尺 0~100 得分（作为备选标尺供前端切换对照）
    metrics_cfg = [
        ("weak", "sample_weak_dmg", -1, "弱怪池战损"),
        ("wipe", "act3_high_hp_wipe_rate", -1, "三层高血暴毙"),
        ("smith", "act1_smith_rate", +1, "一层火堆锻造"),
        ("skip", "act1_late_skip_rate", -1, "一层第4抓起跳过"),
    ]
    norm_bounds = {}
    for row in summary_list:
        row["scores"] = {}

    for key, field, sign, label in metrics_cfg:
        vals = [r[field] for r in summary_list if r[field] is not None]
        vmin, vmax = min(vals), max(vals)
        span = vmax - vmin if vmax > vmin else 1.0
        pad = span * 0.20
        low = round(max(0.0, vmin - pad), 2)
        high = round(vmax + pad, 2)
        norm_bounds[key] = {
            "label": label, "field": field,
            "direction": "higher_better" if sign > 0 else "lower_better",
            "min_raw": vmin, "max_raw": vmax, "low": low, "high": high,
        }
        for row in summary_list:
            v = row[field]
            if v is None or high == low:
                score = 50.0
            elif sign > 0:
                score = (v - low) / (high - low) * 100.0
            else:
                score = (high - v) / (high - low) * 100.0
            row["scores"][key] = round(max(0.0, min(100.0, score)), 1)

    boss_names = [name for name, _ in boss_name_totals.most_common()]
    boss_name_to_idx = {name: i for i, name in enumerate(boss_names)}
    runs_compact = []
    for r in raw_compact_runs:
        boss_mask = 0
        if not r[11] and r[9] != 0:
            for bname in r[12]:
                bidx = boss_name_to_idx.get(bname)
                if bidx is not None:
                    boss_mask |= (1 << bidx)
        runs_compact.append([
            r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9],
            boss_name_to_idx[r[10]] if r[10] is not None else -1,
            r[11],
            boss_mask,
        ])

    payload = {
        "meta": {
            "total_runs": sum(r["sample_runs"] for r in summary_list),
            "version_count": len(summary_list),
            "ascension": 10,
            "norm_bounds": norm_bounds,
        },
        "versions": [r["build_id"] for r in summary_list],
        "summary": summary_list,
        "overall_sankey": build_sankey_payload(overall_sankey_links),
        "overall_sankey_endgame": build_sankey_payload(overall_sankey_endgame_links),
        "overall_skip_by_order": format_pick_order(overall_pick_order),
        "details": details_map,
        "boss_names": boss_names,
        "runs_compact": runs_compact,
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # 校验桑基图流量守恒与紧凑明细
    s0_sum = sum(l["value"] for l in payload["overall_sankey"]["links"] if l["source"].startswith("w_"))
    print(f"\n桑基图流量守恒校验: 第1层总流入 = {s0_sum} / 全部样本 = {payload['meta']['total_runs']}")
    print(f"runs_compact 条数: {len(runs_compact)} | boss_names: {boss_names}")
    print(f"已生成最终仪表盘数据: {OUT_JSON.resolve()} ({OUT_JSON.stat().st_size / 1024:.1f} KB)")
    untranslated = sorted({
        item["name"]
        for d in details_map.values()
        for key in ("weak_encounters", "act3_boss_outcomes", "top_skipped_cards", "top_picked_cards")
        for item in d.get(key, [])
        if item.get("name") and all(ord(ch) < 128 for ch in item["name"])
    })
    if untranslated:
        print("警告：以下词条未命中中文词典，请补充至 MANUAL_ZH_*:", untranslated)
    else:
        print("中文化校验通过：所有弱怪、三层 Boss 与上榜卡牌均已汉化。")


if __name__ == "__main__":
    analyze_all()