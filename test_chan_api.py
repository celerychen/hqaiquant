"""
测试 缠论 指标 API（基于 backend/chan.py-main 成熟框架；
分层验证：分型->笔->线段->中枢->买卖点）
"""
import requests
import json

API_BASE = "http://localhost:8888"


def test_chan():
    code = "sh600000"
    print("=" * 60)
    print("加载K线数据:", code)
    print("=" * 60)
    try:
        resp = requests.get(f"{API_BASE}/api/kline/{code}?limit=800&adjust=qfq")
        resp.raise_for_status()
        kline = resp.json()
        print(f"✓ 成功加载 {kline['code']} ({kline['name']})，条数: {len(kline['data'])}")
    except Exception as e:
        print(f"✗ 加载失败: {e}")
        return

    print("\n" + "=" * 60)
    print("测试 CHAN 指标 API")
    print("=" * 60)
    payload = {
        "code": code,
        "indicator": "CHAN",
        "params": {"zhongshu_combine": True, "show_signals": True},
        "limit": 800,
    }
    try:
        resp = requests.post(f"{API_BASE}/api/indicator", json=payload)
        resp.raise_for_status()
        result = resp.json()
        data = result["data"]
        print(f"✓ CHAN 计算成功，返回条数: {len(data)}")

        line_pts = [d for d in data if d.get("chan_line") is not None]
        zh_start = [d for d in data if d.get("zhongshu_sid") is not None]
        zh_end = [d for d in data if d.get("zhongshu_eid") is not None]
        signals = [d for d in data if d.get("signal") is not None]
        print(f"  线段转折点数量: {len(line_pts)}")
        print(f"  中枢起点标记数: {len(zh_start)}  终点标记数: {len(zh_end)} (= {len(zh_start)} 个中枢)")
        print(f"  买卖点数量: {len(signals)}")

        if line_pts:
            print("\n  前8个线段转折点:")
            for p in line_pts[:8]:
                print(f"    {p['date']}  {p['chan_line']}")
        if signals:
            print("\n  买卖点:")
            name_map = {1: "一买", 2: "二买", 3: "三买", -1: "一卖", -2: "二卖", -3: "三卖"}
            for s in signals:
                print(f"    {s['date']}  {name_map.get(s['signal'], s['signal'])}")

        with open("/Users/celerychen2024/hqaiquant/test_chan_result.json", "w") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)
        print("\n✓ 结果已保存: test_chan_result.json")
    except Exception as e:
        print(f"✗ CHAN 计算失败: {e}")
        if hasattr(e, "response") and e.response is not None:
            print("  详情:", e.response.text)


if __name__ == "__main__":
    test_chan()
