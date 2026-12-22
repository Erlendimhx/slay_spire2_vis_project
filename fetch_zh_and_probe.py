import json
import zlib
from pathlib import Path
import requests

BASE = "https://spire-codex.com"
HEADERS = {"User-Agent": "STS2-Student-DataViz-Project/1.0"}


def extract_list(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for v in payload.values():
            if isinstance(v, list):
                return v
    return []


def build_zh_dict():
    """1. 拉取官方简体中文静态数据，生成本地映射表 zh_names.json"""
    endpoints = ["cards", "encounters", "monsters", "relics"]
    zh_map = {}

    for ep in endpoints:
        r = requests.get(f"{BASE}/api/{ep}", params={"lang": "zhs"}, headers=HEADERS, timeout=20)
        r.raise_for_status()
        items = extract_list(r.json())
        mapping = {}
        for item in items:
            raw_id = item.get("id")
            name = item.get("name") or item.get("title")
            if raw_id and name:
                mapping[raw_id] = name
        zh_map[ep] = mapping
        print(f"[中文包] {ep:<10} 获取成功，共 {len(mapping)} 条")

    out = Path("zh_names.json")
    out.write_text(json.dumps(zh_map, indent=2, ensure_ascii=False), encoding="utf-8")

    # 抽查几条你项目里高频出现的 ID，验证中文是否对齐
    print("   抽查卡牌 ABRASIVE          ->", zh_map["cards"].get("ABRASIVE"))
    print("   抽查弱怪 CORPSE_SLUGS_WEAK ->", zh_map["encounters"].get("CORPSE_SLUGS_WEAK"))
    print("   抽查Boss TEST_SUBJECT_BOSS ->", zh_map["encounters"].get("TEST_SUBJECT_BOSS"))
    print(f"   已保存至: {out.resolve()}")
    print("-" * 60)


def probe_bulk_export():
    """2. 探测官方批量导出接口：看清单有哪些版本 + 偷看第一行是否含楼层日志"""
    r_man = requests.get(f"{BASE}/api/exports/runs/manifest", headers=HEADERS, timeout=20)
    print(f"[导出清单] 状态码: {r_man.status_code}")
    if r_man.status_code == 200:
        man = r_man.json()
        print("   清单顶层字段:", list(man.keys()))
        if "versions" in man:
            vers = man["versions"]
            if isinstance(vers, dict):
                print("   包含的版本数:", len(vers), "| 部分示例:", list(vers.keys())[:10])
            elif isinstance(vers, list):
                print("   包含的版本数:", len(vers), "| 部分示例:", vers[:5])
        else:
            print("   清单预览:", str(man)[:350])

    # 流式只读前 1 行（最多读 1MB 立刻断开，不会下载整个文件）
    r_stream = requests.get(
        f"{BASE}/api/exports/runs",
        params={"version": "v0.113.1"},
        headers=HEADERS,
        stream=True,
        timeout=25,
    )
    print(f"[导出样本 v0.113.1] 状态码: {r_stream.status_code} | 最终地址: {r_stream.url}")
    if r_stream.status_code == 200:
        is_gz = None
        dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
        buf = b""
        for chunk in r_stream.iter_content(chunk_size=65536):
            if not chunk:
                break
            if is_gz is None:
                is_gz = chunk.startswith(b"\x1f\x8b")
            buf += dec.decompress(chunk) if is_gz else chunk
            if b"\n" in buf or len(buf) > 1024 * 1024:
                break
        r_stream.close()

        first_line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip()
        try:
            obj = json.loads(first_line)
            keys = list(obj.keys())
            print("   单行顶层字段:", keys)
            print("   是否包含楼层历史 map_point_history:", "map_point_history" in obj)
            print("   是否包含 players 列表:", "players" in obj)
        except Exception as e:
            print("   首行解析失败:", e, "| 原始前200字:", first_line[:200])
    else:
        r_stream.close()
        print("   返回内容:", r_stream.text[:200])


if __name__ == "__main__":
    build_zh_dict()
    probe_bulk_export()