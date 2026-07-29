"""
通达信板块解析（本地，不触网）

提供：
  - get_sectors()      -> {industry:{name:{code,members}}, concept:{...}, region:{...}}
  - index_codes_by_type() -> {'industry':[(name,code)], 'concept':[...], 'region':[...]}

数据来源（均在 T0002/hq_cache，纯本地文件）：
  - 概念板块：infoharbor_block.dat 的 #GN_ 段（含板块名、指数代码、成分股）
  - 行业分类：tdxhy.cfg（每行 市场标志|代码|T码|...），按 T 码对股票分组
  - 指数代码/名称：tdxzs3.cfg（名称|代码|?|类型|?|T码）

注意：通达信行业/概念指数(8803xx/8805xx)的历史日线(.day)默认不在 vipdoc 中，
因此 RPS 主体对「行业/概念」采用「成分股后复权收益等权聚合」得到板块相对强弱
（100% 本地数据，且正好满足"解析所有行业/概念成分股"的要求）。板块成分股成员
代码统一归一化为 sz/sh/bj 前缀的本地代码（与 tdx_source._normalize_code 一致）。
"""

import os
import threading

from backend.core import tdx_source as tdx

_sectors_cache = None
_sectors_lock = threading.Lock()

# infoharbor_block.dat 成员前缀 -> 市场
_PREFIX_MARKET = {"0": "sz", "1": "sh", "2": "bj"}

# infoharbor_block.dat 段类型前缀 -> scope
_SECTION_TYPE = {
    "GN": "concept",
    "HY": "industry",
    "DY": "region",
}


def _hq_cache_dir():
    root = tdx.get_config()["vipdoc_root"]
    return os.path.join(os.path.dirname(os.path.abspath(root)), "T0002", "hq_cache")


def _read_text(path):
    for enc in ("gbk", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except Exception:
            continue
    return ""


def _normalize_member(tok):
    """'0#000408' -> 'sz000408'；非法返回 None。"""
    if "#" not in tok:
        return None
    pre, code = tok.split("#", 1)
    mkt = _PREFIX_MARKET.get(pre)
    if not mkt or not code:
        return None
    return mkt + code


def _parse_concept_blocks():
    """解析 infoharbor_block.dat 的 #GN_（概念）段 -> {name:{code,members}}。"""
    path = os.path.join(_hq_cache_dir(), "infoharbor_block.dat")
    out = {}
    if not os.path.exists(path):
        return out
    text = _read_text(path)
    cur_name = None
    cur_code = None
    cur_members = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            # 收尾上一段
            if cur_name is not None:
                out[cur_name] = {"code": cur_code, "members": cur_members}
            # 新段头：#GN_板块名,数量,指数代码,起始,截止,,
            head = line[1:]
            cur_name = None
            cur_code = None
            cur_members = []
            if "_" in head:
                typ, name = head.split("_", 1)
                typ = typ.strip().upper()
                if typ == "GN":
                    cur_name = name.split(",", 1)[0].strip()
                    parts = head.split(",")
                    if len(parts) >= 3:
                        cur_code = parts[2].strip()
            continue
        if cur_name is not None:
            for tok in line.split(","):
                m = _normalize_member(tok.strip())
                if m:
                    cur_members.append(m)
    if cur_name is not None:
        out[cur_name] = {"code": cur_code, "members": cur_members}
    return out


def _parse_industry_blocks():
    """
    解析 tdxhy.cfg（每行 市场标志|代码|T码|...），按 T 码对股票分组。
    返回 {label:{code,members}}，label 尽量用行业名（tdxzs3.cfg 的 T码->名映射），
    查不到则用 T 码本身标注。
    """
    hq = _hq_cache_dir()
    hy_path = os.path.join(hq, "tdxhy.cfg")
    zs_path = os.path.join(hq, "tdxzs3.cfg")
    # T 码 -> 名称（来自 tdxzs3.cfg 末字段）
    tcode_name = {}
    if os.path.exists(zs_path):
        for raw in _read_text(zs_path).splitlines():
            parts = raw.split("|")
            if len(parts) >= 6:
                nm = parts[0].strip()
                tc = parts[5].strip()
                if nm and tc:
                    tcode_name.setdefault(tc, nm)
    groups = {}
    if not os.path.exists(hy_path):
        return groups
    for raw in _read_text(hy_path).splitlines():
        parts = raw.split("|")
        if len(parts) < 3:
            continue
        mkt_flag, code, tcode = parts[0].strip(), parts[1].strip(), parts[2].strip()
        if not code or not tcode:
            continue
        mkt = "sz" if mkt_flag == "0" else ("sh" if mkt_flag == "1" else ("bj" if mkt_flag == "2" else ""))
        if not mkt:
            continue
        norm = mkt + code
        g = groups.setdefault(tcode, {"code": tcode, "members": []})
        g["members"].append(norm)
    # 命名：尽量用行业名；以「行业名」为 key、T 码存于 code（与概念保持同构）
    out = {}
    for tcode, g in groups.items():
        nm = tcode_name.get(tcode, tcode)
        out[nm] = {"code": tcode, "members": g["members"], "tcode": tcode}
    return out


def get_sectors():
    """返回 {industry:{...}, concept:{...}, region:{...}}（进程内缓存）。"""
    global _sectors_cache
    if _sectors_cache is not None:
        return _sectors_cache
    with _sectors_lock:
        if _sectors_cache is None:
            _sectors_cache = {
                "industry": _parse_industry_blocks(),
                "concept": _parse_concept_blocks(),
                "region": {},
            }
    return _sectors_cache


def index_codes_by_type():
    """返回 {'industry':[(name,code)], 'concept':[(name,code)], 'region':[(name,code)]}。"""
    sec = get_sectors()
    out = {}
    for t, d in sec.items():
        out[t] = [(name, info.get("code", name)) for name, info in d.items()]
    return out
