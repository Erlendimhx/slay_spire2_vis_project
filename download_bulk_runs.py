import json
import time
import zlib
from collections import defaultdict
from pathlib import Path
import requests

BASE = "https://spire-codex.com"
HEADERS = {"User-Agent": "STS2-Student-DataViz-Project/1.0"}

# 每个大版本周期优先扫体积适中的代表版本，凑满 TARGET_PER_GROUP 局即停
TARGET_GROUPS = {
    "v0.103.x": ["v0.103.0", "v0.103.3", "v0.103.2"],
    "v0.106.x": ["v0.106.0", "v0.106.1"],
    "v0.109.x": ["v0.109.1", "v0.109.0"],
    "v0.110.x": ["v0.110.0", "v0.110.1"],
    "v0.111.x": ["v0.111.0", "v0.111.1"],
    "v0.113.x": ["v0.113.1", "v0.113.0"],
    "v0.114.0": ["v0.114.0"],
    "v0.115.0": ["v0.115.0"],
}

TARGET_ASCENSION = 10
# 每个大版本周期最多采集 800 局 A10 猎人单人局（达标即断开流，避免下载 1GB 整包）
TARGET_PER_GROUP = 800
# 相邻两次请求之间的礼貌冷却间隔（秒）
COOLDOWN_SEC = 12

OUT_SILENT_JSONL = Path("silent_runs_bulk.jsonl")
OUT_BASELINE_JSON = Path("a10_weak_baseline.json")


def fetch_manifest() -> dict:
    resp = requests.get(f"{BASE}/api/exports/runs/manifest", headers=HEADERS, timeout=20)
    resp.raise_for_status()
    return resp.json()


def open_export_stream(ver: str):
    """优先直连静态导出地址绕开 API 限流，404 时再回退到 /api/exports/runs"""
    static_url = f"{BASE}/exports/runs-{ver}.jsonl.gz"
    resp = requests.get(static_url, headers=HEADERS, stream=True, timeout=30)
    if resp.status_code == 404:
        resp.close()
        return requests.get(
            f"{BASE}/api/exports/runs",
            params={"version": ver},
            headers=HEADERS,
            stream=True,
            timeout=30,
        )
    return resp


def process_line(
    raw_line: bytes,
    group: str,
    ver: str,
    seen_hashes: set,
    ver_hashes: set,
    ver_silent_lines: list,
    ver_baseline: dict,
    ver_outliers: list,
) -> int:
    text = raw_line.decode("utf-8", errors="replace").strip()
    if not text:
        return 0
    if '"standard"' not in text:
        return 1
    try:
        run = json.loads(text)
    except json.JSONDecodeError:
        return 1

    if run.get("game_mode") != "standard" or run.get("is_custom_game"):
        return 1
    if run.get("ascension") != TARGET_ASCENSION:
        return 1
    players = run.get("players") or []
    if len(players) != 1:
        return 1

    char_raw = str(players[0].get("character", ""))
    char_name = char_raw.replace("CHARACTER.", "") if char_raw.startswith("CHARACTER.") else char_raw
    if not char_name:
        return 1

    run_hash = run.get("run_hash")
    if run_hash:
        if run_hash in seen_hashes or run_hash in ver_hashes:
            return 1
        ver_hashes.add(run_hash)

    acts = run.get("map_point_history") or []
    if acts and isinstance(acts[0], list):
        char_bucket = ver_baseline[char_name]
        for floor in acts[0]:
            rooms = floor.get("rooms") or []
            pstats = floor.get("player_stats") or []
            if not rooms or not pstats:
                continue
            model_id = str(rooms[0].get("model_id", ""))
            if model_id.endswith("_WEAK"):
                dmg = pstats[0].get("damage_taken")
                if isinstance(dmg, (int, float)) and 0 <= dmg <= 200:
                    char_bucket["dmg_sum"] += dmg
                    char_bucket["cnt"] += 1
                else:
                    ver_outliers[0] += 1

    if char_name == "SILENT":
        run["group_id"] = group
        run["source_version"] = ver
        ver_silent_lines.append(json.dumps(run, ensure_ascii=False))

    return 1


