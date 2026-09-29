#!/usr/bin/env python3
"""Import Claude's Markdown candidate pool into the local InfoStream app."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.request import Request, urlopen


FIELD_NAMES = {
    "来源": "source",
    "时间": "published_at",
    "链接": "url",
    "原始链接": "url",
    "互动": "engagement",
    "标签": "tags",
    "中性摘要": "summary",
    "为什么收集": "collection_reason",
    "媒体": "media_label",
    "图片链接": "media_url",
    "图片URL": "media_url",
    "媒体链接": "media_url",
    "媒体URL": "media_url",
    "参考图": "media_url",
    "作者": "author",
    "验证": "verification_status",
    "核验": "verification_status",
}


def split_tags(value: str) -> list[str]:
    return [part.strip() for part in re.split(r"[,，、/|]", value) if part.strip()]


def parse_pool(path: Path) -> list[dict[str, object]]:
    text = path.read_text(encoding="utf-8")
    blocks = re.split(r"(?=^###\s+)", text, flags=re.MULTILINE)
    result: list[dict[str, object]] = []
    for block in blocks:
        if not block.lstrip().startswith("###"):
            continue
        lines = block.splitlines()
        heading = lines[0].replace("###", "", 1).strip()
        if not heading:
            continue
        item: dict[str, object] = {"title": heading, "origin": "claude-candidate-pool"}
        for line in lines[1:]:
            match = re.match(r"^[-*]\s*([^：:]+)[：:](.*)$", line.strip())
            if not match:
                continue
            label, value = match.group(1).strip(), match.group(2).strip()
            field = FIELD_NAMES.get(label)
            if not field or not value or value in {"待评分", "待判断", "—", "-"}:
                continue
            if field == "tags":
                item[field] = split_tags(value)
            elif field == "media_label":
                if any(token in value for token in ["图片", "图像", "截图", "设计图"]):
                    item["media"] = []
                    item["tags"] = list(item.get("tags", [])) + ["视觉参考"]
            elif field == "media_url":
                item["media"] = [{"type": "image", "url": value, "alt": "候选条目的公开参考图"}]
                item["tags"] = list(item.get("tags", [])) + ["视觉参考"]
            else:
                item[field] = value
        if "collection_reason" in item:
            summary = str(item.get("summary", ""))
            reason = str(item.pop("collection_reason"))
            item["summary"] = f"{summary}\n\n采集说明：{reason}".strip()
        if "media_label" in item:
            item.pop("media_label", None)
        if "tags" not in item:
            item["tags"] = []
        result.append(item)
    return result


def send_items(server: str, items: list[dict[str, object]]) -> dict[str, object]:
    from infostream.collect import require_local_server

    server = require_local_server(server)
    payload = json.dumps({"items": items}, ensure_ascii=False).encode("utf-8")
    request = Request(
        f"{server.rstrip('/')}/api/import",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="导入每日候选池 Markdown")
    parser.add_argument("path", type=Path)
    parser.add_argument("--server", default="http://127.0.0.1:8787")
    args = parser.parse_args()
    items = parse_pool(args.path)
    if not items:
        raise SystemExit("没有识别到以 ### 开头的候选条目")
    result = send_items(args.server, items)
    print(json.dumps({"parsed": len(items), **result}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
