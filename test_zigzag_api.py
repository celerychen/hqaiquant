"""
测试 ZigZag 指标 API
"""
import requests
import json

API_BASE = "http://localhost:8888"

def test_zigzag():
    # 1. 先加载一只股票的K线数据（参考前端 loadKline 逻辑）
    print("=" * 60)
    print("步骤1: 加载K线数据")
    print("=" * 60)

    code = "sh600000"  # 浦发银行（使用正确的格式）
    url = f"{API_BASE}/api/kline/{code}?limit=500&adjust=qfq"

    try:
        resp = requests.get(url)
        resp.raise_for_status()
        kline_data = resp.json()
        print(f"✓ 成功加载 {kline_data['code']} ({kline_data['name']})")
        print(f"  数据条数: {len(kline_data['data'])}")
        print(f"  日期范围: {kline_data['data'][0]['date']} ~ {kline_data['data'][-1]['date']}")
    except Exception as e:
        print(f"✗ 加载K线数据失败: {e}")
        return

    # 2. 测试 ZigZag 指标 API
    print("\n" + "=" * 60)
    print("步骤2: 测试 ZigZag 指标 API")
    print("=" * 60)

    zigzag_url = f"{API_BASE}/api/indicator"
    payload = {
        "code": code,
        "indicator": "ZIGZAG",
        "params": {
            "depth": 12,
            "deviation": 5,
            "backstep": 3
        },
        "limit": 500
    }

    try:
        resp = requests.post(zigzag_url, json=payload)
        resp.raise_for_status()
        result = resp.json()

        print(f"✓ ZigZag 指标计算成功")
        print(f"  返回数据条数: {len(result['data'])}")

        # 统计转折点数量
        zigzag_points = [d for d in result['data'] if d['zigzag'] is not None]
        print(f"  转折点数量: {len(zigzag_points)}")

        if zigzag_points:
            print("\n  前10个转折点:")
            for i, point in enumerate(zigzag_points[:10]):
                print(f"    {i+1}. 日期: {point['date']}, 价格: {point['zigzag']}")

        # 3. 保存结果到文件（供前端测试用）
        print("\n" + "=" * 60)
        print("步骤3: 保存测试结果")
        print("=" * 60)

        output_file = "/Users/celerychen2024/hqaiquant/test_zigzag_result.json"
        with open(output_file, 'w') as f:
            json.dump(result, f, indent=2, ensure_ascii=False)
        print(f"✓ 测试结果已保存到: {output_file}")

    except Exception as e:
        print(f"✗ ZigZag 指标计算失败: {e}")
        if hasattr(e, 'response') and e.response is not None:
            print(f"  错误详情: {e.response.text}")
        return

    print("\n" + "=" * 60)
    print("测试完成！")
    print("=" * 60)

if __name__ == "__main__":
    test_zigzag()
