"""
用户K线标注API
"""
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from pathlib import Path
import json

router = APIRouter()

# 标注数据存储目录
BASE_DIR = Path(__file__).resolve().parent.parent.parent
LABELS_DIR = BASE_DIR / "data" / "labels"
LABELS_DIR.mkdir(parents=True, exist_ok=True)


class LabelRequest(BaseModel):
    code: str
    date: str
    label_type: str  # close_buy, open_buy, open_sell, close_sell


@router.get("/api/label/{code}")
async def get_labels(code: str):
    """获取某股票的所有标注"""
    file_path = LABELS_DIR / f"{code}.json"
    if not file_path.exists():
        return {"labels": []}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read().strip()
            if not content:
                return {"labels": []}
            data = json.loads(content)
            if isinstance(data, list):
                return {"labels": data}
            elif isinstance(data, dict) and "labels" in data:
                return {"labels": data["labels"]}
            else:
                return {"labels": []}
    except Exception as e:
        return {"labels": []}


@router.post("/api/label")
async def save_label(req: LabelRequest):
    """保存标注"""
    file_path = LABELS_DIR / f"{req.code}.json"

    # 读取现有标注
    if file_path.exists():
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read().strip()
                if content:
                    data = json.loads(content)
                    if isinstance(data, list):
                        labels = data
                    elif isinstance(data, dict) and "labels" in data:
                        labels = data["labels"]
                    else:
                        labels = []
                else:
                    labels = []
        except Exception:
            labels = []
    else:
        labels = []

    # 检查是否已存在该日期的标注
    existing_idx = next((i for i, l in enumerate(labels) if l.get("date") == req.date), None)
    if existing_idx is not None:
        labels[existing_idx] = {"date": req.date, "type": req.label_type}
    else:
        labels.append({"date": req.date, "type": req.label_type})

    # 按日期排序
    labels.sort(key=lambda x: x["date"])

    # 保存
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(labels, f, indent=2, ensure_ascii=False)

    return {"success": True}


@router.delete("/api/label")
async def delete_label(code: str = Query(...), date: str = Query(...)):
    """删除标注"""
    file_path = LABELS_DIR / f"{code}.json"
    if not file_path.exists():
        return {"success": True}

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read().strip()
            if not content:
                return {"success": True}
            data = json.loads(content)
            if isinstance(data, list):
                labels = data
            elif isinstance(data, dict) and "labels" in data:
                labels = data["labels"]
            else:
                labels = []
    except Exception:
        return {"success": True}

    # 删除指定日期的标注
    labels = [l for l in labels if l.get("date") != date]

    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(labels, f, indent=2, ensure_ascii=False)

    return {"success": True}