def stream_version(group: str, ver: str, seen_hashes: set, need_limit: int, meta=None):
    mb = meta.get("bytes", 0) / (1024 * 1024) if isinstance(meta, dict) and meta.get("bytes") else 0
    hint = f"（全包约 {mb:.1f} MB，最多抓 {need_limit} 局即停）" if mb else f"（最多抓 {need_limit} 局即停）"

    for attempt in range(1, 6):
        ver_hashes = set()
        ver_silent_lines = []
        ver_baseline = defaultdict(lambda: {"dmg_sum": 0.0, "cnt": 0})
        ver_outliers = [0]
        scanned = 0
        dl_bytes = 0
        start_ts = time.time()
        reached_limit = False

        try:
            print(f"[{group}] 正在流式读取 {ver} {hint} ...")
            with open_export_stream(ver) as resp:
                if resp.status_code == 429:
                    retry_hdr = resp.headers.get("Retry-After")
                    wait = int(retry_hdr) + 5 if (retry_hdr and retry_hdr.isdigit()) else 65 * attempt
                    print(f"  [限流 429] {ver} 触发限流，休眠 {wait} 秒后第 {attempt}/5 次重试...")
                    time.sleep(wait)
                    continue

                resp.raise_for_status()
                is_gz = None
                dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
                buf = b""

                for chunk in resp.iter_content(chunk_size=131072):
                    if not chunk:
                        continue
                    dl_bytes += len(chunk)
                    if is_gz is None:
                        is_gz = chunk.startswith(b"\x1f\x8b")

                    if is_gz:
                        rem = chunk
                        while rem:
                            buf += dec.decompress(rem)
                            if dec.eof:
                                rem = dec.unused_data
                                dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
                            else:
                                break
                    else:
                        buf += chunk

                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        scanned += process_line(
                            raw_line, group, ver, seen_hashes,
                            ver_hashes, ver_silent_lines, ver_baseline, ver_outliers,
                        )
                        if len(ver_silent_lines) >= need_limit:
                            reached_limit = True
                            break
                        if scanned % 4000 == 0:
                            dl_mb = dl_bytes / (1024 * 1024)
                            print(
                                f"\r  已下载 {dl_mb:.1f} MB | 已扫 {scanned} 局 | 命中 A10 猎人 {len(ver_silent_lines)}/{need_limit}",
                                end="", flush=True,
                            )

                    if reached_limit:
                        break

                if not reached_limit:
                    if is_gz:
                        buf += dec.flush()
                    if buf.strip():
                        scanned += process_line(
                            buf, group, ver, seen_hashes,
                            ver_hashes, ver_silent_lines, ver_baseline, ver_outliers,
                        )

            elapsed = time.time() - start_ts
            dl_mb = dl_bytes / (1024 * 1024)
            tag = "已达上限提前截断" if reached_limit else "全包读完"
            print(
                f"\r  完成({tag}): 耗时 {elapsed:.1f}s | 仅下 {dl_mb:.1f} MB | 扫 {scanned} 局 | 命中 A10 猎人 {len(ver_silent_lines)} 局"
                + " " * 12
            )
            return True, ver_hashes, ver_silent_lines, ver_baseline, ver_outliers[0]

        except Exception as e:
            wait = 10 * attempt
            print(f"\n  [异常重试 {attempt}/5] {ver}: {e}，{wait} 秒后重试...")
            time.sleep(wait)

    print(f"  [跳过] {ver} 连续 5 次失败，继续下一个。")
    return False, set(), [], {}, 0


def main():
    manifest = fetch_manifest()
    vers_obj = manifest.get("versions", {})
    available = set(vers_obj.keys()) if isinstance(vers_obj, dict) else set(vers_obj)
    print(f"清单加载成功，服务器共提供 {len(available)} 个版本导出包。")

    # 断点续传：仅当基线文件和数据文件都存在时才续传，否则重新干净写入保证口径同步
    saved_baseline = {}
    seen_hashes = set()
    saved_counts = defaultdict(int)

    if OUT_BASELINE_JSON.exists() and OUT_SILENT_JSONL.exists():
        saved_baseline = json.loads(OUT_BASELINE_JSON.read_text(encoding="utf-8"))
        with OUT_SILENT_JSONL.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                rec = json.loads(line)
                h = rec.get("run_hash")
                g = rec.get("group_id")
                if h:
                    seen_hashes.add(h)
                if g:
                    saved_counts[g] += 1
        print("检测到本地已完成版本组:", list(saved_baseline.keys()))
        file_mode = "a"
    else:
        file_mode = "w"

    total_outliers = 0

    with OUT_SILENT_JSONL.open(file_mode, encoding="utf-8") as out_f:
        for group, ver_list in TARGET_GROUPS.items():
            if group in saved_baseline and saved_counts[group] > 0:
                print(f"[{group}] 本地已有 {saved_counts[group]} 局且基线完整，跳过")
                continue

            matched_vers = [v for v in ver_list if v in available]
            if not matched_vers:
                print(f"[{group}] 清单中无对应导出包，跳过")
                continue

            group_lines = []
            group_base = defaultdict(lambda: {"dmg_sum": 0.0, "cnt": 0})
            any_ok = False

            for ver in matched_vers:
                need = TARGET_PER_GROUP - len(group_lines)
                if need <= 0:
                    break
                meta = vers_obj.get(ver) if isinstance(vers_obj, dict) else None
                ok, vh, vlines, vbase, vout = stream_version(group, ver, seen_hashes, need, meta)
                if ok:
                    any_ok = True
                    seen_hashes.update(vh)
                    group_lines.extend(vlines)
                    total_outliers += vout
                    for ch, st in vbase.items():
                        group_base[ch]["dmg_sum"] += st["dmg_sum"]
                        group_base[ch]["cnt"] += st["cnt"]
                time.sleep(COOLDOWN_SEC)

            if any_ok and group_lines:
                for line in group_lines:
                    out_f.write(line + "\n")
                out_f.flush()
                saved_counts[group] += len(group_lines)

                saved_baseline[group] = {
                    ch: {
                        "fights": st["cnt"],
                        "dmg_sum": round(st["dmg_sum"], 2),
                        "avg_dmg": round(st["dmg_sum"] / st["cnt"], 2) if st["cnt"] else None,
                    }
                    for ch, st in group_base.items()
                }
                OUT_BASELINE_JSON.write_text(
                    json.dumps(saved_baseline, indent=2, ensure_ascii=False), encoding="utf-8"
                )
                print(f"[{group}] 已落盘保存 {len(group_lines)} 局，并更新基线缓存。\n")

    print("\n" + "=" * 68)
    print(f"{'版本组':<12} {'A10猎人局数':<12} {'其他4位老角色弱怪场次(参考)'}")
    print("-" * 68)
    orig_others = ("IRONCLAD", "DEFECT", "NECROBINDER", "REGENT")
    total_silent = 0
    for group in TARGET_GROUPS:
        n = saved_counts[group]
        if n == 0:
            continue
        total_silent += n
        other_fights = sum(saved_baseline.get(group, {}).get(c, {}).get("fights", 0) for c in orig_others)
        print(f"{group:<12} {n:<12} {other_fights}")

    print("-" * 68)
    print(f"合计保存 A10 猎人单人标准局: {total_silent} 局（本次过滤异常战损 {total_outliers} 条）")


if __name__ == "__main__":
    main()